"""Binance Vision 4-stream historical downloader, causal cleaner, and 5m->15m resampler."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

from research.phase_transition.config import (
    FIVE_MIN_MS,
    DataCompletenessGate,
    TournamentConfig,
)


BINANCE_VISION_BASE = "https://data.binance.vision/data/futures/um"

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]

FUNDING_COLUMNS = ["calc_time", "funding_interval_hours", "last_funding_rate"]

METRICS_COLUMNS = [
    "create_time",
    "symbol",
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
]

METRICS_VALUE_COLS = (
    "sum_open_interest",
    "sum_open_interest_value",
    "count_long_short_ratio",
    "sum_toptrader_long_short_ratio",
)


@dataclass(frozen=True)
class DownloadSpec:
    """Single archive download job."""

    url: str
    dest: Path
    kind: str
    symbol: str


def iter_months(start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    """Return inclusive UTC (year, month) tuples spanning [start_ms, end_ms]."""
    start_dt = datetime.fromtimestamp(start_ms / 1000, tz=UTC)
    end_dt = datetime.fromtimestamp(end_ms / 1000, tz=UTC)
    months: list[tuple[int, int]] = []
    year, month = start_dt.year, start_dt.month
    while (year, month) <= (end_dt.year, end_dt.month):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def iter_days(start_ms: int, end_ms: int) -> list[date]:
    """Return inclusive UTC dates spanning [start_ms, end_ms]."""
    cur = datetime.fromtimestamp(start_ms / 1000, tz=UTC).date()
    end_d = datetime.fromtimestamp(end_ms / 1000, tz=UTC).date()
    days: list[date] = []
    while cur <= end_d:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def build_download_specs(cfg: TournamentConfig, cache_dir: Path) -> list[DownloadSpec]:
    """Build deterministic list of Binance Vision archive downloads for all symbols."""
    months = iter_months(cfg.dev_start_ms, cfg.oos_end_ms)
    days = iter_days(cfg.dev_start_ms, cfg.oos_end_ms)
    specs: list[DownloadSpec] = []
    for sym in cfg.symbols:
        raw_sym = cache_dir / "raw" / sym
        for year, month in months:
            ym = f"{year:04d}-{month:02d}"
            specs.append(
                DownloadSpec(
                    url=f"{BINANCE_VISION_BASE}/monthly/klines/{sym}/5m/{sym}-5m-{ym}.zip",
                    dest=raw_sym / "klines" / f"{sym}-5m-{ym}.zip",
                    kind="klines",
                    symbol=sym,
                )
            )
            specs.append(
                DownloadSpec(
                    url=(
                        f"{BINANCE_VISION_BASE}/monthly/premiumIndexKlines/{sym}/5m/"
                        f"{sym}-5m-{ym}.zip"
                    ),
                    dest=raw_sym / "premium" / f"{sym}-5m-{ym}.zip",
                    kind="premium",
                    symbol=sym,
                )
            )
            specs.append(
                DownloadSpec(
                    url=(
                        f"{BINANCE_VISION_BASE}/monthly/fundingRate/{sym}/"
                        f"{sym}-fundingRate-{ym}.zip"
                    ),
                    dest=raw_sym / "funding" / f"{sym}-fundingRate-{ym}.zip",
                    kind="funding",
                    symbol=sym,
                )
            )
        for day in days:
            ymd = day.isoformat()
            specs.append(
                DownloadSpec(
                    url=f"{BINANCE_VISION_BASE}/daily/metrics/{sym}/{sym}-metrics-{ymd}.zip",
                    dest=raw_sym / "metrics" / f"{sym}-metrics-{ymd}.zip",
                    kind="metrics",
                    symbol=sym,
                )
            )
    return specs


def _is_valid_zip(path: Path) -> bool:
    """Return True if path exists and passes zip integrity check."""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with zipfile.ZipFile(path, "r") as zf:
            return zf.testzip() is None and len(zf.namelist()) > 0
    except (zipfile.BadZipFile, OSError):
        return False


async def _download_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    spec: DownloadSpec,
) -> tuple[str, DownloadSpec]:
    """Download a single zip archive with atomic write and bounded retry."""
    marker_404 = spec.dest.with_suffix(".404")
    if _is_valid_zip(spec.dest):
        return ("cached", spec)
    if marker_404.is_file():
        return ("missing_404", spec)

    spec.dest.parent.mkdir(parents=True, exist_ok=True)
    backoffs = (0.5, 1.0, 2.0, 4.0)

    async with sem:
        for attempt in range(len(backoffs) + 1):
            try:
                resp = await client.get(spec.url)
                if resp.status_code == 200:
                    tmp = spec.dest.with_suffix(".zip.tmp")
                    tmp.write_bytes(resp.content)
                    if not _is_valid_zip(tmp):
                        tmp.unlink(missing_ok=True)
                        raise OSError("Corrupted zip payload")
                    tmp.replace(spec.dest)
                    return ("downloaded", spec)
                if resp.status_code == 404:
                    marker_404.write_text("404\n", encoding="utf-8")
                    return ("missing_404", spec)
                if resp.status_code in {429, 500, 502, 503, 504} and attempt < len(backoffs):
                    await asyncio.sleep(backoffs[attempt])
                    continue
                return (f"http_{resp.status_code}", spec)
            except (httpx.HTTPError, OSError):
                if attempt < len(backoffs):
                    await asyncio.sleep(backoffs[attempt])
                    continue
                return ("network_error", spec)
    return ("network_error", spec)


async def download_archives(
    cfg: TournamentConfig,
    cache_dir: Path,
) -> dict[str, Any]:
    """Download all required Binance Vision archives concurrently."""
    specs = build_download_specs(cfg, cache_dir)
    sem = asyncio.Semaphore(cfg.max_download_concurrency)
    limits = httpx.Limits(
        max_connections=cfg.max_download_concurrency + 4,
        max_keepalive_connections=cfg.max_download_concurrency,
    )
    timeout = httpx.Timeout(cfg.download_timeout_sec)

    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        tasks = [_download_one(client, sem, sp) for sp in specs]
        results = await asyncio.gather(*tasks)

    counts: dict[str, int] = {"cached": 0, "downloaded": 0, "missing_404": 0, "error": 0}
    missing_archives: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    for status, sp in results:
        if status in {"cached", "downloaded"}:
            counts[status] += 1
        elif status == "missing_404":
            counts["missing_404"] += 1
            missing_archives.append({"symbol": sp.symbol, "kind": sp.kind, "url": sp.url})
        else:
            counts["error"] += 1
            errors.append(
                {"symbol": sp.symbol, "kind": sp.kind, "url": sp.url, "status": status}
            )

    return {
        "total_specs": len(specs),
        "counts": counts,
        "missing_archives": missing_archives,
        "errors": errors,
    }


def _read_csv_from_zip(
    zip_path: Path,
    expected_cols: list[str],
    first_col_is_int: bool,
) -> pd.DataFrame:
    """Read CSV inside zip, sniffing whether the first row is a header."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        raw_bytes = zf.read(zf.namelist()[0])

    first_line = raw_bytes.split(b"\n", 1)[0].decode("utf-8", errors="ignore").strip()
    first_token = first_line.split(",", 1)[0].strip().strip('"')
    has_header = False
    if first_col_is_int:
        has_header = not first_token.isdigit()
    else:
        has_header = first_token.lower() == expected_cols[0].lower()

    if has_header:
        df = pd.read_csv(io.BytesIO(raw_bytes))
        return df
    return pd.read_csv(io.BytesIO(raw_bytes), header=None, names=expected_cols)


def _normalize_epoch_ms(series: pd.Series) -> pd.Series:
    """Normalize integer timestamps to UTC milliseconds (handles microsecond feeds)."""
    vals = pd.to_numeric(series, errors="coerce")
    vals = vals.dropna().astype("int64")
    return vals.where(vals <= 10**14, vals // 1000)


def _parse_metrics_time_ms(series: pd.Series) -> pd.Series:
    """Parse metrics create_time (ISO string or epoch ms) into UTC int64 ms."""
    num = pd.to_numeric(series, errors="coerce")
    if num.notna().all():
        arr = num.astype("int64")
        return arr.where(arr <= 10**14, arr // 1000)
    dt = pd.to_datetime(series, utc=True, errors="coerce")
    return dt.dt.as_unit("ms").astype("int64")


def _load_concat_zips(
    directory: Path,
    expected_cols: list[str],
    first_col_is_int: bool,
) -> pd.DataFrame:
    """Load and concatenate all valid zip archives in a directory."""
    if not directory.is_dir():
        return pd.DataFrame(columns=expected_cols)
    frames = [
        _read_csv_from_zip(p, expected_cols, first_col_is_int)
        for p in sorted(directory.glob("*.zip"))
        if _is_valid_zip(p)
    ]
    if not frames:
        return pd.DataFrame(columns=expected_cols)
    return pd.concat(frames, ignore_index=True)


def _clean_klines(klines_df: pd.DataFrame, grid: pd.DataFrame) -> pd.DataFrame:
    """Align raw 5m klines to canonical UTC grid and compute kline_valid mask."""
    cols = [
        "open",
        "high",
        "low",
        "close",
        "volume",
        "quote_volume",
        "count",
        "taker_buy_volume",
        "taker_buy_quote_volume",
    ]
    if klines_df.empty:
        out = grid.copy()
        for col in cols:
            out[col] = np.nan if col != "count" else 0
        out["kline_valid"] = False
        return out

    df = klines_df.copy()
    df["open_time"] = pd.to_numeric(df["open_time"], errors="coerce")
    df = df.dropna(subset=["open_time"])
    df["open_time"] = _normalize_epoch_ms(df["open_time"])
    for col in cols:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.sort_values("open_time").drop_duplicates(subset=["open_time"], keep="last")

    merged = grid.merge(df[["open_time", *cols]], on="open_time", how="left")
    arr_o = merged["open"].to_numpy(dtype=np.float64)
    arr_h = merged["high"].to_numpy(dtype=np.float64)
    arr_l = merged["low"].to_numpy(dtype=np.float64)
    arr_c = merged["close"].to_numpy(dtype=np.float64)
    arr_v = merged["volume"].to_numpy(dtype=np.float64)
    arr_q = merged["quote_volume"].to_numpy(dtype=np.float64)
    arr_n = merged["count"].to_numpy(dtype=np.float64)
    arr_tbv = merged["taker_buy_volume"].to_numpy(dtype=np.float64)
    arr_tbq = merged["taker_buy_quote_volume"].to_numpy(dtype=np.float64)

    finite_all = (
        np.isfinite(arr_o)
        & np.isfinite(arr_h)
        & np.isfinite(arr_l)
        & np.isfinite(arr_c)
        & np.isfinite(arr_v)
        & np.isfinite(arr_q)
        & np.isfinite(arr_n)
        & np.isfinite(arr_tbv)
        & np.isfinite(arr_tbq)
    )
    valid_ohlc = (
        (arr_o > 0.0)
        & (arr_c > 0.0)
        & (arr_h >= arr_l)
        & (arr_h >= np.maximum(arr_o, arr_c))
        & (arr_l <= np.minimum(arr_o, arr_c))
        & (arr_v >= 0.0)
        & (arr_q >= 0.0)
        & (arr_n >= 0.0)
        & (arr_tbv >= 0.0)
        & (arr_tbq >= 0.0)
    )
    merged["count"] = np.where(np.isfinite(arr_n) & (arr_n >= 0.0), arr_n, 0.0).astype(np.int64)
    merged["kline_valid"] = finite_all & valid_ohlc
    return merged


def _attach_premium(panel: pd.DataFrame, prem_df: pd.DataFrame) -> pd.DataFrame:
    """Left-join 5m premiumIndexKlines and validate OHLC bounds."""
    out = panel.copy()
    if prem_df.empty:
        for name in ("prem_open", "prem_high", "prem_low", "prem_close"):
            out[name] = np.nan
        out["prem_valid"] = False
        return out

    df = prem_df.copy()
    df["open_time"] = pd.to_numeric(df["open_time"], errors="coerce")
    df = df.dropna(subset=["open_time"])
    df["open_time"] = _normalize_epoch_ms(df["open_time"])
    for src, dst in (
        ("open", "prem_open"),
        ("high", "prem_high"),
        ("low", "prem_low"),
        ("close", "prem_close"),
    ):
        df[dst] = pd.to_numeric(df[src], errors="coerce")
    df = df.sort_values("open_time").drop_duplicates(subset=["open_time"], keep="last")

    cols = ["prem_open", "prem_high", "prem_low", "prem_close"]
    merged = out.merge(df[["open_time", *cols]], on="open_time", how="left")
    po = merged["prem_open"].to_numpy(dtype=np.float64)
    ph = merged["prem_high"].to_numpy(dtype=np.float64)
    pl = merged["prem_low"].to_numpy(dtype=np.float64)
    pc = merged["prem_close"].to_numpy(dtype=np.float64)
    valid = (
        np.isfinite(po)
        & np.isfinite(ph)
        & np.isfinite(pl)
        & np.isfinite(pc)
        & (ph >= pl)
        & (ph >= np.maximum(po, pc))
        & (pl <= np.minimum(po, pc))
    )
    merged["prem_valid"] = valid
    return merged


def _attach_metrics(
    panel: pd.DataFrame,
    metrics_df: pd.DataFrame,
    max_stale_ms: int,
) -> pd.DataFrame:
    """Sort unsorted metrics CSV rows, deduplicate, and causally merge_asof <= close_time."""
    out = panel.copy()
    if metrics_df.empty:
        for col in METRICS_VALUE_COLS:
            out[col] = np.nan
        out["metrics_valid"] = False
        return out

    df = metrics_df.copy()
    df["create_time_ms"] = _parse_metrics_time_ms(df["create_time"])
    df = df.dropna(subset=["create_time_ms"])
    df["create_time_ms"] = df["create_time_ms"].astype("int64")
    for col in METRICS_VALUE_COLS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    # Mandatory ascending sort to repair unsorted Binance Vision daily metrics CSVs.
    df = df.sort_values("create_time_ms").drop_duplicates(subset=["create_time_ms"], keep="last")

    merged = pd.merge_asof(
        out,
        df[["create_time_ms", *METRICS_VALUE_COLS]],
        left_on="close_time",
        right_on="create_time_ms",
        direction="backward",
        tolerance=max_stale_ms,
    )
    valid = merged["create_time_ms"].notna().to_numpy(dtype=bool)
    for col in METRICS_VALUE_COLS:
        vals = merged[col].to_numpy(dtype=np.float64)
        valid = valid & np.isfinite(vals) & (vals > 0.0)
    merged["metrics_valid"] = valid
    return merged.drop(columns=["create_time_ms"])


def _attach_funding(
    panel: pd.DataFrame,
    funding_df: pd.DataFrame,
    jitter_ms: int,
) -> pd.DataFrame:
    """Attach strictly causal last_funding_rate and exact-bar funding_settlement_rate."""
    out = panel.copy()
    n_rows = len(out)
    if funding_df.empty or n_rows == 0:
        out["last_funding_rate"] = np.nan
        out["funding_settlement_rate"] = 0.0
        return out

    df = funding_df.copy()
    df["calc_time"] = pd.to_numeric(df["calc_time"], errors="coerce")
    df["last_funding_rate"] = pd.to_numeric(df["last_funding_rate"], errors="coerce")
    df = df.dropna(subset=["calc_time", "last_funding_rate"])
    df["calc_time"] = _normalize_epoch_ms(df["calc_time"])
    df = df.sort_values("calc_time").drop_duplicates(subset=["calc_time"], keep="last")

    # Feature column strictly lags by jitter_ms to block negative-jitter lookahead.
    out["_funding_asof_key"] = out["close_time"] - jitter_ms
    merged = pd.merge_asof(
        out,
        df[["calc_time", "last_funding_rate"]],
        left_on="_funding_asof_key",
        right_on="calc_time",
        direction="backward",
    ).drop(columns=["_funding_asof_key", "calc_time"])

    # Attribute each settlement to the unique bar closing at calc_time (e.g. 07:55-08:00 for 08:00).
    start_ms = int(merged["open_time"].iloc[0])
    close_arr = merged["close_time"].to_numpy(dtype=np.int64)
    settle = np.zeros(n_rows, dtype=np.float64)
    first_boundary = start_ms + FIVE_MIN_MS

    for ct_val, rate_val in zip(
        df["calc_time"].to_numpy(dtype=np.int64),
        df["last_funding_rate"].to_numpy(dtype=np.float64),
        strict=True,
    ):
        if not np.isfinite(rate_val):
            continue
        idx = round((int(ct_val) - first_boundary) / FIVE_MIN_MS)
        if 0 <= idx < n_rows and abs((int(close_arr[idx]) + 1) - int(ct_val)) <= jitter_ms:
            settle[idx] += float(rate_val)

    merged["funding_settlement_rate"] = settle
    return merged


def build_causal_5m_panel(
    klines_df: pd.DataFrame,
    prem_df: pd.DataFrame,
    metrics_df: pd.DataFrame,
    funding_df: pd.DataFrame,
    start_ms: int,
    end_ms: int,
    cfg: TournamentConfig,
) -> pd.DataFrame:
    """Build a strictly causal, aligned 5m panel DataFrame across [start_ms, end_ms]."""
    if start_ms > end_ms or (start_ms % FIVE_MIN_MS) != 0 or (end_ms % FIVE_MIN_MS) != 0:
        raise ValueError("start_ms and end_ms must align to 5m UTC boundaries with start <= end")
    open_times = np.arange(start_ms, end_ms + 1, FIVE_MIN_MS, dtype=np.int64)
    grid = pd.DataFrame({"open_time": open_times, "close_time": open_times + (FIVE_MIN_MS - 1)})
    panel = _clean_klines(klines_df, grid)
    panel = _attach_premium(panel, prem_df)
    panel = _attach_metrics(panel, metrics_df, cfg.metrics_max_stale_ms)
    panel = _attach_funding(panel, funding_df, cfg.funding_jitter_ms)
    return panel


def resample_panel(panel_5m: pd.DataFrame, target_minutes: int) -> pd.DataFrame:
    """Strictly causal 5m -> N-minute UTC aggregation; incomplete buckets marked invalid."""
    if target_minutes < 5 or (target_minutes % 5) != 0 or (1440 % target_minutes) != 0:
        raise ValueError(
            f"target_minutes must be a multiple of 5 dividing 1440, got {target_minutes}"
        )
    if panel_5m.empty:
        return panel_5m.copy()

    bucket_ms = target_minutes * 60_000
    expected_bars = target_minutes // 5

    df = (
        panel_5m.sort_values("open_time")
        .drop_duplicates(subset=["open_time"], keep="last")
        .copy()
    )
    df["_bucket"] = (df["open_time"] // bucket_ms) * bucket_ms
    grouped = df.groupby("_bucket", sort=True)
    row_counts = grouped.size()

    agg = grouped.agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        quote_volume=("quote_volume", "sum"),
        count=("count", "sum"),
        taker_buy_volume=("taker_buy_volume", "sum"),
        taker_buy_quote_volume=("taker_buy_quote_volume", "sum"),
        kline_valid=("kline_valid", "all"),
        prem_open=("prem_open", "first"),
        prem_high=("prem_high", "max"),
        prem_low=("prem_low", "min"),
        prem_close=("prem_close", "last"),
        prem_valid=("prem_valid", "all"),
        sum_open_interest=("sum_open_interest", "last"),
        sum_open_interest_value=("sum_open_interest_value", "last"),
        count_long_short_ratio=("count_long_short_ratio", "last"),
        sum_toptrader_long_short_ratio=("sum_toptrader_long_short_ratio", "last"),
        metrics_valid=("metrics_valid", "last"),
        last_funding_rate=("last_funding_rate", "last"),
        funding_settlement_rate=("funding_settlement_rate", "sum"),
    )
    full_bucket = (row_counts == expected_bars).to_numpy(dtype=bool)
    agg["kline_valid"] = agg["kline_valid"].to_numpy(dtype=bool) & full_bucket
    agg["prem_valid"] = agg["prem_valid"].to_numpy(dtype=bool) & full_bucket
    agg["metrics_valid"] = agg["metrics_valid"].to_numpy(dtype=bool) & full_bucket
    agg = agg.reset_index().rename(columns={"_bucket": "open_time"})
    agg.insert(1, "close_time", agg["open_time"] + (bucket_ms - 1))
    agg["count"] = agg["count"].astype(np.int64)
    return agg


def resample_panel_15m(panel_5m: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal 5m -> 15m aggregation; backward-compatible wrapper."""
    return resample_panel(panel_5m, 15)


def panel_path(cache_dir: Path, symbol: str) -> Path:
    """Return canonical Parquet path for a symbol's 5m panel."""
    return cache_dir / "panels" / f"{symbol}_5m.parquet"


def build_and_cache_panels(cfg: TournamentConfig, cache_dir: Path) -> dict[str, dict[str, Any]]:
    """Build and write 5m Parquet panels from cached raw zips for every symbol."""
    panels_dir = cache_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, dict[str, Any]] = {}

    for sym in cfg.symbols:
        raw_sym = cache_dir / "raw" / sym
        klines_df = _load_concat_zips(raw_sym / "klines", KLINE_COLUMNS, first_col_is_int=True)
        prem_df = _load_concat_zips(raw_sym / "premium", KLINE_COLUMNS, first_col_is_int=True)
        metrics_df = _load_concat_zips(raw_sym / "metrics", METRICS_COLUMNS, first_col_is_int=False)
        funding_df = _load_concat_zips(raw_sym / "funding", FUNDING_COLUMNS, first_col_is_int=True)

        panel = build_causal_5m_panel(
            klines_df=klines_df,
            prem_df=prem_df,
            metrics_df=metrics_df,
            funding_df=funding_df,
            start_ms=cfg.dev_start_ms,
            end_ms=cfg.oos_end_ms,
            cfg=cfg,
        )
        dest = panel_path(cache_dir, sym)
        tmp = dest.with_suffix(".parquet.tmp")
        panel.to_parquet(tmp, index=False)
        tmp.replace(dest)

        summary[sym] = {
            "rows": len(panel),
            "kline_valid_ratio": float(panel["kline_valid"].mean()),
            "prem_valid_ratio": float(panel["prem_valid"].mean()),
            "metrics_valid_ratio": float(panel["metrics_valid"].mean()),
            "funding_settlement_count": int((panel["funding_settlement_rate"] != 0.0).sum()),
        }
    return summary


def fetch_and_build_all(cfg: TournamentConfig, cache_dir: Path) -> dict[str, Any]:
    """Run full download + causal panel build + persist fetch_audit.json."""
    download_audit = asyncio.run(download_archives(cfg, cache_dir))
    panel_summary = build_and_cache_panels(cfg, cache_dir)
    audit = {
        "fetched_at_utc": datetime.now(tz=UTC).isoformat(),
        "download": download_audit,
        "panels": panel_summary,
    }
    audit_path = cache_dir / "raw" / "fetch_audit.json"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    return audit


def load_panels(cfg: TournamentConfig, cache_dir: Path) -> dict[str, pd.DataFrame]:
    """Load cached 5m Parquet panels for all configured symbols."""
    panels: dict[str, pd.DataFrame] = {}
    missing: list[str] = []
    for sym in cfg.symbols:
        path = panel_path(cache_dir, sym)
        if not path.is_file():
            missing.append(str(path))
            continue
        panels[sym] = pd.read_parquet(path)
    if missing:
        raise FileNotFoundError(
            f"Missing cached panel files (run `fetch` first): {', '.join(missing)}"
        )
    return panels


def validate_panel_completeness(
    panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
    completeness_gate: DataCompletenessGate | None = None,
) -> dict[str, dict[str, dict[str, float]]]:
    """Enforce hard data completeness thresholds on Dev and OOS slices before tournament."""
    gate = completeness_gate if completeness_gate is not None else cfg.completeness_gate
    audit: dict[str, dict[str, dict[str, float]]] = {}
    failures: list[str] = []

    slices = (
        ("dev", cfg.dev_start_ms, cfg.dev_end_ms),
        ("oos", cfg.oos_start_ms, cfg.oos_end_ms),
    )

    for sym in cfg.symbols:
        if sym not in panels:
            raise ValueError(f"Missing symbol in panels: {sym}")
        df = panels[sym]
        audit[sym] = {}
        for split_name, s_ms, e_ms in slices:
            sub = df[(df["open_time"] >= s_ms) & (df["open_time"] <= e_ms)]
            if sub.empty:
                raise ValueError(f"Empty {split_name} slice for {sym}")
            k_ratio = float(sub["kline_valid"].mean())
            p_ratio = float(sub["prem_valid"].mean())
            m_ratio = float(sub["metrics_valid"].mean())
            audit[sym][split_name] = {
                "rows": float(len(sub)),
                "kline_valid_ratio": k_ratio,
                "prem_valid_ratio": p_ratio,
                "metrics_valid_ratio": m_ratio,
            }
            if k_ratio < gate.min_kline_valid_ratio:
                failures.append(f"{sym}/{split_name} kline_valid={k_ratio:.4f}")
            if p_ratio < gate.min_prem_valid_ratio:
                failures.append(f"{sym}/{split_name} prem_valid={p_ratio:.4f}")
            if m_ratio < gate.min_metrics_valid_ratio:
                failures.append(f"{sym}/{split_name} metrics_valid={m_ratio:.4f}")

    if failures:
        raise ValueError(
            "Data completeness gate failed; refusing to burn OOS: " + "; ".join(failures)
        )
    return audit
