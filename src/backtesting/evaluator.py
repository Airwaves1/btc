from __future__ import annotations

from pathlib import Path

import pandas as pd


def load_market_data(csv_path: Path) -> pd.DataFrame:
    frame = pd.read_csv(csv_path)
    frame["open_time"] = pd.to_datetime(frame["open_time"], utc=True)
    frame["close_time"] = pd.to_datetime(frame["close_time"], utc=True)
    return frame


def _build_settlement_frame(frame: pd.DataFrame) -> pd.DataFrame:
    settlement = frame[["close_time", "close"]].copy()
    settlement = settlement.rename(columns={"close_time": "settlement_time", "close": "settlement_price"})
    settlement = settlement.sort_values("settlement_time").reset_index(drop=True)
    return settlement


def build_trade_log(
    signal_frame: pd.DataFrame,
    settlement_frame: pd.DataFrame,
    expiry_minutes: int,
) -> pd.DataFrame:
    signal_rows = signal_frame.index[signal_frame["signal"] != 0]
    trade_records: list[dict[str, object]] = []
    settlement_times = settlement_frame["settlement_time"]

    for entry_index in signal_rows:
        entry_time = signal_frame.at[entry_index, "close_time"]
        expiry_time = entry_time + pd.Timedelta(minutes=expiry_minutes)
        settlement_index = settlement_times.searchsorted(expiry_time, side="left")
        if settlement_index >= len(settlement_frame):
            continue

        signal = int(signal_frame.at[entry_index, "signal"])
        entry_price = float(signal_frame.at[entry_index, "close"])
        settlement_price = float(settlement_frame.at[settlement_index, "settlement_price"])
        raw_return_pct = (settlement_price - entry_price) / entry_price * 100
        signed_return_pct = raw_return_pct if signal == 1 else -raw_return_pct

        trade_records.append(
            {
                "entry_index": int(entry_index),
                "entry_time": entry_time,
                "expiry_minutes": expiry_minutes,
                "expiry_time": expiry_time,
                "settlement_index": int(settlement_index),
                "settlement_time": settlement_frame.at[settlement_index, "settlement_time"],
                "side": "long" if signal == 1 else "short",
                "entry_price": entry_price,
                "settlement_price": settlement_price,
                "raw_return_pct": raw_return_pct,
                "signed_return_pct": signed_return_pct,
                "result": "win" if signed_return_pct > 0 else "loss" if signed_return_pct < 0 else "draw",
            }
        )

    return pd.DataFrame(trade_records)


def apply_trade_management(
    trades: pd.DataFrame,
    allow_overlap: bool,
    cooldown_after_losses: int | None,
    cooldown_minutes: int,
) -> pd.DataFrame:
    managed_trades, _ = apply_trade_management_with_stats(
        trades=trades,
        allow_overlap=allow_overlap,
        cooldown_after_losses=cooldown_after_losses,
        cooldown_minutes=cooldown_minutes,
    )
    return managed_trades


def apply_trade_management_with_stats(
    trades: pd.DataFrame,
    allow_overlap: bool,
    cooldown_after_losses: int | None,
    cooldown_minutes: int,
) -> tuple[pd.DataFrame, dict[str, object]]:
    if trades.empty:
        return trades, {
            "input_trades": 0,
            "managed_trades": 0,
            "skipped_cooldown": 0,
            "skipped_overlap": 0,
            "retained_trade_pct": 0.0,
        }

    managed_rows: list[dict[str, object]] = []
    next_entry_time: pd.Timestamp | None = None
    cooldown_until: pd.Timestamp | None = None
    consecutive_losses = 0
    skipped_cooldown = 0
    skipped_overlap = 0

    for trade in trades.to_dict("records"):
        entry_time = pd.Timestamp(trade["entry_time"])
        settlement_time = pd.Timestamp(trade["settlement_time"])

        if cooldown_until is not None and entry_time < cooldown_until:
            skipped_cooldown += 1
            continue

        if not allow_overlap and next_entry_time is not None and entry_time <= next_entry_time:
            skipped_overlap += 1
            continue

        managed_rows.append(trade)
        next_entry_time = settlement_time if not allow_overlap else next_entry_time

        if trade["result"] == "loss":
            consecutive_losses += 1
        else:
            consecutive_losses = 0

        if cooldown_after_losses is not None and consecutive_losses >= cooldown_after_losses:
            cooldown_until = settlement_time + pd.Timedelta(minutes=cooldown_minutes)
            consecutive_losses = 0
        else:
            cooldown_until = None

    managed_trades = pd.DataFrame(managed_rows)
    stats = {
        "input_trades": len(trades),
        "managed_trades": len(managed_trades),
        "skipped_cooldown": skipped_cooldown,
        "skipped_overlap": skipped_overlap,
        "retained_trade_pct": round((len(managed_trades) / len(trades) * 100) if len(trades) else 0.0, 2),
    }
    return managed_trades, stats


def _max_consecutive_losses(trades: pd.DataFrame) -> int:
    max_losses = 0
    current_losses = 0
    for result in trades["result"]:
        if result == "loss":
            current_losses += 1
            max_losses = max(max_losses, current_losses)
        else:
            current_losses = 0
    return max_losses


def summarize_trades(
    trades: pd.DataFrame,
    strategy_name: str,
    symbol: str,
    interval: str,
    expiry_minutes: int,
) -> dict[str, object]:
    if trades.empty:
        return {
            "strategy": strategy_name,
            "symbol": symbol,
            "interval": interval,
            "expiry_minutes": expiry_minutes,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "win_rate_pct": 0.0,
            "avg_signed_return_pct": 0.0,
            "cumulative_signed_return_pct": 0.0,
            "long_trades": 0,
            "short_trades": 0,
            "max_consecutive_losses": 0,
        }

    wins = int((trades["result"] == "win").sum())
    losses = int((trades["result"] == "loss").sum())
    draws = int((trades["result"] == "draw").sum())
    decided_trades = wins + losses

    return {
        "strategy": strategy_name,
        "symbol": symbol,
        "interval": interval,
        "expiry_minutes": expiry_minutes,
        "total_trades": len(trades),
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate_pct": round((wins / decided_trades * 100) if decided_trades else 0.0, 2),
        "avg_signed_return_pct": round(float(trades["signed_return_pct"].mean()), 4),
        "cumulative_signed_return_pct": round(float(trades["signed_return_pct"].sum()), 4),
        "long_trades": int((trades["side"] == "long").sum()),
        "short_trades": int((trades["side"] == "short").sum()),
        "max_consecutive_losses": _max_consecutive_losses(trades),
    }


def _extract_symbol_interval(csv_path: Path) -> tuple[str, str]:
    symbol, interval = csv_path.stem.rsplit("_", maxsplit=1)
    return symbol, interval

