"""FastAPI REST and dedicated WebSocket endpoints for WickCatch (/api/v1/wick/*).

- Read-only endpoints (``/status``, ``/episodes``, ``/episodes/by-id``,
  ``/exports``, ``/replays``, ``/events``) work in ``freqtrade webserver`` mode
  via ``get_rpc_optional()`` and ``WickLedgerReader`` (matching ``api_llm.py``).
- Control endpoints (``/admission``, ``/halt``, ``/cancel``) require an active
  ``WickCatchRuntime`` attached to the running strategy, and in ``live`` mode
  require explicit ``confirm_symbol``.
- ``/api/v1/wick/ws`` binds ``token: str | None = Depends(validate_ws_token)``
  directly and returns immediately when falsy (``validate_ws_token`` closes the
  socket with 1008 and returns ``None`` without raising). It is mounted WITHOUT
  ``router``-level ``http_basic_or_jwt_token`` (same as ``api_ws.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from freqtrade.constants import Config
from freqtrade.rpc.api_server.api_auth import validate_ws_token
from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional
from freqtrade.rpc.rpc import RPC
from freqtrade.wickcatch import mode_code
from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime
from freqtrade.wickcatch.core.engine import Admission, parse_execution_policy
from freqtrade.wickcatch.history_analyst import (
    Bar1m,
    build_llm_analysis_bundle,
    coerce_bars,
    run_posthoc_llm_analysis,
    scan_historical_wicks,
)
from freqtrade.wickcatch.ledger import WickLedgerReader, ledger_path_for_mode
from freqtrade.wickcatch.telemetry import WS_CLOSE_RESYNC


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/wick", tags=["WickCatch"])
ws_router = APIRouter(prefix="/wick", tags=["WickCatch"])


class AdmissionRequest(BaseModel):
    symbol: str
    state: Literal["OPEN", "DRAINING"]
    confirm_symbol: str | None = None


class HaltRequest(BaseModel):
    action: Literal["halt", "resume"]
    confirm_symbol: str | None = None
    note: str = Field(default="", max_length=500)


class CancelRequest(BaseModel):
    order_ids: list[str]
    confirm_symbol: str | None = None


class EpisodeFilterBody(BaseModel):
    filter: dict[str, Any] = Field(default_factory=dict)


class HistoryAnalyzeRequest(BaseModel):
    scope: Literal["batch", "single"] = "batch"
    wick_id: str | None = None
    symbol: list[str] | None = None
    min_z: float = Field(default=2.0, ge=0.5, le=20.0)
    min_dd: float = Field(default=0.0015, ge=0.0005, le=0.5)
    limit: int = Field(default=120, ge=1, le=500)
    question: str = Field(default="", max_length=500)


class HistoryBundleRequest(BaseModel):
    scope: Literal["batch", "single"] = "batch"
    wick_id: str | None = None
    symbol: list[str] | None = None
    min_z: float = Field(default=2.0, ge=0.5, le=20.0)
    min_dd: float = Field(default=0.0015, ge=0.0005, le=0.5)
    limit: int = Field(default=120, ge=1, le=500)
    question: str = Field(default="", max_length=500)


_REF_OHLCV_CACHE: dict[str, tuple[float, dict[int, Bar1m]]] = {}
_REF_CACHE_TTL_S = 60.0


def _fetch_okx_ref_bars_cached(symbols: list[str], limit: int = 300) -> dict[str, dict[int, Bar1m]]:
    """Best-effort cached public OKX 1m candle lookup for cross-venue historical alignment."""
    import time as _time

    now = _time.monotonic()
    out: dict[str, dict[int, Bar1m]] = {}
    missing: list[str] = []
    for sym in symbols:
        cached = _REF_OHLCV_CACHE.get(sym)
        if cached is not None and (now - cached[0]) < _REF_CACHE_TTL_S:
            out[sym] = cached[1]
        else:
            missing.append(sym)
    if not missing:
        return out
    try:
        import ccxt

        ex = ccxt.okx({"enableRateLimit": True, "timeout": 3500})
        for sym in missing:
            try:
                raw = ex.fetch_ohlcv(sym, timeframe="1m", limit=limit)
                bars = coerce_bars(raw or [])
                indexed = {b.ts_ms: b for b in bars}
                _REF_OHLCV_CACHE[sym] = (now, indexed)
                out[sym] = indexed
            except Exception:
                logger.debug("OKX historical 1m fetch skipped for %s", sym, exc_info=True)
    except Exception:
        logger.debug("OKX historical 1m client unavailable", exc_info=True)
    return out


def _scan_history_for_request(
    *,
    config: Config,
    rpc: RPC | None,
    symbols: list[str] | None,
    min_z: float,
    min_dd: float,
    limit: int,
    include_okx: bool = True,
) -> dict[str, Any]:
    import time as _time

    rt = _runtime_from_rpc(rpc)
    raw_bars = rt.get_recent_bars() if rt is not None else {}
    if symbols:
        sym_set = set(symbols)
        raw_bars = {s: rows for s, rows in raw_bars.items() if s in sym_set}
    bars_by_sym = {s: coerce_bars(rows) for s, rows in raw_bars.items() if rows}
    ref_bars = (
        _fetch_okx_ref_bars_cached(list(bars_by_sym.keys()))
        if (include_okx and bars_by_sym)
        else {}
    )
    cfg = rt.cfg if rt is not None else None
    scanned = scan_historical_wicks(
        bars_by_sym,
        ref_bars_by_symbol=ref_bars,
        min_dd=min_dd,
        min_z=min_z,
        limit=limit,
        **({"cfg": cfg} if cfg is not None else {}),
    )
    return {
        **scanned,
        "symbols_scanned": sorted(bars_by_sym.keys()),
        "bars_per_symbol": {s: len(v) for s, v in bars_by_sym.items()},
        "okx_aligned": bool(ref_bars),
        "generated_at_ms": int(_time.time() * 1000),
    }


def _list_saved_llm_analyses(reader: WickLedgerReader, limit: int = 20) -> list[dict[str, Any]]:
    import sqlite3

    if not reader.path.exists():
        return []
    con = sqlite3.connect(f"file:{reader.path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT seq, ts_ms, payload_json FROM events "
            "WHERE kind = 'METRIC' AND payload_json LIKE '%\"wick_llm_review\"%' "
            "ORDER BY seq DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
            if payload.get("kind") == "wick_llm_review":
                out.append({"seq": int(row["seq"]), **payload})
        except Exception:
            logger.debug("Skipping malformed wick_llm_review row", exc_info=True)
            continue
    return out


def _is_runtime(obj: Any) -> bool:
    if isinstance(obj, WickCatchRuntime):
        return True
    return type(obj).__name__ == "WickCatchRuntime" and callable(getattr(obj, "build_status", None))


def _runtime_from_rpc(rpc: RPC | None) -> WickCatchRuntime | None:
    if rpc is None:
        return None
    ft = getattr(rpc, "_freqtrade", None)
    if ft is None:
        return None
    direct = getattr(ft, "wick_runtime", None)
    if _is_runtime(direct):
        return direct
    strat = getattr(ft, "strategy", None)
    rt = getattr(strat, "runtime", None) if strat is not None else None
    return rt if _is_runtime(rt) else None


def _require_runtime(rpc: RPC | None) -> WickCatchRuntime:
    rt = _runtime_from_rpc(rpc)
    if rt is None:
        raise HTTPException(status_code=503, detail="WickCatch runtime is not active.")
    return rt


def _reader_for(config: Config, rpc: RPC | None) -> WickLedgerReader:
    rt = _runtime_from_rpc(rpc)
    if rt is not None:
        return rt.ledger.reader()
    user_data = Path(config.get("user_data_dir") or "user_data")
    return WickLedgerReader(ledger_path_for_mode(user_data, mode_code(config)))


def _open_orders_for_rpc(rpc: RPC | None, symbol: str | None = None) -> list[dict[str, Any]]:
    if rpc is None:
        return []
    try:
        from freqtrade.persistence import Trade

        trades = Trade.get_open_trades()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for trade in trades:
        if symbol is not None and trade.pair != symbol:
            continue
        for o in trade.open_orders:
            out.append(
                {
                    "order_id": str(o.order_id),
                    "symbol": str(trade.pair),
                    "side": "sell" if o.ft_order_side == "sell" else "buy",
                    "price": float(o.safe_price or 0.0),
                    "qty": float(o.safe_remaining or 0.0),
                    "tier": None,
                }
            )
    return out


def _open_positions_for_rpc(rpc: RPC | None) -> tuple[dict[str, float], dict[str, int]]:
    if rpc is None:
        return {}, {}
    try:
        from freqtrade.persistence import Trade

        trades = Trade.get_open_trades()
    except Exception:
        return {}, {}
    qty: dict[str, float] = {}
    cnt: dict[str, int] = {}
    for trade in trades:
        qty[trade.pair] = qty.get(trade.pair, 0.0) + float(trade.amount or 0.0)
        cnt[trade.pair] = cnt.get(trade.pair, 0) + len(trade.open_orders)
    return qty, cnt


@router.get("/status")
def get_status(config: Config = Depends(get_config)) -> dict[str, Any]:
    rpc = get_rpc_optional()
    rt = _runtime_from_rpc(rpc)
    if rt is not None:
        pqty, ocnt = _open_positions_for_rpc(rpc)
        return rt.build_status(position_qty=pqty, open_counts=ocnt)
    reader = _reader_for(config, rpc)
    _, head = reader.list_events(after_seq=0, limit=1)
    admissions = reader.load_admissions()
    whitelist = list(config.get("exchange", {}).get("pair_whitelist") or ())
    return {
        "mode": mode_code(config),
        "execution_policy": parse_execution_policy(
            config.get("wick_catch", {}).get("execution_policy")
        ).value,
        "run_id": "",
        "boot_state": "SHUTTING_DOWN",
        "head_seq": head,
        "halted_reason": "readonly_webserver_mode",
        "manual_approval_required": True,
        "symbols": [
            {
                "symbol": sym,
                "admission": admissions.get(sym, Admission.OPEN).value,
                "effective_admission": admissions.get(sym, Admission.OPEN).value,
                "fsm_state": "IDLE",
                "position_qty": 0.0,
                "open_order_count": 0,
                "budget_used": 0.0,
                "last_episode_ts_ms": None,
            }
            for sym in whitelist
        ],
    }


@router.get("/snapshot")
def get_snapshot(config: Config = Depends(get_config)) -> dict[str, Any]:
    rpc = get_rpc_optional()
    rt = _runtime_from_rpc(rpc)
    if rt is not None:
        return rt.telemetry.snapshot()
    reader = _reader_for(config, rpc)
    events, head = reader.list_events(after_seq=0, limit=500)
    return {
        "kind": "snapshot",
        "reset": True,
        "run_id": "",
        "mode": mode_code(config),
        "execution_policy": parse_execution_policy(
            config.get("wick_catch", {}).get("execution_policy")
        ).value,
        "head_seq": head,
        "symbols": [],
        "events": events,
    }


@router.get("/events")
def get_events(
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=5000),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    events, head = _reader_for(config, rpc).list_events(after_seq=after_seq, limit=limit)
    return {"events": events, "head_seq": head}


@router.post("/admission")
def post_admission(body: AdmissionRequest) -> dict[str, Any]:
    rpc = get_rpc_optional()
    rt = _require_runtime(rpc)
    if rt.mode == "live" and body.confirm_symbol != body.symbol:
        raise HTTPException(
            status_code=400,
            detail=f"live mode requires confirm_symbol == {body.symbol!r}.",
        )
    try:
        seq = rt.set_admission(body.symbol, Admission(body.state), changed_by="web")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Never cancel orders silently on admission change; report remaining open orders.
    return {
        "symbol": body.symbol,
        "admission": body.state,
        "changed_seq": seq,
        "open_orders": _open_orders_for_rpc(rpc, symbol=body.symbol),
    }


@router.post("/halt")
def post_halt(body: HaltRequest) -> dict[str, Any]:
    rpc = get_rpc_optional()
    rt = _require_runtime(rpc)
    if rt.mode == "live" and body.action == "resume" and body.confirm_symbol != "RESUME":
        raise HTTPException(
            status_code=400, detail="live resume requires confirm_symbol == 'RESUME'."
        )
    pqty, _ = _open_positions_for_rpc(rpc)
    try:
        seq = rt.halt_or_resume(body.action, note=body.note, open_positions=pqty)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "halted_reason": rt.halted_reason,
        "boot_state": rt.boot_state.value,
        "changed_seq": seq,
    }


@router.post("/cancel")
def post_cancel(body: CancelRequest) -> dict[str, Any]:
    """D2 conservative explicit open-order cancel confirmation endpoint."""
    rpc = get_rpc_optional()
    rt = _require_runtime(rpc)
    if rpc is None:
        raise HTTPException(status_code=503, detail="RPC is not active.")
    open_orders = _open_orders_for_rpc(rpc)
    by_id = {o["order_id"]: o for o in open_orders}
    if rt.mode == "live":
        symbols = {by_id[oid]["symbol"] for oid in body.order_ids if oid in by_id}
        if len(symbols) != 1 or body.confirm_symbol not in symbols:
            raise HTTPException(
                status_code=400,
                detail="live cancel requires confirm_symbol matching the target symbol.",
            )
    cancelled: list[str] = []
    failed: list[dict[str, str]] = []
    try:
        from freqtrade.persistence import Trade

        trades = Trade.get_open_trades()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    order_to_trade = {str(o.order_id): int(t.id) for t in trades for o in t.open_orders}
    for oid in body.order_ids:
        tid = order_to_trade.get(oid)
        if tid is None:
            failed.append({"order_id": oid, "detail": "open order not found"})
            continue
        try:
            rpc._rpc_cancel_open_order(tid)
            cancelled.append(oid)
        except Exception as exc:
            failed.append({"order_id": oid, "detail": str(exc)})
    return {"cancelled": cancelled, "failed": failed}


@router.get("/episodes")
def get_episodes(
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    symbol: list[str] | None = Query(default=None),
    regime: list[str] | None = Query(default=None),
    outcome: list[str] | None = Query(default=None),
    mode: str | None = Query(default=None),
    from_ms: int | None = Query(default=None),
    to_ms: int | None = Query(default=None),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    return _reader_for(config, rpc).list_episodes(
        symbols=symbol,
        regimes=regime,
        outcomes=outcome,
        mode=mode,
        from_ms=from_ms,
        to_ms=to_ms,
        cursor=cursor,
        limit=limit,
    )


@router.get("/episodes/by-id")
def get_episode_by_id(
    episode_id: str = Query(...),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    detail = _reader_for(config, rpc).get_episode(episode_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"episode not found: {episode_id}")
    return detail


@router.post("/exports")
def post_exports(
    body: EpisodeFilterBody, config: Config = Depends(get_config)
) -> StreamingResponse:
    rpc = get_rpc_optional()
    reader = _reader_for(config, rpc)
    return StreamingResponse(
        reader.iter_export_jsonl(body.filter), media_type="application/x-ndjson"
    )


@router.post("/replays")
def post_replays(body: EpisodeFilterBody, config: Config = Depends(get_config)) -> dict[str, Any]:
    rpc = get_rpc_optional()
    return _reader_for(config, rpc).run_replay(body.filter)


@router.get("/history/wicks")
async def get_history_wicks(
    symbol: list[str] | None = Query(default=None),
    min_z: float = Query(default=2.0, ge=0.5, le=20.0),
    min_dd: float = Query(default=0.0015, ge=0.0005, le=0.5),
    limit: int = Query(default=120, ge=1, le=500),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    return await asyncio.to_thread(
        _scan_history_for_request,
        config=config,
        rpc=rpc,
        symbols=symbol,
        min_z=min_z,
        min_dd=min_dd,
        limit=limit,
        include_okx=True,
    )


@router.post("/history/llm-bundle")
async def post_history_llm_bundle(
    body: HistoryBundleRequest,
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    scanned = await asyncio.to_thread(
        _scan_history_for_request,
        config=config,
        rpc=rpc,
        symbols=body.symbol,
        min_z=body.min_z,
        min_dd=body.min_dd,
        limit=body.limit,
        include_okx=True,
    )
    return build_llm_analysis_bundle(
        scan_result=scanned,
        scope=body.scope,
        wick_id=body.wick_id,
        question=body.question,
    )


@router.post("/history/analyze")
async def post_history_analyze(
    body: HistoryAnalyzeRequest,
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    rt = _runtime_from_rpc(rpc)
    scanned = await asyncio.to_thread(
        _scan_history_for_request,
        config=config,
        rpc=rpc,
        symbols=body.symbol,
        min_z=body.min_z,
        min_dd=body.min_dd,
        limit=body.limit,
        include_okx=True,
    )
    bundle = build_llm_analysis_bundle(
        scan_result=scanned,
        scope=body.scope,
        wick_id=body.wick_id,
        question=body.question,
    )
    try:
        result = await run_posthoc_llm_analysis(
            config=config,
            bundle=bundle,
            question=body.question,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Post-hoc Wick LLM analysis failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"LLM 分析调用失败: {exc}") from exc
    if rt is not None:
        rt.record_llm_analysis(result)
    return result


@router.get("/history/analyses")
def get_history_analyses(
    limit: int = Query(default=20, ge=1, le=100),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    rpc = get_rpc_optional()
    reader = _reader_for(config, rpc)
    return {"items": _list_saved_llm_analyses(reader, limit=limit)}


@ws_router.websocket("/ws")
async def wick_ws_endpoint(  # noqa: C901
    websocket: WebSocket,
    token: str | None = Depends(validate_ws_token),
) -> None:
    if not token:
        return
    rpc = get_rpc_optional()
    rt = _runtime_from_rpc(rpc)
    if rt is None:
        await websocket.close(code=1013, reason="WickCatch runtime unavailable")
        return
    await websocket.accept()
    hub = rt.telemetry
    hub.bind_loop(asyncio.get_running_loop())
    client = hub.register()

    async def _sender() -> None:
        while True:
            if client.overflowed:
                await websocket.close(code=WS_CLOSE_RESYNC, reason="event queue overflow")
                return
            frame = await client.queue.get()
            if client.overflowed:
                await websocket.close(code=WS_CLOSE_RESYNC, reason="event queue overflow")
                return
            await websocket.send_json(frame)

    async def _receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            mtype = msg.get("type")
            if mtype == "hello":
                after_seq = int(msg.get("after_seq") or 0)
                client_run_id = msg.get("run_id")
                needs_snap, missed = hub.replay_since(after_seq, client_run_id)
                if needs_snap:
                    hub.enqueue_frame(client, hub.snapshot())
                else:
                    for ev in missed:
                        if not hub.enqueue_frame(client, ev):
                            return
                hub.enqueue_frame(client, hub.build_heartbeat())
            elif mtype == "visibility":
                hub.set_visibility(client, bool(msg.get("visible", True)))

    sender_task = asyncio.create_task(_sender())
    receiver_task = asyncio.create_task(_receiver())
    try:
        done, pending = await asyncio.wait(
            {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                logger.debug("Wick WS task ended: %s", exc)
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(client)
