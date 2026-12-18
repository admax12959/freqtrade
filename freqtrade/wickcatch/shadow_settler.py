"""Causal observe-only shadow fill and automatic settlement state machine.

Runs strictly under ``ExecutionPolicy.OBSERVE_ONLY`` with zero exchange orders.
For each closed 1m bar:
1. Advances active ``FILLED`` shadow lots with strictly subsequent closed bars and
   settles once ``horizon_bars`` (default 10m) elapse or hard-stop triggers.
2. Uses the pre-bar engine state (strict causality) to check whether the bar's low
   pierced any theoretical ladder rung ``limit_price`` and arms/fills a shadow lot.
3. Emits canonical ``LabelBatch`` objects so ``WickCatchRuntime`` applies them via
   ``engine.step`` and persists ``LABEL`` events to the ledger (100% bit-exact replay).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from freqtrade.wickcatch.core.attribution import (
    AttributionConfig,
    FillObservation,
    WickRegime,
    classify_wick,
    compute_recovery_half_life,
)
from freqtrade.wickcatch.core.engine import (
    EngineConfig,
    EngineState,
    ExecutionPolicy,
    LabelBatch,
    LotLabel,
    theoretical_ladder,
    tier_views,
)
from freqtrade.wickcatch.history_analyst import Bar1m, _simulate_shadow_exit


DEFAULT_SHADOW_HORIZON_BARS = 10


class ShadowLotState(StrEnum):
    """Explicit closed lifecycle of an observe-only shadow lot."""

    FILLED = "FILLED"
    SETTLED = "SETTLED"


class GraduationStage(StrEnum):
    """Explicit closed Bayesian warm-up / graduation stage for UI transparency."""

    WARMING_Z = "WARMING_Z"
    COLLECTING_SHADOW_LABELS = "COLLECTING_SHADOW_LABELS"
    GRADUATED = "GRADUATED"


@dataclass(frozen=True, slots=True)
class ShadowFillLot:
    """Immutable in-flight shadow fill awaiting horizon settlement."""

    lot_id: str
    symbol: str
    tier: int
    fill_ts_ms: int
    ref_price: float
    entry_price: float
    r_local: float
    r_ref: float
    market_breadth: float
    major_drawdown_z: float
    horizon_bars: int = DEFAULT_SHADOW_HORIZON_BARS
    state: ShadowLotState = ShadowLotState.FILLED
    post_bars: tuple[Bar1m, ...] = ()


@dataclass(frozen=True, slots=True)
class ShadowSettlementRecord:
    """Auditable record of a settled shadow fill and its emitted ``LabelBatch``."""

    lot_id: str
    symbol: str
    tier: int
    fill_ts_ms: int
    settle_ts_ms: int
    ref_price: float
    entry_price: float
    exit_price: float
    exit_reason: str
    regime: str
    reason_code: str
    gross_ret: float
    net_pnl_bps: float
    half_life_s: float | None
    end_recovery_ratio: float
    horizon_bars: int
    batch: LabelBatch

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "symbol": self.symbol,
            "tier": self.tier,
            "fill_ts_ms": self.fill_ts_ms,
            "settle_ts_ms": self.settle_ts_ms,
            "ref_price": self.ref_price,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "exit_reason": self.exit_reason,
            "regime": self.regime,
            "reason_code": self.reason_code,
            "gross_ret": self.gross_ret,
            "net_pnl_bps": round(self.net_pnl_bps, 2),
            "half_life_s": self.half_life_s,
            "end_recovery_ratio": round(self.end_recovery_ratio, 4),
            "horizon_bars": self.horizon_bars,
        }


def compute_graduation_stage(
    state: EngineState, cfg: EngineConfig
) -> tuple[GraduationStage, list[int]]:
    """Derive explicit graduation stage directly from canonical ``EngineState``."""
    if len(state.z_sorted) < cfg.min_samples:
        return GraduationStage.WARMING_Z, []
    views = tier_views(state, cfg)
    graduated = [v.tier for v in views if v.ev_lcb is not None and v.ev_lcb > cfg.ev_min]
    any_priced = any(v.ev_lcb is not None for v in views)
    if graduated or any_priced:
        return (
            GraduationStage.GRADUATED if graduated else GraduationStage.COLLECTING_SHADOW_LABELS,
            graduated,
        )
    return GraduationStage.COLLECTING_SHADOW_LABELS, []


class ObserveShadowSettler:
    """Tracks causal observe-only shadow fills and emits canonical ``LabelBatch`` settlements."""

    def __init__(
        self,
        *,
        execution_policy: ExecutionPolicy,
        horizon_bars: int = DEFAULT_SHADOW_HORIZON_BARS,
        attr_cfg: AttributionConfig | None = None,
        start_seq: int = 1,
    ) -> None:
        if horizon_bars < 1 or horizon_bars > 120:
            raise ValueError(f"horizon_bars must be in [1, 120], got {horizon_bars}")
        self._execution_policy = execution_policy
        self._horizon_bars = int(horizon_bars)
        self._attr_cfg = attr_cfg or AttributionConfig()
        self._next_seq = max(1, int(start_seq))
        self._active: dict[tuple[str, int], ShadowFillLot] = {}
        self._recent_settlements: deque[ShadowSettlementRecord] = deque(maxlen=200)
        self._settled_total = 0
        self._settled_rebound = 0
        self._settled_adverse = 0
        self._fills_total = 0

    @property
    def enabled(self) -> bool:
        return self._execution_policy is ExecutionPolicy.OBSERVE_ONLY

    @property
    def horizon_bars(self) -> int:
        return self._horizon_bars

    def on_closed_bar(
        self,
        *,
        symbol: str,
        bar: Bar1m,
        pre_state: EngineState,
        cfg: EngineConfig,
        ref_drawdown: float | None = None,
        basket_breadth: float | None = None,
        major_drawdown_z: float = 0.0,
        n_symbols: int = 1,
    ) -> list[ShadowSettlementRecord]:
        """Process one newly closed 1m bar causally; return any newly settled records."""
        if not self.enabled:
            return []
        if not (
            math.isfinite(bar.open)
            and math.isfinite(bar.high)
            and math.isfinite(bar.low)
            and math.isfinite(bar.close)
            and bar.open > 0.0
            and bar.low > 0.0
        ):
            return []

        settled_now: list[ShadowSettlementRecord] = []
        # 1. Advance existing FILLED lots for this symbol using strictly subsequent bars.
        sym_keys = [k for k in list(self._active.keys()) if k[0] == symbol]
        for key in sym_keys:
            lot = self._active[key]
            if bar.ts_ms <= lot.fill_ts_ms:
                continue
            post_bars = (*lot.post_bars, bar)
            hit_hard_stop = bar.low <= lot.entry_price * (1.0 - cfg.hard_stop)
            if len(post_bars) >= lot.horizon_bars or hit_hard_stop:
                record = self._settle_lot(
                    lot=replace(lot, post_bars=post_bars, state=ShadowLotState.SETTLED),
                    cfg=cfg,
                    n_symbols=max(1, n_symbols),
                )
                del self._active[key]
                self._recent_settlements.append(record)
                self._settled_total += 1
                if record.regime == WickRegime.ADVERSE_TREND_REGIME.value:
                    self._settled_adverse += 1
                else:
                    self._settled_rebound += 1
                settled_now.append(record)
            else:
                self._active[key] = replace(lot, post_bars=post_bars)

        # 2. Check theoretical ladder from strictly pre-bar state for new virtual fills.
        ladder = theoretical_ladder(pre_state, cfg, symbol, bar.open)
        if not ladder:
            return settled_now

        safe_ref_dd = (
            max(0.0, min(1.0, float(ref_drawdown)))
            if (ref_drawdown is not None and math.isfinite(ref_drawdown))
            else 0.0
        )
        safe_breadth = (
            max(0.0, min(1.0, float(basket_breadth)))
            if (basket_breadth is not None and math.isfinite(basket_breadth))
            else 0.0
        )
        safe_major_z = (
            max(0.0, float(major_drawdown_z))
            if math.isfinite(major_drawdown_z)
            else 0.0
        )

        for rung in ladder:
            tier = int(rung["tier"])  # type: ignore[arg-type]
            limit_px = float(rung["limit_price"])  # type: ignore[arg-type]
            if not math.isfinite(limit_px) or limit_px <= 0.0 or limit_px >= bar.open:
                continue
            key = (symbol, tier)
            if key in self._active:
                continue
            if bar.low <= limit_px:
                r_local = max(1e-6, min(1.0, (bar.open - limit_px) / bar.open))
                lot_id = f"shadow:{symbol}:t{tier}:{bar.ts_ms}"
                self._active[key] = ShadowFillLot(
                    lot_id=lot_id,
                    symbol=symbol,
                    tier=tier,
                    fill_ts_ms=bar.ts_ms,
                    ref_price=bar.open,
                    entry_price=limit_px,
                    r_local=r_local,
                    r_ref=safe_ref_dd,
                    market_breadth=safe_breadth,
                    major_drawdown_z=safe_major_z,
                    horizon_bars=self._horizon_bars,
                )
                self._fills_total += 1

        return settled_now

    def _settle_lot(
        self,
        *,
        lot: ShadowFillLot,
        cfg: EngineConfig,
        n_symbols: int,
    ) -> ShadowSettlementRecord:
        post_bars = lot.post_bars
        post_points = [(float(i * 60), b.high) for i, b in enumerate(post_bars, start=1)]
        half_life_s = compute_recovery_half_life(lot.ref_price, lot.entry_price, post_points)
        denom = max(lot.ref_price - lot.entry_price, 1e-12)
        end_close = post_bars[-1].close if post_bars else lot.entry_price
        end_recovery = (end_close - lot.entry_price) / denom

        obs = FillObservation(
            r_local=lot.r_local,
            r_ref=lot.r_ref,
            market_breadth=lot.market_breadth,
            major_drawdown_z=lot.major_drawdown_z,
            recovery_half_life_s=half_life_s,
            end_recovery_ratio=end_recovery,
        )
        attr = classify_wick(obs, self._attr_cfg)
        sim = _simulate_shadow_exit(
            entry_price=lot.entry_price,
            ref_price=lot.ref_price,
            post_bars=post_bars,
            cfg=cfg,
        )
        gross_ret = (float(sim["exit_price"]) - lot.entry_price) / lot.entry_price
        # Keep engine sign convention consistent with engine._apply_labels:
        # ADVERSE_TREND_REGIME logs positive loss (-lot.gross), rebound logs +lot.gross.
        if attr.regime is WickRegime.ADVERSE_TREND_REGIME:
            label_gross = min(gross_ret, -1e-6)
        else:
            label_gross = max(gross_ret, 1e-6)

        seq = self._next_seq
        self._next_seq += 1
        batch = LabelBatch(
            seq=seq,
            tier=lot.tier,
            n_symbols=max(1, n_symbols),
            lots=(LotLabel(regime=attr.regime, gross=label_gross, half_life_s=half_life_s),),
        )
        settle_ts = post_bars[-1].ts_ms if post_bars else lot.fill_ts_ms + lot.horizon_bars * 60_000
        return ShadowSettlementRecord(
            lot_id=lot.lot_id,
            symbol=lot.symbol,
            tier=lot.tier,
            fill_ts_ms=lot.fill_ts_ms,
            settle_ts_ms=settle_ts,
            ref_price=lot.ref_price,
            entry_price=lot.entry_price,
            exit_price=float(sim["exit_price"]),
            exit_reason=str(sim["exit_reason"]),
            regime=attr.regime.value,
            reason_code=attr.reason_code.value,
            gross_ret=gross_ret,
            net_pnl_bps=float(sim["shadow_pnl_bps"]),
            half_life_s=half_life_s,
            end_recovery_ratio=end_recovery,
            horizon_bars=lot.horizon_bars,
            batch=batch,
        )

    def snapshot_summary(self, state: EngineState, cfg: EngineConfig) -> dict[str, Any]:
        stage, grad_tiers = compute_graduation_stage(state, cfg)
        active_list = [
            {
                "lot_id": lot.lot_id,
                "symbol": lot.symbol,
                "tier": lot.tier,
                "fill_ts_ms": lot.fill_ts_ms,
                "entry_price": lot.entry_price,
                "ref_price": lot.ref_price,
                "bars_elapsed": len(lot.post_bars),
                "horizon_bars": lot.horizon_bars,
            }
            for lot in sorted(self._active.values(), key=lambda x: (x.fill_ts_ms, x.symbol, x.tier))
        ]
        return {
            "enabled": self.enabled,
            "horizon_bars": self._horizon_bars,
            "graduation_stage": stage.value,
            "graduated_tiers": grad_tiers,
            "fills_total": self._fills_total,
            "active_count": len(active_list),
            "active_lots": active_list,
            "settled_total": self._settled_total,
            "settled_rebound": self._settled_rebound,
            "settled_adverse": self._settled_adverse,
            "recent_settlements": [
                rec.to_public_dict() for rec in list(self._recent_settlements)[-20:][::-1]
            ],
        }
