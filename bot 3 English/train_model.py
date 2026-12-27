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
        raise SystemExit("Твърде малко данни за обучение и тест - увеличи TRAIN_BARS в config.py.")
    # The label of each row looks LABEL_HORIZON bars ahead. We remove the last
    # such rows from the training, so that they do not "peek" into the test period.
    train_end = split - config.LABEL_HORIZON
    X_train, X_test = X.iloc[:train_end], X.iloc[split:]
    y_train, y_test = y.iloc[:train_end], y.iloc[split:]
    test_start = df.index[split]

    print(f"Трениращи редове: {len(X_train)} | Тестови редове: {len(X_test)} (от {test_start})")
    print("Разпределение на етикетите (трениране):")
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
    print("\n--- Резултати на ТЕСТОВИЯ (невиждан) сет ---")
    print(classification_report(y_test, preds, zero_division=0))
    print("Матрица на объркване (редове=реално, колони=предсказано), ред/кол ред: [-1, 0, 1]:")
    print(confusion_matrix(y_test, preds, labels=[-1, 0, 1]))

    # Does the model have an "edge"? Compare the accuracy of its signals with the random level
    # (how often this label occurs at all in the test period).
    print("\nПроверка за edge (точност на сигналите срещу случайно познаване):")
    for cls, name in ((1, "BUY"), (-1, "SELL")):
        picked = preds == cls
        base = (y_test == cls).mean()
        if picked.any():
            precision = (y_test[picked] == cls).mean()
            verdict = "по-добре от случайното" if precision > base + 0.03 else "НЕ е по-добре от случайното"
            print(f"  {name}: {precision:.2f} срещу {base:.2f} -> {verdict}")
        else:
            print(f"  {name}: моделът не дава такива сигнали в теста (случайно ниво {base:.2f})")

    return model, scaler, test_start


def main():
    print(f"Тегля данни: {config.SYMBOL}, {config.TRAIN_BARS} свещи...")
    df = load_data()
    print(f"Заредени {len(df)} затворени свещи от {df.index[0]} до {df.index[-1]}")

    model, scaler, test_start = train(df)

    save_model_bundle(model, scaler, test_start)
    print(f"\nМоделът е запазен в {config.MODEL_PATH}")
    print("Следваща стъпка: python backtest.py - за да видиш как се държи на исторически данни.")


if __name__ == "__main__":
    main()
