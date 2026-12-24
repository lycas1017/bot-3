"""
backtest.py
-----------
Симулира стратегията свещ по свещ върху ДАННИ, КОИТО МОДЕЛЪТ НЕ Е ВИЖДАЛ
(от датата, която train_model.py е записал в model.pkl, нататък) - за
реалистична представа за представянето, преди да пуснеш бота на живо.

Симулацията следва live_bot.py: сигналът се смята при затварянето на свещ,
входът е при отварянето на следващата (+ спред), а лотът се закръглява
надолу като при брокера (сделката се пропуска, ако и мин. лот е твърде голям).

Опростявания (виж README): фиксиран спред в цена, без комисионна и swap,
SL/TP се проверяват през high/low на свещта (не тик по тик).

Пусни: python backtest.py
       python backtest.py --balance 1000    (с твоя реален/демо баланс)
"""

import argparse
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from dotenv import load_dotenv

import config
from data_utils import connect_from_env, disconnect, get_rates
from features import FEATURE_COLUMNS, add_features
from model_io import load_model_bundle
from risk_manager import compute_lot_size

load_dotenv(config.ENV_FILE)

INITIAL_BALANCE = 10000.0  # обичаен депозит на демо сметка; смени с --balance
SPREAD_PRICE = 0.30  # приблизителен спред в цена на инструмента (напр. злато) - коригирай при нужда

# Параметри на договора (в MT5: десен клик върху символа -> Specification).
# Стойностите са за злато (XAUUSD): 1 лот = 100 унции, мин. лот 0.01, стъпка 0.01.
CONTRACT_SIZE = 100.0
MIN_LOT = 0.01
MAX_LOT = 100.0
LOT_STEP = 0.01

EQUITY_PNG = os.path.join(config.BASE_DIR, "backtest_equity.png")


def run_backtest(df, model, scaler, initial_balance=INITIAL_BALANCE, spread_price=SPREAD_PRICE):
    """Връща (краен баланс, equity крива по свещи, P/L на всяка сделка, статистика)."""
    X_scaled = scaler.transform(df[FEATURE_COLUMNS])
    preds = model.predict(X_scaled)
    probs = model.predict_proba(X_scaled)
    col = {c: k for k, c in enumerate(model.classes_)}
    signal_cols = [col[c] for c in (1, -1) if c in col]

    times = df.index
    opens, highs, lows, closes, atrs = (df[c].values for c in ("open", "high", "low", "close", "atr"))
    bar_seconds = times.to_series().diff().median().total_seconds()

    balance = initial_balance
    equity_curve = [balance]
    trades = []
    position = None
    pending = None  # сигнал от затворената свещ, изпълнява се при отварянето на следващата
    stats = {
        "signals": 0,
        "skipped_min_lot": 0,
        "skipped_stale": 0,
        "needed_balance": [],
        "max_conf": float(probs[:, signal_cols].max()) if signal_cols else 0.0,
    }

    def close_position(price):
        nonlocal balance, position
        if position["side"] == "buy":
            pnl = (price - position["entry"]) * position["units"]
        else:
            pnl = (position["entry"] - price) * position["units"]
        balance += pnl
        trades.append(pnl)
        position = None

    for i in range(len(df)):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]

        # 1) Вход при отварянето на свещта (сигналът е от предишната затворена свещ).
        if pending is not None and position is None and balance > 0:
            side, atr = pending
            sl_dist, tp_dist = atr * config.SL_ATR_MULT, atr * config.TP_ATR_MULT
            lot = compute_lot_size(balance, config.RISK_PERCENT, sl_dist, CONTRACT_SIZE, MIN_LOT, MAX_LOT, LOT_STEP)
            if lot <= 0:
                stats["skipped_min_lot"] += 1
                stats["needed_balance"].append(MIN_LOT * sl_dist * CONTRACT_SIZE / (config.RISK_PERCENT / 100))
            elif side == "buy":
                entry = o + spread_price
                position = {"side": "buy", "entry": entry, "sl": entry - sl_dist, "tp": entry + tp_dist,
                            "units": lot * CONTRACT_SIZE, "opened": i}
            else:
                entry = o - spread_price
                position = {"side": "sell", "entry": entry, "sl": entry + sl_dist, "tp": entry - tp_dist,
                            "units": lot * CONTRACT_SIZE, "opened": i}
        pending = None

        # 2) SL/TP през свещта. Ако цената е прескочила SL с гап при отварянето
        #    (напр. след уикенд), затваряме на цената на отваряне, не на SL.
        if position is not None:
            gap = position["opened"] < i
            if position["side"] == "buy":
                if gap and o <= position["sl"]:
                    close_position(o)
                elif l <= position["sl"]:
                    close_position(position["sl"])
                elif h >= position["tp"]:
                    close_position(position["tp"])
            else:
                if gap and o >= position["sl"]:
                    close_position(o)
                elif h >= position["sl"]:
                    close_position(position["sl"])
                elif l <= position["tp"]:
                    close_position(position["tp"])

        # 3) Сигнал при затварянето на свещта, за вход на следващата.
        if position is None and i + 1 < len(df):
            pred = preds[i]
            if pred in (1, -1) and probs[i][col[pred]] >= config.PROB_THRESHOLD:
                stats["signals"] += 1
                # Като live_bot.py: не влизаме, ако следващата свещ идва след затворен
                # пазар (уикенд/празник) - тогава сигналът вече е стар.
                if (times[i + 1] - times[i]).total_seconds() > 2 * bar_seconds:
                    stats["skipped_stale"] += 1
                else:
                    pending = ("buy" if pred == 1 else "sell", atrs[i])

        # Equity при затварянето на свещта, включително отворената позиция.
        unrealized = 0.0
        if position is not None:
            if position["side"] == "buy":
                unrealized = (c - position["entry"]) * position["units"]
            else:
                unrealized = (position["entry"] - c) * position["units"]
        equity_curve.append(balance + unrealized)

    if position is not None:  # отворена позиция в края -> затваряме по последната цена
        close_position(closes[-1])
        equity_curve[-1] = balance

    return balance, equity_curve, trades, stats


def summarize(initial_balance, final_balance, equity_curve, trades, stats):
    equity = np.array(equity_curve)
    peak = np.maximum.accumulate(equity)
    drawdown = np.where(peak > 0, (equity - peak) / peak, 0)
    max_dd = drawdown.min() * 100

    wins = [t for t in trades if t > 0]
    losses = [t for t in trades if t <= 0]
    win_rate = (len(wins) / len(trades) * 100) if trades else 0.0
    gross_loss = -sum(losses)
    profit_factor = sum(wins) / gross_loss if gross_loss > 0 else float("inf") if wins else 0.0

    print("=" * 46)
    print(f"Начален баланс:      {initial_balance:.2f}")
    print(f"Краен баланс:        {final_balance:.2f}")
    print(f"Доходност:           {(final_balance / initial_balance - 1) * 100:.2f}%")
    print(f"Брой сделки:         {len(trades)}")
    print(f"Win rate:            {win_rate:.1f}%")
    print(f"Profit factor:       {profit_factor:.2f}   (над 1 = печеливша)")
    print(f"Макс. просадка:      {max_dd:.2f}%")
    print("=" * 46)
    print(f"Сигнали с увереност над PROB_THRESHOLD={config.PROB_THRESHOLD}: {stats['signals']} "
          f"(най-високата увереност за BUY/SELL в периода: {stats['max_conf']:.2f})")
    if stats["signals"] == 0:
        print("⚠️  Моделът нито веднъж не стига прага, затова няма сделки. С тези данни и "
              "настройки той няма достатъчно уверени сигнали (виж README).")
    if stats["skipped_min_lot"]:
        print(f"⚠️  {stats['skipped_min_lot']} сигнала пропуснати: дори мин. лот {MIN_LOT} би рискувал над "
              f"{config.RISK_PERCENT}% от баланса. Нужен е баланс ~{np.median(stats['needed_balance']):.0f}+.")
    if stats["skipped_stale"]:
        print(f"{stats['skipped_stale']} сигнала пропуснати: идват точно преди затворен пазар (уикенд/празник).")
    if 0 < len(trades) < 30:
        print("⚠️  Малко на брой сделки за статистическа значимост - увеличи TRAIN_BARS или периода.")


def main():
    parser = argparse.ArgumentParser(description="Бектест на модела върху невиждани от него данни")
    parser.add_argument("--balance", type=float, default=INITIAL_BALANCE, help="начален баланс (по подразбиране %(default).0f)")
    parser.add_argument("--spread", type=float, default=SPREAD_PRICE, help="спред в цена (по подразбиране %(default).2f)")
    args = parser.parse_args()

    bundle = load_model_bundle()
    model, scaler = bundle["model"], bundle["scaler"]

    connect_from_env()
    try:
        df = get_rates(config.SYMBOL, config.TIMEFRAME, n_bars=config.TRAIN_BARS)
    finally:
        disconnect()

    df = add_features(df)

    test_start = bundle.get("test_start")
    if test_start is not None:
        test_df = df[df.index >= test_start]  # само невиждани от модела данни
    else:
        print("⚠️  model.pkl е от стара версия - пусни отново train_model.py за точно разделяне на данните.")
        test_df = df.iloc[int(len(df) * config.TRAIN_TEST_SPLIT):]
    if len(test_df) < 50:
        raise SystemExit("Твърде малко невиждани свещи за бектест - пусни train_model.py отново или увеличи TRAIN_BARS.")
    print(f"Бектествам върху {len(test_df)} свещи ({test_df.index[0]} -> {test_df.index[-1]}), "
          f"баланс {args.balance:.0f}, спред {args.spread}")

    final_balance, equity_curve, trades, stats = run_backtest(test_df, model, scaler, args.balance, args.spread)
    summarize(args.balance, final_balance, equity_curve, trades, stats)

    plt.figure(figsize=(10, 5))
    plt.plot(equity_curve)
    plt.title(f"Крива на equity - {config.SYMBOL} ({test_df.index[0]:%Y-%m-%d} -> {test_df.index[-1]:%Y-%m-%d})")
    plt.xlabel("Свещ")
    plt.ylabel("Equity")
    plt.grid(alpha=0.3)
    plt.tight_layout()
    plt.savefig(EQUITY_PNG, dpi=120)
    print(f"Графика: {EQUITY_PNG}")


if __name__ == "__main__":
    main()
