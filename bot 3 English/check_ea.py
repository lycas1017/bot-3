"""
check_ea.py
-----------
Checks that the AI_Forest_EA expert in MetaTrader calculates EXACTLY like the Python bot.
On start the EA writes the signal for the last 100 bars to
MQL5/Files/AI_Forest/selftest_<account>_<symbol>.csv. This script downloads the same
bars from the same terminal, recalculates them with Python (features.py + model.pkl) and compares
the indicators, the probabilities and the direction (BUY/SELL/HOLD).

Run it after you have put the EA on the chart:
    python check_ea.py
The report is also kept in logs/check_ea.log. It also says when the EA wrote the file:
if that is before the last compilation, the old version is still running on the chart.
"""

import glob
import os
import sys
from datetime import datetime

import MetaTrader5 as mt5
import numpy as np
import pandas as pd
from dotenv import load_dotenv

import config
from data_utils import connect_from_env, disconnect, get_rates
from features import FEATURE_COLUMNS, add_features
from model_io import load_model_bundle

WINDOW = 300                         # how many closed bars both the bot and the EA use
PROBS = ["p_sell", "p_hold", "p_buy"]
TOLERANCE = 1e-9
REPORT = os.path.join(config.LOG_DIR, "check_ea.log")
EX5 = os.path.join("MQL5", "Experts", "AI_Forest", "AI_Forest_EA.ex5")


def stamp(ts):
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S")


def compare(ea, df, model, scaler):
    index = {int(ts.timestamp()): i for i, ts in enumerate(df.index)}  # server time, as in the EA
    stats = {"checked": 0, "missing": 0, "validity": 0, "side": 0, "feat": 0.0, "prob": 0.0}
    for _, row in ea.iterrows():
        i = index.get(int(row["time"]))
        if i is None or i < WINDOW - 1:
            stats["missing"] += 1
            continue
        window = df.iloc[i - WINDOW + 1:i + 1]
        fe = add_features(window)
        py_ok = len(fe) > 0 and fe.index[-1] == window.index[-1]
        if py_ok != (int(row["ok"]) == 1):
            stats["validity"] += 1
            continue
        if not py_ok:
            continue
        stats["checked"] += 1
        py = fe[FEATURE_COLUMNS].iloc[-1].to_numpy(np.float64)
        mq = row[FEATURE_COLUMNS].to_numpy(np.float64)
        stats["feat"] = max(stats["feat"], float(np.max(np.abs(py - mq) / np.maximum(np.abs(py), 1e-12))))
        pp = model.predict_proba(scaler.transform(fe[FEATURE_COLUMNS].iloc[[-1]]))[0]
        pe = row[PROBS].to_numpy(np.float64)
        stats["prob"] = max(stats["prob"], float(np.max(np.abs(pp - pe))))
        if int(np.argmax(pp)) != int(np.argmax(pe)):
            stats["side"] += 1
    return stats


def main():
    load_dotenv(config.ENV_FILE)
    os.makedirs(config.LOG_DIR, exist_ok=True)
    lines = []

    def say(text):
        print(text, flush=True)
        lines.append(text)

    info = connect_from_env()
    try:
        data_path = mt5.terminal_info().data_path
        folder = os.path.join(data_path, "MQL5", "Files", "AI_Forest")
        prefix = f"selftest_{info.login}_"
        files = sorted(glob.glob(os.path.join(folder, prefix + "*.csv")), key=os.path.getmtime)
        if not files:
            say(f"Няма самопроверка от EA-то за сметка {info.login} в {folder}.")
            say("Сложи AI_Forest_EA на XAUUSD H1 графика в този терминал (Navigator -> Expert Advisors) и пусни пак.")
            return 1
        path = files[-1]
        written = os.path.getmtime(path)
        ex5 = os.path.join(data_path, EX5)
        built = os.path.getmtime(ex5) if os.path.exists(ex5) else None
        symbol = os.path.basename(path)[len(prefix):-len(".csv")]
        ea = pd.read_csv(path, float_precision="round_trip")  # exact reading of the 17-digit numbers
        bundle = load_model_bundle()
        df = get_rates(symbol, config.TIMEFRAME, n_bars=5000)
        stats = compare(ea, df, bundle["model"], bundle["scaler"])
    finally:
        disconnect()

    say(f"Файл: {path}")
    say(f"Записан от EA-то: {stamp(written)}" + ("" if built is None else f" | EA-то е компилирано: {stamp(built)}"))
    stale = built is not None and written < built
    say(f"Сравнени свещи: {stats['checked']} от {len(ea)} (без история: {stats['missing']})")
    say(f"Най-голяма разлика: индикатори {stats['feat']:.1e} (относителна), вероятности {stats['prob']:.1e}")
    say(f"Различна валидност: {stats['validity']} | различна посока (BUY/SELL/HOLD): {stats['side']}")
    ok = stats["checked"] > 0 and stats["validity"] == 0 and stats["side"] == 0 \
        and stats["feat"] <= TOLERANCE and stats["prob"] <= TOLERANCE
    if not ok:
        say("РЕЗУЛТАТ: има РАЗЛИКИ - не ползвай EA-то на живо, докато не се изясни (изпрати ми този отчет).")
    elif stale:
        say("РЕЗУЛТАТ: файлът е от СТАРАТА версия на EA-то (записан е преди последната компилация). "
            "Изчакай EA-то да се презареди на графика или го сложи наново, после пусни пак.")
    else:
        say("РЕЗУЛТАТ: EA-то и Python ботът СЪВПАДАТ.")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 2 if not ok else (3 if stale else 0)


if __name__ == "__main__":
    sys.exit(main())
