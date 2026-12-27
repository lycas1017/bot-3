"""
model_io.py
-----------
Saves and loads model.pkl together with information on how it was trained (symbol,
timeframe, indicators, where the unseen data starts). That way backtest.py
and live_bot.py refuse to work with a model that does not match config.py,
instead of quietly trading with the wrong model.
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
        "test_start": test_start,  # from this bar on, the model has not seen the data
        "label_horizon": config.LABEL_HORIZON,
        "label_threshold": config.LABEL_THRESHOLD,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    joblib.dump(bundle, config.MODEL_PATH)
    return bundle


def load_model_bundle():
    if not os.path.exists(config.MODEL_PATH):
        raise SystemExit(f"Cannot find {config.MODEL_PATH}. First run: python train_model.py")
    bundle = joblib.load(config.MODEL_PATH)

    problems = []
    if list(bundle.get("features", FEATURE_COLUMNS)) != list(FEATURE_COLUMNS):
        problems.append("the list of indicators (FEATURE_COLUMNS) was changed after the training")
    if bundle.get("symbol", config.SYMBOL) != config.SYMBOL:
        problems.append(f"the model is for {bundle['symbol']}, but config.py has SYMBOL = {config.SYMBOL}")
    if bundle.get("timeframe", config.TIMEFRAME) != config.TIMEFRAME:
        problems.append("the model was trained on another TIMEFRAME")
    if problems:
        raise SystemExit("model.pkl does not match config.py: " + "; ".join(problems)
                         + ". Run again: python train_model.py")
    return bundle
