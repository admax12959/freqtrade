import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.prompts import (
    compute_prompt_hash,
    default_sample_context,
    diff_prompts,
    load_prompt_bundle_from_dir,
    render_prompt_pair,
    validate_prompt_templates,
)
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import PromptCreate, ProviderCreate, ProviderUpdate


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
