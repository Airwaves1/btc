from __future__ import annotations

import pandas as pd

from src.indicators.ta import average_volume, bollinger_bands, ema, rsi


def generate_event_combo_signals(frame: pd.DataFrame) -> pd.DataFrame:
    frame["bb_mid"], frame["bb_upper"], frame["bb_lower"] = bollinger_bands(
        frame["close"],
        period=20,
        std_dev=2.0,
    )
    frame["volume_ma_20"] = average_volume(frame["volume"], 20)

    volume_filter = frame["volume"] > frame["volume_ma_20"] * 1.1
    bullish_reentry = (
        (frame["low"].shift(1) < frame["bb_lower"].shift(1))
        & (frame["close"] > frame["bb_lower"])
        & (frame["close"] > frame["close"].shift(1))
        & (frame["close"] > frame["open"])
    )
    bearish_reentry = (
        (frame["high"].shift(1) > frame["bb_upper"].shift(1))
        & (frame["close"] < frame["bb_upper"])
        & (frame["close"] < frame["close"].shift(1))
        & (frame["close"] < frame["open"])
    )

    frame["signal"] = 0
    frame.loc[bullish_reentry & volume_filter, "signal"] = 1
    frame.loc[bearish_reentry & volume_filter, "signal"] = -1
    frame["signal_name"] = frame["signal"].map({1: "long", -1: "short", 0: "flat"})
    return frame


def _resample_ohlcv(frame: pd.DataFrame, interval: str) -> pd.DataFrame:
    indexed = frame.sort_values("open_time").set_index("open_time")
    resampled = indexed.resample(interval).agg(
        {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
            "quote_asset_volume": "sum",
            "number_of_trades": "sum",
            "taker_buy_base_asset_volume": "sum",
            "taker_buy_quote_asset_volume": "sum",
        }
    )
    resampled = resampled.dropna(subset=["open", "high", "low", "close"]).reset_index()

    if interval != "1h":
        raise ValueError(f"Unsupported resample interval: {interval}")

    resampled["close_time"] = resampled["open_time"] + pd.Timedelta(hours=1) - pd.Timedelta(milliseconds=1)
    resampled["ignore"] = 0
    return resampled[
        [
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
    ]


def _build_hourly_regime_frame(frame: pd.DataFrame) -> pd.DataFrame:
    hourly = _resample_ohlcv(frame, "1h")
    hourly["htf_ema_20"] = ema(hourly["close"], 20)
    hourly["htf_ema_slope"] = hourly["htf_ema_20"].diff()
    hourly["htf_rsi_14"] = rsi(hourly["close"], 14)
    hourly["htf_bb_mid"], hourly["htf_bb_upper"], hourly["htf_bb_lower"] = bollinger_bands(
        hourly["close"],
        period=20,
        std_dev=2.0,
    )
    hourly["htf_band_width_pct"] = (hourly["htf_bb_upper"] - hourly["htf_bb_lower"]) / hourly["htf_bb_mid"] * 100
    hourly["htf_band_width_ma_10"] = hourly["htf_band_width_pct"].rolling(10).mean()
    hourly["htf_trend_extension_pct"] = (hourly["close"] - hourly["htf_ema_20"]).abs() / hourly["close"] * 100
    hourly["htf_expansion_veto"] = (
        (hourly["htf_band_width_pct"] > hourly["htf_band_width_ma_10"] * 1.25)
        & (hourly["htf_trend_extension_pct"] > 1.2)
    )

    bullish_state = (
        (hourly["close"] > hourly["htf_ema_20"])
        & (hourly["htf_ema_slope"] > 0)
        & hourly["htf_rsi_14"].between(45, 70)
    )
    bearish_state = (
        (hourly["close"] < hourly["htf_ema_20"])
        & (hourly["htf_ema_slope"] < 0)
        & hourly["htf_rsi_14"].between(30, 55)
    )

    hourly["htf_regime_signal"] = 0
    hourly.loc[bullish_state, "htf_regime_signal"] = 1
    hourly.loc[bearish_state, "htf_regime_signal"] = -1
    hourly.loc[hourly["htf_expansion_veto"], "htf_regime_signal"] = 0
    return hourly[
        [
            "close_time",
            "htf_ema_20",
            "htf_ema_slope",
            "htf_rsi_14",
            "htf_band_width_pct",
            "htf_band_width_ma_10",
            "htf_trend_extension_pct",
            "htf_expansion_veto",
            "htf_regime_signal",
        ]
    ]


def add_event_combo_1h_context(frame: pd.DataFrame, signal_frame: pd.DataFrame) -> pd.DataFrame:
    hourly_regime = _build_hourly_regime_frame(frame)
    merged = pd.merge_asof(
        signal_frame.sort_values("close_time"),
        hourly_regime.sort_values("close_time"),
        on="close_time",
        direction="backward",
    )
    merged["htf_ema_gap_pct"] = (merged["close"] - merged["htf_ema_20"]) / merged["close"] * 100
    merged["htf_band_width_ratio"] = merged["htf_band_width_pct"] / merged["htf_band_width_ma_10"]
    merged["htf_expansion_veto_int"] = merged["htf_expansion_veto"].eq(True).astype(int)
    return merged


def generate_event_combo_1h_regime_signals(frame: pd.DataFrame) -> pd.DataFrame:
    base = generate_event_combo_signals(frame.copy())
    hourly_regime = _build_hourly_regime_frame(frame)
    merged = pd.merge_asof(
        base.sort_values("close_time"),
        hourly_regime.sort_values("close_time"),
        on="close_time",
        direction="backward",
    )

    merged["base_signal"] = merged["signal"]
    aligned_signal = merged["base_signal"] == merged["htf_regime_signal"]
    expansion_veto = merged["htf_expansion_veto"].eq(True)
    missing_regime = merged["htf_regime_signal"].isna()
    merged.loc[~aligned_signal | expansion_veto | missing_regime, "signal"] = 0
    merged["signal_name"] = merged["signal"].map({1: "long", -1: "short", 0: "flat"})
    return merged