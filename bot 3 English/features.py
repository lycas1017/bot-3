"""
features.py
------------
Calculates technical indicators (features) from the raw OHLCV data
and generates the labels for training the ML model.

It is used both by train_model.py (training) and by live_bot.py
(calculating the signal in real time), so the logic lives here, in one place,
and "how the model was trained" never differs from "how it is used live".
"""

import pandas as pd
import ta

# The columns the model sees. If you add a new indicator, add it here too,
# otherwise train_model.py and live_bot.py will get out of sync.
FEATURE_COLUMNS = [
    "rsi",
    "macd",
    "macd_signal",
    "macd_diff",
    "ema_diff",
    "price_vs_ema_trend",
    "bb_pct",
    "atr_pct",
    "stoch_k",
    "stoch_d",
    "adx",
    "returns_1",
    "returns_3",
    "returns_5",
]


def add_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Takes a DataFrame with the columns: open, high, low, close, tick_volume (index = time)
    Returns a new DataFrame with the indicators added + the raw OHLC columns.
    Every indicator looks only back in time (no lookahead), which is important for ML.
    """
    df = df.copy()

    df["rsi"] = ta.momentum.RSIIndicator(df["close"], window=14).rsi()

    macd = ta.trend.MACD(df["close"], window_slow=26, window_fast=12, window_sign=9)
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()
    df["macd_diff"] = macd.macd_diff()

    ema_fast = ta.trend.EMAIndicator(df["close"], window=12).ema_indicator()
    ema_slow = ta.trend.EMAIndicator(df["close"], window=26).ema_indicator()
    ema_trend = ta.trend.EMAIndicator(df["close"], window=50).ema_indicator()
    df["ema_diff"] = (ema_fast - ema_slow) / df["close"]
    df["price_vs_ema_trend"] = (df["close"] - ema_trend) / df["close"]

    bb = ta.volatility.BollingerBands(df["close"], window=20, window_dev=2)
    df["bb_pct"] = bb.bollinger_pband()

    atr = ta.volatility.AverageTrueRange(df["high"], df["low"], df["close"], window=14).average_true_range()
    df["atr"] = atr  # the raw ATR value, also used for SL/TP by risk_manager
    df["atr_pct"] = atr / df["close"]  # normalised version for the model

    stoch = ta.momentum.StochasticOscillator(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_k"] = stoch.stoch()
    df["stoch_d"] = stoch.stoch_signal()

    df["adx"] = ta.trend.ADXIndicator(df["high"], df["low"], df["close"], window=14).adx()

    df["returns_1"] = df["close"].pct_change(1)
    df["returns_3"] = df["close"].pct_change(3)
    df["returns_5"] = df["close"].pct_change(5)

    df.dropna(inplace=True)
    return df


def make_labels(df: pd.DataFrame, horizon: int = 3, threshold: float = 0.0015) -> pd.DataFrame:
    """
    Labels every row by the future price move 'horizon' bars ahead:
      1  -> BUY  (future return > threshold)
     -1  -> SELL (future return < -threshold)
      0  -> HOLD (the move is below the threshold, "noise")

    IMPORTANT: the last 'horizon' rows are removed because they have no valid future
    (we have no data beyond the last bar): this protects against lookahead bias.
    """
    df = df.copy()
    future_return = df["close"].shift(-horizon) / df["close"] - 1

    df["future_return"] = future_return
    df["label"] = 0
    df.loc[future_return > threshold, "label"] = 1
    df.loc[future_return < -threshold, "label"] = -1

    df = df.iloc[:-horizon].copy()
    return df
