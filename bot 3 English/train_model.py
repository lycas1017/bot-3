"""
train_model.py
---------------
Downloads historical data from MT5, calculates the indicators, trains a classifier
(BUY / HOLD / SELL) and saves it to model.pkl.

Run: python train_model.py
"""

from dotenv import load_dotenv
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.preprocessing import StandardScaler

import config
from data_utils import connect_from_env, disconnect, get_rates
from features import FEATURE_COLUMNS, add_features, make_labels
from model_io import save_model_bundle

load_dotenv(config.ENV_FILE)


def load_data():
    connect_from_env()
    try:
        df = get_rates(config.SYMBOL, config.TIMEFRAME, n_bars=config.TRAIN_BARS)
    finally:
        disconnect()
    return df


def train(df):
    df = add_features(df)
    df = make_labels(df, horizon=config.LABEL_HORIZON, threshold=config.LABEL_THRESHOLD)

    X = df[FEATURE_COLUMNS]
    y = df["label"]

    split = int(len(df) * config.TRAIN_TEST_SPLIT)
    if split <= config.LABEL_HORIZON or split >= len(df):
        raise SystemExit("Too little data for training and testing - increase TRAIN_BARS in config.py.")
    # The label of each row looks LABEL_HORIZON bars ahead. We remove the last
    # such rows from the training, so that they do not "peek" into the test period.
    train_end = split - config.LABEL_HORIZON
    X_train, X_test = X.iloc[:train_end], X.iloc[split:]
    y_train, y_test = y.iloc[:train_end], y.iloc[split:]
    test_start = df.index[split]

    print(f"Training rows: {len(X_train)} | Test rows: {len(X_test)} (from {test_start})")
    print("Distribution of the labels (training):")
    print(y_train.value_counts())

    scaler = StandardScaler()
    X_train_scaled = scaler.fit_transform(X_train)
    X_test_scaled = scaler.transform(X_test)

    model = RandomForestClassifier(
        n_estimators=300,
        max_depth=6,
        min_samples_leaf=30,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X_train_scaled, y_train)

    preds = model.predict(X_test_scaled)
    print("\n--- Results on the TEST (unseen) set ---")
    print(classification_report(y_test, preds, zero_division=0))
    print("Confusion matrix (rows=actual, columns=predicted), row/col order: [-1, 0, 1]:")
    print(confusion_matrix(y_test, preds, labels=[-1, 0, 1]))

    # Does the model have an "edge"? Compare the accuracy of its signals with the random level
    # (how often this label occurs at all in the test period).
    print("\nCheck for an edge (precision of the signals against random guessing):")
    for cls, name in ((1, "BUY"), (-1, "SELL")):
        picked = preds == cls
        base = (y_test == cls).mean()
        if picked.any():
            precision = (y_test[picked] == cls).mean()
            verdict = "better than random" if precision > base + 0.03 else "NOT better than random"
            print(f"  {name}: {precision:.2f} against {base:.2f} -> {verdict}")
        else:
            print(f"  {name}: the model gives no such signals in the test (random level {base:.2f})")

    return model, scaler, test_start


def main():
    print(f"Downloading data: {config.SYMBOL}, {config.TRAIN_BARS} bars...")
    df = load_data()
    print(f"Loaded {len(df)} closed bars from {df.index[0]} to {df.index[-1]}")

    model, scaler, test_start = train(df)

    save_model_bundle(model, scaler, test_start)
    print(f"\nThe model is saved in {config.MODEL_PATH}")
    print("Next step: python backtest.py - to see how it behaves on historical data.")


if __name__ == "__main__":
    main()
