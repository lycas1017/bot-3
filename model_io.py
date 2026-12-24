"""
model_io.py
-----------
Записва и зарежда model.pkl заедно с информация как е трениран (символ,
таймфрейм, индикатори, откъде започват невижданите данни). Така backtest.py
и live_bot.py отказват да работят с модел, който не пасва на config.py,
вместо тихо да търгуват с грешен модел.
"""

import os
from datetime import datetime, timezone

import joblib

import config
from features import FEATURE_COLUMNS


def save_model_bundle(model, scaler, test_start):
    bundle = {
        "model": model,
        "scaler": scaler,
        "features": list(FEATURE_COLUMNS),
        "symbol": config.SYMBOL,
        "timeframe": config.TIMEFRAME,
        "test_start": test_start,  # от тази свещ нататък данните са невиждани от модела
        "label_horizon": config.LABEL_HORIZON,
        "label_threshold": config.LABEL_THRESHOLD,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    joblib.dump(bundle, config.MODEL_PATH)
    return bundle


def load_model_bundle():
    if not os.path.exists(config.MODEL_PATH):
        raise SystemExit(f"Не намирам {config.MODEL_PATH}. Първо пусни: python train_model.py")
    bundle = joblib.load(config.MODEL_PATH)

    problems = []
    if list(bundle.get("features", FEATURE_COLUMNS)) != list(FEATURE_COLUMNS):
        problems.append("списъкът с индикатори (FEATURE_COLUMNS) е променен след обучението")
    if bundle.get("symbol", config.SYMBOL) != config.SYMBOL:
        problems.append(f"моделът е за {bundle['symbol']}, а в config.py SYMBOL = {config.SYMBOL}")
    if bundle.get("timeframe", config.TIMEFRAME) != config.TIMEFRAME:
        problems.append("моделът е трениран на друг TIMEFRAME")
    if problems:
        raise SystemExit("model.pkl не пасва на config.py: " + "; ".join(problems)
                         + ". Пусни отново: python train_model.py")
    return bundle
