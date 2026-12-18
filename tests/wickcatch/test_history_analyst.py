"""Unit and Hypothesis property tests for historical wick scanner and post-hoc LLM analyst."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.rpc.api_server.api_wick import _list_saved_llm_analyses
from freqtrade.wickcatch.adapter_strategy import PROTECTIVE_EXIT_REASONS, WickCatchRuntime
from freqtrade.wickcatch.core.prob_model import HARD_STOP_LOSS
from freqtrade.wickcatch.history_analyst import (
    Bar1m,
    _build_pinned_transport,
    build_llm_analysis_bundle,
    parse_llm_review_payload,
    run_posthoc_llm_analysis,
    scan_historical_wicks,
    strip_emojis,
)


def _synth_bars(n: int = 80, spike_idx: int = 40, spike_drop: float = 0.015) -> list[Bar1m]:
    base_ts = 1_797_580_000_000
    bars: list[Bar1m] = []
    px = 100.0
    for i in range(n):
        ts = base_ts + i * 60_000
        if i == spike_idx:
            op = px
            lo = px * (1.0 - spike_drop)
            cl = px * (1.0 - spike_drop * 0.35)
            hi = px * 1.0005
            bars.append(Bar1m(ts, op, hi, lo, cl, 120.0))
            px = cl
        else:
            delta = 0.0004 if i % 2 == 0 else -0.0003
            op = px
            cl = px * (1.0 + delta)
            hi = max(op, cl) * 1.0003
            lo = min(op, cl) * 0.9997
            bars.append(Bar1m(ts, op, hi, lo, cl, 15.0))
            px = cl
    return bars


@settings(max_examples=30, deadline=None)
@given(
    spike_drop=st.floats(min_value=0.004, max_value=0.12, allow_nan=False, allow_infinity=False),
    future_shock=st.floats(min_value=-0.25, max_value=0.25, allow_nan=False, allow_infinity=False),
)
def test_pbt_historical_scanner_causality_and_bounds(
    spike_drop: float, future_shock: float
) -> None:
    bars_a = _synth_bars(n=80, spike_idx=35, spike_drop=spike_drop)
    bars_b = list(bars_a)
    # Perturb strictly future bars after index 35; pre-wick sigma_mad/z_score must match.
    for j in range(36, 80):
        old = bars_b[j]
        scale = max(0.2, 1.0 + future_shock)
        bars_b[j] = Bar1m(
            old.ts_ms,
            old.open * scale,
            old.high * scale,
            old.low * scale,
            old.close * scale,
            old.volume,
        )

    res_a = scan_historical_wicks({"BTC/USDT": bars_a}, min_dd=0.002, min_z=2.0)
    res_b = scan_historical_wicks({"BTC/USDT": bars_b}, min_dd=0.002, min_z=2.0)

    ts_target = bars_a[35].ts_ms
    hit_a = next((x for x in res_a["items"] if x["ts_ms"] == ts_target), None)
    hit_b = next((x for x in res_b["items"] if x["ts_ms"] == ts_target), None)
    assert hit_a is not None
    assert hit_b is not None
    assert hit_a["sigma_mad"] == pytest.approx(hit_b["sigma_mad"], rel=0.0, abs=1e-12)
    assert hit_a["z_score"] == pytest.approx(hit_b["z_score"], rel=0.0, abs=1e-12)
    assert hit_a["drawdown"] == pytest.approx(spike_drop, rel=1e-6)
    assert hit_a["shadow_exit_reason"] in PROTECTIVE_EXIT_REASONS
    assert hit_a["max_rebound_pct"] >= 0.0
    assert hit_a["max_adverse_pct"] >= 0.0
    assert hit_a["shadow_pnl_bps"] >= -(HARD_STOP_LOSS + 0.001) * 10000.0 - 1e-4
    candle_ts = [c[0] for c in hit_a["candles"]]
    assert candle_ts == sorted(candle_ts)
    assert ts_target in candle_ts


@settings(max_examples=40, deadline=None)
@given(
    headline=st.text(min_size=1, max_size=40),
    warn=st.text(min_size=1, max_size=40),
)
def test_pbt_parse_llm_review_strips_emojis_and_returns_valid_shape(
    headline: str, warn: str
) -> None:
    raw = json.dumps(
        {
            "headline": f"\U0001f680 {headline}",
            "regime_audit": "ok \u2705",
            "risk_warnings": [f"\u26a0\ufe0f {warn}"],
            "parameter_suggestions": ["keep hard stop at -15%"],
            "beginner_takeaway": "stay disciplined \U0001f4c8",
        },
        ensure_ascii=False,
    )
    parsed = parse_llm_review_payload(f"```json\n{raw}\n```")
    for field in ("headline", "regime_audit", "beginner_takeaway", "raw_text"):
        assert strip_emojis(parsed[field]) == parsed[field]
    for item in parsed["risk_warnings"]:
        assert strip_emojis(item) == item


def test_bundle_export_and_ledger_llm_analysis_persistence(tmp_path: Path) -> None:
    bars = _synth_bars(n=80, spike_idx=35, spike_drop=0.018)
    scanned = scan_historical_wicks({"BTC/USDT": bars}, min_dd=0.002, min_z=2.0)
    assert scanned["summary"]["total_wicks"] >= 1
    first_id = scanned["items"][0]["id"]

    bundle_batch = build_llm_analysis_bundle(scan_result=scanned, scope="batch")
    assert bundle_batch["json_bundle"]["schema"] == "wick_llm_research_bundle_v1"
    assert "| 时间 (UTC) |" in bundle_batch["markdown_dossier"]

    bundle_single = build_llm_analysis_bundle(
        scan_result=scanned, scope="single", wick_id=first_id
    )
    assert len(bundle_single["json_bundle"]["wicks"]) == 1
    assert bundle_single["json_bundle"]["wicks"][0]["id"] == first_id

    cfg = {
        "dry_run": False,
        "cancel_open_orders_on_exit": False,
        "manual_approval_required": True,
        "user_data_dir": str(tmp_path),
        "exchange": {"name": "binance", "pair_whitelist": ["BTC/USDT"]},
        "wick_catch": {"execution_policy": "observe_only", "enable_ro_feeds": False},
        "internals": {"process_throttle_secs": 1},
    }
    rt = WickCatchRuntime(config=cfg, ledger_path=tmp_path / "ledger.sqlite", start_feeds=False)
    try:
        rt.feeds.update(
            venue="ref",
            symbol="SOL/USDT",
            price=98.0,
            high=100.0,
            low=97.5,
            candle_open=100.0,
            candle_ts_ms=1_797_580_000_000,
            ts_ms=1_797_580_005_000,
        )
        hb = rt.build_heartbeat()
        assert len(hb["basket_coins"]) == 1
        assert hb["basket_coins"][0]["symbol"] == "SOL"
        assert hb["basket_coins"][0]["dropping"] is True

        rt.record_llm_analysis(
            {
                "analysis_id": "llm-abc123",
                "ts_ms": 1_797_580_010_000,
                "provider_name": "local-8001",
                "model": "qwen4",
                "headline": "test headline",
                "regime_audit": "audit text",
                "risk_warnings": ["w1"],
                "parameter_suggestions": ["s1"],
                "beginner_takeaway": "takeaway",
            }
        )
        rt.ledger.flush(timeout_s=3.0)
        saved = _list_saved_llm_analyses(rt.ledger.reader(), limit=10)
        assert len(saved) == 1
        assert saved[0]["analysis_id"] == "llm-abc123"
        assert saved[0]["headline"] == "test headline"
    finally:
        rt.close()


@settings(max_examples=20, deadline=None)
@given(
    activate_provider=st.booleans(),
    headline=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",)),
        min_size=1,
        max_size=30,
    ),
)
def test_pbt_posthoc_llm_analysis_uses_real_llm_store_runtime(
    tmp_path_factory: pytest.TempPathFactory,
    activate_provider: bool,
    headline: str,
) -> None:
    """Bug-to-PBT regression (Fixes #23): real LLMStore resolution works active or fallback."""
    tmp = tmp_path_factory.mktemp("llm_store_pbt")
    cfg = {
        "dry_run": False,
        "user_data_dir": str(tmp),
        "llm": {
            "enabled": True,
            "provider_name": "Local Qwen 8001",
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "himalaya-qwen4-35b-a3b-uncensored",
            "api_key": "",
            "audit_db_path": str(tmp / "llm_audit.sqlite"),
            "master_key_path": str(tmp / ".llm_master.key"),
        },
    }
    from freqtrade.llm.manager import create_llm_store

    store = create_llm_store(cfg)
    provs = store.list_providers()
    assert len(provs) == 1
    if activate_provider:
        store.activate_provider(provs[0].id)

    bars = _synth_bars(n=80, spike_idx=35, spike_drop=0.018)
    scanned = scan_historical_wicks({"BTC/USDT": bars}, min_dd=0.002, min_z=2.0)
    bundle = build_llm_analysis_bundle(scan_result=scanned, scope="batch")

    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://127.0.0.1:8001/v1/chat/completions"
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "headline": f"\U0001f680 {headline}",
                                "regime_audit": "ok",
                                "risk_warnings": ["w1"],
                                "parameter_suggestions": ["s1"],
                                "beginner_takeaway": "summary",
                            },
                            ensure_ascii=False,
                        )
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }
        return httpx.Response(200, json=payload)

    res = asyncio.run(
        run_posthoc_llm_analysis(
            config=cfg,
            bundle=bundle,
            transport=httpx.MockTransport(_handler),
        )
    )
    assert res["model"] == "himalaya-qwen4-35b-a3b-uncensored"
    assert res["base_url"] == "http://127.0.0.1:8001/v1"
    assert strip_emojis(res["headline"]) == res["headline"]
    assert res["prompt_tokens"] == 100
    assert res["completion_tokens"] == 50

    # Regression (Fixes #25): real PinnedAsyncHTTPTransport builds without invalid kwargs.
    real_transport = _build_pinned_transport(cfg)
    assert isinstance(real_transport, httpx.AsyncHTTPTransport)
