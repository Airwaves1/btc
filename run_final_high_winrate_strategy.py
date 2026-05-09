from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.final_high_winrate_strategy import run_final_strategy

OUTPUT_DIR = Path("data/final_high_winrate_strategy")


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    trades, summary = run_final_strategy()

    trades_file = OUTPUT_DIR / "BTCUSDT_5m_10m_final_high_winrate_trades.csv"
    summary_file = OUTPUT_DIR / "summary.csv"
    trades.to_csv(trades_file, index=False)
    pd.DataFrame([summary]).to_csv(summary_file, index=False)

    print(pd.DataFrame([summary]).to_string(index=False))
    print(f"saved trades: {trades_file}")
    print(f"saved summary: {summary_file}")


if __name__ == "__main__":
    main()