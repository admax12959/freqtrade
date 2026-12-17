# ruff: noqa: RUF001
"""Dedicated WAL SQLite persistence for LLM Providers, Prompts, Audit Logs, and Evals.

Completely isolated from Freqtrade's tradesv3.sqlite to eliminate write-lock contention
and upstream migration conflicts.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import orjson

from freqtrade.llm.client import ProviderRuntimeConfig
from freqtrade.llm.crypto import SecretBox, mask_secret
from freqtrade.llm.prompts import (
    PromptBundle,
    compute_activation_key,
    compute_prompt_hash,
    load_prompt_bundle_from_dir,
    normalize_endpoint_scope,
    validate_prompt_templates,
)
from freqtrade.llm.types import (
    AgentMode,
    AttributionEventType,
    AuditLogDetailOut,
    AuditLogItemOut,
    EvalCertificateOut,
    EvalRunOut,
    EvalSampleOut,
    ExecutionStatus,
    ForwardStatus,
    GateCheckOut,
    HumanDecision,
    LLMRole,
    OrderAttributionOut,
    PromptCreate,
    PromptDeleteDisposition,
    PromptDeleteOut,
    PromptVersionOut,
    ProviderCreate,
    ProviderOut,
    ProviderUpdate,
    RiskEpochOut,
    TradeOutcomeRecord,
    TriggerSource,
)


logger = logging.getLogger(__name__)

_TARGET_SCHEMA_VERSION = 2

_ACTIVATION_KEY_PROVIDER_FIELDS = frozenset(
    {
        "model",
        "base_url",
        "response_format_mode",
        "send_chat_template_kwargs",
        "max_tokens",
    }
)

_BASE_TABLE_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS llm_providers (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        model TEXT NOT NULL,
        role_slot TEXT NOT NULL DEFAULT 'fast',
        api_key_enc TEXT NOT NULL DEFAULT '',
        api_key_masked TEXT NOT NULL DEFAULT '',
        response_format_mode TEXT NOT NULL DEFAULT 'json_schema',
        send_chat_template_kwargs INTEGER NOT NULL DEFAULT 1,
        timeout_connect_s REAL NOT NULL DEFAULT 3.0,
        timeout_read_s REAL NOT NULL DEFAULT 15.0,
        max_tokens INTEGER NOT NULL DEFAULT 512,
        rpm_limit INTEGER NOT NULL DEFAULT 60,
        daily_token_limit INTEGER NOT NULL DEFAULT 2000000,
        is_active INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_prompt_versions (
        id TEXT PRIMARY KEY,
        profile TEXT NOT NULL,
        version TEXT NOT NULL,
        prompt_hash TEXT NOT NULL UNIQUE,
        system_template TEXT NOT NULL,
        user_template TEXT NOT NULL,
        required_vars_json TEXT NOT NULL DEFAULT '[]',
        temperature REAL NOT NULL DEFAULT 0.0,
        max_tokens INTEGER NOT NULL DEFAULT 512,
        allow_thinking INTEGER NOT NULL DEFAULT 0,
        output_schema_version TEXT NOT NULL DEFAULT 'v1',
        is_active INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_audit_logs (
        trace_id TEXT PRIMARY KEY,
        ts_utc TEXT NOT NULL,
        pair TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        candle_ts INTEGER,
        provider_id TEXT NOT NULL,
        prompt_version_id TEXT NOT NULL,
        prompt_hash TEXT NOT NULL,
        input_snapshot_json TEXT NOT NULL DEFAULT '{}',
        rendered_system TEXT NOT NULL DEFAULT '',
        rendered_user TEXT NOT NULL DEFAULT '',
        thinking_text TEXT NOT NULL DEFAULT '',
        raw_output TEXT NOT NULL DEFAULT '',
        parsed_decision_json TEXT,
        action TEXT NOT NULL DEFAULT 'hold',
        confidence REAL NOT NULL DEFAULT 0.0,
        risk_scale REAL NOT NULL DEFAULT 0.0,
        error_class TEXT NOT NULL DEFAULT 'NONE',
        error_detail TEXT NOT NULL DEFAULT '',
        http_status INTEGER,
        queue_wait_ms REAL NOT NULL DEFAULT 0.0,
        http_ms REAL NOT NULL DEFAULT 0.0,
        parse_ms REAL NOT NULL DEFAULT 0.0,
        total_ms REAL NOT NULL DEFAULT 0.0,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        was_entry_candidate INTEGER NOT NULL DEFAULT 0,
        gate_outcome TEXT NOT NULL DEFAULT 'none',
        candidate_side TEXT NOT NULL DEFAULT '',
        ref_price REAL,
        linked_trade_id INTEGER
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_llm_audit_ts ON llm_audit_logs(ts_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_llm_audit_pair_candle ON llm_audit_logs(pair, candle_ts)",
    (
        "CREATE INDEX IF NOT EXISTS idx_llm_audit_prompt_err "
        "ON llm_audit_logs(prompt_hash, error_class)"
    ),
    "CREATE INDEX IF NOT EXISTS idx_llm_audit_trade ON llm_audit_logs(linked_trade_id)",
    """
    CREATE TABLE IF NOT EXISTS llm_eval_runs (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        arm_a_provider_id TEXT NOT NULL,
        arm_a_prompt_id TEXT NOT NULL,
        arm_b_provider_id TEXT,
        arm_b_prompt_id TEXT,
        filter_json TEXT NOT NULL DEFAULT '{}',
        total_samples INTEGER NOT NULL DEFAULT 0,
        completed_samples INTEGER NOT NULL DEFAULT 0,
        summary_metrics_json TEXT NOT NULL DEFAULT '{}',
        passed_gates INTEGER,
        gate_reasons_json TEXT NOT NULL DEFAULT '[]',
        error_msg TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_eval_samples (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        eval_run_id TEXT NOT NULL,
        arm TEXT NOT NULL,
        source_trace_id TEXT NOT NULL,
        pair TEXT NOT NULL,
        candle_ts INTEGER,
        ref_price REAL,
        forward_ret_1 REAL,
        forward_ret_4 REAL,
        forward_ret_12 REAL,
        action TEXT NOT NULL DEFAULT 'hold',
        confidence REAL NOT NULL DEFAULT 0.0,
        error_class TEXT NOT NULL DEFAULT 'NONE',
        total_ms REAL NOT NULL DEFAULT 0.0,
        hit_1 INTEGER,
        hit_4 INTEGER,
        hit_12 INTEGER,
        sim_pnl_bps REAL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_llm_eval_samples_run ON llm_eval_samples(eval_run_id, arm)",
)

_V2_NEW_TABLES_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS llm_runtime_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        agent_mode TEXT NOT NULL DEFAULT 'single' CHECK (agent_mode IN ('single', 'multi')),
        binding_epoch INTEGER NOT NULL DEFAULT 1,
        is_halted INTEGER NOT NULL DEFAULT 0 CHECK (is_halted IN (0, 1)),
        halt_code TEXT NOT NULL DEFAULT '',
        actual_value REAL,
        threshold_value REAL,
        trigger_detail_json TEXT NOT NULL DEFAULT '{}',
        halted_at TEXT,
        active_epoch_id INTEGER,
        utc_day_key TEXT NOT NULL DEFAULT '',
        utc_day_baseline_total_pnl_abs REAL NOT NULL DEFAULT 0.0,
        last_reconciled_close_ts TEXT,
        legacy_migration_pending INTEGER NOT NULL DEFAULT 0
            CHECK (legacy_migration_pending IN (0, 1)),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_strategy_bindings (
        quant_strategy TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('reviewer', 'critic')),
        prompt_version_id TEXT NOT NULL,
        provider_id TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (quant_strategy, role)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_eval_certificates (
        cert_id INTEGER PRIMARY KEY AUTOINCREMENT,
        activation_key TEXT NOT NULL,
        quant_strategy TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('reviewer', 'critic')),
        prompt_version_id TEXT NOT NULL,
        prompt_hash TEXT NOT NULL,
        resolved_model_id TEXT NOT NULL,
        provider_endpoint_scope TEXT NOT NULL,
        source_env TEXT NOT NULL
            CHECK (source_env IN ('live', 'dry_run', 'cold_start_override', 'legacy_migrated')),
        eval_run_id TEXT,
        passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
        audit_reason TEXT NOT NULL DEFAULT '',
        metrics_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decision_runs (
        run_id TEXT PRIMARY KEY,
        ts_utc TEXT NOT NULL,
        quant_strategy TEXT NOT NULL,
        pair TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        candle_ts INTEGER NOT NULL,
        mature_at_ts INTEGER NOT NULL,
        agent_mode TEXT NOT NULL CHECK (agent_mode IN ('single', 'multi')),
        binding_epoch INTEGER NOT NULL,
        candidate_side TEXT NOT NULL DEFAULT '',
        ref_price REAL,
        machine_verdict TEXT NOT NULL CHECK (machine_verdict IN ('long', 'short', 'hold')),
        final_confidence REAL NOT NULL DEFAULT 0.0,
        final_risk_scale REAL NOT NULL DEFAULT 0.0,
        reason_code TEXT NOT NULL DEFAULT 'OK',
        reviewer_trace_id TEXT,
        critic_trace_id TEXT,
        approval_signal_id TEXT,
        human_decision TEXT NOT NULL DEFAULT 'none'
            CHECK (human_decision IN (
                'none', 'pending', 'approved', 'rejected', 'expired', 'voided_by_halt'
            )),
        forward_status TEXT NOT NULL DEFAULT 'pending'
            CHECK (forward_status IN ('pending', 'materialized', 'unavailable')),
        forward_ret_1 REAL,
        forward_ret_4 REAL,
        forward_ret_12 REAL,
        forward_materialized_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_attributions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id INTEGER NOT NULL,
        order_id TEXT NOT NULL,
        event_type TEXT NOT NULL
            CHECK (event_type IN (
                'entry', 'pos_adjust', 'partial_exit', 'exit', 'stoploss', 'force_exit'
            )),
        trigger_source TEXT NOT NULL
            CHECK (trigger_source IN (
                'llm_council', 'llm_single', 'strategy_ta',
                'exchange_stoploss', 'human_force', 'human_approval'
            )),
        run_id TEXT,
        trace_id TEXT,
        quant_enter_tag TEXT NOT NULL DEFAULT '',
        exit_reason TEXT NOT NULL DEFAULT '',
        ts_utc TEXT NOT NULL,
        UNIQUE(trade_id, order_id, event_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_outcomes (
        trade_id INTEGER PRIMARY KEY,
        quant_strategy TEXT NOT NULL DEFAULT '',
        is_open INTEGER NOT NULL DEFAULT 1 CHECK (is_open IN (0, 1)),
        is_short INTEGER NOT NULL DEFAULT 0 CHECK (is_short IN (0, 1)),
        close_profit_abs REAL,
        close_profit REAL,
        mfe_pct REAL,
        mae_pct REAL,
        closed_at_utc TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS risk_epochs (
        epoch_id INTEGER PRIMARY KEY AUTOINCREMENT,
        baseline_total_pnl_abs REAL NOT NULL DEFAULT 0.0,
        peak_pnl_abs REAL NOT NULL DEFAULT 0.0,
        baseline_capital REAL NOT NULL CHECK (baseline_capital > 0.0),
        created_at TEXT NOT NULL,
        boundary_closed_trade_ids_json TEXT NOT NULL DEFAULT '[]',
        audit_reason TEXT NOT NULL DEFAULT ''
    )
    """,
)

_V2_INCREMENTAL_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "llm_prompt_versions": (
        ("role", "TEXT NOT NULL DEFAULT 'reviewer'"),
        ("hash_version", "INTEGER NOT NULL DEFAULT 1"),
        ("source_template_id", "TEXT NOT NULL DEFAULT ''"),
        ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "llm_audit_logs": (
        ("run_id", "TEXT"),
        ("role", "TEXT NOT NULL DEFAULT 'reviewer'"),
        ("risk_epoch_id", "INTEGER"),
        ("provider_model_snapshot", "TEXT NOT NULL DEFAULT ''"),
        ("veto", "INTEGER"),
        ("risk_multiplier", "REAL"),
        ("is_truncated", "INTEGER NOT NULL DEFAULT 0"),
        ("execution_status", "TEXT NOT NULL DEFAULT 'completed'"),
    ),
    "llm_eval_runs": (
        ("quant_strategy", "TEXT NOT NULL DEFAULT ''"),
        ("timeframe", "TEXT NOT NULL DEFAULT ''"),
        ("role", "TEXT NOT NULL DEFAULT 'reviewer'"),
        ("snapshot_source", "TEXT NOT NULL DEFAULT 'live'"),
        ("activation_key", "TEXT NOT NULL DEFAULT ''"),
        ("gate_details_json", "TEXT NOT NULL DEFAULT '[]'"),
    ),
    "llm_eval_samples": (
        ("role", "TEXT NOT NULL DEFAULT 'reviewer'"),
        ("candidate_side", "TEXT NOT NULL DEFAULT ''"),
        ("veto", "INTEGER"),
        ("risk_multiplier", "REAL"),
        ("net_ret_4_bps", "REAL"),
    ),
}

_V2_INDEXES_DDL: tuple[str, ...] = (
    (
        "CREATE INDEX IF NOT EXISTS idx_eval_certs_key "
        "ON llm_eval_certificates(activation_key, cert_id DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_eval_certs_scope "
        "ON llm_eval_certificates(quant_strategy, role, source_env)"
    ),
    "CREATE INDEX IF NOT EXISTS idx_runs_approval ON decision_runs(approval_signal_id)",
    "CREATE INDEX IF NOT EXISTS idx_runs_forward ON decision_runs(forward_status, mature_at_ts)",
    (
        "CREATE INDEX IF NOT EXISTS idx_runs_strategy_ts "
        "ON decision_runs(quant_strategy, candle_ts DESC)"
    ),
    "CREATE INDEX IF NOT EXISTS idx_audit_run ON llm_audit_logs(run_id, role)",
    "CREATE INDEX IF NOT EXISTS idx_audit_epoch ON llm_audit_logs(risk_epoch_id, ts_utc DESC)",
    "CREATE INDEX IF NOT EXISTS idx_order_attr_run ON order_attributions(run_id)",
    (
        "CREATE INDEX IF NOT EXISTS idx_trade_outcomes_strat "
        "ON trade_outcomes(quant_strategy, is_open)"
    ),
)

_AUDIT_LIST_PROJECTION = """
    a.trace_id, a.ts_utc, a.pair, a.timeframe, a.candle_ts, a.provider_id,
    a.prompt_version_id, a.prompt_hash, a.action, a.confidence, a.risk_scale,
    a.error_class, a.http_status, a.total_ms, a.prompt_tokens, a.completion_tokens,
    a.was_entry_candidate, a.gate_outcome, a.linked_trade_id,
    a.run_id, a.role, a.execution_status, a.veto, a.risk_multiplier, a.is_truncated,
    dr.quant_strategy, dr.human_decision
"""

_AUDIT_DETAIL_PROJECTION = """
    a.trace_id, a.ts_utc, a.pair, a.timeframe, a.candle_ts, a.provider_id,
    a.prompt_version_id, a.prompt_hash, a.input_snapshot_json, a.rendered_system,
    a.rendered_user, a.thinking_text, a.raw_output, a.parsed_decision_json,
    a.action, a.confidence, a.risk_scale, a.error_class, a.error_detail,
    a.http_status, a.queue_wait_ms, a.http_ms, a.parse_ms, a.total_ms,
    a.prompt_tokens, a.completion_tokens, a.was_entry_candidate, a.gate_outcome,
    a.candidate_side, a.ref_price, a.linked_trade_id,
    a.run_id, a.role, a.execution_status, a.veto, a.risk_multiplier, a.is_truncated,
    dr.quant_strategy, dr.human_decision
"""

_RAW_AUDIT_SCALAR_COLS = (
    "trace_id, ts_utc, pair, timeframe, candle_ts, provider_id, "
    "prompt_version_id, prompt_hash, action, confidence, risk_scale, "
    "error_class, http_status, queue_wait_ms, http_ms, parse_ms, total_ms, "
    "prompt_tokens, completion_tokens, was_entry_candidate, gate_outcome, "
    "candidate_side, ref_price, linked_trade_id, run_id, role, risk_epoch_id, "
    "provider_model_snapshot, veto, risk_multiplier, is_truncated, execution_status"
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_provider_out(
    row: sqlite3.Row,
    *,
    bound_roles: list[str] | None = None,
) -> ProviderOut:
    return ProviderOut(
        id=row["id"],
        name=row["name"],
        base_url=row["base_url"],
        model=row["model"],
        role_slot=row["role_slot"],
        has_api_key=bool(row["api_key_enc"]),
        api_key_masked=row["api_key_masked"],
        response_format_mode=row["response_format_mode"],
        send_chat_template_kwargs=bool(row["send_chat_template_kwargs"]),
        timeout_connect_s=float(row["timeout_connect_s"]),
        timeout_read_s=float(row["timeout_read_s"]),
        max_tokens=int(row["max_tokens"]),
        rpm_limit=int(row["rpm_limit"]),
        daily_token_limit=int(row["daily_token_limit"]),
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        bound_roles=list(bound_roles) if bound_roles is not None else [],
    )


def _row_to_prompt_out(
    row: sqlite3.Row,
    *,
    bound_roles: list[str] | None = None,
    audit_log_count: int = 0,
    eval_run_count: int = 0,
) -> PromptVersionOut:
    req_vars = orjson.loads(row["required_vars_json"] or "[]")
    keys = row.keys()
    role_val = str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value
    hash_ver = int(row["hash_version"]) if "hash_version" in keys else 1
    source_tpl = str(row["source_template_id"]) if "source_template_id" in keys else ""
    is_archived = bool(row["is_archived"]) if "is_archived" in keys else False
    return PromptVersionOut(
        id=row["id"],
        profile=row["profile"],
        version=row["version"],
        role=LLMRole(role_val),
        hash_version=hash_ver,
        source_template_id=source_tpl,
        prompt_hash=row["prompt_hash"],
        system_template=row["system_template"],
        user_template=row["user_template"],
        required_vars=[str(x) for x in req_vars],
        temperature=float(row["temperature"]),
        max_tokens=int(row["max_tokens"]),
        allow_thinking=bool(row["allow_thinking"]),
        output_schema_version=row["output_schema_version"],
        is_active=bool(row["is_active"]),
        is_archived=is_archived,
        bound_roles=list(bound_roles) if bound_roles is not None else [],
        audit_log_count=int(audit_log_count),
        eval_run_count=int(eval_run_count),
        created_at=row["created_at"],
    )


def _row_to_audit_item(row: sqlite3.Row) -> AuditLogItemOut:
    keys = row.keys()
    raw_veto = row["veto"] if "veto" in keys else None
    return AuditLogItemOut(
        trace_id=row["trace_id"],
        ts_utc=row["ts_utc"],
        pair=row["pair"],
        timeframe=row["timeframe"],
        candle_ts=row["candle_ts"],
        provider_id=row["provider_id"],
        prompt_version_id=row["prompt_version_id"],
        prompt_hash=row["prompt_hash"],
        action=row["action"],
        confidence=float(row["confidence"]),
        risk_scale=float(row["risk_scale"]),
        error_class=row["error_class"],
        http_status=row["http_status"],
        total_ms=float(row["total_ms"]),
        prompt_tokens=int(row["prompt_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        was_entry_candidate=bool(row["was_entry_candidate"]),
        gate_outcome=row["gate_outcome"],
        linked_trade_id=row["linked_trade_id"],
        run_id=row["run_id"] if "run_id" in keys else None,
        role=str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value,
        execution_status=(
            str(row["execution_status"])
            if "execution_status" in keys and row["execution_status"]
            else ExecutionStatus.COMPLETED.value
        ),
        veto=None if raw_veto is None else bool(raw_veto),
        risk_multiplier=row["risk_multiplier"] if "risk_multiplier" in keys else None,
        is_truncated=bool(row["is_truncated"]) if "is_truncated" in keys else False,
        quant_strategy=row["quant_strategy"] if "quant_strategy" in keys else None,
        human_decision=row["human_decision"] if "human_decision" in keys else None,
    )


def _row_to_audit_detail(row: sqlite3.Row) -> AuditLogDetailOut:
    snap = orjson.loads(row["input_snapshot_json"] or "{}")
    parsed = orjson.loads(row["parsed_decision_json"]) if row["parsed_decision_json"] else None
    keys = row.keys()
    raw_veto = row["veto"] if "veto" in keys else None
    return AuditLogDetailOut(
        trace_id=row["trace_id"],
        ts_utc=row["ts_utc"],
        pair=row["pair"],
        timeframe=row["timeframe"],
        candle_ts=row["candle_ts"],
        provider_id=row["provider_id"],
        prompt_version_id=row["prompt_version_id"],
        prompt_hash=row["prompt_hash"],
        input_snapshot=snap if isinstance(snap, dict) else {},
        rendered_system=row["rendered_system"],
        rendered_user=row["rendered_user"],
        thinking_text=row["thinking_text"],
        raw_output=row["raw_output"],
        parsed_decision=parsed if isinstance(parsed, dict) else None,
        action=row["action"],
        confidence=float(row["confidence"]),
        risk_scale=float(row["risk_scale"]),
        error_class=row["error_class"],
        error_detail=row["error_detail"],
        http_status=row["http_status"],
        queue_wait_ms=float(row["queue_wait_ms"]),
        http_ms=float(row["http_ms"]),
        parse_ms=float(row["parse_ms"]),
        total_ms=float(row["total_ms"]),
        prompt_tokens=int(row["prompt_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        was_entry_candidate=bool(row["was_entry_candidate"]),
        gate_outcome=row["gate_outcome"],
        candidate_side=row["candidate_side"],
        ref_price=row["ref_price"],
        linked_trade_id=row["linked_trade_id"],
        run_id=row["run_id"] if "run_id" in keys else None,
        role=str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value,
        execution_status=(
            str(row["execution_status"])
            if "execution_status" in keys and row["execution_status"]
            else ExecutionStatus.COMPLETED.value
        ),
        veto=None if raw_veto is None else bool(raw_veto),
        risk_multiplier=row["risk_multiplier"] if "risk_multiplier" in keys else None,
        is_truncated=bool(row["is_truncated"]) if "is_truncated" in keys else False,
        quant_strategy=row["quant_strategy"] if "quant_strategy" in keys else None,
        human_decision=row["human_decision"] if "human_decision" in keys else None,
    )


def _row_to_eval_run(row: sqlite3.Row) -> EvalRunOut:
    summary = orjson.loads(row["summary_metrics_json"] or "{}")
    reasons = orjson.loads(row["gate_reasons_json"] or "[]")
    passed = None if row["passed_gates"] is None else bool(row["passed_gates"])
    keys = row.keys()
    raw_gates = (
        orjson.loads(row["gate_details_json"] or "[]")
        if "gate_details_json" in keys
        else []
    )
    gate_details = [
        GateCheckOut.model_validate(g) for g in raw_gates if isinstance(g, dict)
    ]
    return EvalRunOut(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        arm_a_provider_id=row["arm_a_provider_id"],
        arm_a_prompt_id=row["arm_a_prompt_id"],
        arm_b_provider_id=row["arm_b_provider_id"],
        arm_b_prompt_id=row["arm_b_prompt_id"],
        total_samples=int(row["total_samples"]),
        completed_samples=int(row["completed_samples"]),
        summary_metrics=summary if isinstance(summary, dict) else {},
        passed_gates=passed,
        gate_reasons=[str(r) for r in reasons],
        error_msg=row["error_msg"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        quant_strategy=str(row["quant_strategy"]) if "quant_strategy" in keys else "",
        timeframe=str(row["timeframe"]) if "timeframe" in keys else "",
        role=str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value,
        snapshot_source=(
            str(row["snapshot_source"])
            if "snapshot_source" in keys and row["snapshot_source"]
            else "live"
        ),
        activation_key=str(row["activation_key"]) if "activation_key" in keys else "",
        gate_details=gate_details,
    )


def _row_to_eval_sample(row: sqlite3.Row) -> EvalSampleOut:
    keys = row.keys()
    raw_veto = row["veto"] if "veto" in keys else None
    return EvalSampleOut(
        id=int(row["id"]),
        eval_run_id=row["eval_run_id"],
        arm=row["arm"],
        source_trace_id=row["source_trace_id"],
        pair=row["pair"],
        candle_ts=row["candle_ts"],
        ref_price=row["ref_price"],
        forward_ret_1=row["forward_ret_1"],
        forward_ret_4=row["forward_ret_4"],
        forward_ret_12=row["forward_ret_12"],
        action=row["action"],
        confidence=float(row["confidence"]),
        error_class=row["error_class"],
        total_ms=float(row["total_ms"]),
        hit_1=None if row["hit_1"] is None else bool(row["hit_1"]),
        hit_4=None if row["hit_4"] is None else bool(row["hit_4"]),
        hit_12=None if row["hit_12"] is None else bool(row["hit_12"]),
        sim_pnl_bps=row["sim_pnl_bps"],
        role=str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value,
        candidate_side=str(row["candidate_side"]) if "candidate_side" in keys else "",
        veto=None if raw_veto is None else bool(raw_veto),
        risk_multiplier=row["risk_multiplier"] if "risk_multiplier" in keys else None,
        net_ret_4_bps=row["net_ret_4_bps"] if "net_ret_4_bps" in keys else None,
    )


def _row_to_eval_certificate(row: sqlite3.Row) -> EvalCertificateOut:
    metrics = orjson.loads(row["metrics_json"] or "{}")
    return EvalCertificateOut(
        cert_id=int(row["cert_id"]),
        activation_key=row["activation_key"],
        quant_strategy=row["quant_strategy"],
        timeframe=row["timeframe"],
        role=LLMRole(row["role"]),
        prompt_version_id=row["prompt_version_id"],
        prompt_hash=row["prompt_hash"],
        resolved_model_id=row["resolved_model_id"],
        provider_endpoint_scope=row["provider_endpoint_scope"],
        source_env=row["source_env"],
        eval_run_id=row["eval_run_id"],
        passed=bool(row["passed"]),
        audit_reason=row["audit_reason"],
        metrics=metrics if isinstance(metrics, dict) else {},
        created_at=row["created_at"],
    )


def _row_to_risk_epoch(row: sqlite3.Row) -> RiskEpochOut:
    raw_ids = orjson.loads(row["boundary_closed_trade_ids_json"] or "[]")
    return RiskEpochOut(
        epoch_id=int(row["epoch_id"]),
        baseline_total_pnl_abs=float(row["baseline_total_pnl_abs"]),
        peak_pnl_abs=float(row["peak_pnl_abs"]),
        baseline_capital=float(row["baseline_capital"]),
        created_at=row["created_at"],
        boundary_closed_trade_ids=[int(x) for x in raw_ids] if isinstance(raw_ids, list) else [],
        audit_reason=row["audit_reason"],
    )


def _row_to_order_attribution(row: sqlite3.Row) -> OrderAttributionOut:
    return OrderAttributionOut(
        id=int(row["id"]),
        trade_id=int(row["trade_id"]),
        order_id=row["order_id"],
        event_type=AttributionEventType(row["event_type"]),
        trigger_source=TriggerSource(row["trigger_source"]),
        run_id=row["run_id"],
        trace_id=row["trace_id"],
        quant_enter_tag=row["quant_enter_tag"],
        exit_reason=row["exit_reason"],
        ts_utc=row["ts_utc"],
    )


def pull_sibling_dryrun_data(
    user_data_dir: Path,
    quant_strategy: str,
    activation_key: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Read snapshots and optional matching PASS certificate from sibling llm_audit.dryrun.sqlite.

    Opens a short-lived read-only connection (PRAGMA query_only=ON; PRAGMA busy_timeout=3000;),
    verifies user_version >= 2, copies results into memory, and closes immediately.
    """
    dryrun_path = Path(user_data_dir).resolve() / "llm_audit.dryrun.sqlite"
    if not dryrun_path.is_file():
        return {
            "available": False,
            "migration_required": False,
            "user_version": 0,
            "scored_sample_count": 0,
            "snapshots": [],
            "matching_certificate": None,
        }

    conn = sqlite3.connect(
        f"file:{dryrun_path}?mode=ro",
        uri=True,
        timeout=3.0,
        check_same_thread=False,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 3000;")
        user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if user_ver < _TARGET_SCHEMA_VERSION:
            return {
                "available": False,
                "migration_required": True,
                "user_version": user_ver,
                "scored_sample_count": 0,
                "snapshots": [],
                "matching_certificate": None,
            }

        cnt_row = conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM decision_runs
            WHERE quant_strategy = ?
              AND candidate_side IN ('long', 'short')
              AND forward_status = 'materialized'
              AND forward_ret_4 IS NOT NULL
            """,
            (quant_strategy,),
        ).fetchone()
        scored_count = int(cnt_row["c"]) if cnt_row else 0

        safe_limit = min(max(1, int(limit)), 2000)
        snap_rows = conn.execute(
            """
            SELECT dr.run_id, dr.ts_utc, dr.quant_strategy, dr.pair, dr.timeframe,
                   dr.candle_ts, dr.candidate_side, dr.ref_price,
                   dr.forward_status, dr.forward_ret_1, dr.forward_ret_4, dr.forward_ret_12,
                   COALESCE(dr.reviewer_trace_id, dr.critic_trace_id) AS source_trace_id,
                   al.input_snapshot_json
            FROM decision_runs dr
            LEFT JOIN llm_audit_logs al
              ON al.trace_id = COALESCE(dr.reviewer_trace_id, dr.critic_trace_id)
            WHERE dr.quant_strategy = ?
              AND dr.candidate_side IN ('long', 'short')
              AND dr.forward_status = 'materialized'
              AND dr.forward_ret_4 IS NOT NULL
            ORDER BY dr.candle_ts DESC
            LIMIT ?
            """,
            (quant_strategy, safe_limit),
        ).fetchall()
        snapshots = [dict(r) for r in snap_rows]

        matching_cert: EvalCertificateOut | None = None
        if activation_key:
            cert_row = conn.execute(
                """
                SELECT cert_id, activation_key, quant_strategy, timeframe, role,
                       prompt_version_id, prompt_hash, resolved_model_id,
                       provider_endpoint_scope, source_env, eval_run_id,
                       passed, audit_reason, metrics_json, created_at
                FROM llm_eval_certificates
                WHERE activation_key = ?
                ORDER BY cert_id DESC
                LIMIT 1
                """,
                (activation_key,),
            ).fetchone()
            if cert_row and bool(cert_row["passed"]):
                matching_cert = _row_to_eval_certificate(cert_row)

        return {
            "available": True,
            "migration_required": False,
            "user_version": user_ver,
            "scored_sample_count": scored_count,
            "snapshots": snapshots,
            "matching_certificate": matching_cert,
        }
    finally:
        conn.close()


class LLMStore:
    """Thread-safe WAL SQLite store: single serialized writer + short-lived RO readers."""

    def __init__(
        self,
        db_path: Path,
        secret_box: SecretBox,
        *,
        max_audit_rows: int = 50_000,
        audit_retention_days: int = 30,
    ) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._secrets = secret_box
        self._max_audit_rows = max(1000, max_audit_rows)
        self._retention_days = max(1, audit_retention_days)
        self._write_lock = threading.Lock()
        self._writer_conn: sqlite3.Connection | None = None
        self._init_db()

    def _open_writer(self) -> sqlite3.Connection:
        if self._writer_conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            self._writer_conn = conn
        return self._writer_conn

    def _open_readonly(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            f"file:{self.db_path}?mode=ro",
            uri=True,
            timeout=5.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _chmod_db_files(self) -> None:
        for path in (
            self.db_path,
            Path(f"{self.db_path}-wal"),
            Path(f"{self.db_path}-shm"),
        ):
            if path.exists():
                try:
                    path.chmod(0o600)
                except OSError:
                    pass

    def _init_db(self) -> None:
        if not self.db_path.exists():
            self.db_path.touch(mode=0o600, exist_ok=True)
        self._chmod_db_files()
        with self._write_lock:
            mig_conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
            try:
                mig_conn.row_factory = sqlite3.Row
                mig_conn.execute("PRAGMA journal_mode=WAL;")
                mig_conn.execute("PRAGMA synchronous=NORMAL;")
                mig_conn.execute("PRAGMA busy_timeout=5000;")
                mig_conn.execute("PRAGMA foreign_keys=ON;")

                cur_ver = int(mig_conn.execute("PRAGMA user_version").fetchone()[0])
                if cur_ver < _TARGET_SCHEMA_VERSION:
                    mig_conn.execute("BEGIN IMMEDIATE")
                    try:
                        cur_ver = int(mig_conn.execute("PRAGMA user_version").fetchone()[0])
                        if cur_ver < _TARGET_SCHEMA_VERSION:
                            now = _now_iso()
                            # Phase 0 & 1: Ensure base tables and create 7 new v2 tables
                            for stmt in _BASE_TABLE_DDL:
                                mig_conn.execute(stmt)
                            for stmt in _V2_NEW_TABLES_DDL:
                                mig_conn.execute(stmt)
                            mig_conn.execute(
                                "INSERT OR IGNORE INTO llm_runtime_state (id, updated_at) "
                                "VALUES (1, ?)",
                                (now,),
                            )

                            # Phase 2: Idempotently add incremental columns via PRAGMA table_info
                            for table_name, col_specs in _V2_INCREMENTAL_COLUMNS.items():
                                existing_cols = {
                                    str(r["name"])
                                    for r in mig_conn.execute(
                                        f"PRAGMA table_info({table_name})"
                                    ).fetchall()
                                }
                                for col_name, col_def in col_specs:
                                    if col_name not in existing_cols:
                                        mig_conn.execute(
                                            f"ALTER TABLE {table_name} "
                                            f"ADD COLUMN {col_name} {col_def}"
                                        )

                            # Phase 3: Create 9 composite indexes
                            for stmt in _V2_INDEXES_DDL:
                                mig_conn.execute(stmt)

                            # Mark pending one-shot legacy migration if old active pair exists
                            has_active_prov = mig_conn.execute(
                                "SELECT 1 FROM llm_providers WHERE is_active = 1 LIMIT 1"
                            ).fetchone()
                            has_active_prompt = mig_conn.execute(
                                "SELECT 1 FROM llm_prompt_versions WHERE is_active = 1 LIMIT 1"
                            ).fetchone()
                            bindings_cnt = int(
                                mig_conn.execute(
                                    "SELECT COUNT(*) FROM llm_strategy_bindings"
                                ).fetchone()[0]
                            )
                            if has_active_prov and has_active_prompt and bindings_cnt == 0:
                                mig_conn.execute(
                                    "UPDATE llm_runtime_state "
                                    "SET legacy_migration_pending = 1, updated_at = ? "
                                    "WHERE id = 1",
                                    (now,),
                                )

                            mig_conn.execute(f"PRAGMA user_version = {_TARGET_SCHEMA_VERSION}")
                        mig_conn.execute("COMMIT")
                    except Exception:
                        mig_conn.execute("ROLLBACK")
                        raise
                else:
                    self._ensure_prompt_archived_column(mig_conn)
            finally:
                mig_conn.close()
        self._chmod_db_files()

    @staticmethod
    def _ensure_prompt_archived_column(conn: sqlite3.Connection) -> None:
        """Idempotently ensure llm_prompt_versions.is_archived exists on pre-existing v2 DBs."""
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(llm_prompt_versions)").fetchall()
        }
        if "is_archived" in cols:
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            cols_locked = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(llm_prompt_versions)").fetchall()
            }
            if "is_archived" not in cols_locked:
                conn.execute(
                    "ALTER TABLE llm_prompt_versions "
                    "ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self._write_lock:
            if self._writer_conn is not None:
                try:
                    self._writer_conn.close()
                finally:
                    self._writer_conn = None

    # --- Bootstrap from config.json + prompt directory ---

    def bootstrap_defaults(
        self,
        llm_config: dict[str, Any],
        user_data_dir: Path,
        *,
        activate_legacy: bool = False,
    ) -> None:
        """Seed initial provider and prompt bundle when tables are empty."""
        if not self.list_providers() and llm_config.get("base_url") and llm_config.get("model"):
            created = self.create_provider(
                ProviderCreate(
                    name=str(llm_config.get("provider_name") or "默认 Provider (config.json)"),
                    base_url=str(llm_config["base_url"]),
                    model=str(llm_config["model"]),
                    api_key=llm_config.get("api_key") or None,
                    role_slot=llm_config.get("role_slot", "fast"),
                    response_format_mode=llm_config.get("response_format_mode", "json_schema"),
                    send_chat_template_kwargs=bool(
                        llm_config.get("send_chat_template_kwargs", True)
                    ),
                    timeout_connect_s=float(llm_config.get("timeout_connect_s", 3.0)),
                    timeout_read_s=float(llm_config.get("timeout_read_s", 15.0)),
                    max_tokens=int(llm_config.get("max_tokens", 512)),
                    rpm_limit=int(llm_config.get("rpm_limit", 60)),
                    daily_token_limit=int(llm_config.get("daily_token_limit", 2_000_000)),
                ),
                activate=activate_legacy,
            )
            logger.info(f"已从配置初始化默认 LLM Provider: {created.name} ({created.model})")

        if not self.list_prompts():
            prompt_dir = Path(llm_config.get("prompt_dir") or (user_data_dir / "llm_prompts"))
            active_profile = str(llm_config.get("active_prompt") or "binance_perps_v1")
            target_dir = prompt_dir / active_profile
            if target_dir.is_dir():
                try:
                    bundle = load_prompt_bundle_from_dir(target_dir)
                    self.create_prompt(
                        PromptCreate(
                            profile=bundle.profile,
                            version=bundle.version,
                            role=LLMRole(bundle.role),
                            source_template_id=active_profile,
                            system_template=bundle.system_template,
                            user_template=bundle.user_template,
                            required_vars=list(bundle.required_vars),
                            temperature=bundle.temperature,
                            max_tokens=bundle.max_tokens,
                            allow_thinking=bundle.allow_thinking,
                            output_schema_version=bundle.output_schema_version,
                        ),
                        activate=activate_legacy,
                    )
                    logger.info(f"已加载默认 Prompt 模板: {bundle.profile}@{bundle.version}")
                except Exception as exc:
                    logger.warning(f"加载默认 Prompt 模板失败（{target_dir}）：{exc}")
        else:
            prompt_dir = Path(llm_config.get("prompt_dir") or (user_data_dir / "llm_prompts"))
            active_profile = str(llm_config.get("active_prompt") or "binance_perps_v1")
            target_dir = prompt_dir / active_profile
            active = self.get_active_prompt_bundle()
            if target_dir.is_dir() and active is not None and active.profile == active_profile:
                try:
                    bundle = load_prompt_bundle_from_dir(target_dir)
                    if (
                        bundle.prompt_hash != active.prompt_hash
                        or bundle.required_vars != active.required_vars
                    ):
                        logger.warning(
                            "Existing LLM audit DB retains active prompt %s@%s (hash=%s, "
                            "required_vars=%d) which differs from disk bundle (hash=%s, "
                            "required_vars=%d); create/activate a new prompt version or rotate "
                            "the DB to apply disk updates.",
                            active.profile,
                            active.version,
                            active.prompt_hash[:8],
                            len(active.required_vars),
                            bundle.prompt_hash[:8],
                            len(bundle.required_vars),
                        )
                except Exception:
                    logger.debug(
                        "Skipped disk prompt drift check for %s", target_dir, exc_info=True
                    )

    # --- Providers ---

    def list_providers(self) -> list[ProviderOut]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT * FROM llm_providers ORDER BY is_active DESC, updated_at DESC"
            ).fetchall()
            role_rows = conn.execute(
                "SELECT provider_id, role FROM llm_strategy_bindings WHERE enabled = 1"
            ).fetchall()
            bound_map: dict[str, set[str]] = {}
            for r in role_rows:
                bound_map.setdefault(str(r["provider_id"]), set()).add(str(r["role"]))
            return [
                _row_to_provider_out(r, bound_roles=sorted(bound_map.get(str(r["id"]), set())))
                for r in rows
            ]
        finally:
            conn.close()

    def get_provider(self, provider_id: str) -> ProviderOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            if not row:
                return None
            role_rows = conn.execute(
                "SELECT DISTINCT role FROM llm_strategy_bindings "
                "WHERE provider_id = ? AND enabled = 1 ORDER BY role ASC",
                (provider_id,),
            ).fetchall()
            bound_roles = [str(r["role"]) for r in role_rows]
            return _row_to_provider_out(row, bound_roles=bound_roles)
        finally:
            conn.close()

    def get_provider_runtime(self, provider_id: str | None = None) -> ProviderRuntimeConfig | None:
        conn = self._open_readonly()
        try:
            if provider_id:
                row = conn.execute(
                    "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM llm_providers WHERE is_active = 1 LIMIT 1"
                ).fetchone()
            if not row:
                return None
            api_key = self._secrets.decrypt(row["api_key_enc"]) if row["api_key_enc"] else ""
            return ProviderRuntimeConfig(
                id=row["id"],
                name=row["name"],
                base_url=row["base_url"],
                model=row["model"],
                api_key=api_key,
                response_format_mode=row["response_format_mode"],
                send_chat_template_kwargs=bool(row["send_chat_template_kwargs"]),
                timeout_connect_s=float(row["timeout_connect_s"]),
                timeout_read_s=float(row["timeout_read_s"]),
                max_tokens=int(row["max_tokens"]),
                rpm_limit=int(row["rpm_limit"]),
                daily_token_limit=int(row["daily_token_limit"]),
            )
        finally:
            conn.close()

    def create_provider(self, data: ProviderCreate, *, activate: bool = False) -> ProviderOut:
        pid = uuid4().hex[:12]
        now = _now_iso()
        enc = self._secrets.encrypt(data.api_key) if data.api_key else ""
        masked = mask_secret(data.api_key) if data.api_key else ""
        with self._write_lock:
            conn = self._open_writer()
            if activate:
                conn.execute("UPDATE llm_providers SET is_active = 0")
            conn.execute(
                """
                INSERT INTO llm_providers (
                    id, name, base_url, model, role_slot, api_key_enc, api_key_masked,
                    response_format_mode, send_chat_template_kwargs, timeout_connect_s,
                    timeout_read_s, max_tokens, rpm_limit, daily_token_limit, is_active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    data.name,
                    data.base_url.strip(),
                    data.model.strip(),
                    data.role_slot,
                    enc,
                    masked,
                    data.response_format_mode,
                    int(data.send_chat_template_kwargs),
                    data.timeout_connect_s,
                    data.timeout_read_s,
                    data.max_tokens,
                    data.rpm_limit,
                    data.daily_token_limit,
                    int(activate),
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM llm_providers WHERE id = ?", (pid,)).fetchone()
            return _row_to_provider_out(row)

    def update_provider(self, provider_id: str, data: ProviderUpdate) -> ProviderOut | None:
        with self._write_lock:
            conn = self._open_writer()
            existing = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            if not existing:
                return None

            enc = existing["api_key_enc"]
            masked = existing["api_key_masked"]
            if data.api_key is not None:
                if data.api_key == "":
                    enc = ""
                    masked = ""
                else:
                    enc = self._secrets.encrypt(data.api_key)
                    masked = mask_secret(data.api_key)

            now = _now_iso()
            new_base_url = (
                data.base_url.strip() if data.base_url is not None else existing["base_url"]
            )
            new_model = data.model.strip() if data.model is not None else existing["model"]
            new_resp_mode = (
                data.response_format_mode
                if data.response_format_mode is not None
                else existing["response_format_mode"]
            )
            new_send_kwargs = (
                int(data.send_chat_template_kwargs)
                if data.send_chat_template_kwargs is not None
                else int(existing["send_chat_template_kwargs"])
            )
            new_max_tokens = (
                data.max_tokens if data.max_tokens is not None else int(existing["max_tokens"])
            )

            changed_activation_fields = (
                new_model != existing["model"]
                or new_base_url != existing["base_url"]
                or new_resp_mode != existing["response_format_mode"]
                or new_send_kwargs != int(existing["send_chat_template_kwargs"])
                or new_max_tokens != int(existing["max_tokens"])
            )

            conn.execute(
                """
                UPDATE llm_providers SET
                    name = ?, base_url = ?, model = ?, role_slot = ?,
                    api_key_enc = ?, api_key_masked = ?, response_format_mode = ?,
                    send_chat_template_kwargs = ?, timeout_connect_s = ?, timeout_read_s = ?,
                    max_tokens = ?, rpm_limit = ?, daily_token_limit = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    data.name if data.name is not None else existing["name"],
                    new_base_url,
                    new_model,
                    data.role_slot if data.role_slot is not None else existing["role_slot"],
                    enc,
                    masked,
                    new_resp_mode,
                    new_send_kwargs,
                    (
                        data.timeout_connect_s
                        if data.timeout_connect_s is not None
                        else existing["timeout_connect_s"]
                    ),
                    (
                        data.timeout_read_s
                        if data.timeout_read_s is not None
                        else existing["timeout_read_s"]
                    ),
                    new_max_tokens,
                    data.rpm_limit if data.rpm_limit is not None else existing["rpm_limit"],
                    (
                        data.daily_token_limit
                        if data.daily_token_limit is not None
                        else existing["daily_token_limit"]
                    ),
                    now,
                    provider_id,
                ),
            )
            if changed_activation_fields:
                conn.execute(
                    "UPDATE llm_runtime_state "
                    "SET binding_epoch = binding_epoch + 1, updated_at = ? "
                    "WHERE id = 1",
                    (now,),
                )
            else:
                conn.execute(
                    "UPDATE llm_runtime_state SET updated_at = ? WHERE id = 1",
                    (now,),
                )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            role_rows = conn.execute(
                "SELECT DISTINCT role FROM llm_strategy_bindings "
                "WHERE provider_id = ? AND enabled = 1 ORDER BY role ASC",
                (provider_id,),
            ).fetchall()
            return _row_to_provider_out(row, bound_roles=[str(r["role"]) for r in role_rows])

    def delete_provider(self, provider_id: str) -> tuple[bool, str]:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute(
                "SELECT is_active FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            if not row:
                return False, "未找到指定的 Provider。"
            bound_rows = conn.execute(
                "SELECT quant_strategy, role FROM llm_strategy_bindings "
                "WHERE provider_id = ? AND enabled = 1 "
                "ORDER BY quant_strategy ASC, role ASC",
                (provider_id,),
            ).fetchall()
            if bound_rows:
                strat_roles = ", ".join(
                    f"{b['quant_strategy']}/{b['role']}" for b in bound_rows
                )
                return (
                    False,
                    f"该 Provider 正在被启用的策略绑定（{strat_roles}）引用，不可删除。",
                )
            if row["is_active"]:
                return False, "当前激活的 Provider 不可删除，请先切换激活其他 Provider。"
            conn.execute("DELETE FROM llm_providers WHERE id = ?", (provider_id,))
            conn.commit()
            return True, ""

    def activate_provider(self, provider_id: str) -> ProviderOut | None:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute(
                "SELECT id FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE llm_providers SET is_active = 0")
            conn.execute(
                "UPDATE llm_providers SET is_active = 1, updated_at = ? WHERE id = ?",
                (_now_iso(), provider_id),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            return _row_to_provider_out(updated)

    # --- Prompts (Immutable Versioning) ---

    @staticmethod
    def _prompt_audit_counts(
        conn: sqlite3.Connection,
        prompt_ids: list[str],
        hash_to_ids: dict[str, list[str]],
    ) -> dict[str, int]:
        audit_map: dict[str, int] = {pid: 0 for pid in prompt_ids}
        by_id_rows = conn.execute(
            "SELECT prompt_version_id, COUNT(*) AS c FROM llm_audit_logs GROUP BY prompt_version_id"
        ).fetchall()
        for ar in by_id_rows:
            pid = str(ar["prompt_version_id"])
            if pid in audit_map:
                audit_map[pid] += int(ar["c"])
        by_hash_rows = conn.execute(
            "SELECT prompt_hash, COUNT(*) AS c FROM llm_audit_logs "
            "WHERE prompt_version_id = '' OR prompt_version_id NOT IN "
            "(SELECT id FROM llm_prompt_versions) GROUP BY prompt_hash"
        ).fetchall()
        for hr in by_hash_rows:
            for pid in hash_to_ids.get(str(hr["prompt_hash"]), []):
                audit_map[pid] += int(hr["c"])
        return audit_map

    @staticmethod
    def _prompt_eval_counts(
        conn: sqlite3.Connection,
        prompt_ids: list[str],
    ) -> dict[str, int]:
        eval_map: dict[str, int] = {pid: 0 for pid in prompt_ids}
        for er in conn.execute("SELECT arm_a_prompt_id, arm_b_prompt_id FROM llm_eval_runs"):
            a_id = str(er["arm_a_prompt_id"] or "")
            b_id = str(er["arm_b_prompt_id"] or "")
            if a_id in eval_map:
                eval_map[a_id] += 1
            if b_id and b_id != a_id and b_id in eval_map:
                eval_map[b_id] += 1
        cert_rows = conn.execute(
            "SELECT prompt_version_id, COUNT(*) AS c "
            "FROM llm_eval_certificates GROUP BY prompt_version_id"
        ).fetchall()
        for cr in cert_rows:
            pid = str(cr["prompt_version_id"])
            if pid in eval_map:
                eval_map[pid] += int(cr["c"])
        return eval_map

    @classmethod
    def _prompt_usage_maps(
        cls,
        conn: sqlite3.Connection,
        rows: list[sqlite3.Row],
    ) -> tuple[dict[str, list[str]], dict[str, int], dict[str, int]]:
        if not rows:
            return {}, {}, {}
        prompt_ids = [str(r["id"]) for r in rows]
        hash_to_ids: dict[str, list[str]] = {}
        for r in rows:
            hash_to_ids.setdefault(str(r["prompt_hash"]), []).append(str(r["id"]))

        bound_map: dict[str, list[str]] = {pid: [] for pid in prompt_ids}
        bind_rows = conn.execute(
            "SELECT prompt_version_id, quant_strategy, role "
            "FROM llm_strategy_bindings WHERE enabled = 1 "
            "ORDER BY quant_strategy ASC, role ASC"
        ).fetchall()
        for br in bind_rows:
            pid = str(br["prompt_version_id"])
            if pid in bound_map:
                bound_map[pid].append(f"{br['quant_strategy']}:{br['role']}")

        audit_map = cls._prompt_audit_counts(conn, prompt_ids, hash_to_ids)
        eval_map = cls._prompt_eval_counts(conn, prompt_ids)
        return bound_map, audit_map, eval_map

    def list_prompts(self, *, include_archived: bool = False) -> list[PromptVersionOut]:
        conn = self._open_readonly()
        try:
            if include_archived:
                rows = conn.execute(
                    "SELECT * FROM llm_prompt_versions "
                    "ORDER BY is_archived ASC, is_active DESC, created_at DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM llm_prompt_versions "
                    "WHERE is_archived = 0 "
                    "ORDER BY is_active DESC, created_at DESC"
                ).fetchall()
            bound_map, audit_map, eval_map = self._prompt_usage_maps(conn, rows)
            return [
                _row_to_prompt_out(
                    r,
                    bound_roles=bound_map.get(str(r["id"]), []),
                    audit_log_count=audit_map.get(str(r["id"]), 0),
                    eval_run_count=eval_map.get(str(r["id"]), 0),
                )
                for r in rows
            ]
        finally:
            conn.close()

    def get_prompt(self, prompt_id: str) -> PromptVersionOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE id = ?", (prompt_id,)
            ).fetchone()
            if not row:
                return None
            bound_map, audit_map, eval_map = self._prompt_usage_maps(conn, [row])
            pid = str(row["id"])
            return _row_to_prompt_out(
                row,
                bound_roles=bound_map.get(pid, []),
                audit_log_count=audit_map.get(pid, 0),
                eval_run_count=eval_map.get(pid, 0),
            )
        finally:
            conn.close()

    def get_active_prompt_bundle(self) -> PromptBundle | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE is_active = 1 LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return self._row_to_bundle(row)
        finally:
            conn.close()

    def get_prompt_bundle(self, prompt_id: str) -> PromptBundle | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE id = ?", (prompt_id,)
            ).fetchone()
            return self._row_to_bundle(row) if row else None
        finally:
            conn.close()

    @staticmethod
    def _row_to_bundle(row: sqlite3.Row) -> PromptBundle:
        req = tuple(str(x) for x in orjson.loads(row["required_vars_json"] or "[]"))
        keys = row.keys()
        role_val = str(row["role"]) if "role" in keys and row["role"] else LLMRole.REVIEWER.value
        hash_ver = int(row["hash_version"]) if "hash_version" in keys else 1
        return PromptBundle(
            id=row["id"],
            profile=row["profile"],
            version=row["version"],
            prompt_hash=row["prompt_hash"],
            system_template=row["system_template"],
            user_template=row["user_template"],
            required_vars=req,
            temperature=float(row["temperature"]),
            max_tokens=int(row["max_tokens"]),
            allow_thinking=bool(row["allow_thinking"]),
            output_schema_version=row["output_schema_version"],
            role=role_val,
            hash_version=hash_ver,
        )

    def create_prompt(self, data: PromptCreate, *, activate: bool = False) -> PromptVersionOut:
        explicit_required = list(dict.fromkeys(str(v) for v in data.required_vars))
        validate_prompt_templates(
            system_template=data.system_template,
            user_template=data.user_template,
            required_vars=explicit_required,
        )
        profile = data.profile.strip()
        role_str = data.role.value if isinstance(data.role, LLMRole) else str(data.role)
        with self._write_lock:
            conn = self._open_writer()
            if data.version:
                version = data.version.strip()
            else:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_prompt_versions WHERE profile = ?",
                    (profile,),
                ).fetchone()
                version = f"v{int(cnt_row['c']) + 1}"

            prompt_hash = compute_prompt_hash(
                profile=profile,
                version=version,
                system_template=data.system_template,
                user_template=data.user_template,
                output_schema_version=data.output_schema_version,
                role=role_str,
                temperature=data.temperature,
                max_tokens=data.max_tokens,
                allow_thinking=data.allow_thinking,
                hash_version=2,
            )
            existing = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE prompt_hash = ?", (prompt_hash,)
            ).fetchone()
            if existing:
                needs_update = bool(existing["is_archived"]) or activate
                if needs_update:
                    if activate:
                        conn.execute("UPDATE llm_prompt_versions SET is_active = 0")
                        conn.execute(
                            "UPDATE llm_prompt_versions "
                            "SET is_active = 1, is_archived = 0 WHERE id = ?",
                            (existing["id"],),
                        )
                    else:
                        conn.execute(
                            "UPDATE llm_prompt_versions SET is_archived = 0 WHERE id = ?",
                            (existing["id"],),
                        )
                    conn.commit()
                    existing = conn.execute(
                        "SELECT * FROM llm_prompt_versions WHERE id = ?", (existing["id"],)
                    ).fetchone()
                bound_map, audit_map, eval_map = self._prompt_usage_maps(conn, [existing])
                pid_existing = str(existing["id"])
                return _row_to_prompt_out(
                    existing,
                    bound_roles=bound_map.get(pid_existing, []),
                    audit_log_count=audit_map.get(pid_existing, 0),
                    eval_run_count=eval_map.get(pid_existing, 0),
                )

            pid = uuid4().hex[:12]
            now = _now_iso()
            if activate:
                conn.execute("UPDATE llm_prompt_versions SET is_active = 0")
            conn.execute(
                """
                INSERT INTO llm_prompt_versions (
                    id, profile, version, prompt_hash, system_template, user_template,
                    required_vars_json, temperature, max_tokens, allow_thinking,
                    output_schema_version, is_active, created_at,
                    role, hash_version, source_template_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    profile,
                    version,
                    prompt_hash,
                    data.system_template,
                    data.user_template,
                    orjson.dumps(explicit_required).decode("utf-8"),
                    data.temperature,
                    data.max_tokens,
                    int(data.allow_thinking),
                    data.output_schema_version,
                    int(activate),
                    now,
                    role_str,
                    2,
                    data.source_template_id.strip(),
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM llm_prompt_versions WHERE id = ?", (pid,)).fetchone()
            return _row_to_prompt_out(row)

    def delete_prompt(self, prompt_id: str) -> tuple[bool, PromptDeleteOut | None, str]:
        """Explicit 3-state prompt deletion state machine:
        1) Bound by an enabled strategy binding (or legacy is_active) -> blocked (409).
        2) Referenced by audit logs, eval runs, or eval certificates -> archived (soft hide).
        3) Unreferenced -> physically deleted.
        """
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute(
                "SELECT id, prompt_hash, is_active, is_archived "
                "FROM llm_prompt_versions WHERE id = ?",
                (prompt_id,),
            ).fetchone()
            if not row:
                return False, None, "未找到指定的 Prompt 版本。"

            bound_rows = conn.execute(
                "SELECT quant_strategy, role FROM llm_strategy_bindings "
                "WHERE prompt_version_id = ? AND enabled = 1 "
                "ORDER BY quant_strategy ASC, role ASC",
                (prompt_id,),
            ).fetchall()
            if bound_rows:
                strat_roles = ", ".join(
                    f"{b['quant_strategy']}/{b['role']}" for b in bound_rows
                )
                return (
                    False,
                    None,
                    f"该 Prompt 版本正在被启用的策略绑定（{strat_roles}）引用，不可删除。",
                )
            if row["is_active"]:
                return False, None, "当前激活的 Prompt 版本不可删除，请先切换绑定其他版本。"

            prompt_hash = str(row["prompt_hash"])
            audit_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_audit_logs "
                    "WHERE prompt_version_id = ? OR prompt_hash = ?",
                    (prompt_id, prompt_hash),
                ).fetchone()["c"]
            )
            eval_run_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_eval_runs "
                    "WHERE arm_a_prompt_id = ? OR arm_b_prompt_id = ?",
                    (prompt_id, prompt_id),
                ).fetchone()["c"]
            )
            cert_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_eval_certificates "
                    "WHERE prompt_version_id = ?",
                    (prompt_id,),
                ).fetchone()["c"]
            )
            total_eval_refs = eval_run_cnt + cert_cnt

            if audit_cnt > 0 or total_eval_refs > 0:
                conn.execute(
                    "UPDATE llm_prompt_versions SET is_archived = 1 WHERE id = ?",
                    (prompt_id,),
                )
                conn.commit()
                return (
                    True,
                    PromptDeleteOut(
                        id=prompt_id,
                        disposition=PromptDeleteDisposition.ARCHIVED,
                        audit_log_count=audit_cnt,
                        eval_run_count=total_eval_refs,
                        detail=(
                            f"该版本已被历史审计或评测记录引用（日志 {audit_cnt} 条、"
                            f"评测/凭证 {total_eval_refs} 条），已归档隐藏以保留历史溯源。"
                        ),
                    ),
                    "",
                )

            conn.execute(
                "DELETE FROM llm_strategy_bindings "
                "WHERE prompt_version_id = ? AND enabled = 0",
                (prompt_id,),
            )
            conn.execute("DELETE FROM llm_prompt_versions WHERE id = ?", (prompt_id,))
            conn.commit()
            return (
                True,
                PromptDeleteOut(
                    id=prompt_id,
                    disposition=PromptDeleteDisposition.DELETED,
                    audit_log_count=0,
                    eval_run_count=0,
                    detail="已永久删除未引用的 Prompt 版本。",
                ),
                "",
            )

    def activate_prompt(self, prompt_id: str) -> PromptVersionOut | None:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute(
                "SELECT id FROM llm_prompt_versions WHERE id = ?", (prompt_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE llm_prompt_versions SET is_active = 0")
            conn.execute("UPDATE llm_prompt_versions SET is_active = 1 WHERE id = ?", (prompt_id,))
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE id = ?", (prompt_id,)
            ).fetchone()
            return _row_to_prompt_out(updated)

    # --- Audit Logs ---

    def insert_audit_log(self, record: dict[str, Any]) -> None:
        raw_veto = record.get("veto")
        veto_val = None if raw_veto is None else int(bool(raw_veto))
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_audit_logs (
                    trace_id, ts_utc, pair, timeframe, candle_ts, provider_id,
                    prompt_version_id, prompt_hash, input_snapshot_json, rendered_system,
                    rendered_user, thinking_text, raw_output, parsed_decision_json,
                    action, confidence, risk_scale, error_class, error_detail, http_status,
                    queue_wait_ms, http_ms, parse_ms, total_ms, prompt_tokens,
                    completion_tokens, was_entry_candidate, gate_outcome, candidate_side,
                    ref_price, linked_trade_id,
                    run_id, role, risk_epoch_id, provider_model_snapshot,
                    veto, risk_multiplier, is_truncated, execution_status
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    record["trace_id"],
                    record["ts_utc"],
                    record["pair"],
                    record["timeframe"],
                    record.get("candle_ts"),
                    record["provider_id"],
                    record["prompt_version_id"],
                    record["prompt_hash"],
                    orjson.dumps(record.get("input_snapshot", {})).decode("utf-8"),
                    str(record.get("rendered_system", ""))[:16384],
                    str(record.get("rendered_user", ""))[:16384],
                    str(record.get("thinking_text", ""))[:8192],
                    str(record.get("raw_output", ""))[:16384],
                    (
                        orjson.dumps(record["parsed_decision"]).decode("utf-8")
                        if record.get("parsed_decision") is not None
                        else None
                    ),
                    record.get("action", "hold"),
                    float(record.get("confidence", 0.0)),
                    float(record.get("risk_scale", 0.0)),
                    record.get("error_class", "NONE"),
                    str(record.get("error_detail", ""))[:1000],
                    record.get("http_status"),
                    float(record.get("queue_wait_ms", 0.0)),
                    float(record.get("http_ms", 0.0)),
                    float(record.get("parse_ms", 0.0)),
                    float(record.get("total_ms", 0.0)),
                    int(record.get("prompt_tokens", 0)),
                    int(record.get("completion_tokens", 0)),
                    int(bool(record.get("was_entry_candidate", False))),
                    record.get("gate_outcome", "none"),
                    str(record.get("candidate_side", "")),
                    record.get("ref_price"),
                    record.get("linked_trade_id"),
                    record.get("run_id"),
                    str(record.get("role") or LLMRole.REVIEWER.value),
                    record.get("risk_epoch_id"),
                    str(record.get("provider_model_snapshot") or ""),
                    veto_val,
                    record.get("risk_multiplier"),
                    int(bool(record.get("is_truncated", False))),
                    str(record.get("execution_status") or ExecutionStatus.COMPLETED.value),
                ),
            )
            conn.commit()

    def update_audit_gate_outcome(
        self,
        trace_id: str,
        *,
        was_entry_candidate: bool = True,
        gate_outcome: str,
        candidate_side: str = "",
        ref_price: float | None = None,
    ) -> None:
        if not trace_id:
            return
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                UPDATE llm_audit_logs
                SET was_entry_candidate = MAX(was_entry_candidate, ?),
                    gate_outcome = CASE
                        WHEN ? = 'degraded'
                             AND gate_outcome IN ('approved', 'pending_approval', 'blocked')
                        THEN gate_outcome
                        ELSE ?
                    END,
                    candidate_side = CASE WHEN ? != '' THEN ? ELSE candidate_side END,
                    ref_price = COALESCE(?, ref_price)
                WHERE trace_id = ?
                """,
                (
                    int(was_entry_candidate),
                    gate_outcome,
                    gate_outcome,
                    candidate_side,
                    candidate_side,
                    ref_price,
                    trace_id,
                ),
            )
            conn.commit()
            if cur.rowcount == 0:
                logger.warning(
                    "LLM audit gate_outcome update matched 0 rows: trace_id=%s gate_outcome=%s",
                    trace_id,
                    gate_outcome,
                )

    def link_audit_trade(self, trace_id: str, trade_id: int) -> None:
        if not trace_id:
            return
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                "UPDATE llm_audit_logs SET linked_trade_id = ? WHERE trace_id = ?",
                (trade_id, trace_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                logger.warning(
                    "LLM audit link_trade matched 0 rows: trace_id=%s trade_id=%s",
                    trace_id,
                    trade_id,
                )

    def get_latest_audit_by_pair(
        self,
        *,
        prompt_hash: str,
        since_utc: str,
    ) -> list[dict[str, Any]]:
        """Return latest non-error audit row per pair matching prompt_hash since since_utc."""
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                """
                SELECT trace_id, ts_utc, pair, timeframe, candle_ts, provider_id,
                       prompt_version_id, prompt_hash, input_snapshot_json,
                       parsed_decision_json, action, confidence, risk_scale,
                       error_class, error_detail
                FROM llm_audit_logs
                WHERE prompt_hash = ?
                  AND ts_utc >= ?
                  AND error_class IN ('NONE', 'LOW_CONFIDENCE')
                ORDER BY candle_ts DESC, ts_utc DESC
                """,
                (prompt_hash, since_utc),
            ).fetchall()
        finally:
            conn.close()

        latest: list[dict[str, Any]] = []
        seen_pairs: set[str] = set()
        for row in rows:
            pair = str(row["pair"])
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            latest.append(dict(row))
        return latest

    def prune_audit_logs(self, retention_days: int | None = None) -> int:
        days = self._retention_days if retention_days is None else max(1, int(retention_days))
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        protected_subquery = """
            SELECT trace_id FROM order_attributions WHERE trace_id IS NOT NULL
            UNION
            SELECT dr.reviewer_trace_id
            FROM decision_runs dr
            INNER JOIN order_attributions oa ON oa.run_id = dr.run_id
            WHERE dr.reviewer_trace_id IS NOT NULL
            UNION
            SELECT dr.critic_trace_id
            FROM decision_runs dr
            INNER JOIN order_attributions oa ON oa.run_id = dr.run_id
            WHERE dr.critic_trace_id IS NOT NULL
            UNION
            SELECT dr.reviewer_trace_id
            FROM decision_runs dr
            WHERE dr.forward_status = 'pending' AND dr.reviewer_trace_id IS NOT NULL
            UNION
            SELECT dr.critic_trace_id
            FROM decision_runs dr
            WHERE dr.forward_status = 'pending' AND dr.critic_trace_id IS NOT NULL
            UNION
            SELECT al.trace_id
            FROM llm_audit_logs al
            INNER JOIN trade_outcomes t ON t.trade_id = al.linked_trade_id
            WHERE t.is_open = 1
        """
        with self._write_lock:
            conn = self._open_writer()
            state_row = conn.execute(
                "SELECT last_reconciled_close_ts FROM llm_runtime_state WHERE id = 1"
            ).fetchone()
            reconciled_ts = state_row["last_reconciled_close_ts"] if state_row else None

            effective_cutoff = (
                min(cutoff, str(reconciled_ts)) if reconciled_ts else cutoff
            )
            cur1 = conn.execute(
                f"""
                DELETE FROM llm_audit_logs
                WHERE ts_utc < ?
                  AND trace_id NOT IN ({protected_subquery})
                """,
                (effective_cutoff,),
            )

            cap_clauses = [
                (
                    "trace_id NOT IN "
                    "(SELECT trace_id FROM llm_audit_logs ORDER BY ts_utc DESC LIMIT ?)"
                ),
                f"trace_id NOT IN ({protected_subquery})",
            ]
            cap_params: list[Any] = [self._max_audit_rows]
            if reconciled_ts:
                cap_clauses.append("ts_utc < ?")
                cap_params.append(str(reconciled_ts))
            cur2 = conn.execute(
                f"DELETE FROM llm_audit_logs WHERE {' AND '.join(cap_clauses)}",
                cap_params,
            )
            conn.commit()
            return (cur1.rowcount or 0) + (cur2.rowcount or 0)

    def query_audit_logs(
        self,
        *,
        pair: str | None = None,
        provider_id: str | None = None,
        prompt_hash: str | None = None,
        error_class: str | None = None,
        action: str | None = None,
        gate_outcome: str | None = None,
        trade_id: int | None = None,
        run_id: str | None = None,
        role: str | None = None,
        quant_strategy: str | None = None,
        human_decision: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[AuditLogItemOut]]:
        clauses: list[str] = []
        params: list[Any] = []
        filters = [
            ("a.pair = ?", pair),
            ("a.provider_id = ?", provider_id),
            ("a.prompt_hash = ?", prompt_hash),
            ("a.error_class = ?", error_class),
            ("a.action = ?", action),
            ("a.gate_outcome = ?", gate_outcome),
            ("a.linked_trade_id = ?", trade_id),
            ("a.run_id = ?", run_id),
            ("a.role = ?", role),
            ("dr.quant_strategy = ?", quant_strategy),
            ("dr.human_decision = ?", human_decision),
            ("a.ts_utc >= ?", since),
            ("a.ts_utc <= ?", until),
        ]
        for sql_part, val in filters:
            if val is not None and val != "":
                clauses.append(sql_part)
                params.append(val)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        join_sql = "FROM llm_audit_logs a LEFT JOIN decision_runs dr ON a.run_id = dr.run_id"
        conn = self._open_readonly()
        try:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS c {join_sql} {where_sql}", params
            ).fetchone()
            total = int(total_row["c"]) if total_row else 0
            rows = conn.execute(
                f"SELECT {_AUDIT_LIST_PROJECTION} {join_sql} {where_sql} "
                "ORDER BY a.ts_utc DESC LIMIT ? OFFSET ?",
                [*params, min(max(1, limit), 500), max(0, offset)],
            ).fetchall()
            return total, [_row_to_audit_item(r) for r in rows]
        finally:
            conn.close()

    def get_audit_detail(self, trace_id: str) -> AuditLogDetailOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                f"SELECT {_AUDIT_DETAIL_PROJECTION} "
                "FROM llm_audit_logs a "
                "LEFT JOIN decision_runs dr ON a.run_id = dr.run_id "
                "WHERE a.trace_id = ?",
                (trace_id,),
            ).fetchone()
            return _row_to_audit_detail(row) if row else None
        finally:
            conn.close()

    def get_recent_1h_stats(self) -> dict[str, Any]:
        cutoff = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT total_ms, error_class FROM llm_audit_logs WHERE ts_utc >= ?",
                (cutoff,),
            ).fetchall()
        finally:
            conn.close()

        total = len(rows)
        if total == 0:
            return {
                "latency_p50_ms": None,
                "latency_p95_ms": None,
                "total_requests_1h": 0,
                "error_rate_1h": 0.0,
                "error_counts_1h": {},
            }

        latencies = sorted(float(r["total_ms"]) for r in rows)
        error_counts: dict[str, int] = {}
        err_total = 0
        for r in rows:
            ec = str(r["error_class"])
            if ec not in ("NONE", "LOW_CONFIDENCE"):
                err_total += 1
                error_counts[ec] = error_counts.get(ec, 0) + 1

        p50 = latencies[int(0.50 * (total - 1))]
        p95 = latencies[int(0.95 * (total - 1))]
        return {
            "latency_p50_ms": round(p50, 2),
            "latency_p95_ms": round(p95, 2),
            "total_requests_1h": total,
            "error_rate_1h": round(err_total / total, 4),
            "error_counts_1h": error_counts,
        }

    def fetch_raw_audit_rows(
        self,
        *,
        pair: str | None = None,
        since: str | None = None,
        until: str | None = None,
        prompt_hash: str | None = None,
        provider_id: str | None = None,
        limit: int = 2000,
        include_snapshot: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for sql_part, val in [
            ("pair = ?", pair),
            ("ts_utc >= ?", since),
            ("ts_utc <= ?", until),
            ("prompt_hash = ?", prompt_hash),
            ("provider_id = ?", provider_id),
        ]:
            if val:
                clauses.append(sql_part)
                params.append(val)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = (
            f"{_RAW_AUDIT_SCALAR_COLS}, input_snapshot_json"
            if include_snapshot
            else _RAW_AUDIT_SCALAR_COLS
        )
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                f"SELECT {cols} FROM llm_audit_logs {where_sql} ORDER BY ts_utc DESC LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- Eval Runs & Samples ---

    def create_eval_run(
        self,
        *,
        run_id: str,
        name: str,
        arm_a_provider_id: str,
        arm_a_prompt_id: str,
        arm_b_provider_id: str | None,
        arm_b_prompt_id: str | None,
        filter_payload: dict[str, Any],
        total_samples: int,
        quant_strategy: str = "",
        timeframe: str = "",
        role: str = "reviewer",
        snapshot_source: str = "live",
        activation_key: str = "",
    ) -> EvalRunOut:
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO llm_eval_runs (
                    id, name, status, arm_a_provider_id, arm_a_prompt_id,
                    arm_b_provider_id, arm_b_prompt_id, filter_json, total_samples,
                    completed_samples, summary_metrics_json, passed_gates,
                    gate_reasons_json, error_msg, started_at, finished_at,
                    quant_strategy, timeframe, role, snapshot_source,
                    activation_key, gate_details_json
                ) VALUES (
                    ?, ?, 'running', ?, ?, ?, ?, ?, ?, 0, '{}', NULL, '[]', '', ?, NULL,
                    ?, ?, ?, ?, ?, '[]'
                )
                """,
                (
                    run_id,
                    name,
                    arm_a_provider_id,
                    arm_a_prompt_id,
                    arm_b_provider_id,
                    arm_b_prompt_id,
                    orjson.dumps(filter_payload).decode("utf-8"),
                    total_samples,
                    now,
                    quant_strategy,
                    timeframe,
                    str(role or LLMRole.REVIEWER.value),
                    str(snapshot_source or "live"),
                    activation_key,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            return _row_to_eval_run(row)

    def update_eval_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        completed_samples: int | None = None,
        total_samples: int | None = None,
        summary_metrics: dict[str, Any] | None = None,
        passed_gates: bool | None = None,
        gate_reasons: list[str] | None = None,
        gate_details: list[GateCheckOut] | list[dict[str, Any]] | None = None,
        error_msg: str | None = None,
        finished: bool = False,
    ) -> EvalRunOut | None:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            if gate_details is not None:
                serialized_gates = orjson.dumps(
                    [
                        g.model_dump() if isinstance(g, GateCheckOut) else dict(g)
                        for g in gate_details
                    ]
                ).decode("utf-8")
            else:
                serialized_gates = row["gate_details_json"]
            conn.execute(
                """
                UPDATE llm_eval_runs SET
                    status = ?, completed_samples = ?, total_samples = ?,
                    summary_metrics_json = ?, passed_gates = ?,
                    gate_reasons_json = ?, gate_details_json = ?,
                    error_msg = ?, finished_at = ?
                WHERE id = ?
                """,
                (
                    status if status is not None else row["status"],
                    (
                        completed_samples
                        if completed_samples is not None
                        else row["completed_samples"]
                    ),
                    total_samples if total_samples is not None else row["total_samples"],
                    (
                        orjson.dumps(summary_metrics).decode("utf-8")
                        if summary_metrics is not None
                        else row["summary_metrics_json"]
                    ),
                    (int(passed_gates) if passed_gates is not None else row["passed_gates"]),
                    (
                        orjson.dumps(gate_reasons).decode("utf-8")
                        if gate_reasons is not None
                        else row["gate_reasons_json"]
                    ),
                    serialized_gates,
                    error_msg if error_msg is not None else row["error_msg"],
                    _now_iso() if finished else row["finished_at"],
                    run_id,
                ),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            return _row_to_eval_run(updated)

    def insert_eval_sample(self, sample: dict[str, Any]) -> None:
        raw_veto = sample.get("veto")
        veto_val = None if raw_veto is None else int(bool(raw_veto))
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO llm_eval_samples (
                    eval_run_id, arm, source_trace_id, pair, candle_ts, ref_price,
                    forward_ret_1, forward_ret_4, forward_ret_12, action, confidence,
                    error_class, total_ms, hit_1, hit_4, hit_12, sim_pnl_bps,
                    role, candidate_side, veto, risk_multiplier, net_ret_4_bps
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?
                )
                """,
                (
                    sample["eval_run_id"],
                    sample["arm"],
                    sample["source_trace_id"],
                    sample["pair"],
                    sample.get("candle_ts"),
                    sample.get("ref_price"),
                    sample.get("forward_ret_1"),
                    sample.get("forward_ret_4"),
                    sample.get("forward_ret_12"),
                    sample.get("action", "hold"),
                    float(sample.get("confidence", 0.0)),
                    sample.get("error_class", "NONE"),
                    float(sample.get("total_ms", 0.0)),
                    None if sample.get("hit_1") is None else int(bool(sample["hit_1"])),
                    None if sample.get("hit_4") is None else int(bool(sample["hit_4"])),
                    None if sample.get("hit_12") is None else int(bool(sample["hit_12"])),
                    sample.get("sim_pnl_bps"),
                    str(sample.get("role") or LLMRole.REVIEWER.value),
                    str(sample.get("candidate_side") or ""),
                    veto_val,
                    sample.get("risk_multiplier"),
                    sample.get("net_ret_4_bps"),
                ),
            )
            conn.commit()

    def list_eval_runs(self, limit: int = 50) -> list[EvalRunOut]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT * FROM llm_eval_runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [_row_to_eval_run(r) for r in rows]
        finally:
            conn.close()

    def get_eval_run(self, run_id: str) -> EvalRunOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            return _row_to_eval_run(row) if row else None
        finally:
            conn.close()

    def query_eval_samples(
        self, run_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, list[EvalSampleOut]]:
        conn = self._open_readonly()
        try:
            total_row = conn.execute(
                "SELECT COUNT(*) AS c FROM llm_eval_samples WHERE eval_run_id = ?", (run_id,)
            ).fetchone()
            total = int(total_row["c"]) if total_row else 0
            rows = conn.execute(
                "SELECT * FROM llm_eval_samples WHERE eval_run_id = ? "
                "ORDER BY id ASC LIMIT ? OFFSET ?",
                (run_id, min(max(1, limit), 500), max(0, offset)),
            ).fetchall()
            return total, [_row_to_eval_sample(r) for r in rows]
        finally:
            conn.close()

    # --- Runtime State, Legacy Migration & 2D Strategy Bindings ---

    @staticmethod
    def pull_sibling_dryrun_data(
        user_data_dir: Path,
        quant_strategy: str,
        activation_key: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        return pull_sibling_dryrun_data(
            user_data_dir=user_data_dir,
            quant_strategy=quant_strategy,
            activation_key=activation_key,
            limit=limit,
        )

    def get_runtime_state(self) -> dict[str, Any]:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT id, agent_mode, binding_epoch, is_halted, halt_code,
                       actual_value, threshold_value, trigger_detail_json, halted_at,
                       active_epoch_id, utc_day_key, utc_day_baseline_total_pnl_abs,
                       last_reconciled_close_ts, legacy_migration_pending, updated_at
                FROM llm_runtime_state
                WHERE id = 1
                """
            ).fetchone()
            if not row:
                return {
                    "id": 1,
                    "agent_mode": AgentMode.SINGLE.value,
                    "binding_epoch": 1,
                    "is_halted": False,
                    "halt_code": "",
                    "actual_value": None,
                    "threshold_value": None,
                    "trigger_detail": {},
                    "halted_at": None,
                    "active_epoch_id": None,
                    "utc_day_key": "",
                    "utc_day_baseline_total_pnl_abs": 0.0,
                    "last_reconciled_close_ts": None,
                    "legacy_migration_pending": False,
                    "updated_at": "",
                }
            detail = orjson.loads(row["trigger_detail_json"] or "{}")
            return {
                "id": int(row["id"]),
                "agent_mode": str(row["agent_mode"]),
                "binding_epoch": int(row["binding_epoch"]),
                "is_halted": bool(row["is_halted"]),
                "halt_code": str(row["halt_code"]),
                "actual_value": row["actual_value"],
                "threshold_value": row["threshold_value"],
                "trigger_detail": detail if isinstance(detail, dict) else {},
                "halted_at": row["halted_at"],
                "active_epoch_id": row["active_epoch_id"],
                "utc_day_key": str(row["utc_day_key"]),
                "utc_day_baseline_total_pnl_abs": float(row["utc_day_baseline_total_pnl_abs"]),
                "last_reconciled_close_ts": row["last_reconciled_close_ts"],
                "legacy_migration_pending": bool(row["legacy_migration_pending"]),
                "updated_at": str(row["updated_at"]),
            }
        finally:
            conn.close()

    def get_runtime_state_version(self) -> tuple[int, str]:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT binding_epoch, updated_at FROM llm_runtime_state WHERE id = 1"
            ).fetchone()
            if not row:
                return 1, ""
            return int(row["binding_epoch"]), str(row["updated_at"])
        finally:
            conn.close()

    def update_agent_mode(self, agent_mode: AgentMode | str) -> dict[str, Any]:
        mode = AgentMode(
            agent_mode.value if isinstance(agent_mode, AgentMode) else str(agent_mode)
        )
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                "UPDATE llm_runtime_state "
                "SET agent_mode = ?, binding_epoch = binding_epoch + 1, updated_at = ? "
                "WHERE id = 1",
                (mode.value, now),
            )
            conn.commit()
        return self.get_runtime_state()

    def bump_binding_epoch(self) -> int:
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                "UPDATE llm_runtime_state "
                "SET binding_epoch = binding_epoch + 1, updated_at = ? "
                "WHERE id = 1",
                (now,),
            )
            conn.commit()
            row = conn.execute(
                "SELECT binding_epoch FROM llm_runtime_state WHERE id = 1"
            ).fetchone()
            return int(row["binding_epoch"]) if row else 1

    def ensure_legacy_strategy_binding(self, quant_strategy: str, timeframe: str) -> bool:
        """Idempotently migrate legacy active provider+prompt into a reviewer 2D binding."""
        strat = str(quant_strategy or "").strip()
        tf = str(timeframe or "").strip()
        if not strat or not tf:
            return False

        with self._write_lock:
            conn = self._open_writer()
            state = conn.execute(
                "SELECT legacy_migration_pending FROM llm_runtime_state WHERE id = 1"
            ).fetchone()
            if not state or not bool(state["legacy_migration_pending"]):
                return False

            bindings_cnt = int(
                conn.execute("SELECT COUNT(*) FROM llm_strategy_bindings").fetchone()[0]
            )
            prov = conn.execute(
                "SELECT * FROM llm_providers WHERE is_active = 1 LIMIT 1"
            ).fetchone()
            prompt = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE is_active = 1 LIMIT 1"
            ).fetchone()
            now = _now_iso()
            if bindings_cnt > 0 or not prov or not prompt:
                conn.execute(
                    "UPDATE llm_runtime_state "
                    "SET legacy_migration_pending = 0, updated_at = ? WHERE id = 1",
                    (now,),
                )
                conn.commit()
                return False

            endpoint_scope = normalize_endpoint_scope(str(prov["base_url"]))
            eff_max_tokens = min(int(prompt["max_tokens"]), int(prov["max_tokens"]))
            activation_key = compute_activation_key(
                quant_strategy=strat,
                timeframe=tf,
                prompt_hash=str(prompt["prompt_hash"]),
                resolved_model_id=str(prov["model"]).strip(),
                provider_endpoint_scope=endpoint_scope,
                response_format_mode=str(prov["response_format_mode"]),
                send_chat_template_kwargs=bool(prov["send_chat_template_kwargs"]),
                effective_max_tokens=eff_max_tokens,
                role=LLMRole.REVIEWER,
            )
            conn.execute(
                """
                INSERT INTO llm_strategy_bindings (
                    quant_strategy, role, prompt_version_id, provider_id, enabled, updated_at
                ) VALUES (?, 'reviewer', ?, ?, 1, ?)
                ON CONFLICT(quant_strategy, role) DO UPDATE SET
                    prompt_version_id = excluded.prompt_version_id,
                    provider_id = excluded.provider_id,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (strat, str(prompt["id"]), str(prov["id"]), now),
            )
            conn.execute(
                """
                INSERT INTO llm_eval_certificates (
                    activation_key, quant_strategy, timeframe, role, prompt_version_id,
                    prompt_hash, resolved_model_id, provider_endpoint_scope, source_env,
                    eval_run_id, passed, audit_reason, metrics_json, created_at
                ) VALUES (?, ?, ?, 'reviewer', ?, ?, ?, ?, 'legacy_migrated', NULL, 1, ?, '{}', ?)
                """,
                (
                    activation_key,
                    strat,
                    tf,
                    str(prompt["id"]),
                    str(prompt["prompt_hash"]),
                    str(prov["model"]).strip(),
                    endpoint_scope,
                    "legacy_v1_active_migration",
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE llm_runtime_state
                SET agent_mode = 'single',
                    legacy_migration_pending = 0,
                    binding_epoch = binding_epoch + 1,
                    updated_at = ?
                WHERE id = 1
                """,
                (now,),
            )
            conn.commit()
            return True

    def list_strategy_bindings(self, quant_strategy: str | None = None) -> list[dict[str, Any]]:
        conn = self._open_readonly()
        try:
            if quant_strategy:
                rows = conn.execute(
                    """
                    SELECT quant_strategy, role, prompt_version_id, provider_id, enabled, updated_at
                    FROM llm_strategy_bindings
                    WHERE quant_strategy = ?
                    ORDER BY quant_strategy ASC, role ASC
                    """,
                    (quant_strategy,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT quant_strategy, role, prompt_version_id, provider_id, enabled, updated_at
                    FROM llm_strategy_bindings
                    ORDER BY quant_strategy ASC, role ASC
                    """
                ).fetchall()
            return [
                {
                    "quant_strategy": str(r["quant_strategy"]),
                    "role": str(r["role"]),
                    "prompt_version_id": str(r["prompt_version_id"]),
                    "provider_id": str(r["provider_id"]),
                    "enabled": bool(r["enabled"]),
                    "updated_at": str(r["updated_at"]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def get_strategy_binding(
        self, quant_strategy: str, role: LLMRole | str
    ) -> dict[str, Any] | None:
        role_val = LLMRole(role.value if isinstance(role, LLMRole) else str(role)).value
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT quant_strategy, role, prompt_version_id, provider_id, enabled, updated_at
                FROM llm_strategy_bindings
                WHERE quant_strategy = ? AND role = ?
                """,
                (quant_strategy, role_val),
            ).fetchone()
            if not row:
                return None
            return {
                "quant_strategy": str(row["quant_strategy"]),
                "role": str(row["role"]),
                "prompt_version_id": str(row["prompt_version_id"]),
                "provider_id": str(row["provider_id"]),
                "enabled": bool(row["enabled"]),
                "updated_at": str(row["updated_at"]),
            }
        finally:
            conn.close()

    def upsert_strategy_binding(
        self,
        quant_strategy: str,
        role: LLMRole | str,
        prompt_version_id: str,
        provider_id: str,
        enabled: bool = True,
    ) -> dict[str, Any]:
        role_val = LLMRole(role.value if isinstance(role, LLMRole) else str(role)).value
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO llm_strategy_bindings (
                    quant_strategy, role, prompt_version_id, provider_id, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(quant_strategy, role) DO UPDATE SET
                    prompt_version_id = excluded.prompt_version_id,
                    provider_id = excluded.provider_id,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (quant_strategy, role_val, prompt_version_id, provider_id, int(bool(enabled)), now),
            )
            conn.execute(
                "UPDATE llm_runtime_state "
                "SET binding_epoch = binding_epoch + 1, updated_at = ? "
                "WHERE id = 1",
                (now,),
            )
            conn.commit()
        return {
            "quant_strategy": quant_strategy,
            "role": role_val,
            "prompt_version_id": prompt_version_id,
            "provider_id": provider_id,
            "enabled": bool(enabled),
            "updated_at": now,
        }

    def list_provider_bound_roles(self) -> dict[str, list[str]]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT provider_id, role FROM llm_strategy_bindings WHERE enabled = 1"
            ).fetchall()
            mapping: dict[str, set[str]] = {}
            for r in rows:
                mapping.setdefault(str(r["provider_id"]), set()).add(str(r["role"]))
            return {pid: sorted(roles) for pid, roles in mapping.items()}
        finally:
            conn.close()

    def get_providers_latest_errors(self) -> dict[str, tuple[str, str]]:
        """Return latest active error (error_class, error_detail) per provider.

        Only includes providers whose most recent audit record has error_class != 'NONE',
        so recovered providers automatically clear stale error notices.
        """
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                """
                WITH ranked AS (
                    SELECT
                        provider_id,
                        error_class,
                        error_detail,
                        ROW_NUMBER() OVER (
                            PARTITION BY provider_id
                            ORDER BY ts_utc DESC, rowid DESC
                        ) AS rn
                    FROM llm_audit_logs
                )
                SELECT provider_id, error_class, error_detail
                FROM ranked
                WHERE rn = 1 AND error_class != 'NONE'
                """
            ).fetchall()
            return {
                str(r["provider_id"]): (str(r["error_class"]), str(r["error_detail"] or ""))
                for r in rows
            }
        finally:
            conn.close()

    # --- Append-Only Eval Certificates ---

    def append_eval_certificate(
        self,
        *,
        activation_key: str,
        quant_strategy: str,
        timeframe: str,
        role: LLMRole | str,
        prompt_version_id: str,
        prompt_hash: str,
        resolved_model_id: str,
        provider_endpoint_scope: str,
        source_env: str,
        passed: bool,
        eval_run_id: str | None = None,
        audit_reason: str = "",
        metrics: dict[str, Any] | None = None,
    ) -> EvalCertificateOut:
        role_val = LLMRole(role.value if isinstance(role, LLMRole) else str(role)).value
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                INSERT INTO llm_eval_certificates (
                    activation_key, quant_strategy, timeframe, role, prompt_version_id,
                    prompt_hash, resolved_model_id, provider_endpoint_scope, source_env,
                    eval_run_id, passed, audit_reason, metrics_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activation_key,
                    quant_strategy,
                    timeframe,
                    role_val,
                    prompt_version_id,
                    prompt_hash,
                    resolved_model_id.strip(),
                    normalize_endpoint_scope(provider_endpoint_scope),
                    source_env,
                    eval_run_id,
                    int(bool(passed)),
                    audit_reason,
                    orjson.dumps(metrics or {}).decode("utf-8"),
                    now,
                ),
            )
            cert_id = int(cur.lastrowid or 0)
            conn.commit()
            row = conn.execute(
                "SELECT * FROM llm_eval_certificates WHERE cert_id = ?", (cert_id,)
            ).fetchone()
            return _row_to_eval_certificate(row)

    def get_latest_eval_certificate(self, activation_key: str) -> EvalCertificateOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT * FROM llm_eval_certificates
                WHERE activation_key = ?
                ORDER BY cert_id DESC
                LIMIT 1
                """,
                (activation_key,),
            ).fetchone()
            return _row_to_eval_certificate(row) if row else None
        finally:
            conn.close()

    def has_live_or_override_cert(self, quant_strategy: str, role: LLMRole | str) -> bool:
        role_val = LLMRole(role.value if isinstance(role, LLMRole) else str(role)).value
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT 1 FROM llm_eval_certificates
                WHERE quant_strategy = ?
                  AND role = ?
                  AND source_env IN ('live', 'cold_start_override', 'legacy_migrated')
                  AND passed = 1
                LIMIT 1
                """,
                (quant_strategy, role_val),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    # --- Decision Runs & Forward Return Tracking ---

    def insert_decision_run(self, record: dict[str, Any]) -> None:
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT OR REPLACE INTO decision_runs (
                    run_id, ts_utc, quant_strategy, pair, timeframe, candle_ts, mature_at_ts,
                    agent_mode, binding_epoch, candidate_side, ref_price, machine_verdict,
                    final_confidence, final_risk_scale, reason_code, reviewer_trace_id,
                    critic_trace_id, approval_signal_id, human_decision, forward_status,
                    forward_ret_1, forward_ret_4, forward_ret_12, forward_materialized_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    record["run_id"],
                    record.get("ts_utc") or _now_iso(),
                    record["quant_strategy"],
                    record["pair"],
                    record["timeframe"],
                    int(record["candle_ts"]),
                    int(record["mature_at_ts"]),
                    str(record["agent_mode"]),
                    int(record["binding_epoch"]),
                    str(record.get("candidate_side") or ""),
                    record.get("ref_price"),
                    str(record["machine_verdict"]),
                    float(record.get("final_confidence", 0.0)),
                    float(record.get("final_risk_scale", 0.0)),
                    str(record.get("reason_code") or "OK"),
                    record.get("reviewer_trace_id"),
                    record.get("critic_trace_id"),
                    record.get("approval_signal_id"),
                    str(record.get("human_decision") or HumanDecision.NONE.value),
                    str(record.get("forward_status") or ForwardStatus.PENDING.value),
                    record.get("forward_ret_1"),
                    record.get("forward_ret_4"),
                    record.get("forward_ret_12"),
                    record.get("forward_materialized_at"),
                ),
            )
            conn.commit()

    def get_decision_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM decision_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_decision_run_by_approval(self, approval_signal_id: str) -> dict[str, Any] | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM decision_runs WHERE approval_signal_id = ? LIMIT 1",
                (approval_signal_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_decision_runs(
        self,
        *,
        quant_strategy: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for sql_part, val in [
            ("quant_strategy = ?", quant_strategy),
            ("ts_utc >= ?", since),
            ("ts_utc <= ?", until),
        ]:
            if val:
                clauses.append(sql_part)
                params.append(val)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                f"SELECT * FROM decision_runs {where_sql} ORDER BY candle_ts DESC LIMIT ?",
                [*params, max(1, int(limit))],
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_decision_run_approval(
        self,
        run_id: str,
        approval_signal_id: str,
        human_decision: str = HumanDecision.PENDING.value,
    ) -> None:
        decision_val = HumanDecision(str(human_decision)).value
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                UPDATE decision_runs
                SET approval_signal_id = ?, human_decision = ?
                WHERE run_id = ?
                """,
                (approval_signal_id, decision_val, run_id),
            )
            conn.commit()

    def update_decision_run_human_decision(
        self,
        run_id: str,
        human_decision: str,
        *,
        approval_signal_id: str | None = None,
    ) -> None:
        decision_val = HumanDecision(str(human_decision)).value
        with self._write_lock:
            conn = self._open_writer()
            if run_id:
                conn.execute(
                    "UPDATE decision_runs SET human_decision = ? WHERE run_id = ?",
                    (decision_val, run_id),
                )
            elif approval_signal_id:
                conn.execute(
                    "UPDATE decision_runs SET human_decision = ? WHERE approval_signal_id = ?",
                    (decision_val, approval_signal_id),
                )
            conn.commit()

    def get_pending_forward_runs(self, now_ts: int, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                """
                SELECT run_id, ts_utc, quant_strategy, pair, timeframe, candle_ts,
                       mature_at_ts, candidate_side, ref_price, forward_status
                FROM decision_runs
                WHERE forward_status = 'pending' AND mature_at_ts <= ?
                ORDER BY mature_at_ts ASC
                LIMIT ?
                """,
                (int(now_ts), min(max(1, int(limit)), 500)),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_decision_run_forward(
        self,
        run_id: str,
        *,
        forward_status: str,
        forward_ret_1: float | None = None,
        forward_ret_4: float | None = None,
        forward_ret_12: float | None = None,
    ) -> None:
        status_val = ForwardStatus(str(forward_status)).value
        mat_at = _now_iso() if status_val != ForwardStatus.PENDING.value else None
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                UPDATE decision_runs
                SET forward_status = ?,
                    forward_ret_1 = ?,
                    forward_ret_4 = ?,
                    forward_ret_12 = ?,
                    forward_materialized_at = ?
                WHERE run_id = ?
                """,
                (status_val, forward_ret_1, forward_ret_4, forward_ret_12, mat_at, run_id),
            )
            conn.commit()

    def get_scored_sample_count(self, quant_strategy: str) -> int:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM decision_runs
                WHERE quant_strategy = ?
                  AND candidate_side IN ('long', 'short')
                  AND forward_status = 'materialized'
                  AND forward_ret_4 IS NOT NULL
                """,
                (quant_strategy,),
            ).fetchone()
            return int(row["c"]) if row else 0
        finally:
            conn.close()

    # --- Order Attributions & Trade Outcomes ---

    def upsert_order_attribution(self, record: dict[str, Any]) -> None:
        event_type = AttributionEventType(str(record["event_type"])).value
        trigger_source = TriggerSource(str(record["trigger_source"])).value
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO order_attributions (
                    trade_id, order_id, event_type, trigger_source,
                    run_id, trace_id, quant_enter_tag, exit_reason, ts_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_id, order_id, event_type) DO UPDATE SET
                    trigger_source = excluded.trigger_source,
                    run_id = COALESCE(excluded.run_id, order_attributions.run_id),
                    trace_id = COALESCE(excluded.trace_id, order_attributions.trace_id),
                    quant_enter_tag = CASE
                        WHEN excluded.quant_enter_tag != '' THEN excluded.quant_enter_tag
                        ELSE order_attributions.quant_enter_tag
                    END,
                    exit_reason = CASE
                        WHEN excluded.exit_reason != '' THEN excluded.exit_reason
                        ELSE order_attributions.exit_reason
                    END
                """,
                (
                    int(record["trade_id"]),
                    str(record["order_id"]),
                    event_type,
                    trigger_source,
                    record.get("run_id"),
                    record.get("trace_id"),
                    str(record.get("quant_enter_tag") or ""),
                    str(record.get("exit_reason") or ""),
                    str(record.get("ts_utc") or _now_iso()),
                ),
            )
            conn.commit()

    def list_trade_attributions(self, trade_id: int) -> list[OrderAttributionOut]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                """
                SELECT id, trade_id, order_id, event_type, trigger_source,
                       run_id, trace_id, quant_enter_tag, exit_reason, ts_utc
                FROM order_attributions
                WHERE trade_id = ?
                ORDER BY ts_utc ASC, id ASC
                """,
                (int(trade_id),),
            ).fetchall()
            return [_row_to_order_attribution(r) for r in rows]
        finally:
            conn.close()

    def list_order_attributions(
        self,
        *,
        run_ids: list[str] | None = None,
        trade_ids: list[int] | None = None,
    ) -> list[OrderAttributionOut]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_ids:
            placeholders = ",".join("?" for _ in run_ids)
            clauses.append(f"run_id IN ({placeholders})")
            params.extend(run_ids)
        if trade_ids:
            placeholders = ",".join("?" for _ in trade_ids)
            clauses.append(f"trade_id IN ({placeholders})")
            params.extend(int(t) for t in trade_ids)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                f"""
                SELECT id, trade_id, order_id, event_type, trigger_source,
                       run_id, trace_id, quant_enter_tag, exit_reason, ts_utc
                FROM order_attributions
                {where_sql}
                ORDER BY ts_utc ASC, id ASC
                """,
                params,
            ).fetchall()
            return [_row_to_order_attribution(r) for r in rows]
        finally:
            conn.close()

    def upsert_trade_outcome(self, record: TradeOutcomeRecord | dict[str, Any]) -> None:
        if isinstance(record, TradeOutcomeRecord):
            vals = (
                int(record.trade_id),
                record.quant_strategy,
                int(bool(record.is_open)),
                int(bool(record.is_short)),
                record.close_profit_abs,
                record.close_profit,
                record.mfe_pct,
                record.mae_pct,
                record.closed_at_utc,
            )
        else:
            vals = (
                int(record["trade_id"]),
                str(record.get("quant_strategy") or ""),
                int(bool(record.get("is_open", True))),
                int(bool(record.get("is_short", False))),
                record.get("close_profit_abs"),
                record.get("close_profit"),
                record.get("mfe_pct"),
                record.get("mae_pct"),
                record.get("closed_at_utc"),
            )
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO trade_outcomes (
                    trade_id, quant_strategy, is_open, is_short,
                    close_profit_abs, close_profit, mfe_pct, mae_pct, closed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_id) DO UPDATE SET
                    quant_strategy = excluded.quant_strategy,
                    is_open = excluded.is_open,
                    is_short = excluded.is_short,
                    close_profit_abs = excluded.close_profit_abs,
                    close_profit = excluded.close_profit,
                    mfe_pct = excluded.mfe_pct,
                    mae_pct = excluded.mae_pct,
                    closed_at_utc = excluded.closed_at_utc
                """,
                vals,
            )
            conn.commit()

    def list_trade_outcomes(
        self,
        quant_strategy: str | None = None,
        *,
        is_open: bool | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if quant_strategy:
            clauses.append("quant_strategy = ?")
            params.append(quant_strategy)
        if is_open is not None:
            clauses.append("is_open = ?")
            params.append(int(bool(is_open)))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                f"SELECT * FROM trade_outcomes {where_sql} ORDER BY trade_id DESC",
                params,
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- Risk Epochs, Persistent Halt Latch & Watermarks ---

    def list_risk_epochs(self, limit: int = 50) -> list[RiskEpochOut]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT * FROM risk_epochs ORDER BY epoch_id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [_row_to_risk_epoch(r) for r in rows]
        finally:
            conn.close()

    def get_risk_epoch(self, epoch_id: int) -> RiskEpochOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM risk_epochs WHERE epoch_id = ?", (int(epoch_id),)
            ).fetchone()
            return _row_to_risk_epoch(row) if row else None
        finally:
            conn.close()

    def create_risk_epoch(
        self,
        *,
        baseline_total_pnl_abs: float,
        peak_pnl_abs: float,
        baseline_capital: float,
        boundary_closed_trade_ids: list[int] | None = None,
        audit_reason: str = "",
        utc_day_key: str | None = None,
        set_active: bool = True,
    ) -> RiskEpochOut:
        if baseline_capital <= 0.0:
            raise ValueError("baseline_capital 必须严格大于 0。")
        now = _now_iso()
        day_key = utc_day_key or datetime.now(UTC).strftime("%Y-%m-%d")
        ids_json = orjson.dumps([int(x) for x in (boundary_closed_trade_ids or [])]).decode(
            "utf-8"
        )
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                INSERT INTO risk_epochs (
                    baseline_total_pnl_abs, peak_pnl_abs, baseline_capital,
                    created_at, boundary_closed_trade_ids_json, audit_reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    float(baseline_total_pnl_abs),
                    float(peak_pnl_abs),
                    float(baseline_capital),
                    now,
                    ids_json,
                    audit_reason,
                ),
            )
            epoch_id = int(cur.lastrowid or 0)
            if set_active:
                conn.execute(
                    """
                    UPDATE llm_runtime_state
                    SET active_epoch_id = ?,
                        utc_day_key = ?,
                        utc_day_baseline_total_pnl_abs = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (epoch_id, day_key, float(baseline_total_pnl_abs), now),
                )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM risk_epochs WHERE epoch_id = ?", (epoch_id,)
            ).fetchone()
            return _row_to_risk_epoch(row)

    def update_risk_epoch_peak(self, epoch_id: int, peak_pnl_abs: float) -> None:
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                "UPDATE risk_epochs SET peak_pnl_abs = MAX(peak_pnl_abs, ?) WHERE epoch_id = ?",
                (float(peak_pnl_abs), int(epoch_id)),
            )
            conn.commit()

    def set_halt_state(
        self,
        *,
        halt_code: str,
        actual_value: float | None = None,
        threshold_value: float | None = None,
        trigger_detail: dict[str, Any] | None = None,
        halted_at: str | None = None,
    ) -> bool:
        """Atomically latch halt state 0 -> 1 (first-cause latch; never overwrites active halt)."""
        now = halted_at or _now_iso()
        detail_json = orjson.dumps(trigger_detail or {}).decode("utf-8")
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                UPDATE llm_runtime_state
                SET is_halted = 1,
                    halt_code = ?,
                    actual_value = ?,
                    threshold_value = ?,
                    trigger_detail_json = ?,
                    halted_at = ?,
                    updated_at = ?
                WHERE id = 1 AND is_halted = 0
                """,
                (halt_code, actual_value, threshold_value, detail_json, now, now),
            )
            conn.commit()
            return (cur.rowcount or 0) > 0

    def clear_halt_and_create_epoch(
        self,
        *,
        baseline_total_pnl_abs: float,
        peak_pnl_abs: float = 0.0,
        baseline_capital: float,
        boundary_closed_trade_ids: list[int] | None = None,
        audit_reason: str = "",
        utc_day_key: str | None = None,
    ) -> RiskEpochOut:
        """Atomically create a new risk epoch, reset UTC day baseline, and clear halt latch."""
        if baseline_capital <= 0.0:
            raise ValueError("baseline_capital 必须严格大于 0。")
        now = _now_iso()
        day_key = utc_day_key or datetime.now(UTC).strftime("%Y-%m-%d")
        ids_json = orjson.dumps([int(x) for x in (boundary_closed_trade_ids or [])]).decode(
            "utf-8"
        )
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                INSERT INTO risk_epochs (
                    baseline_total_pnl_abs, peak_pnl_abs, baseline_capital,
                    created_at, boundary_closed_trade_ids_json, audit_reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    float(baseline_total_pnl_abs),
                    float(peak_pnl_abs),
                    float(baseline_capital),
                    now,
                    ids_json,
                    audit_reason,
                ),
            )
            epoch_id = int(cur.lastrowid or 0)
            conn.execute(
                """
                UPDATE llm_runtime_state
                SET is_halted = 0,
                    halt_code = '',
                    actual_value = NULL,
                    threshold_value = NULL,
                    trigger_detail_json = '{}',
                    halted_at = NULL,
                    active_epoch_id = ?,
                    utc_day_key = ?,
                    utc_day_baseline_total_pnl_abs = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (epoch_id, day_key, float(baseline_total_pnl_abs), now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM risk_epochs WHERE epoch_id = ?", (epoch_id,)
            ).fetchone()
            return _row_to_risk_epoch(row)

    def roll_utc_day_baseline(self, utc_day_key: str, baseline_total_pnl_abs: float) -> bool:
        """Roll UTC day MtM baseline atomically only when not halted."""
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            cur = conn.execute(
                """
                UPDATE llm_runtime_state
                SET utc_day_key = ?,
                    utc_day_baseline_total_pnl_abs = ?,
                    updated_at = ?
                WHERE id = 1 AND is_halted = 0 AND utc_day_key != ?
                """,
                (utc_day_key, float(baseline_total_pnl_abs), now, utc_day_key),
            )
            conn.commit()
            return (cur.rowcount or 0) > 0

    def advance_reconciled_close_ts(self, new_ts_utc: str) -> None:
        """Monotonically advance last_reconciled_close_ts watermark."""
        if not new_ts_utc:
            return
        now = _now_iso()
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                UPDATE llm_runtime_state
                SET last_reconciled_close_ts = CASE
                        WHEN last_reconciled_close_ts IS NULL OR ? > last_reconciled_close_ts
                        THEN ?
                        ELSE last_reconciled_close_ts
                    END,
                    updated_at = ?
                WHERE id = 1
                """,
                (new_ts_utc, new_ts_utc, now),
            )
            conn.commit()

    # --- Per-Provider Usage Hydration & Epoch Error Streaks ---

    def get_provider_today_usage(self, provider_id: str) -> dict[str, Any]:
        """Return UTC-day request count and token sum for a provider from llm_audit_logs."""
        now_utc = datetime.now(UTC)
        utc_day = now_utc.strftime("%Y-%m-%d")
        day_start = f"{utc_day}T00:00:00+00:00"
        conn = self._open_readonly()
        try:
            row = conn.execute(
                """
                SELECT COUNT(*) AS reqs,
                       COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS toks
                FROM llm_audit_logs
                WHERE provider_id = ? AND ts_utc >= ?
                """,
                (provider_id, day_start),
            ).fetchone()
            return {
                "utc_day": utc_day,
                "requests_used": int(row["reqs"]) if row else 0,
                "tokens_used": int(row["toks"]) if row else 0,
            }
        finally:
            conn.close()

    @staticmethod
    def _reduce_candle_bucket_streaks(
        candle_map: dict[int, list[bool]],
    ) -> tuple[int, int]:
        timeout_streak = 0
        provider_streak = 0
        for c_ts in sorted(candle_map):
            has_ok, has_timeout, has_provider_err = candle_map[c_ts]
            if has_ok:
                timeout_streak = 0
                provider_streak = 0
            else:
                if has_timeout:
                    timeout_streak += 1
                if has_provider_err:
                    provider_streak += 1
        return timeout_streak, provider_streak

    def get_epoch_error_streaks(
        self, active_epoch_id: int | None
    ) -> dict[str, dict[tuple[str, str, str], int]]:
        """Reconstruct per-(role, provider_id, prompt_version_id) parse and bucket streaks."""
        parse_streaks: dict[tuple[str, str, str], int] = {}
        timeout_buckets: dict[tuple[str, str, str], int] = {}
        provider_buckets: dict[tuple[str, str, str], int] = {}

        if active_epoch_id is None:
            return {
                "parse_streaks": parse_streaks,
                "timeout_buckets": timeout_buckets,
                "provider_buckets": provider_buckets,
            }

        conn = self._open_readonly()
        try:
            rows = conn.execute(
                """
                SELECT role, provider_id, prompt_version_id, candle_ts, error_class, http_status
                FROM llm_audit_logs
                WHERE risk_epoch_id = ?
                ORDER BY ts_utc ASC
                """,
                (int(active_epoch_id),),
            ).fetchall()
        finally:
            conn.close()

        parse_err_classes = frozenset(
            {"INVALID_JSON", "SCHEMA_VALIDATION_ERROR", "THINKING_TRUNCATED"}
        )
        ok_classes = frozenset({"NONE", "LOW_CONFIDENCE"})
        local_fast_fail_classes = frozenset(
            {"CIRCUIT_OPEN", "RATE_LIMITED", "STALE_TTL", "UNAVAILABLE", "SSRF_BLOCKED"}
        )

        # key -> candle_ts -> [has_ok, has_timeout, has_provider_err]
        buckets_by_key: dict[tuple[str, str, str], dict[int, list[bool]]] = {}

        for row in rows:
            key = (
                str(row["role"] or LLMRole.REVIEWER.value),
                str(row["provider_id"]),
                str(row["prompt_version_id"]),
            )
            ec = str(row["error_class"])
            http_status = row["http_status"]

            if ec in ok_classes:
                parse_streaks[key] = 0
            elif ec in parse_err_classes:
                parse_streaks[key] = parse_streaks.get(key, 0) + 1

            candle_ts = row["candle_ts"]
            if candle_ts is None or ec in local_fast_fail_classes:
                continue

            flags = buckets_by_key.setdefault(key, {}).setdefault(
                int(candle_ts), [False, False, False]
            )
            if ec in ok_classes:
                flags[0] = True
            elif ec == "TIMEOUT":
                flags[1] = True
            elif ec in ("HTTP_5XX", "CONNECTION_ERROR") or (
                ec == "HTTP_4XX" and http_status in (401, 403)
            ):
                flags[2] = True

        for key, candle_map in buckets_by_key.items():
            t_streak, p_streak = self._reduce_candle_bucket_streaks(candle_map)
            if t_streak > 0:
                timeout_buckets[key] = t_streak
            if p_streak > 0:
                provider_buckets[key] = p_streak

        return {
            "parse_streaks": {k: v for k, v in parse_streaks.items() if v > 0},
            "timeout_buckets": timeout_buckets,
            "provider_buckets": provider_buckets,
        }
