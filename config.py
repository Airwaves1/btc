from __future__ import annotations

from pathlib import Path

# Trading/data identity
SYMBOL = "BTCUSDT"
DATA_DIR = Path("data/raw_1y")

# Runtime mode. Keep this as "paper" until a reviewed order adapter is implemented.
MODE = "paper"

# Realtime polling and kline windows
POLL_SECONDS = 5
CYCLES = 0  # 0 means run forever
LIMIT_1M = 1500
LIMIT_5M = 500
ALLOW_OVERLAP = False
CANDLE_FINALIZATION_SECONDS = 2
MARKET_KLINE_SOURCE = "spot_ui"

# Logs
LOG_DIR = Path("logs/live_event_monitor")
LOG_ERROR_TRACEBACKS = False

# Binance futures public market-data endpoints. If your network blocks Binance,
# configure HTTPS_PROXY/HTTP_PROXY in the shell or replace this list with an accessible endpoint.
BASE_URLS = [
    "https://fapi.binance.com",
    "https://fapi1.binance.com",
    "https://fapi2.binance.com",
    "https://fapi3.binance.com",
    "https://fapi4.binance.com",
]

# Optional proxy environment variables for this process only. Leave as None if your shell already sets them.
HTTP_PROXY = "http://127.0.0.1:10808"
HTTPS_PROXY = "http://127.0.0.1:10808"