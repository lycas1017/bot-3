"""
check_ea.py
-----------
Проверява, че експертът AI_Forest_EA в MetaTrader смята ТОЧНО като Python бота.
При старт EA-то записва сигнала за последните 100 свещи в
MQL5/Files/AI_Forest/selftest_<сметка>_<символ>.csv. Този скрипт тегли същите
свещи от същия терминал, пресмята ги с Python (features.py + model.pkl) и сравнява
индикаторите, вероятностите и посоката (BUY/SELL/HOLD).

Пусни, след като си сложил/а EA-то на графика:
    python check_ea.py
Отчетът се пази и в logs/check_ea.log. В него пише и кога EA-то е записало файла:
ако е отпреди последната компилация, на графика още върви старата версия.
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

WINDOW = 300                         # толкова затворени свещи ползват и ботът, и EA-то
PROBS = ["p_sell", "p_hold", "p_buy"]
TOLERANCE = 1e-9
REPORT = os.path.join(config.LOG_DIR, "check_ea.log")
EX5 = os.path.join("MQL5", "Experts", "AI_Forest", "AI_Forest_EA.ex5")


def stamp(ts):
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S")


def compare(ea, df, model, scaler):
    index = {int(ts.timestamp()): i for i, ts in enumerate(df.index)}  # времето на сървъра, както в EA-то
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
        ea = pd.read_csv(path, float_precision="round_trip")  # точно четене на 17-цифрените числа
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
