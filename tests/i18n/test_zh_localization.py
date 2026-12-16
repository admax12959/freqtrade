"""Tests for Simplified Chinese (zh-CN) localization across i18n, Telegram, and CLI."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Message, Update, User
from telegram.ext import Application

from freqtrade.commands.arguments import Arguments
from freqtrade.enums import RPCMessageType, State, TradingMode
from freqtrade.i18n import resolve_locale, t
from freqtrade.i18n.zh_cn import ZH_CN_MESSAGES
from freqtrade.rpc import RPCException
from freqtrade.rpc.telegram import Telegram


def _make_update() -> Update:
    user = User(id=5432, first_name="test", is_bot=False)
    msg = MagicMock(spec=Message)
    msg.chat_id = 1235
    msg.message_thread_id = None
    upd = MagicMock(spec=Update)
    upd.message = msg
    upd.callback_query = None
    upd.effective_user = user
    return upd


def _make_telegram(mocker, locale: str = "zh-CN") -> tuple[Telegram, MagicMock, AsyncMock]:
    mocker.patch("freqtrade.rpc.telegram.Telegram._start_thread", MagicMock())
    mocker.patch("freqtrade.rpc.telegram.Trade.rollback", MagicMock())
    mocker.patch("freqtrade.rpc.telegram.Trade.session", MagicMock(), create=True)
    mocker.patch("freqtrade.rpc.telegram._CustomData.session", MagicMock(), create=True)

    config = {
        "locale": locale,
        "dry_run": True,
        "stake_currency": "USDT",
        "fiat_display_currency": "USD",
        "force_entry_enable": True,
        "max_open_trades": 3,
        "stake_amount": 100,
        "minimal_roi": {"0": 0.05},
        "stoploss": -0.05,
        "timeframe": "5m",
        "strategy": "SampleStrategy",
        "exchange": {"name": "binance"},
        "telegram": {
            "enabled": True,
            "token": "123:abc",
            "chat_id": "1235",
            "reload": True,
            "notification_settings": {},
        },
    }

    rpc = MagicMock()
    rpc._freqtrade.trading_mode = TradingMode.FUTURES
    rpc._freqtrade.strategy.can_short = True
    rpc._freqtrade.strategy.version.return_value = "1.0.0"
    rpc._freqtrade.state = State.RUNNING
    rpc._fiat_converter = None

    tg = Telegram(rpc, config)
    tg._app = MagicMock(spec=Application)
    tg._app.bot = MagicMock()
    tg._app.bot.set_my_commands = AsyncMock()
    send_mock = AsyncMock()
    tg._send_msg = send_mock  # type: ignore[method-assign]
    tg._send_typing = AsyncMock()  # type: ignore[method-assign]
    return tg, rpc, send_mock


def test_resolve_locale_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    # Inside pytest, unset config & env falls back to "en" for zero regression
    monkeypatch.delenv("FREQTRADE_LOCALE", raising=False)
    assert resolve_locale() == "en"
    assert resolve_locale({}) == "en"

    # Config overrides env and pytest fallback
    monkeypatch.setenv("FREQTRADE_LOCALE", "en")
    assert resolve_locale({"locale": "zh-CN"}) == "zh-CN"
    assert resolve_locale({"locale": "zh"}) == "zh-CN"

    monkeypatch.setenv("FREQTRADE_LOCALE", "zh-CN")
    assert resolve_locale({"locale": "en"}) == "en"
    assert resolve_locale({}) == "zh-CN"
    assert resolve_locale() == "zh-CN"

    # Interactive CLI default outside pytest is zh-CN when FREQTRADE_LOCALE is unset
    monkeypatch.delenv("FREQTRADE_LOCALE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert resolve_locale() == "zh-CN"
    assert resolve_locale({}) == "zh-CN"


def test_translator_safe_formatting_and_fallbacks() -> None:
    assert t("tg.cmd.llm_status", locale="zh-CN") == ZH_CN_MESSAGES["tg.cmd.llm_status"]
    assert t("tg.cmd.llm_status", locale="en", default="English default") == "English default"
    assert t("nonexistent.key", locale="zh-CN", default="Fallback") == "Fallback"
    assert t("nonexistent.key", locale="zh-CN") == "nonexistent.key"

    # Safe formatting keeps missing placeholders instead of raising KeyError
    formatted = t("tg.blacklist.msg", locale="zh-CN", length=3)
    assert "3" in formatted
    safe_missing = t("tg.blacklist.msg", locale="zh-CN")
    assert "{length}" in safe_missing


def test_proper_nouns_preserved_in_zh_catalog() -> None:
    assert "Freqtrade" in ZH_CN_MESSAGES["cli.description"]
    assert "Hyperopt" in ZH_CN_MESSAGES["cli.subcmd.hyperopt"]
    assert "FreqAI" in ZH_CN_MESSAGES["cli.subcmd.list-freqaimodels"]
    assert "Dry-Run" in ZH_CN_MESSAGES["cli.opt.dry_run"]
    assert "Dry-Run" in ZH_CN_MESSAGES["tg.balance.dry_warning"]
    assert "PnL" in ZH_CN_MESSAGES["tg.cmd.profit"]
    assert "ROI" in ZH_CN_MESSAGES["tg.cmd.profit"]
    assert "Provider" in ZH_CN_MESSAGES["tg.cmd.llm_health"]
    assert "Prompt" in ZH_CN_MESSAGES["tg.cmd.llm_reload"]
    assert "StopLoss" in ZH_CN_MESSAGES["tg.status.initial_stoploss"]
    assert "StopLoss" in ZH_CN_MESSAGES["tg.status.stoploss"]


async def test_telegram_setup_commands_zh_cn(mocker) -> None:
    tg, _, _ = _make_telegram(mocker, locale="zh-CN")
    await tg._setup_commands()

    tg._app.bot.set_my_commands.assert_awaited_once()
    bot_commands = tg._app.bot.set_my_commands.call_args[0][0]
    cmd_map = {c.command: c.description for c in bot_commands}

    for expected in ("status", "profit", "balance", "start", "stop", "help"):
        assert expected in cmd_map
    assert "PnL" in cmd_map["profit"]
    assert "ROI" in cmd_map["profit"]

    assert cmd_map["llm_status"] == ZH_CN_MESSAGES["tg.cmd.llm_status"]
    assert cmd_map["llm_health"] == ZH_CN_MESSAGES["tg.cmd.llm_health"]
    assert cmd_map["llm_reload"] == ZH_CN_MESSAGES["tg.cmd.llm_reload"]
    assert "Provider" in cmd_map["llm_health"]
    assert "Prompt" in cmd_map["llm_reload"]


async def test_telegram_help_zh_cn(mocker) -> None:
    tg, _, send_mock = _make_telegram(mocker, locale="zh-CN")
    await tg._help(update=_make_update(), context=MagicMock())

    send_mock.assert_awaited_once()
    help_text = send_mock.call_args[0][0]
    for expected in (
        "机器人控制",
        "当前状态",
        "统计信息",
        "LLM 智能决策",
        "/start",
        "/status",
        "/profit",
        "/balance",
        "/forceexit",
        "/forcelong",
        "/forceshort",
        "/llm_status",
        "/llm_health",
        "/llm_reload",
        "Provider",
        "Prompt",
        "PnL",
        "ROI",
        "Freqtrade",
    ):
        assert expected in help_text


async def test_telegram_llm_commands_disabled_and_enabled(mocker) -> None:
    # Case 1: RPC does not have _rpc_llm_* methods -> friendly Chinese disabled message
    tg, rpc, send_mock = _make_telegram(mocker, locale="zh-CN")
    del rpc._rpc_llm_status
    del rpc._rpc_llm_health
    del rpc._rpc_llm_reload

    upd = _make_update()
    await tg._llm_status(update=upd, context=MagicMock())
    await tg._llm_health(update=upd, context=MagicMock())
    await tg._llm_reload(update=upd, context=MagicMock())

    assert send_mock.await_count == 3
    for call in send_mock.await_args_list:
        assert "LLM 模块未启用" in call[0][0]
        assert "Provider" in call[0][0]

    # Case 2: Real RPC raises RPCException when self._freqtrade.llm is None
    for locale_val, expected_snippet in (
        ("zh-CN", "LLM 模块未启用"),
        ("en", "LLM module is not enabled"),
    ):
        tg_exc, rpc_exc, exc_send = _make_telegram(mocker, locale=locale_val)
        rpc_exc._rpc_llm_status = MagicMock(side_effect=RPCException("disabled"))
        rpc_exc._rpc_llm_health = MagicMock(side_effect=RPCException("disabled"))
        rpc_exc._rpc_llm_reload = MagicMock(side_effect=RPCException("disabled"))
        await tg_exc._llm_status(update=upd, context=MagicMock())
        await tg_exc._llm_health(update=upd, context=MagicMock())
        await tg_exc._llm_reload(update=upd, context=MagicMock())
        assert exc_send.await_count == 3
        for call in exc_send.await_args_list:
            assert expected_snippet in call[0][0]

    # Case 3: RPC returns structured dicts (including "v2" string version and "NONE" error_class)
    send_mock.reset_mock()
    rpc._rpc_llm_status = MagicMock(
        return_value={
            "enabled": True,
            "runtime_attached": True,
            "circuit_state": "CLOSED",
            "consecutive_failures": 0,
            "active_provider": {"name": "colab-qwen4", "model": "himalaya-qwen4-35b-a3b"},
            "active_prompt": {
                "profile": "binance_perps_v1",
                "version": "v2",
                "prompt_hash": "abcd1234",
            },
            "latency_p50_ms": 142.5,
            "latency_p95_ms": 310.2,
            "total_requests_1h": 24,
            "error_rate_1h": 0.0,
            "pair_freshness": [
                {
                    "pair": "BTC/USDT:USDT",
                    "action": "allow",
                    "confidence": 0.87,
                    "age_secs": 15,
                    "error_class": "NONE",
                },
                {
                    "pair": "SOL/USDT:USDT",
                    "action": "hold",
                    "confidence": 0.0,
                    "age_secs": 40,
                    "error_class": "TIMEOUT",
                },
            ],
        }
    )
    rpc._rpc_llm_health = MagicMock(
        return_value={
            "ok": True,
            "http_status": 200,
            "latency_ms": 88.4,
            "model": "himalaya-qwen4-35b-a3b",
            "error_class": "",
            "message": "探活成功",
            "json_supported": True,
        }
    )
    rpc._rpc_llm_reload = MagicMock(
        return_value={
            "status": "ok",
            "active_provider": "colab-qwen4",
            "active_model": "himalaya-qwen4-35b-a3b",
            "active_prompt": "binance_perps_v1@4",
            "prompt_hash": "deadbeef1234",
        }
    )

    await tg._llm_status(update=upd, context=MagicMock())
    status_out = send_mock.call_args[0][0]
    assert "LLM 运行状态" in status_out
    assert "已挂载" in status_out
    assert "CLOSED" in status_out
    assert "BTC/USDT:USDT" in status_out
    assert "[NONE]" not in status_out
    assert "SOL/USDT:USDT" in status_out
    assert "[TIMEOUT]" in status_out
    assert "binance_perps_v1 v2 [abcd1234]" in status_out
    assert "vv2" not in status_out
    assert "Provider" in status_out
    assert "Prompt" in status_out

    await tg._llm_health(update=upd, context=MagicMock())
    health_out = send_mock.call_args[0][0]
    assert "LLM Provider 探活结果" in health_out
    assert "探活成功" in health_out
    assert "JSON 支持" in health_out

    await tg._llm_reload(update=upd, context=MagicMock())
    reload_out = send_mock.call_args[0][0]
    assert "LLM 热重载完成" in reload_out
    assert "colab-qwen4 (himalaya-qwen4-35b-a3b)" in reload_out
    assert "binance_perps_v1@4 [deadbeef]" in reload_out


def test_telegram_notifications_zh_cn(mocker) -> None:
    tg, _, _ = _make_telegram(mocker, locale="zh-CN")
    now = datetime(2026, 12, 16, 6, 0, 0, tzinfo=UTC)

    entry_msg = tg.compose_message(
        {
            "type": RPCMessageType.ENTRY,
            "trade_id": 7,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "enter_tag": "qwen_long",
            "amount": 0.05,
            "direction": "Long",
            "leverage": 3.0,
            "open_rate": 95000.0,
            "current_rate": 95010.0,
            "stake_amount": 1500.0,
            "quote_currency": "USDT",
            "stake_currency": "USDT",
            "sub_trade": False,
        }  # type: ignore[arg-type]
    )
    assert entry_msg is not None
    assert "Binance (Dry-Run)" in entry_msg
    assert "新建交易" in entry_msg
    assert "做多 (3x)" in entry_msg
    assert "开仓价" in entry_msg

    exit_msg = tg.compose_message(
        {
            "type": RPCMessageType.EXIT_FILL,
            "trade_id": 7,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "gain": "profit",
            "profit_amount": 45.0,
            "profit_ratio": 0.03,
            "exit_reason": "roi",
            "enter_tag": "qwen_long",
            "direction": "Long",
            "leverage": 3.0,
            "amount": 0.05,
            "open_rate": 95000.0,
            "close_rate": 95900.0,
            "current_rate": 95900.0,
            "order_rate": 95900.0,
            "open_date": now,
            "close_date": now,
            "stake_amount": 1500.0,
            "quote_currency": "USDT",
            "stake_currency": "USDT",
            "sub_trade": False,
        }  # type: ignore[arg-type]
    )
    assert exit_msg is not None
    assert "已平仓" in exit_msg
    assert "已实现 PnL" in exit_msg
    assert "盈利" in exit_msg
    assert "平仓原因" in exit_msg

    prot_msg = tg.compose_message(
        {
            "type": RPCMessageType.PROTECTION_TRIGGER,
            "pair": "ETH/USDT:USDT",
            "reason": "StoplossGuard",
            "lock_end_time": "2026-12-16 07:00:00",
        }  # type: ignore[arg-type]
    )
    assert prot_msg is not None
    assert "风控保护触发" in prot_msg

    warn_msg = tg.compose_message({"type": RPCMessageType.WARNING, "status": "Colab timeout"})
    assert warn_msg is not None
    assert "告警" in warn_msg


def test_cli_help_zh_cn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FREQTRADE_LOCALE", "zh-CN")
    arguments = Arguments(["--help"])
    arguments._build_subcommands()
    help_output = arguments.parser.format_help()

    assert "免费、开源的加密货币量化交易机器人 (Freqtrade)" in help_output
    assert "启动交易主程序。" in help_output
    assert "启动 Freqtrade Webserver" in help_output
    assert "运行历史回测模块。" in help_output
    assert "运行 Hyperopt 参数优化模块。" in help_output
    assert "下载历史回测行情数据。" in help_output
    assert "绘制带有技术指标的 K 线图表。" in help_output
    assert "显示解析后的完整配置。" in help_output
    assert "列出支持的交易所。" in help_output
    assert "Lookahead" in help_output
    assert "递归指标" in help_output

    # Verify subcommand options also localize cleanly without breaking flags
    trade_args = Arguments(["trade", "--help"])
    trade_args._build_subcommands()
    subparsers_action = next(
        a for a in trade_args.parser._actions if hasattr(a, "choices") and a.choices
    )
    assert isinstance(subparsers_action.choices, dict)
    trade_help = subparsers_action.choices["trade"].format_help()
    assert "--dry-run" in trade_help
    assert "Dry-Run 模拟交易模式" in trade_help
    assert "--strategy" in trade_help
    assert "指定机器人使用的策略类名" in trade_help


async def test_telegram_status_profit_balance_zh_cn(mocker) -> None:
    tg, rpc, send_mock = _make_telegram(mocker, locale="zh-CN")
    now = datetime(2026, 12, 16, 6, 0, 0, tzinfo=UTC)

    rpc._rpc_trade_status.return_value = [
        {
            "trade_id": 12,
            "pair": "ETH/USDT:USDT",
            "is_open": True,
            "is_short": False,
            "leverage": 3.0,
            "open_date": now,
            "close_date": None,
            "open_rate": 3200.0,
            "close_rate": None,
            "current_rate": 3250.0,
            "amount": 1.5,
            "stake_amount": 1600.0,
            "max_stake_amount": 1600.0,
            "quote_currency": "USDT",
            "enter_tag": "qwen_trend",
            "exit_reason": None,
            "profit_ratio": 0.0468,
            "profit_abs": 75.0,
            "realized_profit": None,
            "realized_profit_ratio": None,
            "total_profit_ratio": None,
            "total_profit_abs": 75.0,
            "liquidation_price": 2400.0,
            "stop_loss_abs": 3040.0,
            "initial_stop_loss_abs": 3000.0,
            "initial_stop_loss_ratio": -0.0625,
            "stop_loss_ratio": -0.05,
            "stoploss_current_dist": 210.0,
            "stoploss_current_dist_ratio": -0.0646,
            "open_orders": None,
            "nr_of_successful_entries": 1,
            "nr_of_successful_exits": 0,
        }
    ]
    await tg._status(update=_make_update(), context=MagicMock(args=[]))
    status_out = send_mock.call_args[0][0]
    assert "当前交易对" in status_out
    assert "做多" in status_out
    assert "未实现 PnL" in status_out
    assert "初始 StopLoss" in status_out
    assert "StopLoss 距离" in status_out

    send_mock.reset_mock()
    rpc._rpc_trade_statistics.return_value = {
        "profit_closed_coin": 120.5,
        "profit_closed_ratio_mean": 0.025,
        "profit_closed_percent": 12.05,
        "profit_closed_fiat": 120.5,
        "profit_all_coin": 195.5,
        "profit_all_ratio_mean": 0.03,
        "profit_all_percent": 19.55,
        "profit_all_fiat": 195.5,
        "trade_count": 5,
        "closed_trade_count": 4,
        "first_trade_humanized": "2 days ago",
        "first_trade_date": "2026-12-14 06:00:00",
        "latest_trade_humanized": "1 hour ago",
        "latest_trade_date": "2026-12-16 05:00:00",
        "avg_duration": "1:30:00",
        "best_pair": "BTC/USDT:USDT",
        "best_pair_profit_ratio": 0.04,
        "best_pair_profit_abs": 80.0,
        "winrate": 0.75,
        "expectancy": 25.0,
        "expectancy_ratio": 1.5,
        "winning_trades": 3,
        "losing_trades": 1,
        "bot_start_date": "2026-12-14 00:00:00",
        "trading_volume": 15000.0,
        "profit_factor": 2.4,
        "max_drawdown": 0.02,
        "max_drawdown_abs": 20.0,
        "max_drawdown_start": "2026-12-15 00:00:00",
        "drawdown_high": 1020.0,
        "max_drawdown_end": "2026-12-15 04:00:00",
        "drawdown_low": 1000.0,
        "current_drawdown": 0.0,
        "current_drawdown_abs": 0.0,
        "current_drawdown_start": "2026-12-16 00:00:00",
        "current_drawdown_high": 1195.5,
    }
    await tg._profit(update=_make_update(), context=MagicMock(args=[]))
    profit_out = send_mock.call_args[0][0]
    assert "ROI:" in profit_out
    assert "总交易笔数" in profit_out
    assert "胜率" in profit_out
    assert "盈利因子" in profit_out
    assert "最大回撤" in profit_out

    send_mock.reset_mock()
    rpc._rpc_balance.return_value = {
        "starting_capital": 1000.0,
        "starting_capital_fiat": 1000.0,
        "starting_capital_ratio": 0.1,
        "starting_capital_fiat_ratio": 0.1,
        "currencies": [
            {
                "currency": "USDT",
                "free": 900.0,
                "balance": 1100.0,
                "used": 200.0,
                "bot_owned": 1100.0,
                "est_stake": 1100.0,
                "est_stake_bot": 1100.0,
                "stake": "USDT",
                "is_position": False,
                "is_bot_managed": True,
            }
        ],
        "stake": "USDT",
        "symbol": "USD",
        "value": 1100.0,
        "value_bot": 1100.0,
        "total": 1100.0,
        "total_bot": 1100.0,
        "trade_count": 5,
    }
    await tg._balance(update=_make_update(), context=MagicMock(args=[]))
    bal_out = send_mock.call_args[0][0]
    assert "Dry-Run 模式" in bal_out
    assert "初始资金" in bal_out
    assert "机器人托管" in bal_out
    assert "资产估值" in bal_out
