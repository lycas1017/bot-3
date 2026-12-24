"""
features.py
------------
Изчислява технически индикатори (feature-и) от суровите OHLCV данни
и генерира етикети (labels) за обучение на ML модела.

Използва се както от train_model.py (обучение), така и от live_bot.py
(изчисляване на сигнал в реално време) — затова логиката е тук, на едно място,
за да няма разминаване между "как е трениран модела" и "как се ползва на живо".
"""

import pandas as pd
import ta

# Колоните, които моделът вижда. Ако добавиш нов индикатор, добави го и тук,
# иначе train_model.py и live_bot.py ще излязат от синхрон.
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
    Приема DataFrame с колони: open, high, low, close, tick_volume (индекс = време)
    Връща нов DataFrame с добавени индикатори + суровите OHLC колони.
    Всеки индикатор гледа само назад във времето (без lookahead) — важно за ML.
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
    df["atr"] = atr  # суровата ATR стойност — ползва се и за SL/TP от risk_manager
    df["atr_pct"] = atr / df["close"]  # нормализирана версия за модела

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
    Етикетира всеки ред според бъдещото движение на цената 'horizon' свещи напред:
      1  -> BUY  (бъдеща доходност > threshold)
     -1  -> SELL (бъдеща доходност < -threshold)
      0  -> HOLD (движението е под прага, "шум")

    ВАЖНО: последните 'horizon' реда се махат, защото нямат валидно бъдеще
    (нямаме данни отвъд последната свещ) — това предпазва от lookahead bias.
    """
    df = df.copy()
    future_return = df["close"].shift(-horizon) / df["close"] - 1

    df["future_return"] = future_return
    df["label"] = 0
    df.loc[future_return > threshold, "label"] = 1
    df.loc[future_return < -threshold, "label"] = -1

    df = df.iloc[:-horizon].copy()
    return df
