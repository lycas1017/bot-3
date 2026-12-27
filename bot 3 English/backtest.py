"""
backtest.py
-----------
Simulates the strategy bar by bar on DATA THE MODEL HAS NOT SEEN
(from the date that train_model.py stored in model.pkl onwards), for a
realistic idea of the performance before you run the bot live.

The simulation follows live_bot.py: the signal is calculated at the close of a bar,
the entry is at the open of the next one (+ spread), and the lot is rounded
down as at the broker (the trade is skipped if even the min. lot is too big).

Simplifications (see README): a fixed spread in price, no commission or swap,
SL/TP are checked with the bar's high/low (not tick by tick).

Run: python backtest.py
     python backtest.py --balance 1000    (with your real/demo balance)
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

INITIAL_BALANCE = 10000.0  # the usual deposit of a demo account; change it with --balance
SPREAD_PRICE = 0.30  # approximate spread in the instrument's price (e.g. gold); adjust if needed

# Contract parameters (in MT5: right click on the symbol -> Specification).
# The values are for gold (XAUUSD): 1 lot = 100 ounces, min. lot 0.01, step 0.01.
CONTRACT_SIZE = 100.0
MIN_LOT = 0.01
MAX_LOT = 100.0
LOT_STEP = 0.01

EQUITY_PNG = os.path.join(config.BASE_DIR, "backtest_equity.png")


def run_backtest(df, model, scaler, initial_balance=INITIAL_BALANCE, spread_price=SPREAD_PRICE):
    """Returns (final balance, equity curve by bar, P/L of every trade, statistics)."""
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
    pending = None  # signal from the closed bar, executed at the open of the next one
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

        # 1) Entry at the bar's open (the signal is from the previous closed bar).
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

        # 2) SL/TP during the bar. If the price jumped over the SL with a gap at the open
        #    (e.g. after a weekend), we close at the open price, not at the SL.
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

        # 3) Signal at the bar's close, for an entry on the next one.
        if position is None and i + 1 < len(df):
            pred = preds[i]
            if pred in (1, -1) and probs[i][col[pred]] >= config.PROB_THRESHOLD:
                stats["signals"] += 1
                # Like live_bot.py: no entry if the next bar comes after a closed
                # market (weekend/holiday), because by then the signal is old.
                if (times[i + 1] - times[i]).total_seconds() > 2 * bar_seconds:
                    stats["skipped_stale"] += 1
                else:
                    pending = ("buy" if pred == 1 else "sell", atrs[i])

        # Equity at the bar's close, including the open position.
        unrealized = 0.0
        if position is not None:
            if position["side"] == "buy":
                unrealized = (c - position["entry"]) * position["units"]
            else:
                unrealized = (position["entry"] - c) * position["units"]
        equity_curve.append(balance + unrealized)

    if position is not None:  # an open position at the end -> close it at the last price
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
    print(f"Starting balance:    {initial_balance:.2f}")
    print(f"Final balance:       {final_balance:.2f}")
    print(f"Return:              {(final_balance / initial_balance - 1) * 100:.2f}%")
    print(f"Number of trades:    {len(trades)}")
    print(f"Win rate:            {win_rate:.1f}%")
    print(f"Profit factor:       {profit_factor:.2f}   (above 1 = profitable)")
    print(f"Max. drawdown:       {max_dd:.2f}%")
    print("=" * 46)
    print(f"Signals with confidence above PROB_THRESHOLD={config.PROB_THRESHOLD}: {stats['signals']} "
          f"(the highest confidence for BUY/SELL in the period: {stats['max_conf']:.2f})")
    if stats["signals"] == 0:
        print("⚠️  The model never reaches the threshold, so there are no trades. With this data and "
              "these settings it has no signals that are confident enough (see README).")
    if stats["skipped_min_lot"]:
        print(f"⚠️  {stats['skipped_min_lot']} signals skipped: even the min. lot {MIN_LOT} would risk more than "
              f"{config.RISK_PERCENT}% of the balance. A balance of ~{np.median(stats['needed_balance']):.0f}+ "
              "is needed.")
    if stats["skipped_stale"]:
        print(f"{stats['skipped_stale']} signals skipped: they come right before a closed market (weekend/holiday).")
    if 0 < len(trades) < 30:
        print("⚠️  Too few trades for statistical significance - increase TRAIN_BARS or the period.")


def main():
    parser = argparse.ArgumentParser(description="Backtest of the model on data it has not seen")
    parser.add_argument("--balance", type=float, default=INITIAL_BALANCE, help="starting balance (default "
                                                                               "%(default).0f)")
    parser.add_argument("--spread", type=float, default=SPREAD_PRICE, help="spread in price (default %(default).2f)")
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
        test_df = df[df.index >= test_start]  # only data the model has not seen
    else:
        print("⚠️  model.pkl is from an old version - run train_model.py again for an exact split of the data.")
        test_df = df.iloc[int(len(df) * config.TRAIN_TEST_SPLIT):]
    if len(test_df) < 50:
        raise SystemExit("Too few unseen bars for a backtest - run train_model.py again or increase TRAIN_BARS.")
    print(f"Backtesting on {len(test_df)} bars ({test_df.index[0]} -> {test_df.index[-1]}), "
          f"balance {args.balance:.0f}, spread {args.spread}")

    final_balance, equity_curve, trades, stats = run_backtest(test_df, model, scaler, args.balance, args.spread)
    summarize(args.balance, final_balance, equity_curve, trades, stats)

    plt.figure(figsize=(10, 5))
    plt.plot(equity_curve)
    plt.title(f"Equity curve - {config.SYMBOL} ({test_df.index[0]:%Y-%m-%d} -> {test_df.index[-1]:%Y-%m-%d})")
    plt.xlabel("Bar")
    plt.ylabel("Equity")
    plt.grid(alpha=0.3)
    plt.tight_layout()
    plt.savefig(EQUITY_PNG, dpi=120)
    print(f"Chart: {EQUITY_PNG}")


if __name__ == "__main__":
    main()
