import socket
import stat
from unittest.mock import AsyncMock

import pytest

from freqtrade.configuration.config_secrets import sanitize_config
from freqtrade.llm.crypto import SecretBox, mask_secret
from freqtrade.llm.ssrf import (
    PinnedIPAsyncNetworkBackend,
    SSRFBlockedError,
    SSRFPolicy,
    is_ip_allowed,
    resolve_and_validate_host,
    validate_url_static,
)


def test_secret_box_keyfile_permissions_and_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("FREQTRADE_LLM_MASTER_KEY", raising=False)
    key_file = tmp_path / ".llm_master.key"
    box = SecretBox(key_file=key_file)
    assert key_file.exists()
    mode = stat.S_IMODE(key_file.stat().st_mode)
    assert mode == 0o600

    enc = box.encrypt("sk-super-secret-token-9876")
    assert enc and "super-secret" not in enc
    assert box.decrypt(enc) == "sk-super-secret-token-9876"
    assert box.encrypt("") == ""
    assert box.decrypt("") == ""

    # Reload from same keyfile decrypts cleanly
    box2 = SecretBox(key_file=key_file)
    assert box2.decrypt(enc) == "sk-super-secret-token-9876"


def test_secret_box_env_var_and_wrong_key_failure(tmp_path, monkeypatch):
    key_file = tmp_path / ".llm_master.key"
    monkeypatch.setenv("FREQTRADE_LLM_MASTER_KEY", "master-secret-A")
    box_a = SecretBox(key_file=key_file)
    enc = box_a.encrypt("sk-1234567890")
    assert not key_file.exists()

    monkeypatch.setenv("FREQTRADE_LLM_MASTER_KEY", "master-secret-B")
    box_b = SecretBox(key_file=key_file)
    with pytest.raises(ValueError, match="解密失败"):
        box_b.decrypt(enc)


def test_mask_secret_and_sanitize_config():
    assert mask_secret("") == ""
    assert mask_secret("abc") == "••••"
    assert mask_secret("sk-1234567890abcd") == "sk-••••abcd"

    cfg = {"llm": {"enabled": True, "api_key": "sk-live-secret"}}
    sanitized = sanitize_config(cfg)
    assert sanitized["llm"]["api_key"] == "REDACTED"


def test_ssrf_ip_classification_blocks_metadata_and_ipv4_mapped_ipv6():
    # Default allow_loopback=False blocks loopback for external hosts
    assert not is_ip_allowed("127.0.0.1", allow_private_urls=False)
    assert not is_ip_allowed("::1", allow_private_urls=False)
    assert not is_ip_allowed("::ffff:127.0.0.1", allow_private_urls=False)
    assert is_ip_allowed("127.0.0.1", allow_private_urls=False, allow_loopback=True)
    assert is_ip_allowed("::1", allow_private_urls=False, allow_loopback=True)
    assert is_ip_allowed("8.8.8.8", allow_private_urls=False)

    # Cloud metadata, IPv4-mapped IPv6 metadata, unspecified, RFC1918
    for blocked in (
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "0.0.0.0",
        "::",
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.10",
        "::ffff:10.0.0.1",
        "fe80::1",
        "224.0.0.1",
    ):
        assert not is_ip_allowed(blocked, allow_private_urls=False), f"Should block {blocked}"

    # Private RFC1918 allowed only when explicitly opted in; link-local metadata STILL blocked!
    assert is_ip_allowed("192.168.1.10", allow_private_urls=True)
    assert not is_ip_allowed("169.254.169.254", allow_private_urls=True)
    assert not is_ip_allowed("::ffff:169.254.169.254", allow_private_urls=True)


def test_ssrf_static_url_validation():
    policy = SSRFPolicy()
    assert validate_url_static("http://127.0.0.1:8001/v1", policy) == ("http", "127.0.0.1", 8001)
    assert validate_url_static("http://localhost/v1", policy) == ("http", "localhost", 80)
    assert validate_url_static("https://abc-123.trycloudflare.com/v1", policy)[0] == "https"

    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example.com/v1",
        "https://evil.example.com/.trycloudflare.com/v1",
        "https://trycloudflare.com.evil.com/v1",
        "http://api.openai.com/v1",
        "https://user:pass@api.openai.com/v1",
        "file:///etc/passwd",
    ):
        with pytest.raises(SSRFBlockedError):
            validate_url_static(bad_url, policy)


async def test_pinned_ip_backend_pins_validated_ip_and_blocks_rebinding(monkeypatch):
    policy = SSRFPolicy()
    fake_loop = AsyncMock()
    fake_loop.getaddrinfo = AsyncMock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    )
    monkeypatch.setattr("asyncio.get_running_loop", lambda: fake_loop)

    ip = await resolve_and_validate_host("demo.trycloudflare.com", 443, policy)
    assert ip == "93.184.216.34"

    inner = AsyncMock()
    backend = PinnedIPAsyncNetworkBackend(policy, inner=inner)
    await backend.connect_tcp("demo.trycloudflare.com", 443, timeout=3.0)
    inner.connect_tcp.assert_awaited_once()
    assert inner.connect_tcp.call_args.kwargs["host"] == "93.184.216.34"

    # Simulate DNS rebinding returning cloud metadata IPv4-mapped IPv6
    fake_loop.getaddrinfo = AsyncMock(
        return_value=[
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", 443, 0, 0))
        ]
    )
    with pytest.raises(SSRFBlockedError, match="受限 IP"):
        await backend.connect_tcp("rebind.trycloudflare.com", 443, timeout=3.0)

    # Simulate external hostname DNS-rebinding to loopback (127.0.0.1 & ::ffff:127.0.0.1)
    fake_loop.getaddrinfo = AsyncMock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    )
    with pytest.raises(SSRFBlockedError, match="受限 IP"):
        await backend.connect_tcp("rebind.trycloudflare.com", 443, timeout=3.0)

    fake_loop.getaddrinfo = AsyncMock(
        return_value=[(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 443, 0, 0))]
    )
    with pytest.raises(SSRFBlockedError, match="受限 IP"):
        await backend.connect_tcp("rebind.trycloudflare.com", 443, timeout=3.0)
