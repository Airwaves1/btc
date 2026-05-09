from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Iterable
from zipfile import ZipFile

import httpx
import pandas as pd

BINANCE_VISION_BASE_URL = "https://data.binance.vision/data/futures/um/daily/klines"
KLINE_COLUMNS = [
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
    "ignore",
]


def _archive_url(symbol: str, interval: str, trading_day: date) -> str:
    file_name = f"{symbol}-{interval}-{trading_day.isoformat()}.zip"
    return f"{BINANCE_VISION_BASE_URL}/{symbol}/{interval}/{file_name}"


def _fetch_daily_archive(
    client: httpx.Client,
    symbol: str,
    interval: str,
    trading_day: date,
) -> pd.DataFrame:
    url = _archive_url(symbol, interval, trading_day)
    response: httpx.Response | None = None

    for attempt in range(3):
        try:
            response = client.get(url)
            break
        except (httpx.ReadTimeout, httpx.ConnectTimeout):
            if attempt == 2:
                raise

    if response is None:
        raise RuntimeError(f"Failed to download archive: {url}")

    if response.status_code == 404:
        return pd.DataFrame(columns=KLINE_COLUMNS)

    response.raise_for_status()
    with ZipFile(BytesIO(response.content)) as archive:
        archive_members = archive.namelist()
        if not archive_members:
            return pd.DataFrame(columns=KLINE_COLUMNS)

        with archive.open(archive_members[0]) as csv_file:
            frame = pd.read_csv(csv_file, header=None)

    frame = frame.iloc[:, : len(KLINE_COLUMNS)]
    frame.columns = KLINE_COLUMNS[: frame.shape[1]]
    for missing_column in KLINE_COLUMNS[frame.shape[1] :]:
        frame[missing_column] = None
    return frame[KLINE_COLUMNS]


def fetch_klines(symbol: str, interval: str, days: int) -> pd.DataFrame:
    utc_now = datetime.now(timezone.utc)
    latest_complete_day = utc_now.date() - timedelta(days=1)
    requested_days = [latest_complete_day - timedelta(days=offset) for offset in range(days - 1, -1, -1)]

    frames: list[pd.DataFrame] = []
    timeout = httpx.Timeout(connect=30.0, read=90.0, write=30.0, pool=30.0)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        for trading_day in requested_days:
            day_frame = _fetch_daily_archive(client, symbol, interval, trading_day)
            if not day_frame.empty:
                frames.append(day_frame)

    if not frames:
        return pd.DataFrame(columns=KLINE_COLUMNS)

    frame = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["open_time"]).sort_values("open_time")

    numeric_columns = [
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "close_time",
        "quote_asset_volume",
        "taker_buy_base_asset_volume",
        "taker_buy_quote_asset_volume",
    ]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")

    frame["number_of_trades"] = pd.to_numeric(frame["number_of_trades"], errors="coerce")
    frame = frame.dropna(subset=["open_time", "close_time", "open", "high", "low", "close", "volume"])
    frame["open_time"] = pd.to_datetime(frame["open_time"], unit="ms", utc=True)
    frame["close_time"] = pd.to_datetime(frame["close_time"], unit="ms", utc=True)
    return frame


def download_interval(
    symbol: str,
    interval: str,
    days: int,
    output_dir: Path,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    frame = fetch_klines(symbol=symbol, interval=interval, days=days)
    if frame.empty:
        raise ValueError(f"No kline data returned for {symbol} {interval}")

    output_file = output_dir / f"{symbol}_{interval}.csv"
    frame.to_csv(output_file, index=False)
    print(f"saved {interval}: {output_file}")
    return output_file


def download_multiple_intervals(
    symbol: str,
    intervals: Iterable[str],
    days: int,
    output_dir: Path,
) -> list[Path]:
    files: list[Path] = []
    for interval in intervals:
        files.append(download_interval(symbol, interval, days, output_dir))
    return files