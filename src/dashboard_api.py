from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from src.live_event_monitor import (
    MonitorConfig,
    build_http_client,
    fetch_latest_market_price,
    fetch_recent_klines,
    get_market_source_spec,
    latest_kline_evaluation,
    latest_signal,
    load_config,
    to_beijing_display_text,
    train_live_model,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.py"
DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8787
CHART_INTERVALS = {"1m", "5m", "1h"}


def resolve_config_path() -> Path:
    configured_path = os.getenv("BTC_CONFIG_PATH")
    if configured_path:
        return Path(configured_path).resolve()
    return DEFAULT_CONFIG_PATH


@lru_cache(maxsize=1)
def get_monitor_config() -> MonitorConfig:
    return load_config(resolve_config_path())


@lru_cache(maxsize=1)
def get_live_model_bundle() -> tuple[Any, list[str]]:
    config = get_monitor_config()
    return train_live_model(config.data_dir)


def latest_run_dir(log_dir: Path) -> Path | None:
    run_dirs = [path for path in log_dir.iterdir() if path.is_dir()] if log_dir.exists() else []
    if not run_dirs:
        return None
    return sorted(run_dirs, key=lambda path: path.name, reverse=True)[0]


def load_csv_records(path: Path, limit: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    frame = pd.read_csv(path)
    if frame.empty:
        return []
    frame = frame.tail(limit).copy()
    frame = frame.where(pd.notna(frame), None)
    return frame.to_dict(orient="records")


def serialize_kline_frame(frame: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for _, row in frame.iterrows():
        records.append(
            {
                "openTime": pd.Timestamp(row["open_time"]).isoformat(),
                "openTimeBj": to_beijing_display_text(pd.Timestamp(row["open_time"])),
                "closeTime": pd.Timestamp(row["close_time"]).isoformat(),
                "closeTimeBj": to_beijing_display_text(pd.Timestamp(row["close_time"])),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            }
        )
    return records


def build_trade_markers(signals: list[dict[str, Any]], settlements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    markers: list[dict[str, Any]] = []
    for signal in signals:
        entry_time = signal.get("entry_time")
        side = signal.get("side")
        ml_score = signal.get("ml_score")
        if entry_time is None or side not in {"long", "short"}:
            continue
        score_text = f" ML {float(ml_score):.3f}" if ml_score is not None else ""
        markers.append(
            {
                "time": entry_time,
                "type": "signal",
                "side": side,
                "label": "做多" if side == "long" else "做空",
                "detail": f"入场{score_text}",
            }
        )
    for settlement in settlements:
        settlement_time = settlement.get("settlement_time")
        side = settlement.get("side")
        result = settlement.get("result")
        signed_return_pct = settlement.get("signed_return_pct")
        if settlement_time is None or side not in {"long", "short"}:
            continue
        pnl_text = ""
        if signed_return_pct is not None:
            pnl_text = f" {float(signed_return_pct) * 100:.2f}%"
        markers.append(
            {
                "time": settlement_time,
                "type": "settlement",
                "side": side,
                "label": "结算赢" if result == "win" else "结算输",
                "detail": f"{result}{pnl_text}",
            }
        )
    return markers


def fetch_live_frames(intervals: set[str], limit: int) -> tuple[dict[str, pd.DataFrame], float | None, str]:
    config = get_monitor_config()
    source_spec = get_market_source_spec(config.market_kline_source, config.base_urls)
    timeout = httpx.Timeout(10.0, connect=5.0)
    frames: dict[str, pd.DataFrame] = {}
    with build_http_client(config, timeout) as client:
        for interval in intervals:
            frames[interval] = fetch_recent_klines(
                client,
                source_spec.kline_base_urls,
                config.symbol,
                interval,
                limit=limit,
                endpoint_path=source_spec.kline_endpoint_path,
                symbol_param=source_spec.kline_symbol_param,
            )
        current_price = fetch_latest_market_price(
            client,
            source_spec.price_base_urls,
            config.symbol,
            source_spec.price_endpoint_path,
            source_spec.price_symbol_param,
            source_spec.price_field,
        )
    return frames, current_price, source_spec.source


def build_live_prediction_payload() -> dict[str, Any]:
    config = get_monitor_config()
    model, feature_columns = get_live_model_bundle()
    source_spec = get_market_source_spec(config.market_kline_source, config.base_urls)
    timeout = httpx.Timeout(10.0, connect=5.0)

    with build_http_client(config, timeout) as client:
        frame_1m = fetch_recent_klines(
            client,
            source_spec.kline_base_urls,
            config.symbol,
            "1m",
            limit=config.limit_1m,
            endpoint_path=source_spec.kline_endpoint_path,
            symbol_param=source_spec.kline_symbol_param,
        )
        frame_5m = fetch_recent_klines(
            client,
            source_spec.kline_base_urls,
            config.symbol,
            "5m",
            limit=config.limit_5m,
            endpoint_path=source_spec.kline_endpoint_path,
            symbol_param=source_spec.kline_symbol_param,
        )
        detected_at = pd.Timestamp.now(tz="UTC")
        current_price = fetch_latest_market_price(
            client,
            source_spec.price_base_urls,
            config.symbol,
            source_spec.price_endpoint_path,
            source_spec.price_symbol_param,
            source_spec.price_field,
        )

    min_signal_close_time = detected_at - pd.Timedelta(days=3)
    evaluation = latest_kline_evaluation(
        frame_5m,
        frame_1m,
        model,
        feature_columns,
        min_signal_close_time,
        detected_at,
        current_price,
        config.candle_finalization_seconds,
    )
    signal = latest_signal(
        frame_5m,
        frame_1m,
        model,
        feature_columns,
        min_signal_close_time,
        detected_at,
        current_price,
        config.candle_finalization_seconds,
    )
    if evaluation is None:
        raise HTTPException(status_code=503, detail="当前还没有可确认的最新K线评估")

    return {
        "symbol": config.symbol,
        "marketSource": source_spec.source,
        "currentPrice": current_price,
        "prediction": evaluation,
        "candidateSignal": signal,
    }


app = FastAPI(title="BTC Event Dashboard API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, Any]:
    config = get_monitor_config()
    run_dir = latest_run_dir(config.log_dir)
    return {
        "ok": True,
        "symbol": config.symbol,
        "configPath": str(resolve_config_path()),
        "latestRun": run_dir.name if run_dir is not None else None,
    }


@app.get("/api/dashboard/summary")
def dashboard_summary() -> dict[str, Any]:
    config = get_monitor_config()
    run_dir = latest_run_dir(config.log_dir)
    recent_signals = load_csv_records(run_dir / "signals.csv", 8) if run_dir is not None else []
    recent_settlements = load_csv_records(run_dir / "settlements.csv", 8) if run_dir is not None else []
    prediction = build_live_prediction_payload()
    return {
        "runId": run_dir.name if run_dir is not None else None,
        "recentSignals": recent_signals,
        "recentSettlements": recent_settlements,
        **prediction,
    }


@app.get("/api/market/klines")
def market_klines(
    interval: str = Query("5m", pattern="^(1m|5m|1h)$"),
    limit: int = Query(240, ge=30, le=1000),
) -> dict[str, Any]:
    if interval not in CHART_INTERVALS:
        raise HTTPException(status_code=400, detail="不支持的周期")

    config = get_monitor_config()
    run_dir = latest_run_dir(config.log_dir)
    signals = load_csv_records(run_dir / "signals.csv", 30) if run_dir is not None else []
    settlements = load_csv_records(run_dir / "settlements.csv", 30) if run_dir is not None else []

    try:
        frames, current_price, source_name = fetch_live_frames({interval}, limit)
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    return {
        "symbol": config.symbol,
        "interval": interval,
        "priceSource": source_name,
        "currentPrice": current_price,
        "items": serialize_kline_frame(frames[interval]),
        "markers": build_trade_markers(signals, settlements) if interval == "5m" else [],
    }


@app.get("/api/prediction/latest")
def prediction_latest() -> dict[str, Any]:
    return build_live_prediction_payload()