"""Property-based & unit tests for degraded/outage isolation in Machine Ledger & Provider health."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.llm.attribution import compute_live_attribution
from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import ErrorClass, ProviderCreate
from freqtrade.rpc.api_server.api_llm import _enrich_provider_out


_OUTAGE_ERRORS = [
    ErrorClass.CONNECTION_ERROR.value,
    ErrorClass.CIRCUIT_OPEN.value,
    ErrorClass.TIMEOUT.value,
    ErrorClass.HTTP_5XX.value,
    ErrorClass.STALE_TTL.value,
]


def _insert_pair(
    store: LLMStore,
    *,
    idx: int,
    role: str,
    veto: bool | None,
    error_class: str,
    fwd_ret_4: float,
    verdict: str = "long",
) -> None:
    run_id = f"run-deg-{role}-{idx}"
    tid = f"tr-deg-{role}-{idx}"
    store.insert_audit_log(
        {
            "trace_id": tid,
            "ts_utc": f"2026-12-17T08:{idx // 60:02d}:{idx % 60:02d}+00:00",
            "pair": "BTC/USDT:USDT",
            "timeframe": "5m",
            "candle_ts": 1797500000 + idx * 300,
            "provider_id": "prov-1",
            "prompt_version_id": f"pr-{role}",
            "prompt_hash": f"hash-{role}",
            "action": "hold" if error_class != "NONE" else verdict,
            "confidence": 0.0 if error_class != "NONE" else 0.8,
            "risk_scale": 0.0 if error_class != "NONE" else 1.0,
            "error_class": error_class,
            "error_detail": "connection failed" if error_class != "NONE" else "",
            "gate_outcome": "degraded" if error_class != "NONE" else "approved",
            "candidate_side": "long",
            "ref_price": 90000.0,
            "run_id": run_id,
            "role": role,
            "provider_model_snapshot": "demo-model",
            "veto": veto,
            "risk_multiplier": 0.0 if veto else 1.0,
            "execution_status": "completed",
        }
    )
    store.insert_decision_run(
        {
            "run_id": run_id,
            "ts_utc": f"2026-12-17T08:{idx // 60:02d}:{idx % 60:02d}+00:00",
            "quant_strategy": "StratDeg",
            "pair": "BTC/USDT:USDT",
            "timeframe": "5m",
            "candle_ts": 1797500000 + idx * 300,
            "mature_at_ts": 1797503600 + idx * 300,
            "agent_mode": "multi",
            "binding_epoch": 1,
            "candidate_side": "long",
            "ref_price": 90000.0,
            "machine_verdict": "hold" if error_class != "NONE" else verdict,
            "final_confidence": 0.0 if error_class != "NONE" else 0.8,
            "final_risk_scale": 0.0 if error_class != "NONE" else 1.0,
            "reason_code": error_class if error_class != "NONE" else "OK",
            "reviewer_trace_id": tid if role == "reviewer" else None,
            "critic_trace_id": tid if role == "critic" else None,
            "forward_status": "materialized",
            "forward_ret_4": fwd_ret_4,
        }
    )


@settings(max_examples=30, deadline=None)
@given(
    valid_critic=st.lists(
        st.tuples(st.booleans(), st.floats(min_value=-0.05, max_value=0.05, allow_nan=False)),
        min_size=0,
        max_size=8,
    ),
    outage_critic=st.lists(
        st.tuples(
            st.sampled_from(_OUTAGE_ERRORS),
            st.floats(min_value=-0.05, max_value=0.05, allow_nan=False),
        ),
        min_size=1,
        max_size=10,
    ),
)
def test_pbt_critic_outage_rows_never_pollute_veto_rate_or_filter_alpha(
    valid_critic: list[tuple[bool, float]],
    outage_critic: list[tuple[str, float]],
) -> None:
    """Property: Injecting arbitrary fail-closed Provider outage rows (veto=True, error_class!=NONE)
    MUST NOT change Critic veto_rate or filter_alpha_bps compared to valid-only decisions,
    and MUST record exact degraded_n and reduced coverage_pct."""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        clean_store = LLMStore(td_path / "clean.sqlite", SecretBox(td_path / "clean.key"))
        mixed_store = LLMStore(td_path / "mixed.sqlite", SecretBox(td_path / "mixed.key"))
        try:
            for idx, (veto_flag, fwd) in enumerate(valid_critic):
                _insert_pair(
                    clean_store,
                    idx=idx,
                    role="critic",
                    veto=veto_flag,
                    error_class="NONE",
                    fwd_ret_4=fwd,
                )
                _insert_pair(
                    mixed_store,
                    idx=idx,
                    role="critic",
                    veto=veto_flag,
                    error_class="NONE",
                    fwd_ret_4=fwd,
                )
            base_offset = len(valid_critic)
            for j, (err_cls, fwd) in enumerate(outage_critic):
                # Fail-closed outage sets veto=True and execution_status='completed'
                _insert_pair(
                    mixed_store,
                    idx=base_offset + j,
                    role="critic",
                    veto=True,
                    error_class=err_cls,
                    fwd_ret_4=fwd,
                )

            mixed_out = compute_live_attribution(mixed_store, {}, quant_strategy="StratDeg")
            mixed_critic_rows = [r for r in mixed_out.machine_ledger if r.role == "critic"]
            assert len(mixed_critic_rows) == 1
            mixed_row = mixed_critic_rows[0]

            total_n = len(valid_critic) + len(outage_critic)
            assert mixed_row.n_signals == total_n
            assert mixed_row.degraded_n == len(outage_critic)
            assert mixed_row.coverage_pct == pytest.approx(
                round((len(valid_critic) / total_n) * 100.0, 2)
            )

            if not valid_critic:
                assert mixed_row.veto_rate is None
                assert mixed_row.filter_alpha_bps is None
                assert mixed_row.coverage_pct == 0.0
            else:
                clean_out = compute_live_attribution(clean_store, {}, quant_strategy="StratDeg")
                clean_row = next(r for r in clean_out.machine_ledger if r.role == "critic")
                assert mixed_row.veto_rate == clean_row.veto_rate
                assert mixed_row.filter_alpha_bps == clean_row.filter_alpha_bps
        finally:
            clean_store.close()
            mixed_store.close()


def test_provider_latest_error_clears_after_recovery(tmp_path: Path) -> None:
    store = LLMStore(tmp_path / "prov_err.sqlite", SecretBox(tmp_path / "prov_err.key"))
    try:
        prov = store.create_provider(
            ProviderCreate(
                name="Colab Node",
                base_url="https://example.com/v1",
                model="qwen-35b",
            )
        )
        store.insert_audit_log(
            {
                "trace_id": "t-err-1",
                "ts_utc": "2026-12-17T01:00:00+00:00",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "provider_id": prov.id,
                "prompt_version_id": "pr-1",
                "prompt_hash": "h1",
                "error_class": "CONNECTION_ERROR",
                "error_detail": "All connection attempts failed",
            }
        )
        err_map = store.get_providers_latest_errors()
        assert err_map[prov.id] == ("CONNECTION_ERROR", "All connection attempts failed")

        class _FakeMgr:
            def get_provider_usage_snapshot(self, _pid: str) -> dict[str, Any]:
                return {"today_requests": 10, "today_tokens": 5000, "daily_token_ratio": 0.1}

            def get_provider_circuit_state(self, _pid: str) -> Any:
                from freqtrade.llm.types import CircuitState

                return CircuitState.OPEN

            def get_provider_consecutive_failures(self, _pid: str) -> int:
                return 242

        enriched = _enrich_provider_out(store, prov, _FakeMgr(), {}, err_map)
        assert enriched.circuit_state == "OPEN"
        assert enriched.consecutive_failures == 242
        assert enriched.last_error_class == "CONNECTION_ERROR"
        assert enriched.last_error_detail == "All connection attempts failed"

        # Subsequent healthy call clears active latest error
        store.insert_audit_log(
            {
                "trace_id": "t-ok-2",
                "ts_utc": "2026-12-17T01:05:00+00:00",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "provider_id": prov.id,
                "prompt_version_id": "pr-1",
                "prompt_hash": "h1",
                "error_class": "NONE",
                "error_detail": "",
            }
        )
        assert prov.id not in store.get_providers_latest_errors()
    finally:
        store.close()
