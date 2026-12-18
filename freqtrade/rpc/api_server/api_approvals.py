"""FastAPI REST endpoints for Human-in-the-Loop Manual Approval Queue (/api/v1/approvals)."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field

from freqtrade.constants import Config
from freqtrade.rpc.api_server.deps import get_config, get_rpc, get_rpc_optional
from freqtrade.rpc.approval import SignalApprovalManager
from freqtrade.rpc.rpc import RPC


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/approvals", tags=["Approvals"])


class SizingOptionOut(BaseModel):
    label: str
    fraction: float
    stake_amount: float
    notional: float
    max_loss_usdt: float | None = None
    min_notional: float = 0.0
    meets_min_notional: bool


class RetreatPlanOut(BaseModel):
    hard_stop: str = ""
    invalidation_exit: str = ""
    profit_protection: str = ""
    time_and_fallback: str = ""
    stop_distance_pct: float | None = None
    tp_distance_pct: float | None = None
    max_margin_loss_pct: float | None = None
    breakeven_price: float | None = None
    risk_reward_ratio: float | None = None


class PendingSignalOut(BaseModel):
    id: str
    kind: Literal["entry", "exit", "cancel"]
    pair: str
    side: str
    trade_id: int | None = None
    ref_price: float
    stake_amount: float
    leverage: float
    notional: float
    stoploss_price: float | None = None
    take_profit_price: float | None = None
    timeframe: str
    entry_tag: str
    confidence: float | None = None
    risk_scale: float | None = None
    reasoning: str
    trace_id: str
    ta_summary: str
    account_summary: str
    risk_note: str
    brief_text: str
    created_at: str
    expires_at: str
    ttl_remaining_secs: int
    available_margin: float = 0.0
    min_notional: float = 0.0
    sizing_options: list[SizingOptionOut] = Field(default_factory=list)
    retreat_plan: RetreatPlanOut | None = None
    bluf: str = ""
    strategy_name: str = ""
    status: str
    decision_note: str
    decision_channel: Literal["web", "discord", "telegram", "system"] | None = None
    decided_at: str | None = None
    executed_trade_id: int | None = None
    limit_price: float | None = None


class ApprovalsListOut(BaseModel):
    manual_approval_required: bool
    pending: list[PendingSignalOut]
    recent: list[PendingSignalOut]


class ApproveSignalRequest(BaseModel):
    position_fraction: Literal[1.0, 0.75, 0.5, 0.25] | None = None
    stake_amount: float | None = Field(default=None, gt=0.0)
    leverage: float | None = Field(default=None, ge=1.0, le=125.0)
    use_min_stake: bool = False
    note: str = Field(default="", max_length=500)


class RejectSignalRequest(BaseModel):
    note: str = Field(default="", max_length=500)


class ApprovalActionOut(BaseModel):
    ok: bool
    signal: PendingSignalOut | None = None
    detail: str


def _get_approval_manager(rpc: RPC | None) -> SignalApprovalManager | None:
    if rpc is None:
        return None
    ft = getattr(rpc, "_freqtrade", None)
    if ft is None:
        return None
    mgr = getattr(ft, "approval_manager", None)
    if isinstance(mgr, SignalApprovalManager):
        return mgr
    if mgr is not None and callable(getattr(mgr, "list_state", None)):
        return mgr
    return None


@router.get("", response_model=ApprovalsListOut)
def get_approvals(
    config: Config = Depends(get_config),
) -> ApprovalsListOut:
    rpc = get_rpc_optional()
    mgr = _get_approval_manager(rpc)
    if mgr is None:
        return ApprovalsListOut(
            manual_approval_required=bool(config.get("manual_approval_required", False)),
            pending=[],
            recent=[],
        )
    state = mgr.list_state()
    return ApprovalsListOut(**state)


@router.post("/{signal_id}/approve", response_model=ApprovalActionOut)
def approve_signal(
    signal_id: str,
    payload: Annotated[ApproveSignalRequest | None, Body()] = None,
    rpc: RPC = Depends(get_rpc),
) -> ApprovalActionOut:
    mgr = _get_approval_manager(rpc)
    if mgr is None:
        raise HTTPException(status_code=503, detail="Approval manager is not initialized.")

    req = payload or ApproveSignalRequest()
    ok, signal, detail = mgr.approve_and_execute(
        signal_id,
        rpc=rpc,
        position_fraction=req.position_fraction,
        stake_amount=req.stake_amount,
        leverage=req.leverage,
        use_min_stake=req.use_min_stake,
        note=req.note,
        channel="web",
    )
    if signal is None and not ok:
        status_code = 404 if "未找到" in detail else 400
        raise HTTPException(status_code=status_code, detail=detail)
    return ApprovalActionOut(
        ok=ok,
        signal=PendingSignalOut(**signal.to_dict()) if signal is not None else None,
        detail=detail,
    )


@router.post("/{signal_id}/reject", response_model=ApprovalActionOut)
def reject_signal(
    signal_id: str,
    payload: Annotated[RejectSignalRequest | None, Body()] = None,
    rpc: RPC = Depends(get_rpc),
) -> ApprovalActionOut:
    mgr = _get_approval_manager(rpc)
    if mgr is None:
        raise HTTPException(status_code=503, detail="Approval manager is not initialized.")

    req = payload or RejectSignalRequest()
    ok, signal, detail = mgr.reject_signal(signal_id, note=req.note, channel="web")
    if signal is None and not ok:
        status_code = 404 if "未找到" in detail else 400
        raise HTTPException(status_code=status_code, detail=detail)
    return ApprovalActionOut(
        ok=ok,
        signal=PendingSignalOut(**signal.to_dict()) if signal is not None else None,
        detail=detail,
    )
