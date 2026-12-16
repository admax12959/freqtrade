# ruff: noqa: RUF001
"""SSRF validation and DNS-rebinding-proof IP-pinned httpcore network backend."""

from __future__ import annotations

import asyncio
import fnmatch
import ipaddress
import re
import socket
import typing
from dataclasses import dataclass
from urllib.parse import urlparse

import httpcore
import httpx


DEFAULT_ALLOWED_URL_PATTERNS: tuple[str, ...] = (
    "https://*.trycloudflare.com/*",
    "https://*.ngrok-free.app/*",
    "https://*.ngrok.io/*",
    "https://api.openai.com/*",
    "https://api.deepseek.com/*",
    "https://dashscope.aliyuncs.com/*",
    "http://127.0.0.1:*/*",
    "http://localhost:*/*",
    "http://[::1]:*/*",
)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_PATTERN_RE = re.compile(
    r"^(?P<scheme>https?)://"
    r"(?P<host>\[[^\]]+\]|[^/:?#]+)"
    r"(?::(?P<port>\*|\d+))?"
    r"(?P<path>/.*)?$",
    re.IGNORECASE,
)


class SSRFBlockedError(ValueError):
    """Raised when a target URL or resolved IP violates SSRF policy."""


@dataclass(frozen=True, slots=True)
class SSRFPolicy:
    allowed_url_patterns: tuple[str, ...] = DEFAULT_ALLOWED_URL_PATTERNS
    allow_private_urls: bool = False


def _normalize_ip(
    addr_str: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip = ipaddress.ip_address(addr_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_ip_allowed(
    addr_str: str,
    *,
    allow_private_urls: bool,
    allow_loopback: bool = False,
) -> bool:
    """Validate a single IP address (unwrapping IPv4-mapped IPv6 addresses)."""
    try:
        ip = _normalize_ip(addr_str)
    except ValueError:
        return False

    if ip.is_loopback:
        return allow_loopback
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved:
        return False
    if ip.is_private:
        return allow_private_urls
    return ip.is_global


def _host_matches_pattern(host: str, pat_host: str) -> bool:
    clean_pat = pat_host.strip("[]").lower()
    clean_host = host.strip("[]").lower()
    if clean_pat.startswith("*."):
        suffix = clean_pat[1:]  # ".trycloudflare.com"
        return clean_host.endswith(suffix) and len(clean_host) > len(suffix)
    return fnmatch.fnmatch(clean_host, clean_pat)


def _port_matches_pattern(url_port: int, scheme: str, pat_port: str | None) -> bool:
    if pat_port == "*":
        return True
    default_port = 443 if scheme == "https" else 80
    if pat_port is None:
        return url_port == default_port
    return url_port == int(pat_port)


def _url_matches_single_pattern(
    scheme: str,
    host: str,
    port: int,
    path: str,
    pattern: str,
) -> bool:
    m = _PATTERN_RE.match(pattern.strip())
    if not m:
        return False
    if m.group("scheme").lower() != scheme:
        return False
    if not _host_matches_pattern(host, m.group("host")):
        return False
    if not _port_matches_pattern(port, scheme, m.group("port")):
        return False
    pat_path = m.group("path") or "/*"
    norm_path = path if path.startswith("/") else f"/{path}"
    return fnmatch.fnmatch(norm_path, pat_path)


def _url_matches_patterns(
    scheme: str,
    host: str,
    port: int,
    path: str,
    patterns: tuple[str, ...],
) -> bool:
    return any(_url_matches_single_pattern(scheme, host, port, path, pat) for pat in patterns)


def validate_url_static(url: str, policy: SSRFPolicy) -> tuple[str, str, int]:
    """Validate scheme, hostname, port, and config-only URL allowlist component-by-component."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()

    if not scheme or not host:
        raise SSRFBlockedError("Base URL 缺少合法的协议或主机名。")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("Base URL 不允许包含内嵌用户名或密码。")
    if scheme not in ("http", "https"):
        raise SSRFBlockedError(f"Base URL 仅允许 https（本地回环允许 http），当前协议：{scheme}。")
    if scheme == "http" and host not in _LOOPBACK_HOSTS and not policy.allow_private_urls:
        raise SSRFBlockedError("非本地主机仅允许使用 https 协议，禁止明文 http。")

    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"

    if policy.allowed_url_patterns and not _url_matches_patterns(
        scheme, host, port, path, policy.allowed_url_patterns
    ):
        raise SSRFBlockedError(f"Base URL 不在配置允许的白名单内：{host}。")

    # If host is already an IP literal, validate it immediately.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_ip_allowed(
            host,
            allow_private_urls=policy.allow_private_urls,
            allow_loopback=(host in _LOOPBACK_HOSTS),
        ):
            raise SSRFBlockedError(f"目标 IP 地址被 SSRF 策略拦截：{host}。")

    return scheme, host, port


async def resolve_and_validate_host(
    host: str,
    port: int,
    policy: SSRFPolicy,
) -> str:
    """Resolve hostname asynchronously and return the first validated IP address."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"无法解析目标主机 DNS：{host}。") from exc

    if not infos:
        raise SSRFBlockedError(f"目标主机 DNS 未返回任何地址：{host}。")

    allow_loopback = host.lower() in _LOOPBACK_HOSTS
    validated_ips: list[str] = []
    for info in infos:
        raw_ip = str(info[4][0])
        if not is_ip_allowed(
            raw_ip,
            allow_private_urls=policy.allow_private_urls,
            allow_loopback=allow_loopback,
        ):
            raise SSRFBlockedError(f"目标主机 {host} 解析到受限 IP（{raw_ip}），已拒绝连接。")
        validated_ips.append(raw_ip)

    return validated_ips[0]


class PinnedIPAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """Async network backend that validates DNS and pins the connected socket IP.

    Prevents DNS-rebinding TOCTOU while keeping httpcore's TLS SNI (`server_hostname`)
    bound to the original domain name.
    """

    def __init__(
        self,
        policy: SSRFPolicy,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._policy = policy
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        pinned_ip = await resolve_and_validate_host(host, port, self._policy)
        return await self._inner.connect_tcp(
            host=pinned_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise SSRFBlockedError("LLM 客户端禁止连接 Unix Socket。")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class PinnedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """httpx AsyncHTTPTransport backed by PinnedIPAsyncNetworkBackend."""

    def __init__(
        self,
        policy: SSRFPolicy,
        *,
        limits: httpx.Limits | None = None,
        verify: bool = True,
    ) -> None:
        super().__init__(
            verify=verify,
            limits=limits or httpx.Limits(max_connections=4, max_keepalive_connections=2),
            retries=0,
        )
        eff_limits = limits or httpx.Limits(max_connections=4, max_keepalive_connections=2)
        ssl_context = httpx.create_ssl_context(verify=verify)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=eff_limits.max_connections,
            max_keepalive_connections=eff_limits.max_keepalive_connections,
            keepalive_expiry=eff_limits.keepalive_expiry,
            http1=True,
            http2=False,
            retries=0,
            network_backend=PinnedIPAsyncNetworkBackend(policy),
        )
