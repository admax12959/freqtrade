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
    compute_prompt_hash,
    load_prompt_bundle_from_dir,
    validate_prompt_templates,
)
from freqtrade.llm.types import (
    AuditLogDetailOut,
    AuditLogItemOut,
    EvalRunOut,
    EvalSampleOut,
    PromptCreate,
    PromptVersionOut,
    ProviderCreate,
    ProviderOut,
    ProviderUpdate,
)


logger = logging.getLogger(__name__)

_SCHEMA_SQL = """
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
);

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
);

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
);

CREATE INDEX IF NOT EXISTS idx_llm_audit_ts ON llm_audit_logs(ts_utc DESC);
CREATE INDEX IF NOT EXISTS idx_llm_audit_pair_candle ON llm_audit_logs(pair, candle_ts);
CREATE INDEX IF NOT EXISTS idx_llm_audit_prompt_err ON llm_audit_logs(prompt_hash, error_class);
CREATE INDEX IF NOT EXISTS idx_llm_audit_trade ON llm_audit_logs(linked_trade_id);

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
);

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
);

CREATE INDEX IF NOT EXISTS idx_llm_eval_samples_run ON llm_eval_samples(eval_run_id, arm);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_provider_out(row: sqlite3.Row) -> ProviderOut:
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
    )


def _row_to_prompt_out(row: sqlite3.Row) -> PromptVersionOut:
    req_vars = orjson.loads(row["required_vars_json"] or "[]")
    return PromptVersionOut(
        id=row["id"],
        profile=row["profile"],
        version=row["version"],
        prompt_hash=row["prompt_hash"],
        system_template=row["system_template"],
        user_template=row["user_template"],
        required_vars=[str(x) for x in req_vars],
        temperature=float(row["temperature"]),
        max_tokens=int(row["max_tokens"]),
        allow_thinking=bool(row["allow_thinking"]),
        output_schema_version=row["output_schema_version"],
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


def _row_to_audit_item(row: sqlite3.Row) -> AuditLogItemOut:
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
    )


def _row_to_audit_detail(row: sqlite3.Row) -> AuditLogDetailOut:
    snap = orjson.loads(row["input_snapshot_json"] or "{}")
    parsed = orjson.loads(row["parsed_decision_json"]) if row["parsed_decision_json"] else None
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
    )


def _row_to_eval_run(row: sqlite3.Row) -> EvalRunOut:
    summary = orjson.loads(row["summary_metrics_json"] or "{}")
    reasons = orjson.loads(row["gate_reasons_json"] or "[]")
    passed = None if row["passed_gates"] is None else bool(row["passed_gates"])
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
    )


def _row_to_eval_sample(row: sqlite3.Row) -> EvalSampleOut:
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
    )


class LLMStore:
    """Thread-safe WAL SQLite store: single serialized writer + short-lived RO readers."""

    def __init__(
        self,
        db_path: Path,
        secret_box: SecretBox,
        *,
        max_audit_rows: int = 50_000,
        audit_retention_days: int = 90,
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
            conn = self._open_writer()
            conn.executescript(_SCHEMA_SQL)
            conn.commit()
        self._chmod_db_files()

    def close(self) -> None:
        with self._write_lock:
            if self._writer_conn is not None:
                try:
                    self._writer_conn.close()
                finally:
                    self._writer_conn = None

    # --- Bootstrap from config.json + prompt directory ---

    def bootstrap_defaults(self, llm_config: dict[str, Any], user_data_dir: Path) -> None:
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
                activate=True,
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
                            system_template=bundle.system_template,
                            user_template=bundle.user_template,
                            required_vars=list(bundle.required_vars),
                            temperature=bundle.temperature,
                            max_tokens=bundle.max_tokens,
                            allow_thinking=bundle.allow_thinking,
                            output_schema_version=bundle.output_schema_version,
                        ),
                        activate=True,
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
            return [_row_to_provider_out(r) for r in rows]
        finally:
            conn.close()

    def get_provider(self, provider_id: str) -> ProviderOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            return _row_to_provider_out(row) if row else None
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
                    data.base_url.strip() if data.base_url is not None else existing["base_url"],
                    data.model.strip() if data.model is not None else existing["model"],
                    data.role_slot if data.role_slot is not None else existing["role_slot"],
                    enc,
                    masked,
                    (
                        data.response_format_mode
                        if data.response_format_mode is not None
                        else existing["response_format_mode"]
                    ),
                    (
                        int(data.send_chat_template_kwargs)
                        if data.send_chat_template_kwargs is not None
                        else existing["send_chat_template_kwargs"]
                    ),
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
                    data.max_tokens if data.max_tokens is not None else existing["max_tokens"],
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
            conn.commit()
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            return _row_to_provider_out(row)

    def delete_provider(self, provider_id: str) -> tuple[bool, str]:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute(
                "SELECT is_active FROM llm_providers WHERE id = ?", (provider_id,)
            ).fetchone()
            if not row:
                return False, "未找到指定的 Provider。"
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

    def list_prompts(self) -> list[PromptVersionOut]:
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                "SELECT * FROM llm_prompt_versions ORDER BY is_active DESC, created_at DESC"
            ).fetchall()
            return [_row_to_prompt_out(r) for r in rows]
        finally:
            conn.close()

    def get_prompt(self, prompt_id: str) -> PromptVersionOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE id = ?", (prompt_id,)
            ).fetchone()
            return _row_to_prompt_out(row) if row else None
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
        )

    def create_prompt(self, data: PromptCreate, *, activate: bool = False) -> PromptVersionOut:
        explicit_required = list(dict.fromkeys(str(v) for v in data.required_vars))
        validate_prompt_templates(
            system_template=data.system_template,
            user_template=data.user_template,
            required_vars=explicit_required,
        )
        with self._write_lock:
            conn = self._open_writer()
            if data.version:
                version = data.version.strip()
            else:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_prompt_versions WHERE profile = ?",
                    (data.profile,),
                ).fetchone()
                version = f"v{int(cnt_row['c']) + 1}"

            prompt_hash = compute_prompt_hash(
                profile=data.profile,
                version=version,
                system_template=data.system_template,
                user_template=data.user_template,
                output_schema_version=data.output_schema_version,
            )
            existing = conn.execute(
                "SELECT * FROM llm_prompt_versions WHERE prompt_hash = ?", (prompt_hash,)
            ).fetchone()
            if existing:
                if activate:
                    conn.execute("UPDATE llm_prompt_versions SET is_active = 0")
                    conn.execute(
                        "UPDATE llm_prompt_versions SET is_active = 1 WHERE id = ?",
                        (existing["id"],),
                    )
                    conn.commit()
                    existing = conn.execute(
                        "SELECT * FROM llm_prompt_versions WHERE id = ?", (existing["id"],)
                    ).fetchone()
                return _row_to_prompt_out(existing)

            pid = uuid4().hex[:12]
            now = _now_iso()
            if activate:
                conn.execute("UPDATE llm_prompt_versions SET is_active = 0")
            conn.execute(
                """
                INSERT INTO llm_prompt_versions (
                    id, profile, version, prompt_hash, system_template, user_template,
                    required_vars_json, temperature, max_tokens, allow_thinking,
                    output_schema_version, is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    data.profile.strip(),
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
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM llm_prompt_versions WHERE id = ?", (pid,)).fetchone()
            return _row_to_prompt_out(row)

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
                    ref_price, linked_trade_id
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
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

    def prune_audit_logs(self) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=self._retention_days)).isoformat()
        with self._write_lock:
            conn = self._open_writer()
            cur1 = conn.execute("DELETE FROM llm_audit_logs WHERE ts_utc < ?", (cutoff,))
            cur2 = conn.execute(
                """
                DELETE FROM llm_audit_logs
                WHERE trace_id NOT IN (
                    SELECT trace_id FROM llm_audit_logs ORDER BY ts_utc DESC LIMIT ?
                )
                """,
                (self._max_audit_rows,),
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
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[AuditLogItemOut]]:
        clauses: list[str] = []
        params: list[Any] = []
        filters = [
            ("pair = ?", pair),
            ("provider_id = ?", provider_id),
            ("prompt_hash = ?", prompt_hash),
            ("error_class = ?", error_class),
            ("action = ?", action),
            ("gate_outcome = ?", gate_outcome),
            ("linked_trade_id = ?", trade_id),
            ("ts_utc >= ?", since),
            ("ts_utc <= ?", until),
        ]
        for sql_part, val in filters:
            if val is not None and val != "":
                clauses.append(sql_part)
                params.append(val)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._open_readonly()
        try:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS c FROM llm_audit_logs {where_sql}", params
            ).fetchone()
            total = int(total_row["c"]) if total_row else 0
            rows = conn.execute(
                f"SELECT * FROM llm_audit_logs {where_sql} ORDER BY ts_utc DESC LIMIT ? OFFSET ?",
                [*params, min(max(1, limit), 500), max(0, offset)],
            ).fetchall()
            return total, [_row_to_audit_item(r) for r in rows]
        finally:
            conn.close()

    def get_audit_detail(self, trace_id: str) -> AuditLogDetailOut | None:
        conn = self._open_readonly()
        try:
            row = conn.execute(
                "SELECT * FROM llm_audit_logs WHERE trace_id = ?", (trace_id,)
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
            if ec != "NONE":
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
        conn = self._open_readonly()
        try:
            rows = conn.execute(
                f"SELECT * FROM llm_audit_logs {where_sql} ORDER BY ts_utc DESC LIMIT ?",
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
                    gate_reasons_json, error_msg, started_at, finished_at
                ) VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, 0, '{}', NULL, '[]', '', ?, NULL)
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
        error_msg: str | None = None,
        finished: bool = False,
    ) -> EvalRunOut | None:
        with self._write_lock:
            conn = self._open_writer()
            row = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE llm_eval_runs SET
                    status = ?, completed_samples = ?, total_samples = ?,
                    summary_metrics_json = ?, passed_gates = ?,
                    gate_reasons_json = ?, error_msg = ?, finished_at = ?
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
                    error_msg if error_msg is not None else row["error_msg"],
                    _now_iso() if finished else row["finished_at"],
                    run_id,
                ),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM llm_eval_runs WHERE id = ?", (run_id,)).fetchone()
            return _row_to_eval_run(updated)

    def insert_eval_sample(self, sample: dict[str, Any]) -> None:
        with self._write_lock:
            conn = self._open_writer()
            conn.execute(
                """
                INSERT INTO llm_eval_samples (
                    eval_run_id, arm, source_trace_id, pair, candle_ts, ref_price,
                    forward_ret_1, forward_ret_4, forward_ret_12, action, confidence,
                    error_class, total_ms, hit_1, hit_4, hit_12, sim_pnl_bps
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
