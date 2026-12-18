"""Freqtrade adapter package for ``wick_catch`` (offline/dry-run/live-safe, zero ML/LLM)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from freqtrade.rpc.brief_protocol import NotificationEnvMode, resolve_notification_env_mode


def mode_code(config: Mapping[str, Any] | None) -> str:
    """Wire-level mode string derived strictly from ``resolve_notification_env_mode``."""
    env = resolve_notification_env_mode(config)
    if env is NotificationEnvMode.TEST:
        return "test"
    if env is NotificationEnvMode.LIVE:
        return "live"
    return "dry_run"
