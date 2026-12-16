import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.prompts import (
    compute_activation_key,
    compute_prompt_hash,
    default_sample_context,
    diff_prompts,
    list_prompt_templates,
    load_prompt_bundle_from_dir,
    normalize_endpoint_scope,
    render_prompt_pair,
    validate_prompt_templates,
)
from freqtrade.llm.store import LLMStore, pull_sibling_dryrun_data
from freqtrade.llm.types import (
    AgentMode,
    LLMRole,
    PromptCreate,
    ProviderCreate,
    ProviderUpdate,
    TradeOutcomeRecord,
)


def test_prompt_validation_hashing_and_sanitization():
    with pytest.raises(ValueError, match="不允许包含动态变量"):
        validate_prompt_templates(
            system_template="You are {{ pair }}",
            user_template="Close={{ close }}",
        )

    with pytest.raises(ValueError, match="未在白名单中"):
        validate_prompt_templates(
            system_template="固定系统指令",
            user_template="Secret={{ __class__ }}",
        )

    sys_t = "固定系统提示词"
    usr_t = "币种={{ pair }}, 收盘={{ close }}, 备注={{ market_note }}"
    ctx = default_sample_context()
    ctx["market_note"] = "hello\x00</market_data>world"
    r_sys, r_usr, missing = render_prompt_pair(
        system_template=sys_t,
        user_template=usr_t,
        context=ctx,
    )
    assert missing == []
    assert r_sys == sys_t
    assert "<market_data>hello world</market_data>" in r_usr

    # Missing var detection
    _, _, miss2 = render_prompt_pair(
        system_template=sys_t,
        user_template="币种={{ pair }}, RSI={{ rsi }}",
        context={"pair": "BTC/USDT:USDT"},
    )
    assert miss2 == ["rsi"]

    h1 = compute_prompt_hash(profile="p", version="v1", system_template=sys_t, user_template=usr_t)
    h2 = compute_prompt_hash(profile="p", version="v1", system_template=sys_t, user_template=usr_t)
    assert h1 == h2 and len(h1) == 64

    s_diff, u_diff = diff_prompts("sys a\n", "sys b\n", "usr a\n", "usr b\n")
    assert "-sys a" in s_diff and "+sys b" in s_diff
    assert "-usr a" in u_diff and "+usr b" in u_diff


def test_load_default_binance_perps_prompt_bundle():
    bundle_dir = Path(__file__).resolve().parents[2] / "user_data/llm_prompts/binance_perps_v1"
    bundle = load_prompt_bundle_from_dir(bundle_dir)
    assert bundle.profile == "binance_perps_v1"
    assert bundle.version == "1.0.0"
    assert "Mission" in bundle.system_template
    assert "Never" in bundle.system_template
    _, rendered_user, missing = render_prompt_pair(
        system_template=bundle.system_template,
        user_template=bundle.user_template,
        context=default_sample_context(),
        required_vars=list(bundle.required_vars),
    )
    assert missing == []
    assert "BTC/USDT:USDT" in rendered_user


def test_store_provider_secret_lifecycle_and_immutable_prompts(tmp_path):
    box = SecretBox(key_file=tmp_path / ".key")
    store = LLMStore(db_path=tmp_path / "llm_audit.sqlite", secret_box=box)
    try:
        p1 = store.create_provider(
            ProviderCreate(
                name="Qwen 8001",
                base_url="http://127.0.0.1:8001/v1",
                model="himalaya-qwen4-35b-a3b-uncensored",
                api_key="sk-secret-key-1234",
            ),
            activate=True,
        )
        assert p1.has_api_key is True
        assert p1.api_key_masked == "sk-••••1234"
        rt1 = store.get_provider_runtime(p1.id)
        assert rt1 is not None and rt1.api_key == "sk-secret-key-1234"

        # None preserves existing key
        p1_upd = store.update_provider(p1.id, ProviderUpdate(name="Qwen 8001 Renamed"))
        assert p1_upd is not None and p1_upd.has_api_key is True
        rt2 = store.get_provider_runtime(p1.id)
        assert rt2 is not None and rt2.api_key == "sk-secret-key-1234"

        # "" clears key (for keyless local servers)
        p1_clr = store.update_provider(p1.id, ProviderUpdate(api_key=""))
        assert p1_clr is not None and p1_clr.has_api_key is False
        rt3 = store.get_provider_runtime(p1.id)
        assert rt3 is not None and rt3.api_key == ""

        # Cannot delete active provider
        ok, msg = store.delete_provider(p1.id)
        assert not ok and "不可删除" in msg

        # Immutable prompt versions
        pr1 = store.create_prompt(
            PromptCreate(
                profile="perps",
                system_template="固定规则1",
                user_template="价格={{ close }}",
            ),
            activate=True,
        )
        pr2 = store.create_prompt(
            PromptCreate(
                profile="perps",
                system_template="固定规则2",
                user_template="价格={{ close }}",
            ),
            activate=False,
        )
        assert pr1.id != pr2.id
        assert pr1.prompt_hash != pr2.prompt_hash
        assert pr1.version == "v1" and pr2.version == "v2"
    finally:
        store.close()


def test_store_wal_concurrent_writes_and_reads(tmp_path) -> None:
    box = SecretBox(key_file=tmp_path / ".key")
    store = LLMStore(db_path=tmp_path / "wal.sqlite", secret_box=box)
    errors: list[Exception] = []

    def writer(worker_id: int) -> None:
        try:
            for i in range(25):
                store.insert_audit_log(
                    {
                        "trace_id": f"w{worker_id}-{i}",
                        "ts_utc": datetime.now(UTC).isoformat(),
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1765800000 + i * 300,
                        "provider_id": "p1",
                        "prompt_version_id": "pr1",
                        "prompt_hash": "hash1",
                        "action": "long",
                        "confidence": 0.7,
                        "risk_scale": 0.5,
                        "error_class": "NONE",
                        "total_ms": 120.0,
                    }
                )
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(30):
                store.query_audit_logs(limit=20)
                store.get_recent_1h_stats()
        except Exception as exc:
            errors.append(exc)

    try:
        threads = [
            threading.Thread(target=writer, args=(1,)),
            threading.Thread(target=writer, args=(2,)),
            threading.Thread(target=reader),
            threading.Thread(target=reader),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        assert errors == []
        total, _ = store.query_audit_logs(limit=100)
        assert total == 50
    finally:
        store.close()


def test_prompt_hash_v2_endpoint_scope_and_activation_key():
    sys_t = "Fixed system instructions"
    usr_t = "pair={{ pair }} close={{ close }}"

    # v1 hash ignores temperature/allow_thinking for backward compat
    h1_a = compute_prompt_hash(
        profile="p", version="v1", system_template=sys_t, user_template=usr_t, hash_version=1
    )
    h1_b = compute_prompt_hash(
        profile="p",
        version="v1",
        system_template=sys_t,
        user_template=usr_t,
        temperature=0.7,
        allow_thinking=True,
        hash_version=1,
    )
    assert h1_a == h1_b

    # v2 hash covers role, temperature, max_tokens, allow_thinking, and role JSON schema
    h2_rev = compute_prompt_hash(
        profile="p",
        version="v1",
        system_template=sys_t,
        user_template=usr_t,
        role=LLMRole.REVIEWER,
        temperature=0.0,
        max_tokens=512,
        allow_thinking=False,
        hash_version=2,
    )
    h2_crit = compute_prompt_hash(
        profile="p",
        version="v1",
        system_template=sys_t,
        user_template=usr_t,
        role=LLMRole.CRITIC,
        temperature=0.0,
        max_tokens=512,
        allow_thinking=False,
        hash_version=2,
    )
    h2_temp = compute_prompt_hash(
        profile="p",
        version="v1",
        system_template=sys_t,
        user_template=usr_t,
        role=LLMRole.REVIEWER,
        temperature=0.3,
        max_tokens=512,
        allow_thinking=False,
        hash_version=2,
    )
    assert h2_rev != h1_a
    assert h2_rev != h2_crit
    assert h2_rev != h2_temp

    assert (
        normalize_endpoint_scope("HTTPS://API.OpenAI.COM:443/v1/chat/completions/?x=1#frag")
        == "https://api.openai.com/v1"
    )
    assert (
        normalize_endpoint_scope("http://127.0.0.1:8001/gateway/qwen/v1/chat/completions")
        == "http://127.0.0.1:8001/gateway/qwen/v1"
    )
    assert normalize_endpoint_scope("http://Example.ORG:80/") == "http://example.org"

    base_kwargs = {
        "quant_strategy": "QwenBinancePerpsStrategy",
        "timeframe": "5m",
        "prompt_hash": h2_rev,
        "resolved_model_id": "qwen-35b",
        "provider_endpoint_scope": "https://api.example.com:443/v1/chat/completions",
        "response_format_mode": "json_schema",
        "send_chat_template_kwargs": True,
        "effective_max_tokens": 512,
        "role": LLMRole.REVIEWER,
    }
    k_base = compute_activation_key(**base_kwargs)
    # Normalization invariance
    k_same = compute_activation_key(
        **{**base_kwargs, "provider_endpoint_scope": "https://API.EXAMPLE.COM/v1/"}
    )
    assert k_base == k_same

    # Every activation_key dimension changes the hash
    mutations = [
        {"quant_strategy": "OtherStrategy"},
        {"timeframe": "15m"},
        {"prompt_hash": h2_temp},
        {"resolved_model_id": "qwen-72b"},
        {"provider_endpoint_scope": "https://api.example.com/v2"},
        {"response_format_mode": "json_object"},
        {"send_chat_template_kwargs": False},
        {"effective_max_tokens": 256},
        {"role": LLMRole.CRITIC},
    ]
    for mut in mutations:
        assert compute_activation_key(**{**base_kwargs, **mut}) != k_base


@given(
    scheme=st.sampled_from(["http", "https", "HTTP", "HTTPS"]),
    host=st.sampled_from(["127.0.0.1", "api.openai.com", "Gateway.Local"]),
    port=st.sampled_from([None, 80, 443, 8001]),
    path=st.sampled_from(
        ["", "/", "/v1", "/v1/", "/gw/v1/chat/completions", "/v1/chat/completions/"]
    ),
    query=st.sampled_from(["", "?a=1", "?k=v#frag"]),
)
def test_normalize_endpoint_scope_idempotent_property(scheme, host, port, path, query):
    netloc = f"{host}:{port}" if port is not None else host
    url = f"{scheme}://{netloc}{path}{query}"
    norm1 = normalize_endpoint_scope(url)
    norm2 = normalize_endpoint_scope(norm1)
    assert norm1 == norm2
    assert "?" not in norm1 and "#" not in norm1
    assert not norm1.endswith("/")
    assert not norm1.lower().endswith("/chat/completions")


def test_list_prompt_templates_enumerates_catalog_and_invalidates_on_mtime(tmp_path):
    repo_prompts = Path(__file__).resolve().parents[2] / "user_data/llm_prompts"
    catalog = list_prompt_templates(repo_prompts)
    ids = [t.template_id for t in catalog]
    assert "binance_perps_v1" in ids
    assert "perps_reviewer_trend_v1" in ids
    assert "perps_reviewer_conservative_v1" in ids
    assert "perps_critic_falsifier_v1" in ids
    assert "perps_critic_microstructure_v1" in ids
    # Sorted by (role, template_id)
    assert [(t.role.value, t.template_id) for t in catalog] == sorted(
        (t.role.value, t.template_id) for t in catalog
    )

    # Custom directory mtime cache invalidation
    tpl_dir = tmp_path / "custom_critic"
    tpl_dir.mkdir()
    (tpl_dir / "manifest.toml").write_text(
        'profile = "custom_critic"\nprompt_version = "1.0.0"\nrole = "critic"\n'
        'required_vars = ["pair"]\noutput_schema_version = "critic_v1"\n',
        encoding="utf-8",
    )
    (tpl_dir / "system.md").write_text("Critic rule v1", encoding="utf-8")
    (tpl_dir / "user.md").write_text("Pair={{ pair }}", encoding="utf-8")

    first = list_prompt_templates(tmp_path)
    assert len(first) == 1 and first[0].role == LLMRole.CRITIC
    h1 = first[0].prompt_hash

    (tpl_dir / "system.md").write_text("Critic rule v2 updated", encoding="utf-8")
    second = list_prompt_templates(tmp_path)
    assert len(second) == 1 and second[0].prompt_hash != h1


def _seed_legacy_v0_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE llm_providers (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL,
                model TEXT NOT NULL, role_slot TEXT NOT NULL DEFAULT 'fast',
                api_key_enc TEXT NOT NULL DEFAULT '', api_key_masked TEXT NOT NULL DEFAULT '',
                response_format_mode TEXT NOT NULL DEFAULT 'json_schema',
                send_chat_template_kwargs INTEGER NOT NULL DEFAULT 1,
                timeout_connect_s REAL NOT NULL DEFAULT 3.0,
                timeout_read_s REAL NOT NULL DEFAULT 15.0,
                max_tokens INTEGER NOT NULL DEFAULT 512,
                rpm_limit INTEGER NOT NULL DEFAULT 60,
                daily_token_limit INTEGER NOT NULL DEFAULT 2000000,
                is_active INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE llm_prompt_versions (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, version TEXT NOT NULL,
                prompt_hash TEXT NOT NULL UNIQUE, system_template TEXT NOT NULL,
                user_template TEXT NOT NULL, required_vars_json TEXT NOT NULL DEFAULT '[]',
                temperature REAL NOT NULL DEFAULT 0.0, max_tokens INTEGER NOT NULL DEFAULT 512,
                allow_thinking INTEGER NOT NULL DEFAULT 0,
                output_schema_version TEXT NOT NULL DEFAULT 'v1',
                is_active INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
            );
            CREATE TABLE llm_audit_logs (
                trace_id TEXT PRIMARY KEY, ts_utc TEXT NOT NULL, pair TEXT NOT NULL,
                timeframe TEXT NOT NULL, candle_ts INTEGER, provider_id TEXT NOT NULL,
                prompt_version_id TEXT NOT NULL, prompt_hash TEXT NOT NULL,
                input_snapshot_json TEXT NOT NULL DEFAULT '{}',
                rendered_system TEXT NOT NULL DEFAULT '', rendered_user TEXT NOT NULL DEFAULT '',
                thinking_text TEXT NOT NULL DEFAULT '', raw_output TEXT NOT NULL DEFAULT '',
                parsed_decision_json TEXT, action TEXT NOT NULL DEFAULT 'hold',
                confidence REAL NOT NULL DEFAULT 0.0, risk_scale REAL NOT NULL DEFAULT 0.0,
                error_class TEXT NOT NULL DEFAULT 'NONE', error_detail TEXT NOT NULL DEFAULT '',
                http_status INTEGER, queue_wait_ms REAL NOT NULL DEFAULT 0.0,
                http_ms REAL NOT NULL DEFAULT 0.0, parse_ms REAL NOT NULL DEFAULT 0.0,
                total_ms REAL NOT NULL DEFAULT 0.0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                was_entry_candidate INTEGER NOT NULL DEFAULT 0,
                gate_outcome TEXT NOT NULL DEFAULT 'none',
                candidate_side TEXT NOT NULL DEFAULT '', ref_price REAL, linked_trade_id INTEGER
            );
            CREATE TABLE llm_eval_runs (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
                arm_a_provider_id TEXT NOT NULL, arm_a_prompt_id TEXT NOT NULL,
                arm_b_provider_id TEXT, arm_b_prompt_id TEXT,
                filter_json TEXT NOT NULL DEFAULT '{}', total_samples INTEGER NOT NULL DEFAULT 0,
                completed_samples INTEGER NOT NULL DEFAULT 0,
                summary_metrics_json TEXT NOT NULL DEFAULT '{}', passed_gates INTEGER,
                gate_reasons_json TEXT NOT NULL DEFAULT '[]', error_msg TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL, finished_at TEXT
            );
            CREATE TABLE llm_eval_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT, eval_run_id TEXT NOT NULL, arm TEXT NOT NULL,
                source_trace_id TEXT NOT NULL, pair TEXT NOT NULL, candle_ts INTEGER,
                ref_price REAL, forward_ret_1 REAL, forward_ret_4 REAL, forward_ret_12 REAL,
                action TEXT NOT NULL DEFAULT 'hold', confidence REAL NOT NULL DEFAULT 0.0,
                error_class TEXT NOT NULL DEFAULT 'NONE', total_ms REAL NOT NULL DEFAULT 0.0,
                hit_1 INTEGER, hit_4 INTEGER, hit_12 INTEGER, sim_pnl_bps REAL
            );
            INSERT INTO llm_providers (
                id, name, base_url, model, is_active, created_at, updated_at
            ) VALUES (
                'prov_legacy', 'Legacy Qwen', 'http://127.0.0.1:8001/v1',
                'qwen-legacy', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            );
            INSERT INTO llm_prompt_versions (
                id, profile, version, prompt_hash, system_template, user_template,
                is_active, created_at
            ) VALUES (
                'prompt_legacy', 'binance_perps_v1', '1.0.0', 'legacy_hash_v1',
                'Fixed sys', 'Close={{ close }}', 1, '2026-01-01T00:00:00+00:00'
            );
            PRAGMA user_version = 0;
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_store_v0_to_v2_migration_and_deferred_legacy_binding(tmp_path):
    db_path = tmp_path / "legacy_audit.sqlite"
    _seed_legacy_v0_db(db_path)

    store = LLMStore(db_path=db_path, secret_box=SecretBox(tmp_path / ".key"))
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            for expected_table in (
                "llm_runtime_state",
                "llm_strategy_bindings",
                "llm_eval_certificates",
                "decision_runs",
                "order_attributions",
                "trade_outcomes",
                "risk_epochs",
            ):
                assert expected_table in tables

            indexes = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            for expected_idx in (
                "idx_eval_certs_key",
                "idx_eval_certs_scope",
                "idx_runs_approval",
                "idx_runs_forward",
                "idx_runs_strategy_ts",
                "idx_audit_run",
                "idx_audit_epoch",
                "idx_order_attr_run",
                "idx_trade_outcomes_strat",
            ):
                assert expected_idx in indexes
        finally:
            conn.close()

        # Legacy v1 prompt row stays intact with hash_version=1
        legacy_prompt = store.get_prompt("prompt_legacy")
        assert legacy_prompt is not None
        assert legacy_prompt.hash_version == 1
        assert legacy_prompt.role == LLMRole.REVIEWER

        # Pending flag set because active provider+prompt existed and bindings were empty
        rt = store.get_runtime_state()
        assert rt["legacy_migration_pending"] is True

        # Webserver without strategy keeps migration pending
        assert store.ensure_legacy_strategy_binding("", "5m") is False
        assert store.get_runtime_state()["legacy_migration_pending"] is True

        # First trade startup with strategy migrates idempotently once
        assert store.ensure_legacy_strategy_binding("QwenBinancePerpsStrategy", "5m") is True
        assert store.get_runtime_state()["legacy_migration_pending"] is False
        assert store.get_runtime_state()["agent_mode"] == AgentMode.SINGLE.value
        binding = store.get_strategy_binding("QwenBinancePerpsStrategy", LLMRole.REVIEWER)
        assert binding is not None
        assert binding["provider_id"] == "prov_legacy"
        assert binding["prompt_version_id"] == "prompt_legacy"
        assert store.has_live_or_override_cert("QwenBinancePerpsStrategy", LLMRole.REVIEWER) is True

        # Second call is a no-op
        assert store.ensure_legacy_strategy_binding("QwenBinancePerpsStrategy", "5m") is False
    finally:
        store.close()


def test_store_provider_epoch_bump_binding_delete_guard_and_filters(tmp_path):
    store = LLMStore(db_path=tmp_path / "v2.sqlite", secret_box=SecretBox(tmp_path / ".key"))
    try:
        p1 = store.create_provider(
            ProviderCreate(
                name="ProvA",
                base_url="http://127.0.0.1:8001/v1",
                model="model-a",
            ),
            activate=False,
        )
        pr1 = store.create_prompt(
            PromptCreate(
                profile="rev",
                role=LLMRole.REVIEWER,
                source_template_id="perps_reviewer_trend_v1",
                system_template="Fixed reviewer",
                user_template="pair={{ pair }}",
            ),
            activate=False,
        )
        assert pr1.hash_version == 2
        assert pr1.source_template_id == "perps_reviewer_trend_v1"

        # Bind p1 -> delete_provider must refuse even though is_active=False
        store.upsert_strategy_binding("StratA", LLMRole.REVIEWER, pr1.id, p1.id, enabled=True)
        fetched_p1 = store.get_provider(p1.id)
        assert fetched_p1 is not None and fetched_p1.bound_roles == ["reviewer"]
        ok_del, msg_del = store.delete_provider(p1.id)
        assert ok_del is False and "绑定" in msg_del

        # Non-activation-key update refreshes updated_at without bumping binding_epoch
        ep_before, upd_before = store.get_runtime_state_version()
        store.update_provider(p1.id, ProviderUpdate(name="ProvA-Renamed", rpm_limit=120))
        ep_after_non_key, upd_after_non_key = store.get_runtime_state_version()
        assert ep_after_non_key == ep_before
        assert upd_after_non_key >= upd_before

        # Activation-key field update bumps binding_epoch
        store.update_provider(p1.id, ProviderUpdate(model="model-a-v2"))
        ep_after_key, _ = store.get_runtime_state_version()
        assert ep_after_key == ep_before + 1

        # Disable binding -> delete_provider now succeeds
        store.upsert_strategy_binding("StratA", LLMRole.REVIEWER, pr1.id, p1.id, enabled=False)
        ok_del2, _ = store.delete_provider(p1.id)
        assert ok_del2 is True

        # Decision run + dual audit logs + 4 new filters + explicit scalar projection
        now_iso = datetime.now(UTC).isoformat()
        store.insert_decision_run(
            {
                "run_id": "run-100",
                "ts_utc": now_iso,
                "quant_strategy": "StratA",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": 1765800000,
                "mature_at_ts": 1765803600,
                "agent_mode": "multi",
                "binding_epoch": ep_after_key,
                "candidate_side": "long",
                "ref_price": 95000.0,
                "machine_verdict": "long",
                "final_confidence": 0.8,
                "final_risk_scale": 0.6,
                "reviewer_trace_id": "tr-rev-1",
                "critic_trace_id": "tr-crit-1",
                "human_decision": "approved",
            }
        )
        store.insert_audit_log(
            {
                "trace_id": "tr-rev-1",
                "ts_utc": now_iso,
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": 1765800000,
                "provider_id": p1.id,
                "prompt_version_id": pr1.id,
                "prompt_hash": pr1.prompt_hash,
                "rendered_system": "HUGE_SYSTEM_PROMPT",
                "raw_output": "HUGE_RAW_OUTPUT",
                "action": "long",
                "confidence": 0.85,
                "risk_scale": 0.7,
                "run_id": "run-100",
                "role": "reviewer",
                "prompt_tokens": 100,
                "completion_tokens": 25,
            }
        )
        store.insert_audit_log(
            {
                "trace_id": "tr-crit-1",
                "ts_utc": now_iso,
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": 1765800000,
                "provider_id": p1.id,
                "prompt_version_id": pr1.id,
                "prompt_hash": pr1.prompt_hash,
                "action": "hold",
                "confidence": 0.8,
                "risk_scale": 0.0,
                "run_id": "run-100",
                "role": "critic",
                "veto": False,
                "risk_multiplier": 0.85,
                "is_truncated": True,
                "execution_status": "completed",
                "prompt_tokens": 90,
                "completion_tokens": 20,
            }
        )

        # fetch_raw_audit_rows omits large rendered_system/raw_output blobs
        raw_rows = store.fetch_raw_audit_rows(limit=10)
        assert len(raw_rows) == 2
        assert "rendered_system" not in raw_rows[0]
        assert "raw_output" not in raw_rows[0]

        # 4 new query_audit_logs filters via LEFT JOIN decision_runs
        tot, items = store.query_audit_logs(
            run_id="run-100",
            role="critic",
            quant_strategy="StratA",
            human_decision="approved",
        )
        assert tot == 1 and len(items) == 1
        assert items[0].trace_id == "tr-crit-1"
        assert items[0].veto is False
        assert items[0].risk_multiplier == 0.85
        assert items[0].is_truncated is True
        assert items[0].quant_strategy == "StratA"
        assert items[0].human_decision == "approved"

        detail = store.get_audit_detail("tr-crit-1")
        assert detail is not None
        assert detail.quant_strategy == "StratA"
        assert detail.human_decision == "approved"

        # Today usage aggregation
        usage = store.get_provider_today_usage(p1.id)
        assert usage["requests_used"] == 2
        assert usage["tokens_used"] == 235
    finally:
        store.close()


def test_store_prune_dual_role_protection_halt_epochs_streaks_and_dryrun_reader(tmp_path):
    store = LLMStore(db_path=tmp_path / "live.sqlite", secret_box=SecretBox(tmp_path / ".key"))
    try:
        # 1. Halt latch (first-cause), UTC baseline roll, and atomic resume
        ep1 = store.create_risk_epoch(
            baseline_total_pnl_abs=0.0,
            peak_pnl_abs=0.0,
            baseline_capital=1000.0,
            audit_reason="init",
            utc_day_key="2026-12-15",
        )
        assert ep1.epoch_id == 1
        store.update_risk_epoch_peak(ep1.epoch_id, 55.0)
        assert store.get_risk_epoch(ep1.epoch_id).peak_pnl_abs == 55.0

        assert store.roll_utc_day_baseline("2026-12-16", 20.0) is True
        assert store.set_halt_state(halt_code="HALT_DAILY_LOSS", actual_value=-0.025) is True
        # First-cause latch ignores subsequent halt triggers and blocks UTC day roll
        assert store.set_halt_state(halt_code="HALT_PEAK_DRAWDOWN", actual_value=-0.12) is False
        assert store.get_runtime_state()["halt_code"] == "HALT_DAILY_LOSS"
        assert store.roll_utc_day_baseline("2026-12-17", -25.0) is False

        ep2 = store.clear_halt_and_create_epoch(
            baseline_total_pnl_abs=-25.0,
            peak_pnl_abs=0.0,
            baseline_capital=975.0,
            boundary_closed_trade_ids=[10, 11],
            audit_reason="manual resume",
            utc_day_key="2026-12-16",
        )
        assert ep2.epoch_id == 2
        assert store.get_runtime_state()["is_halted"] is False
        assert store.get_runtime_state()["active_epoch_id"] == 2

        # 2. Epoch error streaks: parse reset on ok, same-candle bucket dedup, ignore CIRCUIT_OPEN
        base_ts = datetime.now(UTC)
        streak_rows = [
            ("e1", 1000, "INVALID_JSON", None),
            ("e2", 1000, "NONE", 200),  # resets parse streak and cleans candle 1000
            ("e3", 1300, "SCHEMA_VALIDATION_ERROR", 200),
            ("e4", 1600, "THINKING_TRUNCATED", 200),
            ("e5", 1900, "TIMEOUT", None),
            ("e6", 1900, "TIMEOUT", None),  # same candle_ts -> single bucket
            ("e7", 2200, "TIMEOUT", None),
            ("e8", 2500, "CIRCUIT_OPEN", None),  # ignored local fast fail
            ("e9", 2800, "HTTP_4XX", 401),  # counts as provider bucket
        ]
        for idx, (tid, c_ts, ec, http_st) in enumerate(streak_rows):
            store.insert_audit_log(
                {
                    "trace_id": tid,
                    "ts_utc": (base_ts + timedelta(seconds=idx)).isoformat(),
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": c_ts,
                    "provider_id": "p_s",
                    "prompt_version_id": "pr_s",
                    "prompt_hash": "h_s",
                    "error_class": ec,
                    "http_status": http_st,
                    "risk_epoch_id": ep2.epoch_id,
                    "role": "reviewer",
                }
            )
        streaks = store.get_epoch_error_streaks(ep2.epoch_id)
        k = ("reviewer", "p_s", "pr_s")
        assert streaks["parse_streaks"][k] == 2
        assert streaks["timeout_buckets"][k] == 2
        assert streaks["provider_buckets"][k] == 1

        # 3. prune_audit_logs protects both reviewer_trace_id & critic_trace_id on attributed runs
        old_ts = (datetime.now(UTC) - timedelta(days=45)).isoformat()
        store.insert_decision_run(
            {
                "run_id": "run-old-linked",
                "ts_utc": old_ts,
                "quant_strategy": "StratA",
                "pair": "ETH/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": 1700000000,
                "mature_at_ts": 1700003600,
                "agent_mode": "multi",
                "binding_epoch": 1,
                "candidate_side": "long",
                "machine_verdict": "long",
                "reviewer_trace_id": "old-rev-linked",
                "critic_trace_id": "old-crit-linked",
                "forward_status": "materialized",
                "forward_ret_4": 0.01,
            }
        )
        for tid, role in [
            ("old-rev-linked", "reviewer"),
            ("old-crit-linked", "critic"),
            ("old-unlinked", "reviewer"),
        ]:
            store.insert_audit_log(
                {
                    "trace_id": tid,
                    "ts_utc": old_ts,
                    "pair": "ETH/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1700000000,
                    "provider_id": "p_s",
                    "prompt_version_id": "pr_s",
                    "prompt_hash": "h_s",
                    "run_id": (
                        "run-old-linked" if "linked" in tid and "unlinked" not in tid else None
                    ),
                    "role": role,
                }
            )
        store.upsert_order_attribution(
            {
                "trade_id": 77,
                "order_id": "ord-77",
                "event_type": "entry",
                "trigger_source": "llm_council",
                "run_id": "run-old-linked",
                "trace_id": "old-rev-linked",
                "ts_utc": old_ts,
            }
        )
        store.upsert_trade_outcome(
            TradeOutcomeRecord(
                trade_id=77,
                quant_strategy="StratA",
                is_open=False,
                is_short=False,
                close_profit_abs=5.0,
                closed_at_utc=old_ts,
            )
        )
        store.advance_reconciled_close_ts((datetime.now(UTC) - timedelta(days=1)).isoformat())
        deleted = store.prune_audit_logs(retention_days=30)
        assert deleted == 1
        assert store.get_audit_detail("old-unlinked") is None
        assert store.get_audit_detail("old-rev-linked") is not None
        assert store.get_audit_detail("old-crit-linked") is not None

        # 4. pull_sibling_dryrun_data: missing -> legacy v0 -> migrated v2
        missing_res = pull_sibling_dryrun_data(tmp_path, "StratA")
        assert missing_res["available"] is False and missing_res["migration_required"] is False

        dryrun_path = tmp_path / "llm_audit.dryrun.sqlite"
        _seed_legacy_v0_db(dryrun_path)
        legacy_res = pull_sibling_dryrun_data(tmp_path, "StratA")
        assert legacy_res["available"] is False and legacy_res["migration_required"] is True

        # Upgrade dryrun DB to v2 and populate snapshot + PASS cert
        dry_store = LLMStore(db_path=dryrun_path, secret_box=SecretBox(tmp_path / ".key"))
        try:
            dry_store.insert_audit_log(
                {
                    "trace_id": "dry-tr-1",
                    "ts_utc": base_ts.isoformat(),
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765800300,
                    "provider_id": "prov_legacy",
                    "prompt_version_id": "prompt_legacy",
                    "prompt_hash": "h1",
                    "input_snapshot": {"pair": "BTC/USDT:USDT", "close": 95000.0},
                }
            )
            dry_store.insert_decision_run(
                {
                    "run_id": "dry-run-1",
                    "ts_utc": base_ts.isoformat(),
                    "quant_strategy": "StratA",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765800300,
                    "mature_at_ts": 1765803900,
                    "agent_mode": "single",
                    "binding_epoch": 1,
                    "candidate_side": "long",
                    "ref_price": 95000.0,
                    "machine_verdict": "long",
                    "reviewer_trace_id": "dry-tr-1",
                    "forward_status": "materialized",
                    "forward_ret_4": 0.012,
                }
            )
            dry_store.append_eval_certificate(
                activation_key="ak-dry-pass",
                quant_strategy="StratA",
                timeframe="5m",
                role=LLMRole.REVIEWER,
                prompt_version_id="prompt_legacy",
                prompt_hash="h1",
                resolved_model_id="qwen",
                provider_endpoint_scope="http://127.0.0.1:8001/v1",
                source_env="dry_run",
                passed=True,
                metrics={"filter_alpha_bps": 12.5},
            )
        finally:
            dry_store.close()

        ok_res = pull_sibling_dryrun_data(tmp_path, "StratA", activation_key="ak-dry-pass")
        assert ok_res["available"] is True
        assert ok_res["scored_sample_count"] == 1
        assert len(ok_res["snapshots"]) == 1
        assert ok_res["matching_certificate"] is not None
        assert ok_res["matching_certificate"].passed is True
    finally:
        store.close()
