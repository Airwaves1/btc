from __future__ import annotations

from pathlib import Path

import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from src.backtesting.evaluator import (
    _build_settlement_frame,
    _extract_symbol_interval,
    _max_consecutive_losses,
    apply_trade_management,
    load_market_data,
)
from src.strategies.strategy_5_event_combo.signals import add_event_combo_1h_context, generate_event_combo_signals

FEATURE_COLUMNS = [
    "body_pct",
    "range_pct",
    "close_change_1",
    "close_change_3",
    "close_change_5",
    "volume_ratio",
    "band_width_pct",
    "distance_to_mid_pct",
    "distance_to_upper_pct",
    "distance_to_lower_pct",
    "taker_buy_ratio",
    "taker_buy_quote_ratio",
    "taker_imbalance",
    "taker_quote_imbalance",
    "avg_trade_size",
    "trade_count_ratio",
]

HTF_CONTEXT_FEATURE_COLUMNS = [
    "htf_ema_gap_pct",
    "htf_ema_slope",
    "htf_rsi_14",
    "htf_band_width_pct",
    "htf_band_width_ratio",
    "htf_trend_extension_pct",
    "htf_regime_signal",
    "htf_expansion_veto_int",
]

LTF_ORDER_FLOW_FEATURE_COLUMNS = [
    "ltf_taker_imbalance_5m",
    "ltf_taker_imbalance_10m",
    "ltf_taker_imbalance_15m",
    "ltf_quote_imbalance_5m",
    "ltf_last_1m_imbalance",
    "ltf_flow_acceleration_5m",
    "ltf_volume_ratio_5m",
    "ltf_trade_count_ratio_5m",
]

MODEL_CHOICES = ["logreg", "hgb", "random_forest"]

STREAK_WEIGHT_COLUMN = "sample_weight"
FREQUENCY_STREAK_VETO_COLUMN = "frequency_streak_veto"


def add_event_combo_features(signal_frame: pd.DataFrame) -> pd.DataFrame:
    enriched = signal_frame.copy()
    enriched["body_pct"] = (enriched["close"] - enriched["open"]) / enriched["close"] * 100
    enriched["range_pct"] = (enriched["high"] - enriched["low"]) / enriched["close"] * 100
    enriched["close_change_1"] = enriched["close"].pct_change(1) * 100
    enriched["close_change_3"] = enriched["close"].pct_change(3) * 100
    enriched["close_change_5"] = enriched["close"].pct_change(5) * 100
    enriched["volume_ratio"] = enriched["volume"] / enriched["volume_ma_20"]
    enriched["band_width_pct"] = (enriched["bb_upper"] - enriched["bb_lower"]) / enriched["bb_mid"] * 100
    enriched["distance_to_mid_pct"] = (enriched["close"] - enriched["bb_mid"]) / enriched["close"] * 100
    enriched["distance_to_upper_pct"] = (enriched["bb_upper"] - enriched["close"]) / enriched["close"] * 100
    enriched["distance_to_lower_pct"] = (enriched["close"] - enriched["bb_lower"]) / enriched["close"] * 100
    enriched["taker_buy_ratio"] = enriched["taker_buy_base_asset_volume"] / enriched["volume"].replace(0, pd.NA)
    enriched["taker_buy_quote_ratio"] = enriched["taker_buy_quote_asset_volume"] / enriched[
        "quote_asset_volume"
    ].replace(0, pd.NA)
    enriched["taker_imbalance"] = enriched["taker_buy_ratio"] * 2 - 1
    enriched["taker_quote_imbalance"] = enriched["taker_buy_quote_ratio"] * 2 - 1
    enriched["avg_trade_size"] = enriched["volume"] / enriched["number_of_trades"].replace(0, pd.NA)
    enriched["trade_count_ratio"] = enriched["number_of_trades"] / enriched["number_of_trades"].rolling(20).mean()
    return enriched


def _build_feature_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return add_event_combo_features(generate_event_combo_signals(frame.copy()))


def add_minute_order_flow_context(signal_frame: pd.DataFrame, minute_frame: pd.DataFrame) -> pd.DataFrame:
    enriched = signal_frame.copy().sort_values("close_time")
    minute = minute_frame.copy().sort_values("close_time")

    volume = minute["volume"].replace(0, pd.NA)
    quote_volume = minute["quote_asset_volume"].replace(0, pd.NA)
    taker_buy_base = minute["taker_buy_base_asset_volume"]
    taker_buy_quote = minute["taker_buy_quote_asset_volume"]
    signed_base_volume = taker_buy_base * 2 - minute["volume"]
    signed_quote_volume = taker_buy_quote * 2 - minute["quote_asset_volume"]

    flow = minute[["close_time"]].copy()
    flow["ltf_last_1m_imbalance"] = signed_base_volume / volume
    for window in [5, 10, 15]:
        rolling_volume = minute["volume"].rolling(window).sum().replace(0, pd.NA)
        flow[f"ltf_taker_imbalance_{window}m"] = signed_base_volume.rolling(window).sum() / rolling_volume

    flow["ltf_quote_imbalance_5m"] = signed_quote_volume.rolling(5).sum() / minute[
        "quote_asset_volume"
    ].rolling(5).sum().replace(0, pd.NA)
    recent_flow = signed_base_volume.rolling(2).sum() / minute["volume"].rolling(2).sum().replace(0, pd.NA)
    prior_flow = signed_base_volume.shift(2).rolling(3).sum() / minute["volume"].shift(2).rolling(3).sum().replace(0, pd.NA)
    flow["ltf_flow_acceleration_5m"] = recent_flow - prior_flow
    flow["ltf_volume_ratio_5m"] = minute["volume"].rolling(5).sum() / (
        minute["volume"].rolling(60).mean() * 5
    ).replace(0, pd.NA)
    flow["ltf_trade_count_ratio_5m"] = minute["number_of_trades"].rolling(5).sum() / (
        minute["number_of_trades"].rolling(60).mean() * 5
    ).replace(0, pd.NA)

    return pd.merge_asof(enriched, flow, on="close_time", direction="backward")


def build_event_combo_feature_frame(
    frame: pd.DataFrame,
    include_htf_context: bool = False,
    minute_order_flow_frame: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    feature_frame = add_event_combo_features(generate_event_combo_signals(frame.copy()))
    feature_columns = FEATURE_COLUMNS.copy()
    if include_htf_context:
        feature_frame = add_event_combo_1h_context(frame.copy(), feature_frame)
        feature_columns.extend(HTF_CONTEXT_FEATURE_COLUMNS)
    if minute_order_flow_frame is not None:
        feature_frame = add_minute_order_flow_context(feature_frame, minute_order_flow_frame)
        feature_columns.extend(LTF_ORDER_FLOW_FEATURE_COLUMNS)
    return feature_frame, feature_columns


def add_frequency_streak_veto_features(signal_frame: pd.DataFrame) -> pd.DataFrame:
    enriched = signal_frame.copy()
    enriched["bad_expansion_score"] = enriched["htf_band_width_ratio"] * enriched["htf_trend_extension_pct"]
    return enriched


def apply_frequency_streak_veto(
    trades: pd.DataFrame,
    bad_expansion_score_threshold: float = 1.6,
) -> pd.DataFrame:
    if trades.empty:
        return trades

    filtered = add_frequency_streak_veto_features(trades)
    filtered[FREQUENCY_STREAK_VETO_COLUMN] = filtered["bad_expansion_score"] >= bad_expansion_score_threshold
    return filtered[~filtered[FREQUENCY_STREAK_VETO_COLUMN]].reset_index(drop=True)


def _label_signals(
    signal_frame: pd.DataFrame,
    settlement_frame: pd.DataFrame,
    expiry_minutes: int,
    feature_columns: list[str] | None = None,
) -> pd.DataFrame:
    selected_feature_columns = feature_columns or FEATURE_COLUMNS
    settlement_times = settlement_frame["settlement_time"]
    signal_rows = signal_frame.index[signal_frame["signal"] != 0]
    rows: list[dict[str, object]] = []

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
        result = "win" if signed_return_pct > 0 else "loss" if signed_return_pct < 0 else "draw"

        row = {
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
            "result": result,
            "target": 1 if result == "win" else 0,
        }
        for feature in selected_feature_columns:
            row[feature] = signal_frame.at[entry_index, feature]
        rows.append(row)

    labeled = pd.DataFrame(rows)
    if labeled.empty:
        return labeled
    labeled = labeled.dropna(subset=selected_feature_columns)
    return labeled.reset_index(drop=True)


def add_streak_risk_weights(
    labeled_signals: pd.DataFrame,
    lookback_trades: int = 3,
    decay: float = 0.7,
    win_weight: float = 1.0,
    loss_weight: float = 1.6,
    loss_pressure_multiplier: float = 1.4,
    win_pressure_multiplier: float = 0.2,
) -> pd.DataFrame:
    if labeled_signals.empty:
        return labeled_signals

    weighted = labeled_signals.copy()
    weights: list[float] = []
    for row_index, result in enumerate(weighted["result"]):
        base_weight = win_weight if result == "win" else loss_weight if result == "loss" else 1.0
        recent_loss_pressure = 0.0
        for offset in range(1, lookback_trades + 1):
            prev_index = row_index - offset
            if prev_index < 0:
                break
            if weighted.iloc[prev_index]["result"] == "loss":
                recent_loss_pressure += decay ** (offset - 1)

        if result == "loss":
            base_weight += recent_loss_pressure * loss_pressure_multiplier
        else:
            base_weight += recent_loss_pressure * win_pressure_multiplier

        weights.append(round(base_weight, 4))

    weighted[STREAK_WEIGHT_COLUMN] = weights
    return weighted


def _fit_model(model, features: pd.DataFrame, targets: pd.Series, sample_weights: pd.Series | None = None):
    if sample_weights is None:
        model.fit(features, targets)
        return model

    if isinstance(model, Pipeline):
        model.fit(features, targets, classifier__sample_weight=sample_weights)
        return model

    model.fit(features, targets, sample_weight=sample_weights)
    return model


def _walk_forward_score(
    labeled_signals: pd.DataFrame,
    min_train_samples: int,
    score_threshold: float,
    model_type: str,
    feature_columns: list[str] | None = None,
    retrain_interval: int = 25,
    use_streak_weights: bool = False,
    streak_lookback_trades: int = 3,
    streak_decay: float = 0.7,
    streak_loss_weight: float = 1.6,
    streak_loss_pressure_multiplier: float = 1.4,
    streak_win_pressure_multiplier: float = 0.2,
) -> pd.DataFrame:
    scored_signals = _walk_forward_score_all(
        labeled_signals=labeled_signals,
        min_train_samples=min_train_samples,
        model_type=model_type,
        feature_columns=feature_columns,
        retrain_interval=retrain_interval,
        use_streak_weights=use_streak_weights,
        streak_lookback_trades=streak_lookback_trades,
        streak_decay=streak_decay,
        streak_loss_weight=streak_loss_weight,
        streak_loss_pressure_multiplier=streak_loss_pressure_multiplier,
        streak_win_pressure_multiplier=streak_win_pressure_multiplier,
    )
    if scored_signals.empty:
        return scored_signals

    return scored_signals[scored_signals["ml_score"] >= score_threshold].reset_index(drop=True)


def _walk_forward_score_all(
    labeled_signals: pd.DataFrame,
    min_train_samples: int,
    model_type: str,
    feature_columns: list[str] | None = None,
    retrain_interval: int = 25,
    use_streak_weights: bool = False,
    streak_lookback_trades: int = 3,
    streak_decay: float = 0.7,
    streak_loss_weight: float = 1.6,
    streak_loss_pressure_multiplier: float = 1.4,
    streak_win_pressure_multiplier: float = 0.2,
) -> pd.DataFrame:
    if labeled_signals.empty:
        return labeled_signals

    selected_feature_columns = feature_columns or FEATURE_COLUMNS
    working_signals = (
        add_streak_risk_weights(
            labeled_signals,
            lookback_trades=streak_lookback_trades,
            decay=streak_decay,
            loss_weight=streak_loss_weight,
            loss_pressure_multiplier=streak_loss_pressure_multiplier,
            win_pressure_multiplier=streak_win_pressure_multiplier,
        )
        if use_streak_weights
        else labeled_signals
    )
    accepted_rows: list[dict[str, object]] = []
    model = None
    for row_index in range(min_train_samples, len(working_signals)):
        should_retrain = model is None or (row_index - min_train_samples) % retrain_interval == 0
        if should_retrain:
            train = working_signals.iloc[:row_index]
            if train["target"].nunique() < 2:
                continue

            model = _build_model(model_type)
            sample_weights = train[STREAK_WEIGHT_COLUMN] if use_streak_weights else None
            _fit_model(model, train[selected_feature_columns], train["target"], sample_weights)

        if model is None:
            continue

        current = working_signals.iloc[[row_index]].copy()
        score = float(model.predict_proba(current[selected_feature_columns])[0][1])
        current["ml_score"] = score
        accepted_rows.append(current.iloc[0].to_dict())

    return pd.DataFrame(accepted_rows)


def _build_model(model_type: str):
    if model_type == "logreg":
        return Pipeline(
            [
                ("scaler", StandardScaler()),
                ("classifier", LogisticRegression(max_iter=2000, class_weight="balanced")),
            ]
        )

    if model_type == "hgb":
        return HistGradientBoostingClassifier(
            max_depth=3,
            learning_rate=0.05,
            max_iter=200,
            min_samples_leaf=10,
            random_state=42,
        )

    if model_type == "random_forest":
        return RandomForestClassifier(
            n_estimators=300,
            max_depth=4,
            min_samples_leaf=8,
            random_state=42,
            class_weight="balanced_subsample",
        )

    raise ValueError(f"Unsupported model type: {model_type}")


def _summarize_ml_trades(
    trades: pd.DataFrame,
    symbol: str,
    interval: str,
    expiry_minutes: int,
    score_threshold: float,
    min_train_samples: int,
    model_type: str,
) -> dict[str, object]:
    if trades.empty:
        return {
            "strategy": "strategy_5_event_combo_ml_filter",
            "symbol": symbol,
            "interval": interval,
            "expiry_minutes": expiry_minutes,
            "model_type": model_type,
            "score_threshold": score_threshold,
            "min_train_samples": min_train_samples,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "win_rate_pct": 0.0,
            "avg_ml_score": 0.0,
            "avg_signed_return_pct": 0.0,
            "max_consecutive_losses": 0,
        }

    wins = int((trades["result"] == "win").sum())
    losses = int((trades["result"] == "loss").sum())
    draws = int((trades["result"] == "draw").sum())
    decided = wins + losses
    return {
        "strategy": "strategy_5_event_combo_ml_filter",
        "symbol": symbol,
        "interval": interval,
        "expiry_minutes": expiry_minutes,
        "model_type": model_type,
        "score_threshold": score_threshold,
        "min_train_samples": min_train_samples,
        "total_trades": len(trades),
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate_pct": round((wins / decided * 100) if decided else 0.0, 2),
        "avg_ml_score": round(float(trades["ml_score"].mean()), 4),
        "avg_signed_return_pct": round(float(trades["signed_return_pct"].mean()), 4),
        "max_consecutive_losses": _max_consecutive_losses(trades),
    }


def run_ml_meta_filter_backtest(
    data_dir: Path,
    output_dir: Path,
    interval: str = "5m",
    expiry_minutes: int = 10,
    score_threshold: float = 0.60,
    min_train_samples: int = 80,
    model_type: str = "hgb",
    allow_overlap: bool = False,
    cooldown_after_losses: int | None = 2,
    cooldown_minutes: int = 10,
    include_htf_context: bool = False,
    use_streak_weights: bool = False,
    streak_lookback_trades: int = 3,
    streak_decay: float = 0.7,
    streak_loss_weight: float = 1.6,
) -> Path:
    interval_file = data_dir / f"BTCUSDT_{interval}.csv"
    settlement_file = data_dir / "BTCUSDT_1m.csv"
    if not interval_file.exists() or not settlement_file.exists():
        raise FileNotFoundError("Required BTCUSDT interval files were not found")

    market_frame = load_market_data(interval_file)
    settlement_frame = _build_settlement_frame(load_market_data(settlement_file))
    symbol, _ = _extract_symbol_interval(interval_file)

    feature_frame, feature_columns = build_event_combo_feature_frame(
        market_frame,
        include_htf_context=include_htf_context,
    )
    labeled_signals = _label_signals(
        feature_frame,
        settlement_frame,
        expiry_minutes,
        feature_columns=feature_columns,
    )
    scored_trades = _walk_forward_score(
        labeled_signals,
        min_train_samples,
        score_threshold,
        model_type,
        feature_columns=feature_columns,
        use_streak_weights=use_streak_weights,
        streak_lookback_trades=streak_lookback_trades,
        streak_decay=streak_decay,
        streak_loss_weight=streak_loss_weight,
    )
    managed_trades = apply_trade_management(
        trades=scored_trades,
        allow_overlap=allow_overlap,
        cooldown_after_losses=cooldown_after_losses,
        cooldown_minutes=cooldown_minutes,
    )
    if not managed_trades.empty:
        managed_trades.insert(0, "strategy", "strategy_5_event_combo_ml_filter")
        managed_trades.insert(1, "symbol", symbol)
        managed_trades.insert(2, "interval", interval)

    output_dir.mkdir(parents=True, exist_ok=True)
    trades_file = output_dir / f"{symbol}_{interval}_{expiry_minutes}m_ml_trades.csv"
    managed_trades.to_csv(trades_file, index=False)

    summary_frame = pd.DataFrame(
        [
            _summarize_ml_trades(
                trades=managed_trades,
                symbol=symbol,
                interval=interval,
                expiry_minutes=expiry_minutes,
                score_threshold=score_threshold,
                min_train_samples=min_train_samples,
                model_type=model_type,
            )
        ]
    )
    summary_file = output_dir / "ml_backtest_summary.csv"
    summary_frame.to_csv(summary_file, index=False)
    print(f"saved ml trades: {trades_file}")
    print(f"saved ml summary: {summary_file}")
    return summary_file