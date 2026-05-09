from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import logging
import os
import time
import warnings
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(os.cpu_count() or 1))
warnings.filterwarnings(
    "ignore",
    message="Could not find the number of physical cores.*",
    category=UserWarning,
    module="joblib.externals.loky.backend.context",
)

import httpx
import pandas as pd

from src.backtesting.evaluator import _build_settlement_frame, load_market_data
from src.backtesting.ml_meta_filter import _build_model, _label_signals, build_event_combo_feature_frame
from src.data.binance_downloader import KLINE_COLUMNS
from src.final_high_winrate_strategy import (
    DATA_DIR,
    EXPIRY_MINUTES,
    INTERVAL,
    MIN_TRAIN_SAMPLES,
    MODEL_TYPE,
    SYMBOL,
)

DEFAULT_FUTURES_BASE_URLS = [
    "https://fapi.binance.com",
    "https://fapi1.binance.com",
    "https://fapi2.binance.com",
    "https://fapi3.binance.com",
    "https://fapi4.binance.com",
]

SPOT_BASE_URL = "https://api.binance.com"

BEIJING_TZ = ZoneInfo("Asia/Shanghai")


@dataclass
class MonitorConfig:
    symbol: str = SYMBOL
    data_dir: Path = DATA_DIR
    log_dir: Path = Path("logs/live_event_monitor")
    mode: str = "paper"
    poll_seconds: int = 30
    cycles: int = 0
    limit_1m: int = 1500
    limit_5m: int = 500
    base_urls: list[str] | None = None
    allow_overlap: bool = False
    candle_finalization_seconds: int = 2
    market_kline_source: str = "spot_ui"
    http_proxy: str | None = None
    https_proxy: str | None = None
    log_error_tracebacks: bool = False


def load_config(config_path: Path) -> MonitorConfig:
    spec = importlib.util.spec_from_file_location("btc_live_config", config_path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Cannot load config file: {config_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return MonitorConfig(
        symbol=getattr(module, "SYMBOL", SYMBOL),
        data_dir=Path(getattr(module, "DATA_DIR", DATA_DIR)),
        log_dir=Path(getattr(module, "LOG_DIR", "logs/live_event_monitor")),
        mode=getattr(module, "MODE", "paper"),
        poll_seconds=int(getattr(module, "POLL_SECONDS", 30)),
        cycles=int(getattr(module, "CYCLES", 0)),
        limit_1m=int(getattr(module, "LIMIT_1M", 1500)),
        limit_5m=int(getattr(module, "LIMIT_5M", 500)),
        base_urls=list(getattr(module, "BASE_URLS", DEFAULT_FUTURES_BASE_URLS)),
        allow_overlap=bool(getattr(module, "ALLOW_OVERLAP", False)),
        candle_finalization_seconds=int(getattr(module, "CANDLE_FINALIZATION_SECONDS", 2)),
        market_kline_source=str(getattr(module, "MARKET_KLINE_SOURCE", "spot_ui")),
        http_proxy=getattr(module, "HTTP_PROXY", None),
        https_proxy=getattr(module, "HTTPS_PROXY", None),
        log_error_tracebacks=bool(getattr(module, "LOG_ERROR_TRACEBACKS", False)),
    )


@dataclass(frozen=True)
class MarketSourceSpec:
    source: str
    kline_base_urls: list[str]
    kline_endpoint_path: str
    kline_symbol_param: str
    price_base_urls: list[str]
    price_endpoint_path: str
    price_symbol_param: str
    price_field: str


def get_market_source_spec(source: str, futures_base_urls: list[str]) -> MarketSourceSpec:
    normalized = source.strip().lower()
    if normalized == "spot_ui":
        return MarketSourceSpec(
            source="spot_ui",
            kline_base_urls=[SPOT_BASE_URL],
            kline_endpoint_path="/api/v3/uiKlines",
            kline_symbol_param="symbol",
            price_base_urls=[SPOT_BASE_URL],
            price_endpoint_path="/api/v3/ticker/price",
            price_symbol_param="symbol",
            price_field="price",
        )
    if normalized == "spot":
        return MarketSourceSpec(
            source="spot",
            kline_base_urls=[SPOT_BASE_URL],
            kline_endpoint_path="/api/v3/klines",
            kline_symbol_param="symbol",
            price_base_urls=[SPOT_BASE_URL],
            price_endpoint_path="/api/v3/ticker/price",
            price_symbol_param="symbol",
            price_field="price",
        )
    if normalized == "futures_last_trade":
        return MarketSourceSpec(
            source="futures_last_trade",
            kline_base_urls=futures_base_urls,
            kline_endpoint_path="/fapi/v1/klines",
            kline_symbol_param="symbol",
            price_base_urls=futures_base_urls,
            price_endpoint_path="/fapi/v1/ticker/price",
            price_symbol_param="symbol",
            price_field="price",
        )
    raise ValueError(f"Unsupported market_kline_source: {source}")


@dataclass
class MonitorState:
    status: str = "ACTIVE"
    account_loss_streak: int = 0
    paper_win_streak: int = 0
    paper_trades_seen: int = 0
    last_signal_close_time: str | None = None
    last_evaluated_close_time: str | None = None


@dataclass
class EventPosition:
    position_id: str
    entry_time: str
    expiry_time: str
    side: str
    entry_price: float
    mode: str
    ml_score: float
    signal_close_time: str


def utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def beijing_now_text() -> str:
    return datetime.now(BEIJING_TZ).isoformat()


def to_beijing_text(value: str | pd.Timestamp) -> str:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    return timestamp.tz_convert(BEIJING_TZ).isoformat()


def to_beijing_display_text(value: str | pd.Timestamp) -> str:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    return timestamp.tz_convert(BEIJING_TZ).strftime("%m-%d %H:%M:%S")


def add_beijing_time_fields(payload: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    for field in fields:
        if payload.get(field) is not None:
            payload[f"{field}_bj"] = to_beijing_text(payload[field])
    return payload


def format_log_block(title: str, fields: list[tuple[str, Any]]) -> str:
    lines = [title]
    for key, value in fields:
        lines.append(f"  - {key}: {value}")
    return "\n".join(lines)


def bool_to_cn(value: bool | None) -> str:
    if value is None:
        return "未知"
    return "满足" if value else "不满足"


def side_to_cn(side: str) -> str:
    return {"long": "做多", "short": "做空", "flat": "观望"}.get(side, side)


def decision_to_cn(decision: str) -> str:
    return {
        "candidate": "进入候选信号",
        "missing_features": "基础信号出现，但特征不完整",
        "no_signal": "不做",
    }.get(decision, decision)


def status_to_cn(status: str) -> str:
    return {"ACTIVE": "可交易", "PAUSED": "暂停恢复中"}.get(status, status)


def build_kline_rule_diagnostics(feature_frame: pd.DataFrame, row_index: int) -> dict[str, Any]:
    current = feature_frame.iloc[row_index]
    previous = feature_frame.iloc[row_index - 1] if row_index > 0 else None
    volume_threshold = None
    volume_filter = None
    if previous is not None and pd.notna(current.get("volume_ma_20")):
        volume_threshold = float(current["volume_ma_20"]) * 1.1
        volume_filter = bool(float(current["volume"]) > volume_threshold)

    checks = {
        "volume_filter": volume_filter,
        "long_prev_low_break_lower": bool(previous is not None and previous["low"] < previous["bb_lower"]),
        "long_close_back_above_lower": bool(pd.notna(current["bb_lower"]) and current["close"] > current["bb_lower"]),
        "long_close_gt_prev_close": bool(previous is not None and current["close"] > previous["close"]),
        "long_close_gt_open": bool(current["close"] > current["open"]),
        "short_prev_high_break_upper": bool(previous is not None and previous["high"] > previous["bb_upper"]),
        "short_close_back_below_upper": bool(pd.notna(current["bb_upper"]) and current["close"] < current["bb_upper"]),
        "short_close_lt_prev_close": bool(previous is not None and current["close"] < previous["close"]),
        "short_close_lt_open": bool(current["close"] < current["open"]),
    }

    long_failed = []
    if not checks["long_prev_low_break_lower"]:
        long_failed.append("前一根最低价没有跌破布林下轨")
    if not checks["long_close_back_above_lower"]:
        long_failed.append("当前收盘价没有回到布林下轨上方")
    if not checks["long_close_gt_prev_close"]:
        long_failed.append("当前收盘价没有高于前一根收盘价")
    if not checks["long_close_gt_open"]:
        long_failed.append("当前K线不是阳线")
    if not checks["volume_filter"]:
        long_failed.append("成交量没有达到放量阈值")

    short_failed = []
    if not checks["short_prev_high_break_upper"]:
        short_failed.append("前一根最高价没有突破布林上轨")
    if not checks["short_close_back_below_upper"]:
        short_failed.append("当前收盘价没有回到布林上轨下方")
    if not checks["short_close_lt_prev_close"]:
        short_failed.append("当前收盘价没有低于前一根收盘价")
    if not checks["short_close_lt_open"]:
        short_failed.append("当前K线不是阴线")
    if not checks["volume_filter"]:
        short_failed.append("成交量没有达到放量阈值")

    return {
        "volume_threshold": round(volume_threshold, 6) if volume_threshold is not None else None,
        **checks,
        "long_failed_reasons_cn": "；".join(long_failed) if long_failed else "全部满足",
        "short_failed_reasons_cn": "；".join(short_failed) if short_failed else "全部满足",
    }


def setup_run_dir(base_dir: Path) -> Path:
    run_dir = base_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_dir


class BeijingLogFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        timestamp = datetime.fromtimestamp(record.created, BEIJING_TZ)
        if datefmt:
            return timestamp.strftime(datefmt)
        return f"{timestamp:%Y-%m-%d %H:%M:%S},{int(record.msecs):03d}+08:00"


def setup_logger(run_dir: Path) -> logging.Logger:
    logger = logging.getLogger("live_event_monitor")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    formatter = BeijingLogFormatter("%(asctime)s %(levelname)s %(message)s")

    file_handler = logging.FileHandler(run_dir / "runner.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def configure_loky_cpu_detection() -> None:
    try:
        from joblib.externals.loky.backend import context as loky_context

        if getattr(loky_context, "physical_cores_cache", None) is None:
            loky_context.physical_cores_cache = os.cpu_count() or 1
    except Exception:
        return


def proxy_for_logs(proxy_url: str | None) -> str:
    if not proxy_url:
        return "none"
    return proxy_url.split("@", maxsplit=1)[-1]


def build_http_client(config: MonitorConfig, timeout: httpx.Timeout) -> httpx.Client:
    proxy_url = config.https_proxy or config.http_proxy
    if proxy_url:
        return httpx.Client(timeout=timeout, proxy=proxy_url, trust_env=False)
    return httpx.Client(timeout=timeout, trust_env=True)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")


def append_text_block(path: Path, title: str, fields: list[tuple[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(format_log_block(title, fields) + "\n\n")


def write_state(path: Path, state: MonitorState, positions: list[EventPosition]) -> None:
    payload = {
        "updated_at": utc_now_text(),
        "updated_at_bj": beijing_now_text(),
        "state": asdict(state),
        "open_positions": [asdict(position) for position in positions],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def append_csv(path: Path, row: dict[str, Any], fieldnames: list[str]) -> None:
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if not exists:
            writer.writeheader()
        writer.writerow({field: row.get(field) for field in fieldnames})


def normalize_kline_frame(rows: list[list[Any]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=KLINE_COLUMNS[: len(rows[0])] if rows else KLINE_COLUMNS)
    for column in KLINE_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame = frame[KLINE_COLUMNS]

    numeric_columns = [
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "close_time",
        "quote_asset_volume",
        "number_of_trades",
        "taker_buy_base_asset_volume",
        "taker_buy_quote_asset_volume",
    ]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open_time", "close_time", "open", "high", "low", "close", "volume"])
    frame["open_time"] = pd.to_datetime(frame["open_time"], unit="ms", utc=True)
    frame["close_time"] = pd.to_datetime(frame["close_time"], unit="ms", utc=True)
    return frame.sort_values("open_time").reset_index(drop=True)


def fetch_recent_klines(
    client: httpx.Client,
    base_urls: list[str],
    symbol: str,
    interval: str,
    limit: int,
    endpoint_path: str = "/fapi/v1/klines",
    symbol_param: str = "symbol",
) -> pd.DataFrame:
    errors: list[str] = []
    payload: list[list[Any]] | None = None
    for base_url in base_urls:
        try:
            response = client.get(
                f"{base_url.rstrip('/')}{endpoint_path}",
                params={symbol_param: symbol, "interval": interval, "limit": limit},
            )
            response.raise_for_status()
            payload = response.json()
            break
        except Exception as error:
            errors.append(f"{base_url}: {error}")

    if payload is None:
        raise RuntimeError("All Binance futures kline endpoints failed: " + " | ".join(errors))

    frame = normalize_kline_frame(payload)
    now = pd.Timestamp.now(tz="UTC")
    return frame[frame["close_time"] <= now].reset_index(drop=True)


def fetch_reference_kline_row(
    client: httpx.Client,
    base_urls: list[str],
    symbol: str,
    close_time: pd.Timestamp,
    source: str,
) -> dict[str, Any] | None:
    endpoint_map: dict[str, tuple[list[str], str, str]] = {
        "spot_ui": ([SPOT_BASE_URL], "/api/v3/uiKlines", "symbol"),
        "spot": ([SPOT_BASE_URL], "/api/v3/klines", "symbol"),
        "mark": (base_urls, "/fapi/v1/markPriceKlines", "symbol"),
        "index": (base_urls, "/fapi/v1/indexPriceKlines", "pair"),
    }
    source_spec = endpoint_map.get(source)
    if source_spec is None:
        return None
    reference_base_urls, endpoint_path, symbol_param = source_spec

    frame = fetch_recent_klines(
        client,
        reference_base_urls,
        symbol,
        "5m",
        limit=4,
        endpoint_path=endpoint_path,
        symbol_param=symbol_param,
    )
    matched = frame[frame["close_time"] == close_time]
    if matched.empty:
        return None

    row = matched.iloc[-1]
    return {
        f"{source}_open": float(row["open"]),
        f"{source}_high": float(row["high"]),
        f"{source}_low": float(row["low"]),
        f"{source}_close": float(row["close"]),
    }


def merge_kline_frames(existing_frame: pd.DataFrame | None, incoming_frame: pd.DataFrame, max_rows: int) -> pd.DataFrame:
    if existing_frame is None or existing_frame.empty:
        return incoming_frame.tail(max_rows).reset_index(drop=True)
    if incoming_frame.empty:
        return existing_frame.tail(max_rows).reset_index(drop=True)

    merged = (
        pd.concat([existing_frame, incoming_frame], ignore_index=True)
        .drop_duplicates(subset=["open_time"], keep="last")
        .sort_values("open_time")
    )
    return merged.tail(max_rows).reset_index(drop=True)


def refresh_market_frame(
    client: httpx.Client,
    base_urls: list[str],
    symbol: str,
    interval: str,
    existing_frame: pd.DataFrame | None,
    history_limit: int,
    refresh_limit: int,
    endpoint_path: str = "/fapi/v1/klines",
    symbol_param: str = "symbol",
) -> pd.DataFrame:
    fetch_limit = history_limit if existing_frame is None else min(history_limit, refresh_limit)
    incoming_frame = fetch_recent_klines(
        client,
        base_urls,
        symbol,
        interval,
        fetch_limit,
        endpoint_path=endpoint_path,
        symbol_param=symbol_param,
    )
    return merge_kline_frames(existing_frame, incoming_frame, history_limit)


def fetch_latest_market_price(client: httpx.Client, base_urls: list[str], symbol: str, endpoint_path: str, symbol_param: str, price_field: str) -> float | None:
    errors: list[str] = []
    for base_url in base_urls:
        try:
            response = client.get(
                f"{base_url.rstrip('/')}{endpoint_path}",
                params={symbol_param: symbol},
            )
            response.raise_for_status()
            payload = response.json()
            return float(payload[price_field])
        except Exception as error:
            errors.append(f"{base_url}: {error}")

    if errors:
        return None
    return None


def train_live_model(data_dir: Path) -> tuple[Any, list[str]]:
    market_frame = load_market_data(data_dir / f"{SYMBOL}_{INTERVAL}.csv")
    minute_frame = load_market_data(data_dir / f"{SYMBOL}_1m.csv")
    settlement_frame = _build_settlement_frame(minute_frame)
    feature_frame, feature_columns = build_event_combo_feature_frame(
        market_frame,
        include_htf_context=True,
        minute_order_flow_frame=minute_frame,
    )
    labeled = _label_signals(feature_frame, settlement_frame, EXPIRY_MINUTES, feature_columns=feature_columns)
    train = labeled.dropna(subset=feature_columns).iloc[MIN_TRAIN_SAMPLES:]
    if train.empty or train["target"].nunique() < 2:
        raise RuntimeError("Not enough historical labeled signals to train live model")

    model = _build_model(MODEL_TYPE)
    model.fit(train[feature_columns], train["target"])
    return model, feature_columns


def latest_signal(
    frame_5m: pd.DataFrame,
    frame_1m: pd.DataFrame,
    model: Any,
    feature_columns: list[str],
    min_signal_close_time: pd.Timestamp,
    detected_at: pd.Timestamp,
    detected_market_price: float | None,
    candle_finalization_seconds: int,
) -> dict[str, Any] | None:
    feature_frame, _ = build_event_combo_feature_frame(
        frame_5m,
        include_htf_context=True,
        minute_order_flow_frame=frame_1m,
    )
    finalization_cutoff = detected_at - pd.Timedelta(seconds=candle_finalization_seconds)
    signal_frame = feature_frame[feature_frame["signal"] != 0].dropna(subset=feature_columns)
    signal_frame = signal_frame[signal_frame["close_time"] >= min_signal_close_time]
    signal_frame = signal_frame[signal_frame["close_time"] <= finalization_cutoff]
    if signal_frame.empty:
        return None

    row = signal_frame.iloc[-1]
    signal_close_time = pd.Timestamp(row["close_time"])
    signal_delay_seconds = max((detected_at - signal_close_time).total_seconds(), 0.0)
    side = "long" if int(row["signal"]) == 1 else "short"
    entry_price = float(row["close"])
    detected_price_gap_bps: float | None = None
    execution_slippage_bps: float | None = None
    if detected_market_price is not None and entry_price != 0:
        detected_price_gap_bps = (detected_market_price - entry_price) / entry_price * 10000
        execution_slippage_bps = detected_price_gap_bps if side == "long" else -detected_price_gap_bps
    score = float(model.predict_proba(row[feature_columns].to_frame().T)[0][1])
    return add_beijing_time_fields(
        {
        "detected_at": detected_at.isoformat(),
        "signal_close_time": signal_close_time.isoformat(),
        "entry_time": signal_close_time.isoformat(),
        "expiry_time": (signal_close_time + pd.Timedelta(minutes=EXPIRY_MINUTES)).isoformat(),
        "side": side,
        "entry_price": entry_price,
        "detected_market_price": detected_market_price,
        "detected_price_gap_bps": round(detected_price_gap_bps, 3) if detected_price_gap_bps is not None else None,
        "execution_slippage_bps": round(execution_slippage_bps, 3) if execution_slippage_bps is not None else None,
        "ml_score": score,
        "signal_delay_seconds": round(signal_delay_seconds, 3),
        },
        ["detected_at", "signal_close_time", "entry_time", "expiry_time"],
    )


def latest_kline_evaluation(
    frame_5m: pd.DataFrame,
    frame_1m: pd.DataFrame,
    model: Any,
    feature_columns: list[str],
    min_signal_close_time: pd.Timestamp,
    detected_at: pd.Timestamp,
    detected_market_price: float | None,
    candle_finalization_seconds: int,
) -> dict[str, Any] | None:
    feature_frame, _ = build_event_combo_feature_frame(
        frame_5m,
        include_htf_context=True,
        minute_order_flow_frame=frame_1m,
    )
    finalization_cutoff = detected_at - pd.Timedelta(seconds=candle_finalization_seconds)
    evaluation_frame = feature_frame[feature_frame["close_time"] >= min_signal_close_time]
    evaluation_frame = evaluation_frame[evaluation_frame["close_time"] <= finalization_cutoff]
    if evaluation_frame.empty:
        return None

    row = evaluation_frame.iloc[-1]
    row_index = feature_frame.index.get_loc(row.name)
    signal_close_time = pd.Timestamp(row["close_time"])
    entry_price = float(row["close"])
    signal_delay_seconds = max((detected_at - signal_close_time).total_seconds(), 0.0)
    base_signal = int(row["signal"])
    side = "long" if base_signal == 1 else "short" if base_signal == -1 else "flat"
    feature_ready = bool(pd.notna(row[feature_columns]).all())
    decision = "candidate" if base_signal != 0 and feature_ready else "missing_features" if base_signal != 0 else "no_signal"
    diagnostics = build_kline_rule_diagnostics(feature_frame, row_index)
    conclusion_cn = "做多" if base_signal == 1 and feature_ready else "做空" if base_signal == -1 and feature_ready else "不做"
    analysis_summary_cn = (
        f"结论：{conclusion_cn}。"
        if decision == "candidate"
        else f"结论：{conclusion_cn}。做多未过：{diagnostics['long_failed_reasons_cn']}。做空未过：{diagnostics['short_failed_reasons_cn']}。"
    )

    detected_price_gap_bps: float | None = None
    execution_slippage_bps: float | None = None
    if detected_market_price is not None and entry_price != 0:
        detected_price_gap_bps = (detected_market_price - entry_price) / entry_price * 10000
        if side == "long":
            execution_slippage_bps = detected_price_gap_bps
        elif side == "short":
            execution_slippage_bps = -detected_price_gap_bps

    ml_score: float | None = None
    if decision == "candidate":
        ml_score = float(model.predict_proba(row[feature_columns].to_frame().T)[0][1])

    return add_beijing_time_fields(
        {
            "timestamp": utc_now_text(),
            "timestamp_bj": beijing_now_text(),
            "event": "kline_evaluation",
            "event_cn": "K线评估",
            "detected_at": detected_at.isoformat(),
            "close_time": signal_close_time.isoformat(),
            "open_time": pd.Timestamp(row["open_time"]).isoformat(),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": entry_price,
            "volume": float(row["volume"]),
            "base_signal": base_signal,
            "side": side,
            "side_cn": side_to_cn(side),
            "decision": decision,
            "decision_cn": decision_to_cn(decision),
            "conclusion_cn": conclusion_cn,
            "analysis_summary_cn": analysis_summary_cn,
            "feature_ready": feature_ready,
            "feature_ready_cn": "完整" if feature_ready else "不完整",
            "volume_threshold": diagnostics["volume_threshold"],
            "volume_filter": diagnostics["volume_filter"],
            "volume_filter_cn": bool_to_cn(diagnostics["volume_filter"]),
            "long_prev_low_break_lower": diagnostics["long_prev_low_break_lower"],
            "long_close_back_above_lower": diagnostics["long_close_back_above_lower"],
            "long_close_gt_prev_close": diagnostics["long_close_gt_prev_close"],
            "long_close_gt_open": diagnostics["long_close_gt_open"],
            "short_prev_high_break_upper": diagnostics["short_prev_high_break_upper"],
            "short_close_back_below_upper": diagnostics["short_close_back_below_upper"],
            "short_close_lt_prev_close": diagnostics["short_close_lt_prev_close"],
            "short_close_lt_open": diagnostics["short_close_lt_open"],
            "long_failed_reasons_cn": diagnostics["long_failed_reasons_cn"],
            "short_failed_reasons_cn": diagnostics["short_failed_reasons_cn"],
            "detected_market_price": detected_market_price,
            "detected_price_gap_bps": round(detected_price_gap_bps, 3) if detected_price_gap_bps is not None else None,
            "execution_slippage_bps": round(execution_slippage_bps, 3) if execution_slippage_bps is not None else None,
            "signal_delay_seconds": round(signal_delay_seconds, 3),
            "ml_score": ml_score,
            "detected_at_display_bj": to_beijing_display_text(detected_at),
            "close_time_display_bj": to_beijing_display_text(signal_close_time),
            "open_time_display_bj": to_beijing_display_text(pd.Timestamp(row["open_time"])),
        },
        ["detected_at", "close_time", "open_time"],
    )


def settlement_price(frame_1m: pd.DataFrame, expiry_time: str) -> tuple[str, float] | None:
    expiry = pd.Timestamp(expiry_time)
    eligible = frame_1m[frame_1m["close_time"] >= expiry]
    if eligible.empty:
        return None
    row = eligible.iloc[0]
    return pd.Timestamp(row["close_time"]).isoformat(), float(row["close"])


def settle_position(
    position: EventPosition,
    close_time: str,
    close_price: float,
    state: MonitorState,
) -> dict[str, Any]:
    settlement_delay_seconds = max((pd.Timestamp(close_time) - pd.Timestamp(position.expiry_time)).total_seconds(), 0.0)
    raw_return_pct = (close_price - position.entry_price) / position.entry_price * 100
    signed_return_pct = raw_return_pct if position.side == "long" else -raw_return_pct
    result = "win" if signed_return_pct > 0 else "loss" if signed_return_pct < 0 else "draw"

    if position.mode == "account":
        if result == "loss":
            state.account_loss_streak += 1
            state.status = "PAUSED"
            state.paper_win_streak = 0
            state.paper_trades_seen = 0
        else:
            state.account_loss_streak = 0
    else:
        state.paper_trades_seen += 1
        if result == "win":
            state.paper_win_streak += 1
        else:
            state.paper_win_streak = 0
        if state.paper_trades_seen >= 1 and state.paper_win_streak >= 1:
            state.status = "ACTIVE"
            state.paper_trades_seen = 0
            state.paper_win_streak = 0

    return add_beijing_time_fields(
        {
        "timestamp": utc_now_text(),
        "timestamp_bj": beijing_now_text(),
        "event": "settlement",
        "event_cn": "结算结果",
        "position_id": position.position_id,
        "mode": position.mode,
        "mode_cn": "实盘跟踪" if position.mode == "account" else "纸面恢复",
        "side": position.side,
        "side_cn": side_to_cn(position.side),
        "entry_time": position.entry_time,
        "expiry_time": position.expiry_time,
        "settlement_time": close_time,
        "entry_price": position.entry_price,
        "settlement_price": close_price,
        "settlement_delay_seconds": round(settlement_delay_seconds, 3),
        "raw_return_pct": raw_return_pct,
        "signed_return_pct": signed_return_pct,
        "result": result,
        "result_cn": {"win": "赢", "loss": "亏", "draw": "平"}.get(result, result),
        "status_cn": status_to_cn(state.status),
        "state_after": asdict(state),
        "entry_time_display_bj": to_beijing_display_text(position.entry_time),
        "expiry_time_display_bj": to_beijing_display_text(position.expiry_time),
        "settlement_time_display_bj": to_beijing_display_text(close_time),
        },
        ["entry_time", "expiry_time", "settlement_time"],
    )


def run_monitor(config: MonitorConfig) -> None:
    if config.http_proxy:
        os.environ["HTTP_PROXY"] = config.http_proxy
    if config.https_proxy:
        os.environ["HTTPS_PROXY"] = config.https_proxy
    os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(os.cpu_count() or 1))
    configure_loky_cpu_detection()

    run_dir = setup_run_dir(config.log_dir)
    logger = setup_logger(run_dir)
    events_file = run_dir / "events.jsonl"
    state_file = run_dir / "state.json"
    signals_file = run_dir / "signals.csv"
    settlements_file = run_dir / "settlements.csv"
    evaluations_file = run_dir / "kline_evaluations.csv"
    evaluations_log_file = run_dir / "kline_evaluations.log"

    if config.mode == "live":
        raise RuntimeError(
            "Live order placement is intentionally disabled. Run --mode paper first and add a reviewed Binance event-order adapter before real money."
        )

    logger.info("运行目录=%s", run_dir)
    logger.info("开始训练模型 数据目录=%s", config.data_dir)
    model, feature_columns = train_live_model(config.data_dir)
    logger.info(
        format_log_block(
            "模型就绪",
            [
                ("模型类型", MODEL_TYPE),
                ("特征数量", len(feature_columns)),
            ],
        )
    )
    base_urls = config.base_urls or DEFAULT_FUTURES_BASE_URLS
    logger.info(
        format_log_block(
            "运行配置",
            [
                ("合约接口列表", ",".join(base_urls)),
                ("主K线源", config.market_kline_source),
                ("HTTP代理", proxy_for_logs(config.http_proxy)),
                ("HTTPS代理", proxy_for_logs(config.https_proxy)),
                ("显式客户端代理", proxy_for_logs(config.https_proxy or config.http_proxy)),
                ("模式", config.mode),
                ("轮询秒数", config.poll_seconds),
                ("运行轮次", config.cycles),
                ("允许重叠持仓", config.allow_overlap),
                ("K线最终确认秒数", config.candle_finalization_seconds),
            ],
        )
    )
    market_source_spec = get_market_source_spec(config.market_kline_source, base_urls)

    state = MonitorState()
    open_positions: list[EventPosition] = []
    cycles = 0
    last_error_message: str | None = None
    frame_1m_cache: pd.DataFrame | None = None
    frame_5m_cache: pd.DataFrame | None = None
    min_signal_close_time = pd.Timestamp.now(tz="UTC")
    logger.info(
        format_log_block(
            "启动信号门槛",
            [
                ("最早收盘时间UTC", min_signal_close_time.isoformat()),
                ("最早收盘时间北京时间", to_beijing_display_text(min_signal_close_time)),
            ],
        )
    )
    timeout = httpx.Timeout(connect=15.0, read=30.0, write=15.0, pool=15.0)

    with build_http_client(config, timeout) as client:
        while config.cycles == 0 or cycles < config.cycles:
            cycles += 1
            try:
                cycle_started_at = time.perf_counter()
                market_fetch_started_at = time.perf_counter()
                frame_1m_cache = refresh_market_frame(
                    client,
                    market_source_spec.kline_base_urls,
                    config.symbol,
                    "1m",
                    frame_1m_cache,
                    config.limit_1m,
                    refresh_limit=6,
                    endpoint_path=market_source_spec.kline_endpoint_path,
                    symbol_param=market_source_spec.kline_symbol_param,
                )
                frame_5m_cache = refresh_market_frame(
                    client,
                    market_source_spec.kline_base_urls,
                    config.symbol,
                    "5m",
                    frame_5m_cache,
                    config.limit_5m,
                    refresh_limit=3,
                    endpoint_path=market_source_spec.kline_endpoint_path,
                    symbol_param=market_source_spec.kline_symbol_param,
                )
                market_fetch_ms = round((time.perf_counter() - market_fetch_started_at) * 1000, 3)
                frame_1m = frame_1m_cache
                frame_5m = frame_5m_cache
                detected_at = pd.Timestamp.now(tz="UTC")
                price_fetch_started_at = time.perf_counter()
                detected_market_price = fetch_latest_market_price(
                    client,
                    market_source_spec.price_base_urls,
                    config.symbol,
                    market_source_spec.price_endpoint_path,
                    market_source_spec.price_symbol_param,
                    market_source_spec.price_field,
                )
                price_fetch_ms = round((time.perf_counter() - price_fetch_started_at) * 1000, 3)
                if last_error_message is not None:
                    logger.info("行情接口已恢复")
                    append_jsonl(events_file, {"timestamp": utc_now_text(), "event": "market_data_recovered"})
                    last_error_message = None
                latest_1m_close = frame_1m.iloc[-1]["close_time"] if not frame_1m.empty else None
                latest_5m_close = frame_5m.iloc[-1]["close_time"] if not frame_5m.empty else None
                append_jsonl(
                    events_file,
                    {
                        "timestamp": utc_now_text(),
                        "timestamp_bj": beijing_now_text(),
                        "event": "heartbeat",
                        "event_cn": "心跳",
                        "cycle": cycles,
                        "status": state.status,
                        "status_cn": status_to_cn(state.status),
                        "open_positions": len(open_positions),
                        "latest_1m_close": latest_1m_close.isoformat() if latest_1m_close is not None else None,
                        "latest_1m_close_bj": to_beijing_text(latest_1m_close) if latest_1m_close is not None else None,
                        "latest_1m_close_display_bj": to_beijing_display_text(latest_1m_close) if latest_1m_close is not None else None,
                        "latest_5m_close": latest_5m_close.isoformat() if latest_5m_close is not None else None,
                        "latest_5m_close_bj": to_beijing_text(latest_5m_close) if latest_5m_close is not None else None,
                        "latest_5m_close_display_bj": to_beijing_display_text(latest_5m_close) if latest_5m_close is not None else None,
                        "latest_1m_close_lag_seconds": round(max((detected_at - latest_1m_close).total_seconds(), 0.0), 3) if latest_1m_close is not None else None,
                        "latest_5m_close_lag_seconds": round(max((detected_at - latest_5m_close).total_seconds(), 0.0), 3) if latest_5m_close is not None else None,
                        "detected_market_price": detected_market_price,
                        "market_fetch_ms": market_fetch_ms,
                        "price_fetch_ms": price_fetch_ms,
                    },
                )

                remaining_positions: list[EventPosition] = []
                for position in open_positions:
                    settlement = settlement_price(frame_1m, position.expiry_time)
                    if settlement is None:
                        remaining_positions.append(position)
                        continue

                    settlement_time, close_price = settlement
                    settlement_row = settle_position(position, settlement_time, close_price, state)
                    append_jsonl(events_file, settlement_row)
                    append_csv(
                        settlements_file,
                        settlement_row,
                        [
                            "timestamp",
                            "timestamp_bj",
                            "position_id",
                            "mode",
                            "side",
                            "entry_time",
                            "entry_time_bj",
                            "expiry_time",
                            "expiry_time_bj",
                            "settlement_time",
                            "settlement_time_bj",
                            "entry_price",
                            "settlement_price",
                            "settlement_delay_seconds",
                            "signed_return_pct",
                            "result",
                        ],
                    )
                    logger.info(
                        format_log_block(
                            "结算结果",
                            [
                                ("持仓ID", position.position_id),
                                ("执行模式", position.mode),
                                ("方向", side_to_cn(position.side)),
                                ("入场时间", to_beijing_display_text(settlement_row["entry_time"])),
                                ("到期时间", to_beijing_display_text(settlement_row["expiry_time"])),
                                ("结算时间", to_beijing_display_text(settlement_row["settlement_time"])),
                                ("入场价", position.entry_price),
                                ("结算价", settlement_row["settlement_price"]),
                                ("结算延迟秒", settlement_row["settlement_delay_seconds"]),
                                ("方向收益率%", round(float(settlement_row["signed_return_pct"]), 6)),
                                ("结果", {"win": "赢", "loss": "亏", "draw": "平"}.get(settlement_row["result"], settlement_row["result"])),
                                ("账户连亏", state.account_loss_streak),
                                ("当前状态", status_to_cn(state.status)),
                            ],
                        )
                    )
                open_positions = remaining_positions

                evaluation = latest_kline_evaluation(
                    frame_5m,
                    frame_1m,
                    model,
                    feature_columns,
                    min_signal_close_time,
                    detected_at,
                    detected_market_price,
                    config.candle_finalization_seconds,
                )
                if evaluation is not None and evaluation["close_time"] != state.last_evaluated_close_time:
                    evaluation["price_source"] = market_source_spec.source
                    if market_source_spec.source == "spot_ui":
                        evaluation.update({
                            "spot_ui_open": evaluation["open"],
                            "spot_ui_high": evaluation["high"],
                            "spot_ui_low": evaluation["low"],
                            "spot_ui_close": evaluation["close"],
                        })
                    if market_source_spec.source == "spot":
                        evaluation.update({
                            "spot_open": evaluation["open"],
                            "spot_high": evaluation["high"],
                            "spot_low": evaluation["low"],
                            "spot_close": evaluation["close"],
                        })
                    for source in ("spot_ui", "spot", "mark", "index"):
                        if source == market_source_spec.source:
                            continue
                        reference_row = fetch_reference_kline_row(
                            client,
                            base_urls,
                            config.symbol,
                            pd.Timestamp(evaluation["close_time"]),
                            source,
                        )
                        if reference_row is not None:
                            evaluation.update(reference_row)
                    state.last_evaluated_close_time = evaluation["close_time"]
                    append_jsonl(events_file, evaluation)
                    append_text_block(
                        evaluations_log_file,
                        "K线评估",
                        [
                            ("检测时间", evaluation["detected_at_display_bj"]),
                            ("开盘时间", evaluation["open_time_display_bj"]),
                            ("收盘时间", evaluation["close_time_display_bj"]),
                            ("主源", evaluation["price_source"]),
                            ("开", evaluation["open"]),
                            ("高", evaluation["high"]),
                            ("低", evaluation["low"]),
                            ("收", evaluation["close"]),
                            ("量", round(float(evaluation["volume"]), 6)),
                            ("结论", evaluation["conclusion_cn"]),
                            ("决策", evaluation["decision_cn"]),
                            ("方向", evaluation["side_cn"]),
                            ("特征状态", evaluation["feature_ready_cn"]),
                            ("分析摘要", evaluation["analysis_summary_cn"]),
                            ("放量阈值", evaluation["volume_threshold"]),
                            ("放量条件", evaluation["volume_filter_cn"]),
                            ("做多失败原因", evaluation["long_failed_reasons_cn"]),
                            ("做空失败原因", evaluation["short_failed_reasons_cn"]),
                            ("多头-前一根下破下轨", bool_to_cn(evaluation["long_prev_low_break_lower"])),
                            ("多头-收盘回到下轨上方", bool_to_cn(evaluation["long_close_back_above_lower"])),
                            ("多头-收盘高于前收", bool_to_cn(evaluation["long_close_gt_prev_close"])),
                            ("多头-K线收阳", bool_to_cn(evaluation["long_close_gt_open"])),
                            ("空头-前一根突破上轨", bool_to_cn(evaluation["short_prev_high_break_upper"])),
                            ("空头-收盘回到上轨下方", bool_to_cn(evaluation["short_close_back_below_upper"])),
                            ("空头-收盘低于前收", bool_to_cn(evaluation["short_close_lt_prev_close"])),
                            ("空头-K线收阴", bool_to_cn(evaluation["short_close_lt_open"])),
                            ("现货展示开", evaluation.get("spot_ui_open", evaluation["open"] if evaluation["price_source"] == "spot_ui" else None)),
                            ("现货展示高", evaluation.get("spot_ui_high", evaluation["high"] if evaluation["price_source"] == "spot_ui" else None)),
                            ("现货展示低", evaluation.get("spot_ui_low", evaluation["low"] if evaluation["price_source"] == "spot_ui" else None)),
                            ("现货展示收", evaluation.get("spot_ui_close", evaluation["close"] if evaluation["price_source"] == "spot_ui" else None)),
                            ("现货成交开", evaluation.get("spot_open", evaluation["open"] if evaluation["price_source"] == "spot" else None)),
                            ("现货成交高", evaluation.get("spot_high", evaluation["high"] if evaluation["price_source"] == "spot" else None)),
                            ("现货成交低", evaluation.get("spot_low", evaluation["low"] if evaluation["price_source"] == "spot" else None)),
                            ("现货成交收", evaluation.get("spot_close", evaluation["close"] if evaluation["price_source"] == "spot" else None)),
                            ("标记价开", evaluation.get("mark_open")),
                            ("标记价高", evaluation.get("mark_high")),
                            ("标记价低", evaluation.get("mark_low")),
                            ("标记价收", evaluation.get("mark_close")),
                            ("指数价开", evaluation.get("index_open")),
                            ("指数价高", evaluation.get("index_high")),
                            ("指数价低", evaluation.get("index_low")),
                            ("指数价收", evaluation.get("index_close")),
                            ("检测时市场价", evaluation["detected_market_price"]),
                            ("检测价差bps", evaluation["detected_price_gap_bps"]),
                            ("执行滑点bps", evaluation["execution_slippage_bps"]),
                            ("信号延迟秒", evaluation["signal_delay_seconds"]),
                            ("ML分数", round(float(evaluation["ml_score"]), 6) if evaluation["ml_score"] is not None else None),
                        ],
                    )
                    append_csv(
                        evaluations_file,
                        evaluation,
                        [
                            "timestamp",
                            "timestamp_bj",
                            "detected_at",
                            "detected_at_bj",
                            "open_time",
                            "open_time_bj",
                            "close_time",
                            "close_time_bj",
                            "open",
                            "high",
                            "low",
                            "close",
                            "volume",
                            "price_source",
                            "base_signal",
                            "side_cn",
                            "side",
                            "decision_cn",
                            "decision",
                            "conclusion_cn",
                            "analysis_summary_cn",
                            "feature_ready",
                            "feature_ready_cn",
                            "volume_threshold",
                            "volume_filter",
                            "volume_filter_cn",
                            "long_prev_low_break_lower",
                            "long_close_back_above_lower",
                            "long_close_gt_prev_close",
                            "long_close_gt_open",
                            "short_prev_high_break_upper",
                            "short_close_back_below_upper",
                            "short_close_lt_prev_close",
                            "short_close_lt_open",
                            "long_failed_reasons_cn",
                            "short_failed_reasons_cn",
                            "spot_ui_open",
                            "spot_ui_high",
                            "spot_ui_low",
                            "spot_ui_close",
                            "spot_open",
                            "spot_high",
                            "spot_low",
                            "spot_close",
                            "mark_open",
                            "mark_high",
                            "mark_low",
                            "mark_close",
                            "index_open",
                            "index_high",
                            "index_low",
                            "index_close",
                            "detected_market_price",
                            "detected_price_gap_bps",
                            "execution_slippage_bps",
                            "signal_delay_seconds",
                            "ml_score",
                        ],
                    )

                signal = latest_signal(
                    frame_5m,
                    frame_1m,
                    model,
                    feature_columns,
                    min_signal_close_time,
                    detected_at,
                    detected_market_price,
                    config.candle_finalization_seconds,
                )
                if signal is not None and signal["signal_close_time"] != state.last_signal_close_time:
                    state.last_signal_close_time = signal["signal_close_time"]
                    has_overlap = bool(open_positions)
                    mode = "paper" if state.status == "PAUSED" else "account"
                    action = "skip_overlap" if has_overlap and not config.allow_overlap else "track"

                    signal_row = {
                        "timestamp": utc_now_text(),
                        "timestamp_bj": beijing_now_text(),
                        "event": "signal",
                        "event_cn": "信号跟踪",
                        "action": action,
                        "action_cn": {"track": "开始跟踪", "skip_overlap": "已有持仓，跳过"}.get(action, action),
                        "execution_mode": mode,
                        "execution_mode_cn": "实盘跟踪" if mode == "account" else "纸面恢复",
                        **signal,
                        "status_cn": status_to_cn(state.status),
                        "detected_at_display_bj": to_beijing_display_text(signal["detected_at"]),
                        "signal_close_time_display_bj": to_beijing_display_text(signal["signal_close_time"]),
                        "entry_time_display_bj": to_beijing_display_text(signal["entry_time"]),
                        "expiry_time_display_bj": to_beijing_display_text(signal["expiry_time"]),
                        "state_before": asdict(state),
                    }
                    append_jsonl(events_file, signal_row)
                    append_csv(
                        signals_file,
                        signal_row,
                        [
                            "timestamp",
                            "timestamp_bj",
                            "action",
                            "execution_mode",
                            "detected_at",
                            "detected_at_bj",
                            "signal_close_time",
                            "signal_close_time_bj",
                            "entry_time",
                            "entry_time_bj",
                            "expiry_time",
                            "expiry_time_bj",
                            "side",
                            "entry_price",
                            "detected_market_price",
                            "detected_price_gap_bps",
                            "execution_slippage_bps",
                            "signal_delay_seconds",
                            "ml_score",
                        ],
                    )
                    logger.info(
                        format_log_block(
                            "信号跟踪",
                            [
                                ("动作", signal_row["action_cn"]),
                                ("执行模式", signal_row["execution_mode_cn"]),
                                ("方向", side_to_cn(signal["side"])),
                                ("检测时间", signal_row["detected_at_display_bj"]),
                                ("信号收盘时间", signal_row["signal_close_time_display_bj"]),
                                ("入场价", signal["entry_price"]),
                                ("检测时市场价", signal["detected_market_price"]),
                                ("检测价差bps", signal["detected_price_gap_bps"]),
                                ("执行滑点bps", signal["execution_slippage_bps"]),
                                ("到期时间", signal_row["expiry_time_display_bj"]),
                                ("信号延迟秒", signal["signal_delay_seconds"]),
                                ("ML分数", round(float(signal["ml_score"]), 6)),
                                ("当前状态", status_to_cn(state.status)),
                            ],
                        )
                    )

                    if action == "track":
                        open_positions.append(
                            EventPosition(
                                position_id=f"{signal['signal_close_time']}_{mode}",
                                entry_time=signal["entry_time"],
                                expiry_time=signal["expiry_time"],
                                side=signal["side"],
                                entry_price=signal["entry_price"],
                                mode=mode,
                                ml_score=signal["ml_score"],
                                signal_close_time=signal["signal_close_time"],
                            )
                        )

                write_state(state_file, state, open_positions)
                cycle_duration_ms = round((time.perf_counter() - cycle_started_at) * 1000, 3)
                append_jsonl(
                    events_file,
                    {
                        "timestamp": utc_now_text(),
                        "timestamp_bj": beijing_now_text(),
                        "event": "cycle_metrics",
                        "cycle": cycles,
                        "market_fetch_ms": market_fetch_ms,
                        "price_fetch_ms": price_fetch_ms,
                        "cycle_duration_ms": cycle_duration_ms,
                    },
                )
            except Exception as error:
                error_message = str(error)
                if config.log_error_tracebacks:
                    logger.exception("cycle_failed error=%s", error_message)
                elif error_message != last_error_message:
                    logger.error("cycle_failed error=%s", error_message)
                else:
                    logger.warning("cycle_failed repeated_error=%s", type(error).__name__)
                last_error_message = error_message
                append_jsonl(
                    events_file,
                    {
                        "timestamp": utc_now_text(),
                        "event": "error",
                        "message": error_message,
                        "error_type": type(error).__name__,
                    },
                )

            if config.cycles == 0 or cycles < config.cycles:
                time.sleep(config.poll_seconds)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the BTC event-contract real-time paper monitor.")
    parser.add_argument("--config", default="config.py", help="Path to Python config file")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    run_monitor(load_config(Path(args.config)))


if __name__ == "__main__":
    main()