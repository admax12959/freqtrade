# ruff: noqa: RUF001
"""Versioned Prompt bundle management, sandboxed rendering, hashing, and diffing."""

from __future__ import annotations

import difflib
import hashlib
import math
import re
import tomllib
from dataclasses import dataclass
from numbers import Real
from pathlib import Path
from typing import Any

import orjson
from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta
from jinja2.sandbox import SandboxedEnvironment

from freqtrade.llm.types import LLMDecisionPayload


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


def compute_prompt_hash(
    *,
    profile: str,
    version: str,
    system_template: str,
    user_template: str,
    output_schema_version: str = "v1",
) -> str:
    """Compute canonical SHA-256 hash over prompt contract and output JSON schema."""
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


def load_prompt_bundle_from_dir(profile_dir: Path) -> PromptBundle:
    """Load a prompt profile bundle (manifest.toml + system.md + user.md) from disk."""
    manifest_path = profile_dir / "manifest.toml"
    if not manifest_path.is_file():
        raise ValueError(f"未找到 Prompt 配置文件：{manifest_path}")

    data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    profile = str(data.get("profile") or profile_dir.name)
    version = str(data.get("prompt_version") or "1.0.0")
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
    schema_ver = str(data.get("output_schema_version") or "v1")
    prompt_hash = compute_prompt_hash(
        profile=profile,
        version=version,
        system_template=system_template,
        user_template=user_template,
        output_schema_version=schema_ver,
    )
    return PromptBundle(
        id=f"file:{profile}:{version}",
        profile=profile,
        version=version,
        prompt_hash=prompt_hash,
        system_template=system_template,
        user_template=user_template,
        required_vars=tuple(required_vars),
        temperature=float(data.get("temperature", 0.0)),
        max_tokens=int(data.get("max_tokens", 512)),
        allow_thinking=bool(data.get("allow_thinking", False)),
        output_schema_version=schema_ver,
    )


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
