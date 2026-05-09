from __future__ import annotations

import argparse
import os
import sys
import warnings
from pathlib import Path

os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(os.cpu_count() or 1))
warnings.filterwarnings(
    "ignore",
    message="Could not find the number of physical cores.*",
    category=UserWarning,
    module="joblib.externals.loky.backend.context",
)

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.data.binance_downloader import download_multiple_intervals
from src.final_high_winrate_strategy import run_final_strategy
from src.live_event_monitor import load_config, run_monitor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BTCUSDT final event-contract strategy tools.")
    parser.add_argument("--config", default="config.py", help="Config file used by the default live monitor")
    subparsers = parser.add_subparsers(dest="command")

    download_parser = subparsers.add_parser("download", help="Download BTCUSDT klines")
    download_parser.add_argument("--symbol", default="BTCUSDT")
    download_parser.add_argument("--days", type=int, default=3)
    download_parser.add_argument(
        "--intervals",
        nargs="+",
        default=["1m", "3m", "5m"],
        choices=["1m", "3m", "5m", "30m", "1h"],
    )
    download_parser.add_argument("--output-dir", default="data/raw")

    final_parser = subparsers.add_parser("final-backtest", help="Run the settled high-winrate strategy")
    final_parser.add_argument("--data-dir", default="data/raw_1y")
    final_parser.add_argument("--output-dir", default="data/final_high_winrate_strategy")

    all_parser = subparsers.add_parser("all", help="Download klines and run the final strategy")
    all_parser.add_argument("--symbol", default="BTCUSDT")
    all_parser.add_argument("--days", type=int, default=3)
    all_parser.add_argument(
        "--intervals",
        nargs="+",
        default=["1m", "3m", "5m"],
        choices=["1m", "3m", "5m", "30m", "1h"],
    )
    all_parser.add_argument("--raw-dir", default="data/raw_1y")
    all_parser.add_argument("--output-dir", default="data/final_high_winrate_strategy")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        run_monitor(load_config(Path(args.config)))
        return

    if args.command == "download":
        download_multiple_intervals(
            symbol=args.symbol,
            intervals=args.intervals,
            days=args.days,
            output_dir=Path(args.output_dir),
        )
        return

    if args.command == "final-backtest":
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        trades, summary = run_final_strategy(Path(args.data_dir))
        trades.to_csv(output_dir / "BTCUSDT_5m_10m_final_high_winrate_trades.csv", index=False)
        import pandas as pd

        pd.DataFrame([summary]).to_csv(output_dir / "summary.csv", index=False)
        print(pd.DataFrame([summary]).to_string(index=False))
        return

    if args.command == "all":
        download_multiple_intervals(
            symbol=args.symbol,
            intervals=args.intervals,
            days=args.days,
            output_dir=Path(args.raw_dir),
        )
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        trades, summary = run_final_strategy(Path(args.raw_dir))
        import pandas as pd

        trades.to_csv(output_dir / "BTCUSDT_5m_10m_final_high_winrate_trades.csv", index=False)
        pd.DataFrame([summary]).to_csv(output_dir / "summary.csv", index=False)
        print(pd.DataFrame([summary]).to_string(index=False))
        return

    parser.error("Unsupported command")


if __name__ == "__main__":
    main()