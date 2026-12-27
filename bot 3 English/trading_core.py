"""
trading_core.py
---------------
Shared by live_bot.py (one account) and sync_bot.py (several accounts at once):
the signal from the model, the risk checks and sending an order in ONE account.

AccountSession follows which account is logged in to the terminal (number + server). If you
switch it in MT5, the session notices by itself and goes on with the new one: a separate daily
limit, the exact symbol name at that broker, a check whether it is demo or real.

Execution costs (execution_costs.py): before a trade it checks rollover, the spread,
the cost against the target and the number of trades today; every order and every skipped
signal goes to logs/executions_<account>.csv, and the spread to logs/spread_*.csv.
"""

import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import namedtuple
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5
import numpy as np

import config
import execution_costs as ec
import news_guard
from data_utils import account_kind, resolve_symbol
from features import FEATURE_COLUMNS
from risk_manager import RiskManager, volume_floor

if os.name == "nt":
    import msvcrt
else:
    import fcntl

SIDE_NAMES = {1: "BUY", -1: "SELL", 0: "HOLD"}
TIMEFRAME_NAMES = {getattr(mt5, n): n[len("TIMEFRAME_"):] for n in dir(mt5) if n.startswith("TIMEFRAME_")}

# bar_time:   when the closed bar behind the signal opened (server time)
# side:       1 = BUY, -1 = SELL, 0 = HOLD (the class with the highest probability)
# confidence: the probability of that class; probs: {class: probability}
# atr:        the bar's ATR (in price units); SL and TP are calculated from it
# created_at: time.time() at the moment of the calculation (to check for a delay)
# close:      the price at the bar's close: the model (and the backtest) calculated with it
Signal = namedtuple("Signal", "bar_time side confidence atr probs created_at close", defaults=(None,))


def timeframe_seconds(tf) -> int:
    """Length of a bar in seconds for mt5.TIMEFRAME_* (M1..MN1)."""
    if tf < 0x4000:
        return tf * 60
    if tf < 0x8000:
        return (tf & 0x3FFF) * 3600
    return 7 * 86400 if tf == 0x8001 else 30 * 86400


def compute_signal(model, scaler, df) -> Signal:
    """df: the result of add_features() on CLOSED bars. The signal is from the last one."""
    latest = df.iloc[[-1]][FEATURE_COLUMNS]
    proba = model.predict_proba(scaler.transform(latest))[0]
    classes = [int(c) for c in model.classes_]
    best = int(np.argmax(proba))  # exactly like model.predict()
    probs = {c: float(p) for c, p in zip(classes, proba)}
    return Signal(df.index[-1], classes[best], float(proba[best]), float(df["atr"].iloc[-1]), probs, time.time(),
                  float(df["close"].iloc[-1]))


def format_signal(sig: Signal) -> str:
    conf = ", ".join(f"{SIDE_NAMES[k]}: {v:.2f}" for k, v in sorted(sig.probs.items()))
    return f"Bar {sig.bar_time} | Signal={SIDE_NAMES[sig.side]} | confidence=({conf}) | ATR={sig.atr:.5f}"


def trade_side(sig: Signal, threshold: float):
    """1 (BUY) or -1 (SELL) if the model is confident enough; otherwise None."""
    if sig.side in (1, -1) and sig.probs.get(sig.side, 0.0) >= threshold:
        return sig.side
    return None


def is_stale(last_closed, current_bar, bar_seconds, max_age_bars=2) -> bool:
    """The market has just opened after a break (weekend, holiday): the last closed
    bar is from long ago and its signal is old."""
    return (current_bar - last_closed).total_seconds() > max_age_bars * bar_seconds


def bar_close_delay(tick_time, current_bar) -> float:
    """How many seconds after the bar's close we are (by the server's clock).
    A large number = the connection was lost and the signal is already old."""
    return float(tick_time) - current_bar.timestamp()


def pick_filling_mode(symbol_info):
    """Every broker allows a different filling mode. symbol_info.filling_mode
    is a bit mask: 1 = FOK, 2 = IOC. If neither is allowed, we use RETURN."""
    flags = symbol_info.filling_mode
    if flags & 2:
        return mt5.ORDER_FILLING_IOC
    if flags & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


def normalize_price(price, symbol_info):
    """Rounds a price to the symbol's step (tick size), otherwise the broker may refuse the SL/TP."""
    tick = symbol_info.trade_tick_size or symbol_info.point
    return round(round(price / tick) * tick, symbol_info.digits)


# ---------- 10 Dec: from which price SL/TP are measured and how close to it they may be ----------
def _is_exchange(info) -> bool:
    """An exchange instrument (shares and funds such as QQQM): EXCHANGE execution or calc mode 32-39."""
    exe, calc = getattr(info, "trade_exemode", None), getattr(info, "trade_calc_mode", None)
    return exe == getattr(mt5, "SYMBOL_TRADE_EXECUTION_EXCHANGE", 3) or (isinstance(calc, int) and 32 <= calc <= 39)


def stop_anchor(symbol, info, tick, is_buy):
    """(the price SL/TP are measured from; are bid/ask stale). Usually ask (BUY) / bid (SELL).
    On the evening of 8 Dec the bid/ask of QQQM in MT5 lagged 17-47 cents behind the market (the 1-min bars kept
    going), SL/TP ended up on the wrong side of the price and the broker refused 3 of 5 orders (10016 Invalid stops).
    So for exchange instruments the last 1-min bar is checked too (otherwise tick.last): if it is far outside
    bid/ask, they are stale and SL/TP are measured from it."""
    bid, ask = float(tick.bid), float(tick.ask)
    point = float(getattr(info, "point", 0) or getattr(info, "trade_tick_size", 0) or 0.01)
    ref = 0.0
    if _is_exchange(info):
        try:
            rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 0, 1)
            # the bar must not be older than the price (e.g. yesterday's close before the open)
            if rates is not None and len(rates) and float(rates[-1]["time"]) + 180 >= float(getattr(tick, "time", 0) or 0):
                ref = float(rates[-1]["close"])
        except Exception:
            ref = 0.0
    if ref <= 0:
        ref = float(getattr(tick, "last", 0) or 0)
    # The last trade is always slightly off bid/ask; they are "stale" when it is far outside them
    # (on 8 Dec: 17-47 cents with a spread of 2 cents and a minimum stop of 5 cents).
    level = int(getattr(info, "trade_stops_level", 0) or 0) * point
    tol = max(level, 2 * max(0.0, ask - bid), 3 * point)
    if ref > 0 and (ref > ask + tol or ref < bid - tol):
        return ref, True
    return (ask if is_buy else bid), False


def fit_stops(info, tick, is_buy, lot, sl_dist, tp_dist, *, stale=False, max_widen=None):
    """-> (lot, sl_dist, tp_dist, note). The broker wants SL and TP at least 'stops level' points away from the price
    at which the position is closed (bid for BUY, ask for SELL; with stale bid/ask, from the last price). If the
    trade has them closer, both are moved away by the same factor and the lot shrinks by it: the money at SL
    and at TP stays the same (never more). Above MAX_STOP_WIDEN or below the minimum lot: lot 0 and why."""
    point = float(getattr(info, "point", 0) or getattr(info, "trade_tick_size", 0) or 0.01)
    level = max(int(getattr(info, "trade_stops_level", 0) or 0), int(getattr(info, "trade_freeze_level", 0) or 0))
    level *= point
    spread = max(0.0, float(tick.ask) - float(tick.bid))
    pad = max(2 * point, 0.25 * spread)  # the price moves while the order travels to the broker
    if stale:
        need_sl = need_tp = level + pad  # from the last price: the stale bid/ask do not count
    else:
        need_sl = spread + level + pad  # SL is compared with the price on the other side of the spread
        need_tp = max(0.0, level - spread) + pad
    f = 1.0
    if sl_dist > 0:
        f = max(f, need_sl / sl_dist)
    if tp_dist > 0:
        f = max(f, need_tp / tp_dist)
    if f <= 1.0 + 1e-9:
        return lot, sl_dist, tp_dist, ""
    d = int(getattr(info, "digits", 2) or 2)
    limit = float(getattr(config, "MAX_STOP_WIDEN", 2.0) if max_widen is None else max_widen)
    if f > limit:
        return 0.0, sl_dist, tp_dist, ("the stop is too close to the price: the broker wants at least "
                                       f"{need_sl:.{d}f}, "
                                       f"the trade has {sl_dist:.{d}f} (x{f:.1f}, the limit is x{limit:g}) - skipping")
    step = float(getattr(info, "volume_step", 0) or 0.01)
    vmin = float(getattr(info, "volume_min", 0) or step)
    new_lot = math.floor(lot / f / step + 1e-9) * step
    new_lot = volume_floor(new_lot, step)
    if new_lot < vmin - 1e-9:
        return 0.0, sl_dist, tp_dist, (f"the stop must be x{f:.2f} further away, and then the lot falls below the "
                                       f"minimum ({vmin:g}) - skipping")
    return new_lot, sl_dist * f, tp_dist * f, (f"SL/TP are moved x{f:.2f} further away (the broker wants the stop "
                                               "at least "
                                               f"{need_sl:.{d}f} from the price), lot {lot:g} -> {new_lot:g}: the loss "
                                               "at SL and the profit at TP in money stay the same")


def both_ways_stops(symbol, info, tick, price, is_buy, sl_dist, tp_dist):
    """10 Dec evening: (factor, note). QQQM got 10016 again on 10 Dec (16:45 and 18:04) after SL/TP were
    measured only from bid/ask or only from the last 1-min bar. How much further away they must be to
    be valid BOTH against bid/ask in MT5 AND against the last bar (we do not know which of the two the
    broker checks)."""
    point = float(getattr(info, "point", 0) or getattr(info, "trade_tick_size", 0) or 0.01)
    level = max(int(getattr(info, "trade_stops_level", 0) or 0), int(getattr(info, "trade_freeze_level", 0) or 0))
    level = level * point
    bid, ask = float(tick.bid), float(tick.ask)
    pad = max(2 * point, 0.25 * max(0.0, ask - bid))
    ref = 0.0
    try:
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 0, 1)
        if rates is not None and len(rates):
            ref = float(rates[-1]["close"])
    except Exception:
        ref = 0.0
    last = float(getattr(tick, "last", 0) or 0)  # for exchange instruments the broker may look at it too
    low = min(x for x in (bid, ref, last, price) if x > 0)
    high = max(ask, ref, last, price)
    if is_buy:
        need_sl, need_tp = price - low + level + pad, high - price + level + pad
    else:
        need_sl, need_tp = high - price + level + pad, price - low + level + pad
    f = max(1.0, need_sl / sl_dist if sl_dist > 0 else 1.0, need_tp / tp_dist if tp_dist > 0 else 1.0)
    return f, (f"bid/ask {bid}/{ask}, last {last or '-'}, last bar {ref or '-'}, price {price}, stop level "
               f"{level:g}: SL at least "
               f"{need_sl:.{int(getattr(info, 'digits', 2) or 2)}f}, TP at least "
               f"{need_tp:.{int(getattr(info, 'digits', 2) or 2)}f}")


def close_position(pos, *, deviation, comment="ai-close", expected_identity=None, expected_kind=None):
    """10 Dec: closes a position at the market price (an opposite trade with the same ticket).
    -> {'status': 'done' | 'error', 'price', 'text', 'retcode'}"""
    info, tick = mt5.symbol_info(pos.symbol), mt5.symbol_info_tick(pos.symbol)
    if info is None or tick is None:
        return {"status": "error", "text": f"no price for {pos.symbol}", "retcode": None}
    buy = pos.type == mt5.POSITION_TYPE_BUY
    req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": pos.symbol, "volume": float(pos.volume),
           "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY, "position": pos.ticket,
           "price": tick.bid if buy else tick.ask, "deviation": deviation, "magic": pos.magic,
           "comment": comment[:31], "type_time": mt5.ORDER_TIME_GTC, "type_filling": pick_filling_mode(info)}
    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return {"status": "error", "text": "the active MT5 account changed; the closing was refused", "retcode": None}
    res = mt5.order_send(req)
    if res is None or res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
        code = getattr(res, "retcode", None)
        why = getattr(res, "comment", "") if res is not None else str(mt5.last_error())
        return {"status": "error", "text": f"the closing failed ({code}: {why})", "retcode": code}
    return {"status": "done", "price": float(res.price or req["price"]), "text": "closed", "retcode": res.retcode}


def _deal_price(ticket):
    """The trade's price from the history (some brokers return price = 0 in the order_send result)."""
    try:
        deals = mt5.history_deals_get(ticket=ticket)
        return float(deals[0].price) if deals else None
    except Exception:
        return None


def send_order(symbol, side, lot, sl_dist, tp_dist, *, dry_run, deviation, magic, comment="ai-signal", log=None,
               journal=None, context=None, expected_identity=None, expected_kind=None):
    """
    A market order (side: 1 = BUY, -1 = SELL). With dry_run it only asks the broker
    whether it would accept it (order_check), without sending it. Returns a dict with a status:
    dry_run | done | rejected | error | skipped and a text with details.

    journal (execution_costs.ExecutionJournal) and context (account, signal, when it was calculated):
    the order is recorded in the journal: the price seen against the price received, spread, delay.
    """
    log = log or logging.getLogger("ai_bot")
    ctx = context or {}

    def note(status, **kw):
        if journal is None:
            return
        try:
            volume = kw.pop("volume", lot)
            journal.write(ec.journal_row(ctx=ctx, symbol=symbol, side=side, volume=volume, status=status, **kw))
        except Exception as e:  # the journal is secondary: it does not stop the order
            log.warning(f"The order journal is not being written ({e}). The bot goes on normally.")

    def account_changed():
        text = "the active MT5 account changed during the check; the order is skipped"
        log.error(text[0].upper() + text[1:] + ".")
        note("skipped", reason="account_changed", text=text)
        return {"status": "skipped", "reason": "account_changed", "text": text}

    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return account_changed()

    if lot <= 0:
        text = "the lot is 0 - skipping the order (the reason is in the warning above)"
        log.warning(text[0].upper() + text[1:] + ".")
        info = mt5.symbol_info(symbol)
        note("skipped", reason="lot", tick=mt5.symbol_info_tick(symbol), point=info.point if info else None, text=text)
        return {"status": "skipped", "text": text}

    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        text = f"no symbol_info/tick for {symbol} ({mt5.last_error()}) - skipping the order"
        log.error(text)
        note("error", tick=tick, text=text)
        return {"status": "error", "text": text}

    is_buy = side == 1
    # 10 Dec: SL/TP are measured from the true price (with stale bid/ask, from the last one) and at least at the
    # distance the broker allows; otherwise MT5 refuses the order (10016 Invalid stops).
    price, stale = stop_anchor(symbol, info, tick, is_buy)
    if stale:
        log.warning(f"{symbol}: bid/ask {tick.bid}/{tick.ask} are behind the market ({price}) - "
                    f"SL/TP are measured from {price}.")
    fit_lot, fit_sl, fit_tp, fit_note = fit_stops(info, tick, is_buy, lot, sl_dist, tp_dist, stale=stale)
    if fit_lot <= 0:
        text = fit_note
        log.warning(f"{'BUY' if is_buy else 'SELL'} {symbol}: {text}.")
        note("skipped", reason="stops", tick=tick, point=info.point, text=text)
        return {"status": "skipped", "reason": "stops", "text": text}
    if fit_note:
        log.info(f"{symbol}: {fit_note}.")
        lot, sl_dist, tp_dist = fit_lot, fit_sl, fit_tp
    sl = normalize_price(price - sl_dist if is_buy else price + sl_dist, info)
    tp = normalize_price(price + tp_dist if is_buy else price - tp_dist, info)

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(lot),
        "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": deviation,
        "magic": magic,
        "comment": comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": pick_filling_mode(info),
    }

    d = info.digits
    summary = f"{'BUY' if is_buy else 'SELL'} {lot} lots {symbol} @ {price:.{d}f} | SL={sl:.{d}f} TP={tp:.{d}f}"
    seen = dict(tick=tick, point=info.point or info.trade_tick_size, digits=d, requested=price, sl=sl, tp=tp)

    if dry_run:
        # order_check asks the broker whether it would accept the order, WITHOUT sending it.
        t_send = time.time()
        check = mt5.order_check(request)
        t_done = time.time()
        ok = check is not None and check.retcode == 0
        if check is None:
            verdict = f"order_check did not answer: {mt5.last_error()}"
        elif ok:
            verdict = "the broker would accept it (order_check OK)"
        else:
            verdict = f"the broker would REFUSE it ({check.retcode}: {check.comment})"
        log.info(f"[DRY RUN] I would send {summary} | {verdict}")
        note("dry_run", retcode=getattr(check, "retcode", None), t_send=t_send, t_done=t_done, text=verdict, **seen)
        return {"status": "dry_run", "text": f"{summary} | {verdict}", "lot": lot, "check_ok": ok}

    if getattr(config, "PRECHECK_ORDERS", True):
        # 4 Dec: a test before the real order. order_check asks the broker whether it would accept it (money, lot,
        # stops, market, trading allowed), without sending it. Refused -> the order is not sent.
        check = mt5.order_check(request)
        invalid_stops = getattr(mt5, "TRADE_RETCODE_INVALID_STOPS", 10016)
        if check is not None and check.retcode == invalid_stops:
            # 10 Dec evening: once more, with SL/TP far from both bid/ask and the last bar (the lot shrinks so that
            # the loss at SL and the profit at TP in money stay the same). Above MAX_STOP_WIDEN it is skipped.
            f, why = both_ways_stops(symbol, info, tick, price, is_buy, sl_dist, tp_dist)
            log.warning(f"{summary} | 10016 Invalid stops: {why}.")
            step = float(getattr(info, "volume_step", 0) or 0.01)
            vmin = float(getattr(info, "volume_min", 0) or step)
            new_lot = volume_floor(math.floor(lot / f / step + 1e-9) * step, step)
            if f > 1.0 + 1e-9 and f <= float(getattr(config, "MAX_STOP_WIDEN", 2.0)) and new_lot >= vmin - 1e-9:
                lot, sl_dist, tp_dist = new_lot, sl_dist * f, tp_dist * f
                sl = normalize_price(price - sl_dist if is_buy else price + sl_dist, info)
                tp = normalize_price(price + tp_dist if is_buy else price - tp_dist, info)
                request.update(volume=float(lot), sl=sl, tp=tp)
                summary = (f"{'BUY' if is_buy else 'SELL'} {lot} lots {symbol} @ {price:.{d}f} | "
                           f"SL={sl:.{d}f} TP={tp:.{d}f}")
                seen.update(sl=sl, tp=tp)
                log.info(f"{symbol}: second attempt with SL/TP x{f:.2f} further away: {summary}")
                check = mt5.order_check(request)
        if check is not None and check.retcode not in (0, mt5.TRADE_RETCODE_DONE):
            text = f"the test before the order refused it ({check.retcode}: {check.comment})"
            log.warning(f"{summary} | {text}")
            note("rejected", retcode=check.retcode, text=text, **seen)
            return {"status": "rejected", "text": text, "lot": lot, "retcode": check.retcode, "precheck": True}
        if check is None:
            log.warning(f"The test before the order did not answer ({mt5.last_error()}); sending it and watching "
                        "the result.")

    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return account_changed()
    t_send = time.time()
    result = mt5.order_send(request)
    t_done = time.time()
    if result is None:
        text = f"order_send returned None: {mt5.last_error()}"
        log.error(text)
        note("error", t_send=t_send, t_done=t_done, text=text, **seen)
        return {"status": "error", "text": text, "lot": lot}
    if result.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
        text = f"the order failed ({result.retcode}): {result.comment}"
        log.error(text[0].upper() + text[1:])
        note("rejected", retcode=result.retcode, t_send=t_send, t_done=t_done, text=text, **seen)
        return {"status": "rejected", "text": text, "lot": lot, "retcode": result.retcode}
    fill = result.price or (_deal_price(result.deal) if result.deal else None)
    text = (f"{'BUY' if is_buy else 'SELL'} {result.volume} lots {symbol} @ {(fill or result.price):.{d}f} | "
            f"SL={sl:.{d}f} TP={tp:.{d}f} | ticket {result.order}")
    log.info(f"Order filled: {text}")
    note("done", volume=result.volume, retcode=result.retcode, filled=fill, order=result.order, deal=result.deal,
         t_send=t_send, t_done=t_done, text=text, **seen)
    return {"status": "done", "text": text, "lot": result.volume, "ticket": result.order}


def _account_matches(expected_identity, expected_kind=None) -> bool:
    """Checks the account once more right before sending an order."""
    info = mt5.account_info()
    if info is None or (info.login, info.server) != tuple(expected_identity):
        return False
    return expected_kind is None or account_kind(info) == expected_kind


# ---------- stopping (STOP file) and PID files ----------
def stop_requested() -> bool:
    return os.path.exists(config.STOP_FILE)


def clear_stop_file(log):
    """Only when starting a bot: the STOP from the previous stop no longer applies. While the bot
    runs, the file is not deleted, so that all processes see it (and the other bot, if there is one)."""
    if stop_requested():
        try:
            os.remove(config.STOP_FILE)
            log.info("Deleted the old STOP file from the previous stop.")
        except OSError as e:
            log.warning(f"Cannot delete {config.STOP_FILE}: {e}")


def write_pid(name):
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(config.pid_file(name), "w") as f:
        f.write(str(os.getpid()))


def remove_pid(name):
    try:
        with open(config.pid_file(name)) as f:
            mine = f.read().strip() == str(os.getpid())
        if mine:
            os.remove(config.pid_file(name))
    except OSError:
        pass


def pid_alive(pid) -> bool:
    """Whether a process with this PID is still running (start_ea.py waits for the bots to stop)."""
    if os.name == "nt":
        # tasklist can hang when started from a restricted process/WindowsApps.
        # We check the PID directly, without an external process and without an endless wait.
        try:
            import ctypes
            from ctypes import wintypes

            pid = int(pid)
            if pid <= 0:
                return False
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = kernel32.OpenProcess
            open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            open_process.restype = wintypes.HANDLE
            get_exit_code = kernel32.GetExitCodeProcess
            get_exit_code.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            get_exit_code.restype = wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = (wintypes.HANDLE,)
            close_handle.restype = wintypes.BOOL

            handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                return bool(get_exit_code(handle, ctypes.byref(exit_code)) and exit_code.value == 259)
            finally:
                close_handle(handle)
        except (OSError, TypeError, ValueError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_bot_pids():
    pids = {}
    for name in ("sync_bot", "live_bot"):
        try:
            with open(config.pid_file(name)) as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            continue
        if pid_alive(pid):
            pids[name] = pid
    return pids


# ---------- only one bot at a time ----------
INSTANCE_LOCK = "bot_instance.lck"
_instance_locks = {}  # lock name -> the open file (held while the process is alive)
_probe_lock = threading.Lock()  # checks from several threads run one after another, not at once
NO_PROMPT_ENV = "AI_FOREST_NO_PROMPT"  # "1" = started from the phone: no YES question in the console


def _try_lock(f) -> bool:
    try:
        f.seek(0)
        if os.name == "nt":
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def acquire_instance_lock(wait=3.0, name=INSTANCE_LOCK) -> bool:
    """Only one bot (live_bot.py or sync_bot.py) from this folder at a time. The lock is at OS
    level: it is held while the process is alive and is released by itself when you stop it, close
    its window or it crashes. False = another bot is already running. It tries for a few seconds,
    because install_bot.py and stop_bot.py touch it for a moment when they check whether the bot is running."""
    if name in _instance_locks:
        return True
    os.makedirs(config.LOG_DIR, exist_ok=True)
    f = open(os.path.join(config.LOG_DIR, name), "a+b")
    deadline = time.monotonic() + wait
    while not _try_lock(f):
        if time.monotonic() >= deadline:
            f.close()
            return False
        time.sleep(0.2)
    _instance_locks[name] = f
    return True


def release_instance_lock(name=INSTANCE_LOCK):
    """Releases the lock before the process ends (otherwise the OS does it on exit)."""
    f = _instance_locks.pop(name, None)
    if f is not None:
        try:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        f.close()


def bot_running(name=INSTANCE_LOCK, folder=None) -> bool:
    """Whether some bot from this folder is running right now (without taking the lock). The check
    takes the lock for a moment; if it fails, it tries once more, because at that same moment another
    program may be checking it (the phone, the installer), not a bot. folder: the logs folder of
    another copy of the bot (take_over.py)."""
    if folder is None and name in _instance_locks:
        return True  # this process holds it
    folder = folder or config.LOG_DIR
    os.makedirs(folder, exist_ok=True)
    with _probe_lock:
        for attempt in range(2):
            with open(os.path.join(folder, name), "a+b") as f:
                if _try_lock(f):
                    f.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    return False
            if attempt == 0:
                time.sleep(0.15)
        return True


# ---------- keep the computer awake while the bot runs ----------
def keep_awake(on: bool) -> bool:
    """Windows: asks the system not to sleep while the bot runs (as a video
    player does). The screen can still turn off and lock. The Windows settings are not
    changed: the request applies only while the process is alive and goes away when the bot stops.
    Turned off with KEEP_PC_AWAKE = False in config.py. Called from the main thread."""
    if os.name != "nt" or (on and not getattr(config, "KEEP_PC_AWAKE", True)):
        return False
    import ctypes
    set_state = ctypes.windll.kernel32.SetThreadExecutionState
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32
    es_continuous, es_system_required = 0x80000000, 0x00000001
    return set_state(es_continuous | (es_system_required if on else 0)) != 0


def power_status():
    """The laptop's power supply: {"ac": is it on the charger, "pct": battery %, "left": seconds left}.
    None outside Windows or on an error; a desktop computer without a battery -> ac=True, pct=None.
    Only reads (GetSystemPowerStatus), changes nothing. It is needed because with a drained battery
    Windows puts the computer to sleep, and then both the bot and the city stop."""
    if os.name != "nt":
        return None
    import ctypes

    class SystemPowerStatus(ctypes.Structure):
        _fields_ = [("ac_line", ctypes.c_ubyte), ("battery_flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                    ("saver", ctypes.c_ubyte), ("life_time", ctypes.c_uint32), ("full_life_time", ctypes.c_uint32)]

    s = SystemPowerStatus()
    try:
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
            return None
    except (AttributeError, OSError):
        return None
    if s.battery_flag != 255 and s.battery_flag & 128:  # no battery (255 = unknown)
        return {"ac": True, "pct": None, "left": None}
    return {"ac": {0: False, 1: True}.get(s.ac_line), "pct": None if s.percent > 100 else int(s.percent),
            "left": None if s.life_time == 0xFFFFFFFF else int(s.life_time)}


# ---------- locking an account between processes ----------
@contextmanager
def account_lock(key, timeout=30.0):
    """Only one process on this computer (live_bot, sync_bot or another) checks the positions
    and sends an order in a given account at a time. The lock is at OS level and is released
    by itself if the process crashes. Returns a dict kept between the processes (the last trade)."""
    os.makedirs(config.LOG_DIR, exist_ok=True)
    lock_path = os.path.join(config.LOG_DIR, f"lock_{key}.lck")
    state_path = os.path.join(config.LOG_DIR, f"lock_{key}.json")
    f = open(lock_path, "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                f.seek(0)
                if os.name == "nt":
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"the account has been in use by another process for over {timeout:.0f} s")
                time.sleep(0.2)
        try:
            try:
                with open(state_path, encoding="utf-8") as sf:
                    state = json.load(sf)
            except (OSError, ValueError):
                state = {}
            if not isinstance(state, dict):  # damaged file: start clean
                state = {}
            before = dict(state)
            yield state
            if state != before:
                with open(state_path, "w", encoding="utf-8") as sf:
                    json.dump(state, sf)
        finally:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


def will_ask_yes(real_logins, assume_yes) -> bool:
    """True if confirm_real_trading will wait for YES in the console (for the status on the phone)."""
    return (bool(real_logins) and os.environ.get(NO_PROMPT_ENV) != "1" and not assume_yes
            and bool(sys.stdin) and sys.stdin.isatty())


def confirm_real_trading(real_logins, assume_yes, log) -> bool:
    """Trading with real money only after an explicit YES (or --yes with an automatic start)."""
    logins = sorted({int(x) for x in real_logins})
    if not logins:
        return False
    names = ", ".join(str(x) for x in logins)
    if os.environ.get(NO_PROMPT_ENV) == "1":  # started from the phone: nobody can type YES
        log.warning(f"This start came from the phone: in the real accounts ({names}) the bot only watches. To trade "
                    "in them, start the bot from the computer and confirm with YES.")
        return False
    if assume_yes:
        log.warning(f"--yes: LIVE trading in real accounts ({names}) is confirmed from the command line.")
        return True
    if not (sys.stdin and sys.stdin.isatty()):
        log.warning(f"The real accounts {names} are allowed, but there is no console in which you can confirm. "
                    "There the bot only watches. Start it from a terminal or with --yes.")
        return False
    print(f"\n!!! WARNING: the bot will send orders with REAL MONEY in real accounts: {names}")
    try:
        answer = input("Type YES (in capital letters) to confirm, or press Enter to refuse: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    ok = answer.strip() == "YES"
    if ok:
        log.warning(f"Confirmed: LIVE trading in real accounts {names}.")
    else:
        log.warning("Not confirmed - in the real accounts the bot only watches.")
    return ok


def _bot_keeps_algo_on() -> bool:
    """Whether the bot turns on the Algo Trading button by itself in a demo account (mt5_autostart.keep_on)."""
    try:
        import mt5_autostart
        return mt5_autostart.keep_on()
    except Exception:
        return False


# ---------- 8 Dec: the news pause and the emergency brake (for the AI bot too) ----------
_NEWS = None


def brake_block(account=None):
    """GuardResult(False, "brake", ...) after a large drop from the peak, otherwise None. The city writes
    logs/brake.json, but it may not be running exactly when the equity falls. So account =
    (AccountSession.account_key(), equity) is also compared with the recorded peak: BRAKE_DRAWDOWN_PERCENT
    below it there are no new trades, without waiting for the city."""
    try:
        with open(os.path.join(config.LOG_DIR, "brake.json"), encoding="utf-8") as f:
            state = json.load(f)
        if (state.get("tripped") or {}).get("mt5"):
            return ec.GuardResult(False, "brake", "the emergency brake is on (the equity fell from its peak) - "
                                                  "no new trades until 'Continue' on the phone")
        key, equity = account or (None, 0.0)
        peak = float((state.get("peak") or {}).get(f"mt5:{key}") or 0.0)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    percent = float(getattr(config, "BRAKE_DRAWDOWN_PERCENT", 0) or 0)
    if not getattr(config, "CITY_ENABLED", False) or percent <= 0 or peak <= 0 or equity > peak * (1 - percent / 100):
        return None
    return ec.GuardResult(False, "brake", f"the equity {equity:,.2f} is {(peak - equity) / peak * 100:.1f}% below "
                                          "its peak "
                                          f"{peak:,.2f} (the brake is at {percent:g}%) - no new trades")


def extra_entry_block(symbol, now=None, account=None):
    """GuardResult(False, ...) if there is no entry right now: a drop from the peak (brake_block) or a pause around
    important news (news_guard.py). Otherwise None."""
    global _NEWS
    now = time.time() if now is None else now
    blocked = brake_block(account)
    if blocked is not None:
        return blocked
    try:
        if _NEWS is None:  # the city downloads the calendar; without the city the AI bot downloads it itself
            _NEWS = news_guard.NewsGuard(fetch=not getattr(config, "CITY_ENABLED", True), backup=True)
        _NEWS.refresh(now)
        e = _NEWS.blocked(now, symbol)
    except Exception:
        return None
    if e is None:
        return None
    at = datetime.fromtimestamp(e["ts"]).strftime("%H:%M")
    return ec.GuardResult(False, "news", f"a pause for important news ({e['country']} {e['title']} at {at}) - "
                                         "no new trade around it")


# ---------- 10 Dec: the weekend (only the AI bot) ----------
def _friday_after(hhmm, server_ts) -> bool:
    """Is it Friday by the broker's clock (MT5 gives its time as UTC) and hhmm or later?
    Empty/wrong hhmm or no time = no."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(hhmm or ""))
    if not m or not server_ts:
        return False
    t = datetime.fromtimestamp(float(server_ts), tz=timezone.utc)
    return t.weekday() == 4 and (t.hour, t.minute) >= (int(m.group(1)), int(m.group(2)))


def weekend_entry_block(server_ts):
    """GuardResult(False, 'weekend', ...) on Friday from WEEKEND_NO_NEW_FROM (the broker's clock): a trade
    opened that late almost always stays open until the market closes. Otherwise None."""
    at = str(getattr(config, "WEEKEND_NO_NEW_FROM", "") or "").strip()
    if _friday_after(at, server_ts):
        return ec.GuardResult(False, "weekend", f"Friday after {at}: no new trades before the weekend (the position "
                                                "would stay open until Monday)")
    return None


def weekend_close_due(server_ts) -> bool:
    """Friday from WEEKEND_CLOSE_AT (the broker's clock): the AI bot closes its positions before the weekend."""
    return _friday_after(getattr(config, "WEEKEND_CLOSE_AT", ""), server_ts)


class AccountSession:
    """One MT5 account in the current process (the Python package MetaTrader5 keeps
    one connection to one terminal per process). The account is recognised by
    number AND server: the same number can exist at two brokers."""

    def __init__(self, *, log, pinned_login=None, pinned_server=None, preferred_symbol=config.SYMBOL,
                 risk_percent=config.RISK_PERCENT, max_daily_loss_percent=config.MAX_DAILY_LOSS_PERCENT,
                 max_positions=config.MAX_OPEN_POSITIONS, dry_run=True, real_logins_allowed=(),
                 real_confirmed=False):
        self.log = log
        self.pinned_login = int(pinned_login) if pinned_login else None
        self.pinned_server = pinned_server or None
        self.preferred_symbol = preferred_symbol
        self.risk_cfg = (risk_percent, max_daily_loss_percent, max_positions)
        self.dry_run = dry_run
        self.real_logins_allowed = {int(x) for x in real_logins_allowed}
        self.real_confirmed = real_confirmed
        self.login = self.kind = self.server = self.symbol = self.risk = None
        self.state, self.reason = "init", ""
        self._login_changed = False
        self._algo_off_warned = False
        # execution costs (execution_costs.py)
        self.journal = None    # every order and every skipped signal: logs/executions_<account>.csv
        self.spread = None     # the spread every minute: logs/spread_<account>_<symbol>_<month>.csv
        self.costs = None      # the report for the phone (refresh_costs)
        self._costs_due = 0.0
        self._costs_positions = None
        self._commission_per_lot = None
        self._week_archived = None
        self._warned = set()   # every cost warning is logged once
        self._weekend_retry = 0.0      # 10 Dec: closing before the weekend: when the next attempt is
        self._weekend_warned = set()   # every failure is logged once

    @property
    def identity(self):
        return (self.login, self.server)

    def account_key(self) -> str:
        return f"{self.login}_{re.sub(r'[^A-Za-z0-9._-]', '_', self.server or '')}"

    # ---------- which account is logged in ----------
    def refresh(self) -> bool:
        """True if trading is possible right now. Notices a change of account."""
        term = mt5.terminal_info()
        if term is None:
            return self._set("offline", "no connection to the MT5 terminal (is it closed?)")
        if not term.connected:
            return self._set("offline", "MT5 has no connection to the broker's server")
        info = mt5.account_info()
        if info is None:
            return self._set("offline", "there is no active account in MT5")
        # The type (demo/real) is checked every time, not only on a new number.
        if (info.login, info.server) != self.identity or account_kind(info) != self.kind:
            self._on_new_login(info)
        if not self._pin_ok():
            pin = f"{self.pinned_login}" + (f" on {self.pinned_server}" if self.pinned_server else "")
            return self._set("paused", f"MT5 is on account {info.login} ({info.server}), and the bot is pinned to "
                                       f"{pin} - "
                                       "not trading until you bring it back (the bot never changes the account "
                                       "by itself)")
        if self.symbol is None:
            try:
                symbol = resolve_symbol(self.preferred_symbol)
            except RuntimeError as e:
                return self._set("paused", str(e))
            if not mt5.symbol_select(symbol, True):  # without this the symbol's prices may not arrive
                return self._set("paused", f"cannot add {symbol} to Market Watch ({mt5.last_error()})")
            self.symbol = symbol
            if symbol != self.preferred_symbol:
                self.log.info(f"At this broker the symbol is called {symbol}.")
        self._check_algo_trading(term)
        self.risk.track_day()  # the daily limit counts from the start of the day, not from the first signal
        return self._set("ok", "")

    def _check_algo_trading(self, term):
        """Says right away (not only at the first order) if the account should send orders but the
        Algo Trading button in MT5 is off: then the broker refuses every order (10027)."""
        off = self.live_allowed() and not term.trade_allowed
        if off and not self._algo_off_warned:
            if self.kind == "demo" and _bot_keeps_algo_on():  # 3 Dec: "turn it on" invited a click
                self.log.warning("The 'Algo Trading' button in MT5 is off - the orders will be refused (10027). "
                                 "The bot will turn it on by itself; if you are at the computer and the button is red, "
                                 "one click "
                                 "turns it on right away. If it is green, do not touch it.")
            else:
                self.log.warning("The 'Algo Trading' button in MT5 is off - the orders will be refused (10027). "
                                 "Turn it on (the toolbar at the top of MT5).")
        elif self._algo_off_warned and not off and term.trade_allowed:
            self.log.info("The 'Algo Trading' button in MT5 is now on.")
        self._algo_off_warned = off

    def _pin_ok(self) -> bool:
        if self.pinned_login and self.login != self.pinned_login:
            return False
        return not (self.pinned_server and self.server != self.pinned_server)

    def _on_new_login(self, info):
        old = self.identity if self.login is not None else None
        self.login, self.kind, self.server = info.login, account_kind(info), info.server
        self.symbol = None
        self.risk = RiskManager(*self.risk_cfg, state_file=config.risk_state_file(info.login, info.server))
        self._login_changed = True
        self.journal = ec.ExecutionJournal(os.path.join(config.LOG_DIR, f"executions_{self.account_key()}.csv"),
                                           log=self.log)
        self.spread, self.costs, self._commission_per_lot, self._week_archived = None, None, None, None
        self._costs_due = 0.0
        kind = {"demo": "demo", "contest": "contest", "real": "REAL"}[self.kind]
        text = f"account {info.login} ({kind}, {info.server}) | Balance={info.balance} {info.currency}"
        if old is None:
            self.log.info(f"Connected to {text}")
        else:
            self.log.warning(f"The account in MT5 changed: {old[0]} ({old[1]}) -> {text}. Going on with the new one; "
                             "the first signal is at the close of the current bar.")
        if self._pin_ok():
            self.log.info(f"Mode for account {info.login}: {self.mode_text()}")

    def consume_login_change(self) -> bool:
        changed, self._login_changed = self._login_changed, False
        return changed

    def _set(self, state, reason) -> bool:
        if (state, reason) != (self.state, self.reason):
            if state == "ok":
                if self.state in ("offline", "paused"):
                    self.log.info("The account is ready for trading again.")
            elif reason:
                self.log.warning(reason[0].upper() + reason[1:] + ".")
            self.state, self.reason = state, reason
        return state == "ok"

    # ---------- mode ----------
    def live_allowed(self) -> bool:
        """Orders are sent on demo; a real account needs explicit permission and confirmation."""
        if self.dry_run:
            return False
        if self.kind == "demo":
            return True
        if self.kind == "real":
            return self.login in self.real_logins_allowed and self.real_confirmed
        return False

    def mode_text(self) -> str:
        if self.dry_run:
            return "DRY RUN (only logs, no orders)"
        if self.live_allowed():
            return "LIVE (sends orders)" + (" - REAL ACCOUNT" if self.kind == "real" else "")
        if self.kind == "contest":
            return "WATCHING: a contest account; orders are sent only to a demo one"
        if self.login in self.real_logins_allowed:
            return "WATCHING: a real account, the trading was not confirmed with YES at the start"
        return "WATCHING: a real account that is not allowed (see README: real accounts)"

    # ---------- trade ----------
    def execute(self, sig: Signal, *, threshold, sl_mult, tp_mult, deviation, magic,
                max_delay=None, bar_seconds=None, comment="ai-signal", max_entry_deviation_atr=None) -> dict:
        """Executes the signal in this account with its own lot, limits and checks."""
        if not self.refresh():
            return {"status": "skipped", "text": self.reason}
        if self._login_changed:  # the signal was calculated before the account changed
            return {"status": "skipped", "text": "the account in MT5 has just changed - starting from the next bar"}
        if stop_requested():
            return {"status": "skipped", "text": "there is a STOP file"}
        if max_delay is not None:
            delay = time.time() - sig.created_at
            if delay > max_delay:
                text = (f"the signal arrived after {delay:.0f} s (limit {max_delay} s) - "
                        "the price is already different, skipping")
                self.log.warning(text[0].upper() + text[1:] + ".")
                return {"status": "skipped", "text": text}

        side = trade_side(sig, threshold)
        if side is None:
            text = f"no signal that is confident enough (threshold {threshold}) - no trade this bar"
            self.log.info(text[0].upper() + text[1:] + ".")
            return {"status": "no_trade", "text": text}
        if self.risk.daily_loss_limit_hit():
            text = f"the daily loss limit is reached ({self.risk.max_daily_loss_percent}%) - no new trades today"
            self.log.warning(text[0].upper() + text[1:] + ".")
            return {"status": "skipped", "text": text}

        live = self.live_allowed()
        if not live and not self.dry_run:
            self.log.warning(f"Account {self.login}: {self.mode_text()} - only checking the order.")
        sl_dist, tp_dist = sig.atr * sl_mult, sig.atr * tp_mult
        min_gap = 0.75 * bar_seconds if bar_seconds else 0
        try:
            # The position check and the order are under one lock: two processes in one
            # account cannot both see "0 positions" at the same time and buy twice.
            with account_lock(self.account_key()) as shared:
                if not self.risk.can_open_position(self.symbol):
                    text = "there is already an open position (or the limit is reached) - waiting"
                    self.log.info(text[0].upper() + text[1:] + ".")
                    return {"status": "skipped", "text": text}
                # The server clock of THIS account (not of the computer): the same for all processes.
                tick = mt5.symbol_info_tick(self.symbol)
                now_srv = float(tick.time) if tick is not None else None
                if max_entry_deviation_atr is not None:
                    if (tick is None or sig.close is None or sig.atr is None or sig.atr <= 0
                            or max_entry_deviation_atr < 0):
                        text = "cannot check how far the price has moved from the signal - skipping"
                        self.log.warning(text[0].upper() + text[1:] + ".")
                        return {"status": "skipped", "text": text}
                    live_entry = float(tick.ask if side == 1 else tick.bid)
                    max_deviation = float(sig.atr) * float(max_entry_deviation_atr)
                    actual_deviation = abs(live_entry - float(sig.close))
                    if actual_deviation > max_deviation:
                        text = (f"the price has moved {actual_deviation:.5f} away from the signal "
                                f"(limit {max_deviation:.5f}) - skipping the entry")
                        self.log.info(text[0].upper() + text[1:] + ".")
                        return {"status": "skipped", "text": text}
                last = shared.get("last_trade_server_time")
                if live and now_srv is not None and last is not None and 0 <= now_srv - float(last) < min_gap:
                    text = (f"this account already has a trade from {(now_srv - float(last)) / 60:.0f} min ago "
                            f"(on the signal for bar {shared.get('bar')}) - a repeated signal, skipping")
                    self.log.warning(text[0].upper() + text[1:] + ".")
                    return {"status": "skipped", "text": text}
                # The costs (execution_costs.py): rollover, spread, cost against the target, trades today.
                ctx = self._order_context(sig, bar_seconds)
                info = mt5.account_info()
                account = (self.account_key(), float(info.equity)) if info is not None else None
                guard = extra_entry_block(self.symbol, account=account) or self._entry_guard(tick, tp_dist, magic)
                if guard.ok:  # 10 Dec: Friday evening, no new trade before the weekend
                    guard = weekend_entry_block(now_srv) or guard
                if not guard.ok:
                    self.log.warning(guard.text[0].upper() + guard.text[1:] + ".")
                    self._journal_skip(ctx, side, tick, guard)
                    return {"status": "skipped", "reason": guard.reason, "text": guard.text}
                lot = self.risk.calculate_lot_size(self.symbol, sl_dist)
                result = send_order(self.symbol, side, lot, sl_dist, tp_dist, dry_run=not live,
                                    deviation=deviation, magic=magic, comment=comment, log=self.log,
                                    journal=self.journal, context=ctx,
                                    expected_identity=self.identity, expected_kind=self.kind)
                if result["status"] == "done" and now_srv is not None:
                    shared.update(last_trade_server_time=now_srv, bar=str(sig.bar_time), pid=os.getpid())
                if result["status"] == "done":
                    self._costs_due = 0.0  # the report for the phone is refreshed right away
                return result
        except TimeoutError as e:
            text = f"{e} - skipping"
            self.log.warning(text[0].upper() + text[1:] + ".")
            return {"status": "skipped", "text": text}

    # ---------- 10 Dec: the weekend ----------
    def weekend_close(self, magic, deviation=None, now=None) -> int:
        """now: the broker's time (by default from the last price). On Friday from WEEKEND_CLOSE_AT it closes the AI
        bot's positions in this account (only this magic: it does not touch the city's, Telegram's or manual ones),
        so they do not stay open over the weekend. Only when the account sends real orders. An error here never
        stops the bot. -> the number closed."""
        try:
            if self.state != "ok" or self.symbol is None or not self.live_allowed():
                return 0
            if now is None:
                tick = mt5.symbol_info_tick(self.symbol)
                now = float(tick.time) if tick is not None else None
            if not weekend_close_due(now):
                return 0
            mono = time.monotonic()
            if mono < self._weekend_retry:
                return 0
            mine = [p for p in mt5.positions_get(symbol=self.symbol) or [] if getattr(p, "magic", None) == magic]
            if not mine:
                return 0
            dev = config.DEVIATION_POINTS if deviation is None else deviation
            closed = 0
            with account_lock(self.account_key(), timeout=10):
                for p in mine:
                    res = close_position(p, deviation=dev, comment="ai-weekend",
                                         expected_identity=self.identity, expected_kind=self.kind)
                    side = "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL"
                    if res["status"] == "done":
                        closed += 1
                        self.log.info(f"Weekend: closed {side} {p.volume:g} {p.symbol} (ticket {p.ticket}) @ "
                                      f"{res['price']} - the AI bot does not hold positions from Friday evening "
                                      "to Monday.")
                    else:
                        self._weekend_retry = mono + 60
                        key = (p.ticket, res.get("retcode"))
                        if key not in self._weekend_warned:
                            self._weekend_warned.add(key)
                            self.log.warning(f"Weekend: {side} {p.volume:g} {p.symbol} (ticket {p.ticket}) was not "
                                             f"closed: {res['text']}. Trying again every minute until it closes.")
            if closed:
                self._costs_due = 0.0  # the report for the phone is refreshed right away
            return closed
        except TimeoutError as e:
            self._weekend_retry = time.monotonic() + 30
            self._warn_once("weekend_lock", f"Weekend: {e} - next attempt in 30 s.")
        except Exception as e:  # noqa: BLE001  (closing before the weekend must not stop the bot)
            self._weekend_retry = time.monotonic() + 60
            self._warn_once("weekend_error", f"Weekend: the closing did not go through ({e}). Next attempt in "
                                             "a minute.")
        return 0

    # ---------- execution costs (execution_costs.py) ----------
    def _warn_once(self, key, text):
        if key not in self._warned:
            self._warned.add(key)
            self.log.warning(text)

    def _symbol_money(self):
        """(point, money for a 1.0 price move at 1 lot) for the symbol, or (None, 0.0)."""
        info = mt5.symbol_info(self.symbol) if self.symbol else None
        if info is None:
            return None, 0.0
        point = info.point or info.trade_tick_size or None
        mpp = info.trade_tick_value / info.trade_tick_size if info.trade_tick_size else 0.0
        return point, mpp

    def commission_per_lot(self) -> float:
        """Commission per lot (opening + closing): learned from the trades, otherwise from config.py."""
        if self._commission_per_lot is not None:
            return self._commission_per_lot
        return float(getattr(config, "COMMISSION_PER_LOT", 0.0) or 0.0)

    def _history(self, lo, hi):
        """The deals with a (broker) time between lo and hi. MT5 interprets the limits differently
        depending on the version, so we ask with a day to spare and filter ourselves. None on an error."""
        deals = mt5.history_deals_get(int(lo) - 2 * 86400, int(hi) + 2 * 86400)
        if deals is None:
            self._warn_once("history", f"MT5 did not return the history of the trades ({mt5.last_error()}) - the "
                                       "report on the "
                                       "costs and the limit of trades per day will be updated later.")
            return None
        return [d for d in deals if lo <= d.time <= hi]

    def trades_today(self, server_now, magic) -> int:
        """How many positions the bot (this magic) has opened since midnight by the broker's clock."""
        day0 = int(server_now) // 86400 * 86400
        deals = self._history(day0, server_now + 3600)
        if not deals:
            return 0
        return len({d.position_id for d in deals if d.entry == 0 and d.magic == magic})

    def _order_context(self, sig, bar_seconds, source="ai"):
        """What we know about the signal: it goes into the journal with the order."""
        try:
            bar_close = sig.bar_time.timestamp() + bar_seconds if bar_seconds else None
        except (AttributeError, TypeError, ValueError):
            bar_close = None
        return {"login": self.login, "server": self.server, "source": source, "signal": str(sig.bar_time),
                "signal_price": getattr(sig, "close", None), "created_at": sig.created_at, "bar_close": bar_close,
                "typical": self.spread.typical() if self.spread is not None else None}

    def _entry_guard(self, tick, tp_dist, magic):
        """The checks before a trade (execution_costs.check_entry)."""
        if tick is None:
            return ec.GuardResult(True, "", "")  # without a price send_order will refuse by itself
        settings = ec.guard_settings(config)
        point, mpp = self._symbol_money()
        spread = float(tick.ask) - float(tick.bid)
        cost = spread + (self.commission_per_lot() / mpp if mpp else 0.0)
        trades = self.trades_today(float(tick.time), magic) if int(settings["max_trades_per_day"] or 0) > 0 else 0
        return ec.check_entry(now_utc=datetime.now(timezone.utc), spread_points=spread / point if point else None,
                              typical_points=self.spread.typical() if self.spread is not None else None,
                              cost_price=cost, tp_dist=tp_dist, trades_today=trades, settings=settings)

    def _journal_skip(self, ctx, side, tick, guard):
        if self.journal is None:
            return
        try:
            point, _mpp = self._symbol_money()
            self.journal.write(ec.journal_row(ctx=ctx, symbol=self.symbol, side=side, volume=0, status="skipped",
                                              reason=guard.reason, tick=tick, point=point, text=guard.text))
        except Exception as e:
            self._warn_once("journal", f"The order journal is not being written ({e}). The bot goes on normally.")

    def sample_spread(self):
        """The current spread -> SpreadTracker (one line per minute in logs/spread_*.csv). Called every few
        seconds (account_worker.py, live_bot.py). An error here never stops trading."""
        if self.state != "ok" or self.symbol is None:
            return
        try:
            if self.spread is None:
                point, _mpp = self._symbol_money()
                if point is None:
                    return
                symbol = re.sub(r"[^A-Za-z0-9._-]", "_", self.symbol)
                path = os.path.join(config.LOG_DIR, f"spread_{self.account_key()}_{symbol}_{{month}}.csv")
                self.spread = ec.SpreadTracker(path, point, log=self.log)
            self.spread.sample(mt5.symbol_info_tick(self.symbol))
        except Exception as e:
            self._warn_once("spread", f"Cannot write the spread ({e}). The bot goes on normally.")

    def refresh_costs(self, force=False):
        """The cost report (the last COST_REPORT_DAYS days) for the phone: every few minutes, right
        after a trade and when the number of open positions changes (SL or TP closed one)."""
        if self.state != "ok" or self.symbol is None or self.journal is None:
            return
        self.journal.flush()  # rows waiting for the file to be released (open in Excel)
        try:
            n_pos = mt5.positions_total()
        except Exception:
            n_pos = None
        now = time.monotonic()
        if not force and now < self._costs_due and n_pos == self._costs_positions:
            return
        self._costs_due = now + 60 * max(1.0, float(getattr(config, "COST_REPORT_REFRESH_MINUTES", 10)))
        self._costs_positions = n_pos
        try:
            self.costs = self._build_costs()
        except Exception as e:
            self._warn_once("costs", f"Cannot calculate the report on the costs ({e}). The bot goes on normally.")

    def _magics(self):
        out = {int(config.MAGIC_NUMBER): "ai"}
        tg = getattr(config, "TELEGRAM_MAGIC", None)
        if tg is not None:
            out[int(tg)] = "telegram"
        return out

    def _build_costs(self):
        acct, tick = mt5.account_info(), mt5.symbol_info_tick(self.symbol)
        point, mpp = self._symbol_money()
        if acct is None or point is None:
            return self.costs
        offset = self.spread.offset if self.spread is not None else None
        # Now by the broker's clock: the last price (may be from a little earlier) or the
        # computer's clock + the broker's time zone, whichever is later.
        server_now = max(float(tick.time) if tick is not None else 0.0,
                         time.time() + offset if offset is not None else 0.0) or time.time()
        days = max(1, int(getattr(config, "COST_REPORT_DAYS", 7)))
        this_week, prev_week = ec.week_bounds(server_now)
        lo = min(server_now - days * 86400, prev_week) - 7 * 86400  # positions opened earlier
        deals = self._history(lo, server_now + 86400)
        if deals is None:
            return self.costs
        rows = self.journal.read(since_server=lo)
        magics = self._magics()
        common = dict(magics=magics, point=point, money_per_price=mpp, currency=acct.currency, server_offset=offset)
        summary = ec.summarize(deals, rows, start=server_now - days * 86400, end=server_now + 3600, **common)
        learned = ec.learned_commission_per_lot(summary)
        if learned is not None:
            self._commission_per_lot = learned
        self._archive_week(deals, rows, this_week, prev_week, common)
        return self._phone_costs(summary, point, mpp, server_now, days)

    def _archive_week(self, deals, rows, this_week, prev_week, common):
        """The weekly report in logs/reports/ (CSV by trades + JSON) once, at the start of the new week."""
        label = ec.week_label(prev_week)
        if self._week_archived == label:
            return
        folder = getattr(config, "REPORTS_DIR", os.path.join(config.LOG_DIR, "reports"))
        base = os.path.join(folder, f"costs_{self.account_key()}_{label}")
        if not os.path.exists(base + ".json"):
            week = ec.summarize(deals, rows, start=prev_week, end=this_week, **common)
            if week["trades"] or week["orders"]["done"] or week["orders"]["rejected"] or any(week["skips"].values()):
                ec.write_week_archive(folder, self.account_key(), label, week)
                self.log.info(f"The weekly report on the costs ({label}): {base}.csv")
        self._week_archived = label

    def _phone_costs(self, summary, point, mpp, server_now, days):
        """Only what the phone shows (logs/status.json is written every 5 s)."""
        settings = ec.guard_settings(config)
        now_utc = datetime.now(timezone.utc)
        tr = self.spread
        by_hour, hours_kind, minutes = tr.by_hour(days) if tr is not None else ([None] * 24, "broker", 0)
        rollover_hours, rollover_now = [], False
        if settings["rollover"]:
            start, end = ec.rollover_window(now_utc, settings["rollover_before"], settings["rollover_after"])
            rollover_now = start <= now_utc < end
            if hours_kind == "local":
                span = int((end - start).total_seconds() // 60)
                rollover_hours = sorted({(start + timedelta(minutes=m)).astimezone().hour
                                         for m in range(0, max(span, 1), 5)})
        max_trades = int(settings["max_trades_per_day"] or 0)
        out = {k: summary[k] for k in ("trades", "wins", "net", "before", "costs", "total_costs", "biggest",
                                       "unmatched", "open", "currency", "skips", "orders", "timing", "last")}
        out.update(
            days=days, updated=time.time(),
            by_source={src: {k: v[k] for k in ("trades", "net", "before", "total_costs")}
                       for src, v in summary["by_source"].items()},
            spread={"now": None if tr is None or tr.current() is None else round(tr.current(), 1),
                    "typical": None if tr is None or tr.typical() is None else round(tr.typical(), 1),
                    "point": point, "money_per_point_lot": round(point * mpp, 6), "by_hour": by_hour,
                    "hours": hours_kind, "minutes": minutes},
            guards={"text": ec.guards_text(settings, now_utc), "rollover_hours": rollover_hours,
                    "rollover_now": rollover_now, "max_trades": max_trades,
                    "trades_today": self.trades_today(server_now, int(config.MAGIC_NUMBER)) if max_trades else None,
                    "commission_per_lot": round(self.commission_per_lot(), 2)})
        return out
