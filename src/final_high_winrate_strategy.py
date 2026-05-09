from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from src.backtesting.evaluator import _build_settlement_frame, _max_consecutive_losses, load_market_data
from src.backtesting.ml_meta_filter import _label_signals, _walk_forward_score_all, build_event_combo_feature_frame

DATA_DIR = Path("data/raw_1y")
SYMBOL = "BTCUSDT"
INTERVAL = "5m"
EXPIRY_MINUTES = 10
MIN_TRAIN_SAMPLES = 80
MODEL_TYPE = "hgb"

LOSS_CAP = 1
PAPER_WINS_TO_RESUME = 1
MIN_PAPER_TRADES = 1
NORMAL_SCORE_THRESHOLD = 0.0


def summarize(trades: pd.DataFrame) -> dict[str, object]:
    if trades.empty:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "win_rate_pct": 0.0,
            "avg_signed_return_pct": 0.0,
            "max_consecutive_losses": 0,
        }

    wins = int((trades["result"] == "win").sum())
    losses = int((trades["result"] == "loss").sum())
    draws = int((trades["result"] == "draw").sum())
    decided = wins + losses
    return {
        "total_trades": len(trades),
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate_pct": round((wins / decided * 100) if decided else 0.0, 2),
        "avg_signed_return_pct": round(float(trades["signed_return_pct"].mean()), 4),
        "max_consecutive_losses": _max_consecutive_losses(trades),
    }


def build_scored_trades(data_dir: Path = DATA_DIR) -> pd.DataFrame:
    market_frame = load_market_data(data_dir / f"{SYMBOL}_{INTERVAL}.csv")
    minute_frame = load_market_data(data_dir / f"{SYMBOL}_1m.csv")
    settlement_frame = _build_settlement_frame(minute_frame)
    feature_frame, feature_columns = build_event_combo_feature_frame(
        market_frame,
        include_htf_context=True,
        minute_order_flow_frame=minute_frame,
    )
    labeled = _label_signals(feature_frame, settlement_frame, EXPIRY_MINUTES, feature_columns=feature_columns)
    scored = _walk_forward_score_all(
        labeled_signals=labeled,
        min_train_samples=MIN_TRAIN_SAMPLES,
        model_type=MODEL_TYPE,
        feature_columns=feature_columns,
        use_streak_weights=False,
    )
    scored["bad_expansion_score"] = scored["htf_band_width_ratio"] * scored["htf_trend_extension_pct"]
    return scored.sort_values("entry_time").reset_index(drop=True)


def simulate_paper_recovery(
    scored: pd.DataFrame,
    loss_cap: int = LOSS_CAP,
    paper_wins_to_resume: int = PAPER_WINS_TO_RESUME,
    min_paper_trades: int = MIN_PAPER_TRADES,
    normal_score_threshold: float = NORMAL_SCORE_THRESHOLD,
) -> tuple[pd.DataFrame, dict[str, int]]:
    rows: list[dict[str, Any]] = []
    live_loss_streak = 0
    paper_trades = 0
    paper_wins = 0
    paused = False
    skipped_paused = 0
    skipped_threshold = 0
    pause_count = 0

    for trade in scored.to_dict("records"):
        if paused:
            paper_trades += 1
            if trade["result"] == "win":
                paper_wins += 1
            else:
                paper_wins = 0

            skipped_paused += 1
            if paper_trades >= min_paper_trades and paper_wins >= paper_wins_to_resume:
                paused = False
                live_loss_streak = 0
                paper_trades = 0
                paper_wins = 0
            continue

        if float(trade["ml_score"]) < normal_score_threshold:
            skipped_threshold += 1
            continue

        rows.append(trade)
        if trade["result"] == "loss":
            live_loss_streak += 1
            if live_loss_streak >= loss_cap:
                paused = True
                pause_count += 1
        else:
            live_loss_streak = 0

    return pd.DataFrame(rows), {
        "skipped_paused": skipped_paused,
        "skipped_threshold": skipped_threshold,
        "pause_count": pause_count,
    }


def run_final_strategy(data_dir: Path = DATA_DIR) -> tuple[pd.DataFrame, dict[str, object]]:
    scored = build_scored_trades(data_dir)
    trades, stats = simulate_paper_recovery(scored)
    summary = summarize(trades)
    summary.update(
        {
            "loss_cap": LOSS_CAP,
            "paper_wins_to_resume": PAPER_WINS_TO_RESUME,
            "min_paper_trades": MIN_PAPER_TRADES,
            "normal_score_threshold": NORMAL_SCORE_THRESHOLD,
            "input_trades": len(scored),
            "skipped_paused": stats["skipped_paused"],
            "skipped_threshold": stats["skipped_threshold"],
            "pause_count": stats["pause_count"],
            "target_met": int(
                summary["total_trades"] >= 3000
                and summary["max_consecutive_losses"] <= 3
                and summary["win_rate_pct"] >= 60.0
            ),
        }
    )
    return trades, summary