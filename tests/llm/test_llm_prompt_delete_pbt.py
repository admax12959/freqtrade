import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    LLMRole,
    PromptCreate,
    PromptDeleteDisposition,
    ProviderCreate,
)
from freqtrade.rpc.api_server import api_llm


def _make_store(root: Path) -> LLMStore:
    return LLMStore(db_path=root / "llm_audit.sqlite", secret_box=SecretBox(key_file=root / ".key"))


def _create_provider(store: LLMStore, name: str = "Qwen Local") -> str:
    return store.create_provider(
        ProviderCreate(
            name=name,
            base_url="http://127.0.0.1:8001/v1",
            model="qwen3-32b",
        ),
        activate=False,
    ).id


def _create_prompt(
    store: LLMStore,
    *,
    profile: str = "perps_trend",
    version: str = "v1",
    activate: bool = False,
):
    return store.create_prompt(
        PromptCreate(
            profile=profile,
            version=version,
            role=LLMRole.REVIEWER,
            system_template="Strict JSON trading reviewer.",
            user_template="Pair={{ pair }} Close={{ close }}",
            required_vars=["pair", "close"],
        ),
        activate=activate,
    )


@settings(max_examples=32, deadline=None)
@given(
    is_bound=st.booleans(),
    is_legacy_active=st.booleans(),
    audit_log_count=st.integers(min_value=0, max_value=3),
    eval_run_count=st.integers(min_value=0, max_value=2),
    cert_count=st.integers(min_value=0, max_value=2),
)
def test_prompt_delete_state_machine_invariants(
    is_bound: bool,
    is_legacy_active: bool,
    audit_log_count: int,
    eval_run_count: int,
    cert_count: int,
):
    """Property test for the 3-state prompt deletion state machine:
    1) Bound (enabled binding) or legacy active -> always blocked without mutating state.
    2) Unbound with audit/eval/certificate references -> always archived & recoverable.
    3) Unbound with zero references -> always physically deleted.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = _make_store(root)
        try:
            prov_id = _create_provider(store)
            prompt = _create_prompt(store, activate=is_legacy_active)
            now = datetime.now(UTC).isoformat()

            if is_bound:
                store.upsert_strategy_binding(
                    quant_strategy="QwenPerpsStrategy",
                    role=LLMRole.REVIEWER,
                    prompt_version_id=prompt.id,
                    provider_id=prov_id,
                    enabled=True,
                )

            for i in range(audit_log_count):
                store.insert_audit_log(
                    {
                        "trace_id": f"trace-{i}",
                        "ts_utc": now,
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1700000000 + i * 300,
                        "provider_id": prov_id,
                        "prompt_version_id": prompt.id,
                        "prompt_hash": prompt.prompt_hash,
                        "action": "hold",
                    }
                )

            for i in range(eval_run_count):
                store.create_eval_run(
                    run_id=f"run-{i}",
                    name=f"eval-{i}",
                    arm_a_provider_id=prov_id,
                    arm_a_prompt_id=prompt.id,
                    arm_b_provider_id=None,
                    arm_b_prompt_id=None,
                    filter_payload={},
                    total_samples=10,
                )

            for i in range(cert_count):
                store.append_eval_certificate(
                    activation_key=f"ak-{i}",
                    quant_strategy="QwenPerpsStrategy",
                    timeframe="5m",
                    role=LLMRole.REVIEWER,
                    prompt_version_id=prompt.id,
                    prompt_hash=prompt.prompt_hash,
                    resolved_model_id="qwen3-32b",
                    provider_endpoint_scope="127.0.0.1:8001",
                    source_env="dry_run",
                    passed=True,
                )

            fetched_before = store.get_prompt(prompt.id)
            assert fetched_before is not None
            assert fetched_before.audit_log_count == audit_log_count
            assert fetched_before.eval_run_count == eval_run_count + cert_count
            assert bool(fetched_before.bound_roles) == is_bound

            ok, res, msg = store.delete_prompt(prompt.id)

            if is_bound or is_legacy_active:
                assert not ok
                assert res is None
                assert msg != ""
                still_there = store.get_prompt(prompt.id)
                assert still_there is not None
                assert still_there.is_archived is False
                assert any(p.id == prompt.id for p in store.list_prompts(include_archived=False))
            elif audit_log_count > 0 or eval_run_count > 0 or cert_count > 0:
                assert ok
                assert res is not None
                assert res.disposition == PromptDeleteDisposition.ARCHIVED
                assert res.audit_log_count == audit_log_count
                assert res.eval_run_count == eval_run_count + cert_count
                assert all(p.id != prompt.id for p in store.list_prompts(include_archived=False))
                assert any(
                    p.id == prompt.id and p.is_archived
                    for p in store.list_prompts(include_archived=True)
                )
                detail = store.get_prompt(prompt.id)
                assert detail is not None and detail.is_archived is True

                # Recreating identical prompt unarchives it cleanly
                restored = _create_prompt(store, activate=False)
                assert restored.id == prompt.id
                assert restored.is_archived is False
                assert any(p.id == prompt.id for p in store.list_prompts(include_archived=False))
            else:
                assert ok
                assert res is not None
                assert res.disposition == PromptDeleteDisposition.DELETED
                assert store.get_prompt(prompt.id) is None
                assert all(p.id != prompt.id for p in store.list_prompts(include_archived=True))
        finally:
            store.close()


def test_v2_db_without_is_archived_column_migrates_idempotently(tmp_path: Path):
    db_path = tmp_path / "llm_audit.sqlite"
    store = _make_store(tmp_path)
    p = _create_prompt(store)
    store.close()

    # Simulate an existing schema v2 DB built before is_archived was added
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("ALTER TABLE llm_prompt_versions DROP COLUMN is_archived")
        conn.commit()
    finally:
        conn.close()

    reopened = _make_store(tmp_path)
    try:
        prompts = reopened.list_prompts()
        assert len(prompts) == 1
        assert prompts[0].id == p.id
        assert prompts[0].is_archived is False
    finally:
        reopened.close()


def test_rest_endpoints_for_provider_detail_and_prompt_lifecycle(tmp_path: Path, monkeypatch):
    store = _make_store(tmp_path)
    app = FastAPI()
    app.include_router(api_llm.router, prefix="/api/v1")
    app.dependency_overrides[api_llm.get_config] = lambda: {"user_data_dir": str(tmp_path)}
    monkeypatch.setattr(api_llm, "_get_store", lambda _cfg: store)
    monkeypatch.setattr(api_llm, "_get_live_manager", lambda: None)

    client = TestClient(app)
    try:
        prov_id = _create_provider(store, name="Primary Qwen")
        p_free = _create_prompt(store, profile="free_prof", version="v1")
        p_ref = _create_prompt(store, profile="ref_prof", version="v1")
        p_bound = _create_prompt(store, profile="bound_prof", version="v1")

        store.upsert_strategy_binding(
            quant_strategy="QwenPerpsStrategy",
            role=LLMRole.REVIEWER,
            prompt_version_id=p_bound.id,
            provider_id=prov_id,
            enabled=True,
        )
        store.insert_audit_log(
            {
                "trace_id": "trace-ref-1",
                "ts_utc": datetime.now(UTC).isoformat(),
                "pair": "ETH/USDT:USDT",
                "timeframe": "5m",
                "provider_id": prov_id,
                "prompt_version_id": p_ref.id,
                "prompt_hash": p_ref.prompt_hash,
                "action": "hold",
            }
        )

        # GET /providers/{id}
        r_prov = client.get(f"/api/v1/llm/providers/{prov_id}")
        assert r_prov.status_code == 200
        assert r_prov.json()["name"] == "Primary Qwen"
        assert client.get("/api/v1/llm/providers/missing").status_code == 404

        # GET /prompts/{id}
        r_prompt = client.get(f"/api/v1/llm/prompts/{p_bound.id}")
        assert r_prompt.status_code == 200
        assert r_prompt.json()["bound_roles"] == ["QwenPerpsStrategy:reviewer"]
        assert client.get("/api/v1/llm/prompts/missing").status_code == 404

        # DELETE bound -> 409 PROMPT_IN_USE
        r_del_bound = client.delete(f"/api/v1/llm/prompts/{p_bound.id}")
        assert r_del_bound.status_code == 409
        assert r_del_bound.json()["detail"]["code"] == "PROMPT_IN_USE"

        # DELETE referenced -> 200 archived
        r_del_ref = client.delete(f"/api/v1/llm/prompts/{p_ref.id}")
        assert r_del_ref.status_code == 200
        assert r_del_ref.json()["disposition"] == "archived"

        # Default list hides archived; include_archived=true returns it
        default_ids = [p["id"] for p in client.get("/api/v1/llm/prompts").json()["prompts"]]
        assert p_ref.id not in default_ids
        all_ids = [
            p["id"]
            for p in client.get("/api/v1/llm/prompts?include_archived=true").json()["prompts"]
        ]
        assert p_ref.id in all_ids

        # DELETE unreferenced -> 200 deleted
        r_del_free = client.delete(f"/api/v1/llm/prompts/{p_free.id}")
        assert r_del_free.status_code == 200
        assert r_del_free.json()["disposition"] == "deleted"
        assert client.get(f"/api/v1/llm/prompts/{p_free.id}").status_code == 404
    finally:
        store.close()
