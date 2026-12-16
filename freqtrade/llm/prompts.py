# ruff: noqa: RUF001
"""Versioned Prompt bundle management, sandboxed rendering, hashing, and diffing."""

from __future__ import annotations

import difflib
import hashlib
import logging
import math
import re
import threading
import tomllib
from dataclasses import dataclass
from numbers import Real
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import orjson
from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta
from jinja2.sandbox import SandboxedEnvironment

from freqtrade.llm.types import (
    CriticDecisionPayload,
    LLMDecisionPayload,
    LLMRole,
    PromptTemplateOut,
)


logger = logging.getLogger(__name__)


ALLOWED_PROMPT_VARS: frozenset[str] = frozenset(
    {
        "pair",
        "timeframe",
        "candle_ts",
        "close",
        "open",
        "high",
        "low",
        "volume",
        "price_change_pct_1",
        "price_change_pct_4",
        "price_change_pct_12",
        "rsi",
        "ema_fast",
        "ema_slow",
        "ema_trend",
        "atr",
        "atr_pct",
        "bb_width",
        "adx",
        "funding_rate",
        "mark_price",
        "open_interest_change_pct",
        "candidate_side",
        "position_side",
        "position_leverage",
        "unrealized_pnl_pct",
        "recent_candles_summary",
        "market_note",
    }
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_FREE_TEXT_LEN = 500
_SANDBOX_ENV = SandboxedEnvironment(
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
)


@dataclass(frozen=True, slots=True)
class PromptBundle:
    id: str
    profile: str
    version: str
    prompt_hash: str
    system_template: str
    user_template: str
    required_vars: tuple[str, ...]
    temperature: float
    max_tokens: int
    allow_thinking: bool
    output_schema_version: str
    role: str = "reviewer"
    hash_version: int = 1


def _normalize_role(role: str | LLMRole) -> LLMRole:
    raw = role.value if isinstance(role, LLMRole) else str(role or "reviewer").strip().lower()
    try:
        return LLMRole(raw)
    except ValueError as exc:
        raise ValueError(f"不支持的 LLM 角色：{role}（仅允许 reviewer 或 critic）。") from exc


def compute_prompt_hash(
    *,
    profile: str,
    version: str,
    system_template: str,
    user_template: str,
    output_schema_version: str = "v1",
    role: str | LLMRole = "reviewer",
    temperature: float = 0.0,
    max_tokens: int = 512,
    allow_thinking: bool = False,
    hash_version: int = 1,
) -> str:
    """Compute canonical SHA-256 hash over prompt contract and role-specific output JSON schema."""
    if hash_version == 1:
        schema_bytes = orjson.dumps(
            LLMDecisionPayload.model_json_schema(),
            option=orjson.OPT_SORT_KEYS,
        )
        payload = orjson.dumps(
            {
                "profile": profile,
                "version": version,
                "system_template": system_template,
                "user_template": user_template,
                "output_schema_version": output_schema_version,
                "output_schema": schema_bytes.decode("utf-8"),
            },
            option=orjson.OPT_SORT_KEYS,
        )
        return hashlib.sha256(payload).hexdigest()

    if hash_version == 2:
        norm_role = _normalize_role(role)
        schema_model = (
            CriticDecisionPayload if norm_role == LLMRole.CRITIC else LLMDecisionPayload
        )
        schema_bytes = orjson.dumps(
            schema_model.model_json_schema(),
            option=orjson.OPT_SORT_KEYS,
        )
        payload = orjson.dumps(
            {
                "hash_version": 2,
                "role": norm_role.value,
                "profile": profile,
                "version": version,
                "system_template": system_template,
                "user_template": user_template,
                "temperature": float(temperature),
                "max_tokens": int(max_tokens),
                "allow_thinking": bool(allow_thinking),
                "output_schema_version": output_schema_version,
                "output_schema": schema_bytes.decode("utf-8"),
            },
            option=orjson.OPT_SORT_KEYS,
        )
        return hashlib.sha256(payload).hexdigest()

    raise ValueError(f"不支持的 prompt hash_version：{hash_version}（仅支持 1 或 2）。")


def normalize_endpoint_scope(base_url: str) -> str:
    """Normalize provider base_url into canonical scheme://host[:port][/path] scope.

    Lowercases scheme and host, drops default ports (:80 for http, :443 for https),
    strips query/fragment, trailing /chat/completions, and trailing slashes while
    preserving multi-route gateway paths.
    """
    raw = str(base_url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not scheme or not host:
        return raw.rstrip("/")

    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None

    host_part = f"[{host}]" if ":" in host else host
    netloc = f"{host_part}:{port}" if port is not None else host_part

    path = parsed.path or ""
    while path.endswith("/"):
        path = path[:-1]
    if path.lower().endswith("/chat/completions"):
        path = path[: -len("/chat/completions")]
        while path.endswith("/"):
            path = path[:-1]

    return f"{scheme}://{netloc}{path}"


def compute_activation_key(
    *,
    quant_strategy: str,
    timeframe: str,
    prompt_hash: str,
    resolved_model_id: str,
    provider_endpoint_scope: str,
    response_format_mode: str,
    send_chat_template_kwargs: bool,
    effective_max_tokens: int,
    role: str | LLMRole,
) -> str:
    """Compute canonical SHA-256 activation key binding strategy, prompt, and provider contract."""
    norm_role = _normalize_role(role)
    payload = orjson.dumps(
        {
            "quant_strategy": str(quant_strategy).strip(),
            "timeframe": str(timeframe).strip(),
            "prompt_hash": str(prompt_hash).strip(),
            "resolved_model_id": str(resolved_model_id).strip(),
            "provider_endpoint_scope": normalize_endpoint_scope(provider_endpoint_scope),
            "response_format_mode": str(response_format_mode).strip(),
            "send_chat_template_kwargs": bool(send_chat_template_kwargs),
            "effective_max_tokens": int(effective_max_tokens),
            "role": norm_role.value,
        },
        option=orjson.OPT_SORT_KEYS,
    )
    return hashlib.sha256(payload).hexdigest()


def extract_template_vars(template_source: str) -> set[str]:
    """Parse a Jinja2 template and return its undeclared variable names."""
    try:
        ast = _SANDBOX_ENV.parse(template_source)
    except TemplateSyntaxError as exc:
        raise ValueError(f"Prompt 模板语法错误（第 {exc.lineno} 行）：{exc.message}") from exc
    return set(meta.find_undeclared_variables(ast))


def validate_prompt_templates(
    *,
    system_template: str,
    user_template: str,
    required_vars: list[str] | None = None,
) -> list[str]:
    """Validate system & user templates against allowlisted variables.

    System template must NOT interpolate dynamic variables (prompt-injection guardrail).
    Returns sorted list of all referenced user variables.
    """
    sys_vars = extract_template_vars(system_template)
    if sys_vars:
        bad = ", ".join(sorted(sys_vars))
        raise ValueError(f"安全限制：system_template 不允许包含动态变量占位符（检测到：{bad}）。")

    user_vars = extract_template_vars(user_template)
    req_set = set(required_vars or [])
    all_vars = user_vars | req_set
    disallowed = sorted(all_vars - ALLOWED_PROMPT_VARS)
    if disallowed:
        raise ValueError(
            f"Prompt 使用了未在白名单中的变量：{', '.join(disallowed)}。"
            f"允许变量请参见市场快照字段定义。"
        )
    return sorted(all_vars)


def sanitize_context_value(key: str, value: Any) -> Any:
    """Sanitize a context field prior to rendering to prevent prompt injection."""
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return "N/A"
        return round(value, 8)
    text = _CONTROL_CHARS_RE.sub(" ", str(value)).strip()
    if len(text) > _MAX_FREE_TEXT_LEN:
        text = text[:_MAX_FREE_TEXT_LEN] + "..."
    if key in ("market_note", "recent_candles_summary"):
        safe_text = text.replace("</market_data>", "")
        return f"<market_data>{safe_text}</market_data>"
    return text


def sanitize_context(raw_context: dict[str, Any]) -> dict[str, Any]:
    return {
        k: sanitize_context_value(k, v) for k, v in raw_context.items() if k in ALLOWED_PROMPT_VARS
    }


def _is_missing_required_value(value: Any) -> bool:
    """Return True if a raw value for an explicitly required prompt variable is absent/invalid."""
    if value is None:
        return True
    if isinstance(value, Real) and not isinstance(value, (bool, int)):
        return not math.isfinite(float(value))
    return isinstance(value, str) and not _CONTROL_CHARS_RE.sub(" ", value).strip()


def render_prompt_pair(
    *,
    system_template: str,
    user_template: str,
    context: dict[str, Any],
    required_vars: list[str] | None = None,
) -> tuple[str, str, list[str]]:
    """Render system & user prompt safely.

    Optional template variables with None/non-finite values render as ``"N/A"``.
    Variables explicitly listed in ``required_vars`` must be present AND non-null,
    finite, and non-blank; otherwise they are returned in ``missing_vars``.

    Returns (rendered_system, rendered_user, missing_vars).
    """
    expected = validate_prompt_templates(
        system_template=system_template,
        user_template=user_template,
        required_vars=required_vars,
    )
    req_set = set(required_vars or [])
    sanitized = sanitize_context(context)
    missing = [
        v
        for v in expected
        if v not in sanitized or (v in req_set and _is_missing_required_value(context.get(v)))
    ]
    if missing:
        return system_template, "", missing

    try:
        rendered_user = _SANDBOX_ENV.from_string(user_template).render(**sanitized)
    except UndefinedError as exc:
        raise ValueError(f"Prompt 渲染缺少变量：{exc}") from exc
    return system_template, rendered_user, []


def estimate_tokens(text: str) -> int:
    """Fast local token estimator (handles mixed Chinese + ASCII/JSON conservatively)."""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_chars = len(text) - ascii_chars
    return max(1, math.ceil(ascii_chars / 3.8 + non_ascii_chars * 1.2))


def diff_prompts(
    from_system: str,
    to_system: str,
    from_user: str,
    to_user: str,
    from_label: str = "from",
    to_label: str = "to",
) -> tuple[str, str]:
    """Compute unified diffs for system and user prompt templates."""
    sys_diff = "".join(
        difflib.unified_diff(
            from_system.splitlines(keepends=True),
            to_system.splitlines(keepends=True),
            fromfile=f"{from_label}/system.md",
            tofile=f"{to_label}/system.md",
        )
    )
    usr_diff = "".join(
        difflib.unified_diff(
            from_user.splitlines(keepends=True),
            to_user.splitlines(keepends=True),
            fromfile=f"{from_label}/user.md",
            tofile=f"{to_label}/user.md",
        )
    )
    return sys_diff, usr_diff


_TEMPLATE_CACHE_LOCK = threading.Lock()
_TEMPLATE_CACHE: dict[Path, tuple[tuple[tuple[str, int], ...], list[PromptTemplateOut]]] = {}


def load_prompt_bundle_from_dir(profile_dir: Path) -> PromptBundle:
    """Load a prompt profile bundle (manifest.toml + system.md + user.md) from disk."""
    manifest_path = profile_dir / "manifest.toml"
    if not manifest_path.is_file():
        raise ValueError(f"未找到 Prompt 配置文件：{manifest_path}")

    data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    profile = str(data.get("profile") or profile_dir.name)
    version = str(data.get("prompt_version") or "1.0.0")
    role = _normalize_role(data.get("role") or "reviewer")
    system_file = profile_dir / str(data.get("system_file") or "system.md")
    user_file = profile_dir / str(data.get("user_file") or "user.md")

    if not system_file.is_file() or not user_file.is_file():
        raise ValueError(f"Prompt 模板文件缺失：{system_file} 或 {user_file}")

    system_template = system_file.read_text(encoding="utf-8")
    user_template = user_file.read_text(encoding="utf-8")
    required_vars = list(dict.fromkeys(str(v) for v in data.get("required_vars", [])))
    validate_prompt_templates(
        system_template=system_template,
        user_template=user_template,
        required_vars=required_vars,
    )
    default_schema = "critic_v1" if role == LLMRole.CRITIC else "v1"
    schema_ver = str(data.get("output_schema_version") or default_schema)
    temperature = float(data.get("temperature", 0.0))
    max_tokens = int(data.get("max_tokens", 512))
    allow_thinking = bool(data.get("allow_thinking", False))
    hash_version = int(data.get("hash_version", 2))
    prompt_hash = compute_prompt_hash(
        profile=profile,
        version=version,
        system_template=system_template,
        user_template=user_template,
        output_schema_version=schema_ver,
        role=role,
        temperature=temperature,
        max_tokens=max_tokens,
        allow_thinking=allow_thinking,
        hash_version=hash_version,
    )
    return PromptBundle(
        id=f"file:{profile}:{version}",
        profile=profile,
        version=version,
        prompt_hash=prompt_hash,
        system_template=system_template,
        user_template=user_template,
        required_vars=tuple(required_vars),
        temperature=temperature,
        max_tokens=max_tokens,
        allow_thinking=allow_thinking,
        output_schema_version=schema_ver,
        role=role.value,
        hash_version=hash_version,
    )


def _dir_mtime_signature(prompts_root: Path) -> tuple[tuple[str, int], ...]:
    sig: list[tuple[str, int]] = []
    try:
        sig.append((".", prompts_root.stat().st_mtime_ns))
    except OSError:
        return ()
    for child in sorted(prompts_root.iterdir()):
        if not child.is_dir():
            continue
        manifest = child / "manifest.toml"
        if not manifest.is_file():
            continue
        try:
            sig.append((child.name, child.stat().st_mtime_ns))
            sig.append((f"{child.name}/manifest.toml", manifest.stat().st_mtime_ns))
            for fname in ("system.md", "user.md"):
                fpath = child / fname
                if fpath.is_file():
                    sig.append((f"{child.name}/{fname}", fpath.stat().st_mtime_ns))
        except OSError:
            continue
    return tuple(sig)


def list_prompt_templates(prompts_root: Path) -> list[PromptTemplateOut]:
    """Enumerate all valid prompt templates under prompts_root, cached by directory mtime."""
    root = prompts_root.resolve()
    if not root.is_dir():
        return []

    sig = _dir_mtime_signature(root)
    with _TEMPLATE_CACHE_LOCK:
        cached = _TEMPLATE_CACHE.get(root)
        if cached is not None and cached[0] == sig:
            return [t.model_copy(deep=True) for t in cached[1]]

    templates: list[PromptTemplateOut] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not (child / "manifest.toml").is_file():
            continue
        try:
            bundle = load_prompt_bundle_from_dir(child)
        except Exception as exc:
            logger.warning("跳过无效 Prompt 模板目录 %s：%s", child, exc)
            continue
        templates.append(
            PromptTemplateOut(
                template_id=child.name,
                profile=bundle.profile,
                version=bundle.version,
                role=LLMRole(bundle.role),
                system_template=bundle.system_template,
                user_template=bundle.user_template,
                required_vars=list(bundle.required_vars),
                temperature=bundle.temperature,
                max_tokens=bundle.max_tokens,
                allow_thinking=bundle.allow_thinking,
                output_schema_version=bundle.output_schema_version,
                prompt_hash=bundle.prompt_hash,
            )
        )

    templates.sort(key=lambda t: (t.role.value, t.template_id))
    with _TEMPLATE_CACHE_LOCK:
        _TEMPLATE_CACHE[root] = (sig, templates)
    return [t.model_copy(deep=True) for t in templates]


def default_sample_context(pair: str = "BTC/USDT:USDT", timeframe: str = "5m") -> dict[str, Any]:
    """Representative Binance USD-M Perps snapshot used for Prompt preview/dry-run."""
    return {
        "pair": pair,
        "timeframe": timeframe,
        "candle_ts": 1765800000,
        "close": 96500.5,
        "open": 96210.0,
        "high": 96720.0,
        "low": 96150.0,
        "volume": 1248.35,
        "price_change_pct_1": 0.302,
        "price_change_pct_4": 0.85,
        "price_change_pct_12": 1.42,
        "rsi": 58.4,
        "ema_fast": 96380.2,
        "ema_slow": 95910.7,
        "ema_trend": "bullish",
        "atr": 310.5,
        "atr_pct": 0.322,
        "bb_width": 0.0185,
        "adx": 27.6,
        "funding_rate": 0.0001,
        "mark_price": 96505.2,
        "open_interest_change_pct": 1.12,
        "candidate_side": "long",
        "position_side": "flat",
        "position_leverage": 3.0,
        "unrealized_pnl_pct": 0.0,
        "recent_candles_summary": "近3根K线温和放量上行，未触及显著阻力位",
        "market_note": "Binance USD-M 永续示例快照",
    }
