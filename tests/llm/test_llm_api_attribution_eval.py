import sqlite3
import time
from datetime import UTC, datetime

import httpx
import pandas as pd
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from freqtrade.data.history import get_datahandler
from freqtrade.enums import CandleType, RunMode
from freqtrade.llm.attribution import COUNTERFACTUAL_NOTE_ZH, compute_live_attribution
from freqtrade.llm.client import OpenAICompatClient
from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.eval_runner import EvalRunner, evaluate_promotion_gates
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import EvalRunCreate, PromptCreate, ProviderCreate
from freqtrade.rpc.api_server.api_auth import http_basic_or_jwt_token, router_login
from freqtrade.rpc.api_server.api_llm import reset_llm_api_caches
from freqtrade.rpc.api_server.api_llm import router as api_llm
from freqtrade.rpc.api_server.web_ui import router_ui
from freqtrade.rpc.api_server.webserver import ApiServer


def _build_test_app(config: dict) -> TestClient:
    ApiServer._config = config
    ApiServer._has_rpc = False
    app = FastAPI()
    app.include_router(router_login, prefix="/api/v1")
    app.include_router(
        api_llm,
        prefix="/api/v1",
        dependencies=[Depends(http_basic_or_jwt_token)],
    )
    app.include_router(router_ui, prefix="")
    return TestClient(app)


def _api_config(tmp_path) -> dict:
    return {
        "runmode": RunMode.WEBSERVER,
        "user_data_dir": str(tmp_path),
        "datadir": str(tmp_path / "data"),
        "dataformat_ohlcv": "feather",
        "candle_type_def": CandleType.FUTURES,
        "db_url": f"sqlite:///{tmp_path / 'tradesv3.dryrun.sqlite'}",
        "api_server": {
            "username": "freqtrader",
            "password": "secret-password",
            "jwt_secret_key": "test-jwt-secret-key-at-least-32-bytes-long",
        },
        "llm": {
            "enabled": True,
            "audit_db_path": str(tmp_path / "llm_audit.sqlite"),
            "master_key_path": str(tmp_path / ".llm_master.key"),
            "allow_shared_live_provider": True,
            "eval_min_delay_secs": 0.0,
        },
    }


def test_api_llm_full_contract_auth_and_ui_traversal_guard(tmp_path):
    reset_llm_api_caches()
    cfg = _api_config(tmp_path)
    client = _build_test_app(cfg)
    try:
        # Unauthenticated request rejected
        assert client.get("/api/v1/llm/providers").status_code == 401

        # Login with Freqtrade native JWT endpoint
        login = client.post(
            "/api/v1/token/login",
            auth=("freqtrader", "secret-password"),
        )
        assert login.status_code == 200
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Create Provider (SSRF-blocked URL rejected with 400)
        bad_p = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "name": "Evil",
                "base_url": "http://169.254.169.254/v1",
                "model": "qwen",
            },
        )
        assert bad_p.status_code == 400

        # Create valid Provider with API key -> never returned in plaintext
        good_p = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "name": "Colab 8001",
                "base_url": "http://127.0.0.1:8001/v1",
                "model": "himalaya-qwen4-35b-a3b-uncensored",
                "api_key": "sk-topsecret-9999",
            },
        )
        assert good_p.status_code == 200
        p_body = good_p.json()
        assert p_body["has_api_key"] is True
        assert p_body["api_key_masked"] == "sk-••••9999"
        assert "topsecret" not in good_p.text

        # List providers
        plist = client.get("/api/v1/llm/providers", headers=headers)
        assert plist.status_code == 200
        assert len(plist.json()["providers"]) == 1
        assert "topsecret" not in plist.text

        # Create two Prompt versions, diff, preview, activate
        pr1 = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "perps",
                "system_template": "规则A",
                "user_template": "交易对={{ pair }} 收盘={{ close }}",
            },
        )
        assert pr1.status_code == 200
        pr1_id = pr1.json()["id"]

        pr2 = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "perps",
                "system_template": "规则B",
                "user_template": "交易对={{ pair }} 收盘={{ close }} RSI={{ rsi }}",
            },
        )
        assert pr2.status_code == 200
        pr2_id = pr2.json()["id"]

        diff_res = client.get(
            f"/api/v1/llm/prompts/{pr1_id}/diff",
            params={"against": pr2_id},
            headers=headers,
        )
        assert diff_res.status_code == 200
        assert "-规则A" in diff_res.json()["system_diff"]

        prev_res = client.post(
            "/api/v1/llm/prompts/preview",
            headers=headers,
            json={
                "system_template": "规则B",
                "user_template": "交易对={{ pair }} 收盘={{ close }}",
            },
        )
        assert prev_res.status_code == 200
        assert prev_res.json()["missing_vars"] == []
        assert prev_res.json()["estimated_tokens"] > 0

        # Legacy /activate endpoints return 410 Gone with ENDPOINT_DEPRECATED
        act_prompt = client.post(f"/api/v1/llm/prompts/{pr2_id}/activate", headers=headers)
        assert act_prompt.status_code == 410
        assert act_prompt.json()["detail"]["code"] == "ENDPOINT_DEPRECATED"

        prov_id = p_body["id"]
        act_prov = client.post(f"/api/v1/llm/providers/{prov_id}/activate", headers=headers)
        assert act_prov.status_code == 410
        assert act_prov.json()["detail"]["code"] == "ENDPOINT_DEPRECATED"

        # New providers/prompts do not auto-activate legacy is_active
        assert p_body["is_active"] is False
        assert pr1.json()["is_active"] is False

        # Bind (QwenBinancePerpsStrategy, reviewer) via 2D bindings
        bind_rev = client.put(
            "/api/v1/llm/bindings/QwenBinancePerpsStrategy/reviewer",
            headers=headers,
            json={"prompt_version_id": pr2_id, "provider_id": prov_id, "enabled": True},
        )
        assert bind_rev.status_code == 200
        assert bind_rev.json()["role"] == "reviewer"
        assert bind_rev.json()["prompt_version_id"] == pr2_id

        # Deleting a provider referenced by an enabled 2D binding fails with 409 PROVIDER_IN_USE
        del_bound = client.delete(f"/api/v1/llm/providers/{prov_id}", headers=headers)
        assert del_bound.status_code == 409
        assert del_bound.json()["detail"]["code"] == "PROVIDER_IN_USE"

        # Switching to multi without critic fails with 409 INCOMPLETE_COUNCIL_BINDINGS
        bad_multi = client.put(
            "/api/v1/llm/config",
            params={"strategy": "QwenBinancePerpsStrategy"},
            headers=headers,
            json={"agent_mode": "multi"},
        )
        assert bad_multi.status_code == 409
        assert bad_multi.json()["detail"]["code"] == "INCOMPLETE_COUNCIL_BINDINGS"

        # Create Critic prompt & bind, then switch to multi -> 200
        pr_critic = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "critic_perps",
                "role": "critic",
                "system_template": "Critic 规则",
                "user_template": "交易对={{ pair }} 收盘={{ close }}",
            },
        )
        assert pr_critic.status_code == 200
        bind_cri = client.put(
            "/api/v1/llm/bindings/QwenBinancePerpsStrategy/critic",
            headers=headers,
            json={
                "prompt_version_id": pr_critic.json()["id"],
                "provider_id": prov_id,
                "enabled": True,
            },
        )
        assert bind_cri.status_code == 200
        ok_multi = client.put(
            "/api/v1/llm/config",
            params={"strategy": "QwenBinancePerpsStrategy"},
            headers=headers,
            json={"agent_mode": "multi"},
        )
        assert ok_multi.status_code == 200
        assert ok_multi.json()["agent_mode"] == "multi"
        assert ok_multi.json()["heterogeneity_status"] == "same_model_diff_prompt"

        # List 2D bindings & templates & trade attribution
        blist = client.get(
            "/api/v1/llm/bindings",
            params={"strategy": "QwenBinancePerpsStrategy"},
            headers=headers,
        )
        assert blist.status_code == 200
        assert len(blist.json()["bindings"]) == 2
        assert blist.json()["agent_mode"] == "multi"

        tpls = client.get("/api/v1/llm/templates", headers=headers)
        assert tpls.status_code == 200
        assert isinstance(tpls.json()["templates"], list)

        tattr = client.get("/api/v1/llm/trades/999/attribution", headers=headers)
        assert tattr.status_code == 200
        assert tattr.json() == {"trade_id": 999, "events": [], "runs": []}

        # Offline webserver halt resume returns 409 RUNTIME_REQUIRED; blank reason returns 422
        bad_resume = client.post(
            "/api/v1/llm/halt/resume",
            headers=headers,
            json={"audit_reason": "   ", "confirmed_capital": 1000.0},
        )
        assert bad_resume.status_code == 422
        assert bad_resume.json()["detail"]["code"] == "VALIDATION_ERROR"

        offline_resume = client.post(
            "/api/v1/llm/halt/resume",
            headers=headers,
            json={"audit_reason": "reviewed", "confirmed_capital": 1000.0},
        )
        assert offline_resume.status_code == 409
        assert offline_resume.json()["detail"]["code"] == "RUNTIME_REQUIRED"

        # Status & logs (with 4 new filters)
        st = client.get(
            "/api/v1/llm/status",
            params={"strategy": "QwenBinancePerpsStrategy"},
            headers=headers,
        )
        assert st.status_code == 200
        assert st.json()["runtime_attached"] is False
        assert st.json()["active_strategy"] == "QwenBinancePerpsStrategy"
        assert st.json()["active_prompt"]["id"] == pr2_id
        assert len(st.json()["preflight_invariants"]) == 4

        logs = client.get(
            "/api/v1/llm/logs",
            params={
                "run_id": "missing-run",
                "role": "reviewer",
                "quant_strategy": "QwenBinancePerpsStrategy",
                "human_decision": "none",
            },
            headers=headers,
        )
        assert logs.status_code == 200
        assert logs.json() == {"total": 0, "items": []}

        # /llm-ui redirects to /llm/logs and blocks traversal
        ui_redirect = client.get("/llm-ui", follow_redirects=False)
        assert ui_redirect.status_code == 307
        assert ui_redirect.headers["location"] == "/llm/logs"
        ui_root = client.get("/llm-ui")
        assert ui_root.status_code == 200
        assert "text/html" in ui_root.headers.get("content-type", "")
        assert client.get("/llm-ui/%2e%2e/%2e%2e/etc/passwd").status_code == 404
        assert client.get("/llm-ui/.env").status_code == 404
        assert "root:" not in client.get("/llm-ui/../../etc/passwd").text
    finally:
        reset_llm_api_caches()


def test_live_attribution_and_eval_runner_ab_gates(tmp_path):
    cfg = _api_config(tmp_path)
    # 1. Create a real dry-run trades sqlite DB
    trades_db = tmp_path / "tradesv3.dryrun.sqlite"
    conn = sqlite3.connect(str(trades_db))
    conn.execute(
        """
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY, is_short INTEGER, is_open INTEGER,
            open_rate REAL, close_profit REAL, close_profit_abs REAL,
            min_rate REAL, max_rate REAL
        )
        """
    )
    conn.execute("INSERT INTO trades VALUES (101, 0, 0, 100.0, 0.04, 20.0, 99.0, 106.0)")
    conn.commit()
    conn.close()

    # 2. Create OHLCV feather data for forward return (+1/+4/+12) scoring
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dh = get_datahandler(data_dir, "feather")
    base_ts = int(datetime(2026, 12, 15, 0, 0, tzinfo=UTC).timestamp())
    candles = []
    # Candle 0 (approved long): price rises from 100 -> 104 by +4 bars
    # Candle 1 (blocked long): price drops from 101 -> 97 by +4 bars
    prices = [100, 101, 102, 103, 104, 97, 96, 95, 94, 95, 96, 97, 105, 92, 91, 90]
    for i, px in enumerate(prices):
        candles.append(
            {
                "date": pd.Timestamp(base_ts + i * 300, unit="s", tz="UTC"),
                "open": float(px),
                "high": float(px + 1),
                "low": float(px - 1),
                "close": float(px),
                "volume": 100.0,
            }
        )
    dh.ohlcv_store("BTC/USDT:USDT", "5m", pd.DataFrame(candles), CandleType.FUTURES)

    # 3. Populate LLMStore with 2 candidate audit rows
    box = SecretBox(key_file=tmp_path / ".llm_master.key")
    store = LLMStore(db_path=tmp_path / "llm_audit.sqlite", secret_box=box)
    try:
        prov = store.create_provider(
            ProviderCreate(
                name="Mock Qwen",
                base_url="http://127.0.0.1:8001/v1",
                model="qwen4",
            ),
            activate=True,
        )
        pr_a = store.create_prompt(
            PromptCreate(profile="p", system_template="A", user_template="pair={{ pair }}"),
            activate=True,
        )
        pr_b = store.create_prompt(
            PromptCreate(profile="p", system_template="B", user_template="pair={{ pair }}"),
            activate=False,
        )

        store.insert_audit_log(
            {
                "trace_id": "tr-approved",
                "ts_utc": datetime.now(UTC).isoformat(),
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts,
                "provider_id": prov.id,
                "prompt_version_id": pr_a.id,
                "prompt_hash": pr_a.prompt_hash,
                "input_snapshot": {"pair": "BTC/USDT:USDT"},
                "action": "long",
                "confidence": 0.8,
                "risk_scale": 0.8,
                "error_class": "NONE",
                "total_ms": 100.0,
                "was_entry_candidate": True,
                "gate_outcome": "approved",
                "candidate_side": "long",
                "ref_price": 100.0,
                "linked_trade_id": 101,
            }
        )
        store.insert_audit_log(
            {
                "trace_id": "tr-blocked",
                "ts_utc": datetime.now(UTC).isoformat(),
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts + 300,
                "provider_id": prov.id,
                "prompt_version_id": pr_a.id,
                "prompt_hash": pr_a.prompt_hash,
                "input_snapshot": {"pair": "BTC/USDT:USDT"},
                "action": "hold",
                "confidence": 0.4,
                "risk_scale": 0.0,
                "error_class": "NONE",
                "total_ms": 120.0,
                "was_entry_candidate": True,
                "gate_outcome": "blocked",
                "candidate_side": "long",
                "ref_price": 101.0,
                "linked_trade_id": None,
            }
        )

        # Verify live attribution math
        attr = compute_live_attribution(store, cfg)
        assert attr.summary.linked_trades == 1
        assert attr.summary.realized_pnl_abs == 20.0
        assert attr.summary.win_rate == 1.0
        assert attr.summary.avg_mfe_pct == 6.0
        assert attr.summary.avg_mae_pct == -1.0
        assert attr.summary.counterfactual_note == COUNTERFACTUAL_NOTE_ZH
        assert attr.summary.filter_alpha_4 is not None and attr.summary.filter_alpha_4 > 0
        assert attr.summary.dodged_loss_rate_4 == 1.0

        # Verify EvalRunner A/B replay with 1.5x cost stress and gates
        def mock_replay(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": (
                                    '{"action":"long","confidence":0.75,'
                                    '"risk_scale":0.5,"reason":"ok"}'
                                )
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                },
            )

        runner = EvalRunner(
            store=store,
            config=cfg,
            ssrf_policy=SSRFPolicy(),
            client_factory=lambda: OpenAICompatClient(
                ssrf_policy=SSRFPolicy(), transport=httpx.MockTransport(mock_replay)
            ),
        )
        run = runner.start_run(
            EvalRunCreate(
                name="Prompt A vs B",
                arm_a_provider_id=prov.id,
                arm_a_prompt_id=pr_a.id,
                arm_b_provider_id=prov.id,
                arm_b_prompt_id=pr_b.id,
                fee_stress_multiplier=1.5,
                min_samples=2,
                max_json_error_rate=0.05,
            )
        )
        deadline = time.monotonic() + 5.0
        cur = store.get_eval_run(run.id)
        while cur and cur.status == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            cur = store.get_eval_run(run.id)

        assert cur is not None and cur.status == "completed"
        assert cur.completed_samples == 4  # 2 rows * 2 arms
        assert cur.passed_gates is True
        total_s, items_s = store.query_eval_samples(run.id)
        assert total_s == 4 and len(items_s) == 4
        runner.shutdown()

        # Promotion gate failure test
        passed, reasons = evaluate_promotion_gates(
            {"samples": 5, "json_error_rate": 0.2, "total_sim_pnl_bps": 10.0},
            None,
            min_samples=20,
            max_json_error_rate=0.05,
        )
        assert passed is False
        assert len(reasons) == 2

        # Live-GPU shared-provider protection rejects when allow_shared_live_provider=False
        cfg_strict = {**cfg, "llm": {**cfg["llm"], "allow_shared_live_provider": False}}
        strict_runner = EvalRunner(
            store=store,
            config=cfg_strict,
            ssrf_policy=SSRFPolicy(),
            live_base_url_fn=lambda: "http://127.0.0.1:8001/v1",
        )
        with pytest.raises(ValueError, match="Colab GPU"):
            strict_runner.start_run(
                EvalRunCreate(
                    name="Blocked Shared GPU",
                    arm_a_provider_id=prov.id,
                    arm_a_prompt_id=pr_a.id,
                )
            )
    finally:
        store.close()


def test_eval_runner_short_scoring_no_double_sign_or_fee_inversion(tmp_path) -> None:
    cfg = _api_config(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dh = get_datahandler(data_dir, "feather")
    base_ts = int(datetime(2026, 12, 15, 0, 0, tzinfo=UTC).timestamp())
    # Price drops from 100 -> 96 at +4 bars (raw_ret_4 = -0.04)
    prices = [100.0, 99.0, 98.0, 97.0, 96.0, 95.0]
    candles = [
        {
            "date": pd.Timestamp(base_ts + i * 300, unit="s", tz="UTC"),
            "open": px,
            "high": px + 0.5,
            "low": px - 0.5,
            "close": px,
            "volume": 100.0,
        }
        for i, px in enumerate(prices)
    ]
    dh.ohlcv_store("ETH/USDT:USDT", "5m", pd.DataFrame(candles), CandleType.FUTURES)

    box = SecretBox(key_file=tmp_path / ".llm_master.key")
    store = LLMStore(db_path=tmp_path / "llm_short.sqlite", secret_box=box)
    try:
        prov = store.create_provider(
            ProviderCreate(name="Mock", base_url="http://127.0.0.1:8001/v1", model="qwen4"),
            activate=True,
        )
        pr = store.create_prompt(
            PromptCreate(profile="p", system_template="S", user_template="pair={{ pair }}"),
            activate=True,
        )
        store.insert_audit_log(
            {
                "trace_id": "tr-short-1",
                "ts_utc": datetime.now(UTC).isoformat(),
                "pair": "ETH/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts,
                "provider_id": prov.id,
                "prompt_version_id": pr.id,
                "prompt_hash": pr.prompt_hash,
                "input_snapshot": {"pair": "ETH/USDT:USDT"},
                "action": "short",
                "confidence": 0.85,
                "risk_scale": 0.6,
                "error_class": "NONE",
                "total_ms": 80.0,
                "was_entry_candidate": True,
                "gate_outcome": "approved",
                "candidate_side": "short",
                "ref_price": 100.0,
            }
        )

        def mock_short(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": (
                                    '{"action":"short","confidence":0.85,'
                                    '"risk_scale":0.6,"reason":"顺势做空"}'
                                )
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                },
            )

        runner = EvalRunner(
            store=store,
            config=cfg,
            ssrf_policy=SSRFPolicy(),
            client_factory=lambda: OpenAICompatClient(
                ssrf_policy=SSRFPolicy(), transport=httpx.MockTransport(mock_short)
            ),
        )
        run = runner.start_run(
            EvalRunCreate(
                name="Short Math Check",
                arm_a_provider_id=prov.id,
                arm_a_prompt_id=pr.id,
                fee_stress_multiplier=1.5,
                min_samples=1,
                max_json_error_rate=0.05,
            )
        )
        deadline = time.monotonic() + 5.0
        cur = store.get_eval_run(run.id)
        while cur and cur.status == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            cur = store.get_eval_run(run.id)

        assert cur is not None and cur.status == "completed"
        _, samples = store.query_eval_samples(run.id)
        assert len(samples) == 1
        s = samples[0]
        assert s.forward_ret_4 == -0.04
        assert s.hit_4 is True
        # (+400 bps gross - 2 * 5 bps * 1.5 stress = 385.0 bps)
        assert s.sim_pnl_bps == 385.0
        runner.shutdown()
    finally:
        store.close()
