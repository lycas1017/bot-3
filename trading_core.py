"""
trading_core.py
---------------
Общото между live_bot.py (една сметка) и sync_bot.py (няколко сметки наведнъж):
сигнал от модела, проверки за риск и пращане на поръчка в ЕДНА сметка.

AccountSession следи коя сметка е логната в терминала (номер + сървър). Ако я
смениш в MT5, сесията го засича сама и продължава с новата: отделен дневен
лимит, точното име на символа при този брокер, проверка дали е демо или реална.

Разходите при изпълнение (execution_costs.py): преди сделка се проверяват rollover,
спредът, разходът спрямо целта и броят сделки за деня; всяка поръчка и всеки пропуснат
сигнал отиват в logs/executions_<сметка>.csv, а спредът - в logs/spread_*.csv.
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

# bar_time:   кога е отворила затворената свещ, по която е сигналът (време на сървъра)
# side:       1 = BUY, -1 = SELL, 0 = HOLD (класът с най-голяма вероятност)
# confidence: вероятността на този клас; probs: {клас: вероятност}
# atr:        ATR на свещта (в единици цена), от него се смятат SL и TP
# created_at: time.time() в момента на изчисляване (за проверка за закъснение)
# close:      цената при затварянето на свещта: с нея сметна моделът (и бектестът)
Signal = namedtuple("Signal", "bar_time side confidence atr probs created_at close", defaults=(None,))


def timeframe_seconds(tf) -> int:
    """Продължителност на свещта в секунди за mt5.TIMEFRAME_* (M1..MN1)."""
    if tf < 0x4000:
        return tf * 60
    if tf < 0x8000:
        return (tf & 0x3FFF) * 3600
    return 7 * 86400 if tf == 0x8001 else 30 * 86400


def compute_signal(model, scaler, df) -> Signal:
    """df: резултатът от add_features() върху ЗАТВОРЕНИ свещи. Сигнал по последната."""
    latest = df.iloc[[-1]][FEATURE_COLUMNS]
    proba = model.predict_proba(scaler.transform(latest))[0]
    classes = [int(c) for c in model.classes_]
    best = int(np.argmax(proba))  # точно както model.predict()
    probs = {c: float(p) for c, p in zip(classes, proba)}
    return Signal(df.index[-1], classes[best], float(proba[best]), float(df["atr"].iloc[-1]), probs, time.time(),
                  float(df["close"].iloc[-1]))


def format_signal(sig: Signal) -> str:
    conf = ", ".join(f"{SIDE_NAMES[k]}: {v:.2f}" for k, v in sorted(sig.probs.items()))
    return f"Свещ {sig.bar_time} | Сигнал={SIDE_NAMES[sig.side]} | увереност=({conf}) | ATR={sig.atr:.5f}"


def trade_side(sig: Signal, threshold: float):
    """1 (BUY) или -1 (SELL), ако моделът е достатъчно уверен; иначе None."""
    if sig.side in (1, -1) and sig.probs.get(sig.side, 0.0) >= threshold:
        return sig.side
    return None


def is_stale(last_closed, current_bar, bar_seconds, max_age_bars=2) -> bool:
    """Пазарът току-що е отворил след пауза (уикенд, празник): последната затворена
    свещ е отдавна и сигналът от нея е стар."""
    return (current_bar - last_closed).total_seconds() > max_age_bars * bar_seconds


def bar_close_delay(tick_time, current_bar) -> float:
    """Колко секунди след затварянето на свещта сме (по часовника на сървъра).
    Голямо число = връзката е прекъсвала и сигналът вече е стар."""
    return float(tick_time) - current_bar.timestamp()


def pick_filling_mode(symbol_info):
    """Всеки брокер разрешава различен режим на изпълнение. symbol_info.filling_mode
    е битова маска: 1 = FOK, 2 = IOC. Ако нито един не е разрешен, ползваме RETURN."""
    flags = symbol_info.filling_mode
    if flags & 2:
        return mt5.ORDER_FILLING_IOC
    if flags & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


def normalize_price(price, symbol_info):
    """Закръгля цена до стъпката на символа (tick size), иначе брокерът може да откаже SL/TP."""
    tick = symbol_info.trade_tick_size or symbol_info.point
    return round(round(price / tick) * tick, symbol_info.digits)


# ---------- 10.12: от коя цена се мерят SL/TP и колко близо до нея може ----------
def _is_exchange(info) -> bool:
    """Борсов инструмент (акции и фондове като QQQM): изпълнение EXCHANGE или calc mode 32-39."""
    exe, calc = getattr(info, "trade_exemode", None), getattr(info, "trade_calc_mode", None)
    return exe == getattr(mt5, "SYMBOL_TRADE_EXECUTION_EXCHANGE", 3) or (isinstance(calc, int) and 32 <= calc <= 39)


def stop_anchor(symbol, info, tick, is_buy):
    """(цената, от която се мерят SL/TP; остарели ли са bid/ask). Обикновено ask (BUY) / bid (SELL).
    08.12 вечерта bid/ask на QQQM в MT5 изоставаха с 17-47 цента от пазара (1-мин свещите вървяха), SL/TP
    излизаха от грешната страна на цената и брокерът отказа 3 от 5 поръчки (10016 Invalid stops). Затова
    при борсовите инструменти се гледа и последната 1-мин свещ (иначе tick.last): ако е далеч извън bid/ask,
    bid/ask са стари и SL/TP се мерят от нея."""
    bid, ask = float(tick.bid), float(tick.ask)
    point = float(getattr(info, "point", 0) or getattr(info, "trade_tick_size", 0) or 0.01)
    ref = 0.0
    if _is_exchange(info):
        try:
            rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 0, 1)
            # свещта не бива да е по-стара от цената (напр. вчерашното затваряне преди отварянето)
            if rates is not None and len(rates) and float(rates[-1]["time"]) + 180 >= float(getattr(tick, "time", 0) or 0):
                ref = float(rates[-1]["close"])
        except Exception:
            ref = 0.0
    if ref <= 0:
        ref = float(getattr(tick, "last", 0) or 0)
    # Последната сделка винаги е малко встрани от bid/ask; "стари" са, когато е далеч извън тях
    # (на 08.12: 17-47 цента при спред 2 цента и минимален стоп 5 цента).
    level = int(getattr(info, "trade_stops_level", 0) or 0) * point
    tol = max(level, 2 * max(0.0, ask - bid), 3 * point)
    if ref > 0 and (ref > ask + tol or ref < bid - tol):
        return ref, True
    return (ask if is_buy else bid), False


def fit_stops(info, tick, is_buy, lot, sl_dist, tp_dist, *, stale=False, max_widen=None):
    """-> (лот, sl_dist, tp_dist, бележка). Брокерът иска SL и TP поне 'stops level' точки от цената, на
    която позицията се затваря (bid при BUY, ask при SELL; при стари bid/ask - от последната цена). Ако
    сделката ги дава по-близо, двата се отдалечават с еднакъв множител, а лотът пада със същия: парите при SL
    и при TP остават същите (никога повече). Над MAX_STOP_WIDEN или под минималния лот: лот 0 и защо."""
    point = float(getattr(info, "point", 0) or getattr(info, "trade_tick_size", 0) or 0.01)
    level = max(int(getattr(info, "trade_stops_level", 0) or 0), int(getattr(info, "trade_freeze_level", 0) or 0))
    level *= point
    spread = max(0.0, float(tick.ask) - float(tick.bid))
    pad = max(2 * point, 0.25 * spread)  # цената мърда, докато поръчката стигне до брокера
    if stale:
        need_sl = need_tp = level + pad  # от последната цена: старите bid/ask не важат
    else:
        need_sl = spread + level + pad  # SL се сравнява с цената от другата страна на спреда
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
        return 0.0, sl_dist, tp_dist, (f"стопът е твърде близо до цената: брокерът иска поне {need_sl:.{d}f}, "
                                      f"сделката дава {sl_dist:.{d}f} (x{f:.1f}, лимитът е x{limit:g}) - пропускам")
    step = float(getattr(info, "volume_step", 0) or 0.01)
    vmin = float(getattr(info, "volume_min", 0) or step)
    new_lot = math.floor(lot / f / step + 1e-9) * step
    new_lot = volume_floor(new_lot, step)
    if new_lot < vmin - 1e-9:
        return 0.0, sl_dist, tp_dist, (f"стопът трябва да е x{f:.2f} по-далеч, а тогава лотът пада под "
                                      f"минималния ({vmin:g}) - пропускам")
    return new_lot, sl_dist * f, tp_dist * f, (f"SL/TP са отдалечени x{f:.2f} (брокерът иска стоп поне "
                                              f"{need_sl:.{d}f} от цената), лот {lot:g} -> {new_lot:g}: загубата "
                                              "при SL и печалбата при TP в пари остават същите")


def both_ways_stops(symbol, info, tick, price, is_buy, sl_dist, tp_dist):
    """10.12 вечер: (множител, бележка). QQQM пак получи 10016 на 10.12 (16:45 и 18:04), след като SL/TP се
    мереха или само от bid/ask, или само от последната 1-мин свещ. Колко по-далеч трябва да са, за да
    са валидни И спрямо bid/ask в MT5, И спрямо последната свещ (която от двете проверява брокерът - не
    знаем)."""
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
    last = float(getattr(tick, "last", 0) or 0)  # при борсовите инструменти брокерът може да гледа и нея
    low = min(x for x in (bid, ref, last, price) if x > 0)
    high = max(ask, ref, last, price)
    if is_buy:
        need_sl, need_tp = price - low + level + pad, high - price + level + pad
    else:
        need_sl, need_tp = high - price + level + pad, price - low + level + pad
    f = max(1.0, need_sl / sl_dist if sl_dist > 0 else 1.0, need_tp / tp_dist if tp_dist > 0 else 1.0)
    return f, (f"bid/ask {bid}/{ask}, last {last or '-'}, последна свещ {ref or '-'}, цена {price}, стоп ниво "
               f"{level:g}: SL поне "
               f"{need_sl:.{int(getattr(info, 'digits', 2) or 2)}f}, TP поне "
               f"{need_tp:.{int(getattr(info, 'digits', 2) or 2)}f}")


def close_position(pos, *, deviation, comment="ai-close", expected_identity=None, expected_kind=None):
    """10.12: затваря позиция на пазарна цена (обратна сделка със същия тикет).
    -> {'status': 'done' | 'error', 'price', 'text', 'retcode'}"""
    info, tick = mt5.symbol_info(pos.symbol), mt5.symbol_info_tick(pos.symbol)
    if info is None or tick is None:
        return {"status": "error", "text": f"няма цена за {pos.symbol}", "retcode": None}
    buy = pos.type == mt5.POSITION_TYPE_BUY
    req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": pos.symbol, "volume": float(pos.volume),
           "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY, "position": pos.ticket,
           "price": tick.bid if buy else tick.ask, "deviation": deviation, "magic": pos.magic,
           "comment": comment[:31], "type_time": mt5.ORDER_TIME_GTC, "type_filling": pick_filling_mode(info)}
    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return {"status": "error", "text": "активната MT5 сметка се смени; отказах затварянето", "retcode": None}
    res = mt5.order_send(req)
    if res is None or res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
        code = getattr(res, "retcode", None)
        why = getattr(res, "comment", "") if res is not None else str(mt5.last_error())
        return {"status": "error", "text": f"затварянето се провали ({code}: {why})", "retcode": code}
    return {"status": "done", "price": float(res.price or req["price"]), "text": "затворена", "retcode": res.retcode}


def _deal_price(ticket):
    """Цената на сделката от историята (някои брокери връщат price = 0 в резултата от order_send)."""
    try:
        deals = mt5.history_deals_get(ticket=ticket)
        return float(deals[0].price) if deals else None
    except Exception:
        return None


def send_order(symbol, side, lot, sl_dist, tp_dist, *, dry_run, deviation, magic, comment="ai-signal", log=None,
               journal=None, context=None, expected_identity=None, expected_kind=None):
    """
    Пазарна поръчка (side: 1 = BUY, -1 = SELL). При dry_run само пита брокера
    дали би я приел (order_check), без да я праща. Връща dict със status:
    dry_run | done | rejected | error | skipped и text с подробности.

    journal (execution_costs.ExecutionJournal) и context (сметка, сигнал, кога е сметнат):
    поръчката се записва в дневника - видяната цена срещу получената, спред, закъснение.
    """
    log = log or logging.getLogger("ai_bot")
    ctx = context or {}

    def note(status, **kw):
        if journal is None:
            return
        try:
            volume = kw.pop("volume", lot)
            journal.write(ec.journal_row(ctx=ctx, symbol=symbol, side=side, volume=volume, status=status, **kw))
        except Exception as e:  # дневникът е второстепенен: не спира поръчката
            log.warning(f"Дневникът на поръчките не се записа ({e}). Ботът продължава нормално.")

    def account_changed():
        text = "активната MT5 сметка се смени по време на проверката; поръчката е пропусната"
        log.error(text[0].upper() + text[1:] + ".")
        note("skipped", reason="account_changed", text=text)
        return {"status": "skipped", "reason": "account_changed", "text": text}

    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return account_changed()

    if lot <= 0:
        text = "лотът е 0 - пропускам поръчката (причината е в предупреждението по-горе)"
        log.warning(text[0].upper() + text[1:] + ".")
        info = mt5.symbol_info(symbol)
        note("skipped", reason="lot", tick=mt5.symbol_info_tick(symbol), point=info.point if info else None, text=text)
        return {"status": "skipped", "text": text}

    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        text = f"няма symbol_info/tick за {symbol} ({mt5.last_error()}) - пропускам поръчката"
        log.error(text)
        note("error", tick=tick, text=text)
        return {"status": "error", "text": text}

    is_buy = side == 1
    # 10.12: SL/TP се мерят от истинската цена (при стари bid/ask - от последната) и поне на разстоянието,
    # което брокерът позволява; иначе MT5 отказва поръчката (10016 Invalid stops).
    price, stale = stop_anchor(symbol, info, tick, is_buy)
    if stale:
        log.warning(f"{symbol}: bid/ask {tick.bid}/{tick.ask} изостават от пазара ({price}) - "
                    f"SL/TP се мерят от {price}.")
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
    summary = f"{'BUY' if is_buy else 'SELL'} {lot} лота {symbol} @ {price:.{d}f} | SL={sl:.{d}f} TP={tp:.{d}f}"
    seen = dict(tick=tick, point=info.point or info.trade_tick_size, digits=d, requested=price, sl=sl, tp=tp)

    if dry_run:
        # order_check пита брокера дали би приел поръчката, БЕЗ да я изпраща.
        t_send = time.time()
        check = mt5.order_check(request)
        t_done = time.time()
        ok = check is not None and check.retcode == 0
        if check is None:
            verdict = f"order_check не отговори: {mt5.last_error()}"
        elif ok:
            verdict = "брокерът би я приел (order_check OK)"
        else:
            verdict = f"брокерът би я ОТКАЗАЛ ({check.retcode}: {check.comment})"
        log.info(f"[DRY RUN] Щях да пратя {summary} | {verdict}")
        note("dry_run", retcode=getattr(check, "retcode", None), t_send=t_send, t_done=t_done, text=verdict, **seen)
        return {"status": "dry_run", "text": f"{summary} | {verdict}", "lot": lot, "check_ok": ok}

    if getattr(config, "PRECHECK_ORDERS", True):
        # 04.12: тест преди истинската поръчка. order_check пита брокера дали би я приел (пари, лот,
        # стопове, пазар, разрешена търговия), без да я праща. Отказ -> поръчката не тръгва.
        check = mt5.order_check(request)
        invalid_stops = getattr(mt5, "TRADE_RETCODE_INVALID_STOPS", 10016)
        if check is not None and check.retcode == invalid_stops:
            # 10.12 вечер: веднъж още, със SL/TP далеч и от bid/ask, и от последната свещ (лотът пада толкова,
            # че загубата при SL и печалбата при TP в пари остават същите). Над MAX_STOP_WIDEN - пропуска.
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
                summary = f"{'BUY' if is_buy else 'SELL'} {lot} лота {symbol} @ {price:.{d}f} | SL={sl:.{d}f} TP={tp:.{d}f}"
                seen.update(sl=sl, tp=tp)
                log.info(f"{symbol}: втори опит със SL/TP x{f:.2f} по-далеч: {summary}")
                check = mt5.order_check(request)
        if check is not None and check.retcode not in (0, mt5.TRADE_RETCODE_DONE):
            text = f"тестът преди поръчката я отказа ({check.retcode}: {check.comment})"
            log.warning(f"{summary} | {text}")
            note("rejected", retcode=check.retcode, text=text, **seen)
            return {"status": "rejected", "text": text, "lot": lot, "retcode": check.retcode, "precheck": True}
        if check is None:
            log.warning(f"Тестът преди поръчката не отговори ({mt5.last_error()}); пращам я и гледам резултата.")

    if expected_identity is not None and not _account_matches(expected_identity, expected_kind):
        return account_changed()
    t_send = time.time()
    result = mt5.order_send(request)
    t_done = time.time()
    if result is None:
        text = f"order_send върна None: {mt5.last_error()}"
        log.error(text)
        note("error", t_send=t_send, t_done=t_done, text=text, **seen)
        return {"status": "error", "text": text, "lot": lot}
    if result.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
        text = f"поръчката се провали ({result.retcode}): {result.comment}"
        log.error(text[0].upper() + text[1:])
        note("rejected", retcode=result.retcode, t_send=t_send, t_done=t_done, text=text, **seen)
        return {"status": "rejected", "text": text, "lot": lot, "retcode": result.retcode}
    fill = result.price or (_deal_price(result.deal) if result.deal else None)
    text = (f"{'BUY' if is_buy else 'SELL'} {result.volume} лота {symbol} @ {(fill or result.price):.{d}f} | "
            f"SL={sl:.{d}f} TP={tp:.{d}f} | тикет {result.order}")
    log.info(f"Поръчка изпълнена: {text}")
    note("done", volume=result.volume, retcode=result.retcode, filled=fill, order=result.order, deal=result.deal,
         t_send=t_send, t_done=t_done, text=text, **seen)
    return {"status": "done", "text": text, "lot": result.volume, "ticket": result.order}


def _account_matches(expected_identity, expected_kind=None) -> bool:
    """Проверява сметката още веднъж непосредствено преди изпращането на поръчка."""
    info = mt5.account_info()
    if info is None or (info.login, info.server) != tuple(expected_identity):
        return False
    return expected_kind is None or account_kind(info) == expected_kind


# ---------- спиране (файл STOP) и PID файлове ----------
def stop_requested() -> bool:
    return os.path.exists(config.STOP_FILE)


def clear_stop_file(log):
    """Само при пускане на бот: STOP от предишното спиране вече не важи. Докато ботът
    работи, файлът не се трие, за да го видят всички процеси (и другият бот, ако има)."""
    if stop_requested():
        try:
            os.remove(config.STOP_FILE)
            log.info("Изтрих стария файл STOP от предишното спиране.")
        except OSError as e:
            log.warning(f"Не мога да изтрия {config.STOP_FILE}: {e}")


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
    """Дали процес с този PID още върви (start_ea.py чака ботовете да спрат)."""
    if os.name == "nt":
        # tasklist може да увисне при стартиране от ограничен процес/WindowsApps.
        # Проверяваме PID директно, без външен процес и без неограничено изчакване.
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


# ---------- само един бот наведнъж ----------
INSTANCE_LOCK = "bot_instance.lck"
_instance_locks = {}  # име на ключалката -> отворения файл (държи се, докато процесът е жив)
_probe_lock = threading.Lock()  # проверките от няколко нишки една след друга, не наведнъж
NO_PROMPT_ENV = "AI_FOREST_NO_PROMPT"  # "1" = пуснат от телефона: без въпрос YES в конзолата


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
    """Само един бот (live_bot.py или sync_bot.py) от тази папка в даден момент. Ключалката е
    на ниво ОС: държи се, докато процесът е жив, и се освобождава сама, щом го спреш, затвориш
    прозореца му или падне. False = друг бот вече работи. Опитва няколко секунди, защото
    install_bot.py и stop_bot.py я пипат за миг, когато проверяват дали ботът работи."""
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
    """Освобождава ключалката преди края на процеса (иначе ОС го прави сама при изход)."""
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


def bot_running(name=INSTANCE_LOCK) -> bool:
    """Дали някой бот от тази папка работи в момента (без да заема ключалката). Проверката
    взема ключалката за миг; ако не успее, опитва още веднъж, защото в същия миг може да я
    проверява друга програма (телефонът, инсталаторът), а не бот."""
    if name in _instance_locks:
        return True  # този процес я държи
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with _probe_lock:
        for attempt in range(2):
            with open(os.path.join(config.LOG_DIR, name), "a+b") as f:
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


# ---------- компютърът да не заспива, докато ботът работи ----------
def keep_awake(on: bool) -> bool:
    """Windows: молба към системата да не заспива, докато ботът работи (както прави видео
    плейър). Екранът пак може да изгасне и да се заключи. Настройките на Windows не се
    променят: молбата важи само докато процесът е жив и изчезва сама, щом ботът спре.
    Изключва се с KEEP_PC_AWAKE = False в config.py. Вика се от главната нишка."""
    if os.name != "nt" or (on and not getattr(config, "KEEP_PC_AWAKE", True)):
        return False
    import ctypes
    set_state = ctypes.windll.kernel32.SetThreadExecutionState
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32
    es_continuous, es_system_required = 0x80000000, 0x00000001
    return set_state(es_continuous | (es_system_required if on else 0)) != 0


def power_status():
    """Захранването на лаптопа: {"ac": на зарядно ли е, "pct": % батерия, "left": секунди до края}.
    None извън Windows или при грешка; настолен компютър без батерия -> ac=True, pct=None.
    Само чете (GetSystemPowerStatus), нищо не променя. Нужно е, защото при изтощена батерия
    Windows приспива компютъра и тогава и ботът, и градът спират."""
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
    if s.battery_flag != 255 and s.battery_flag & 128:  # няма батерия (255 = неизвестно)
        return {"ac": True, "pct": None, "left": None}
    return {"ac": {0: False, 1: True}.get(s.ac_line), "pct": None if s.percent > 100 else int(s.percent),
            "left": None if s.life_time == 0xFFFFFFFF else int(s.life_time)}


# ---------- заключване на сметка между процеси ----------
@contextmanager
def account_lock(key, timeout=30.0):
    """Само един процес на този компютър (live_bot, sync_bot или друг) проверява позициите
    и праща поръчка в дадена сметка в даден момент. Ключалката е на ниво ОС и се освобождава
    сама, ако процесът падне. Връща речник, който се пази между процесите (последна сделка)."""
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
                    raise TimeoutError(f"сметката е заета от друг процес над {timeout:.0f} s")
                time.sleep(0.2)
        try:
            try:
                with open(state_path, encoding="utf-8") as sf:
                    state = json.load(sf)
            except (OSError, ValueError):
                state = {}
            if not isinstance(state, dict):  # повреден файл: започваме на чисто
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
    """True, ако confirm_real_trading ще чака YES в конзолата (за статуса в телефона)."""
    return (bool(real_logins) and os.environ.get(NO_PROMPT_ENV) != "1" and not assume_yes
            and bool(sys.stdin) and sys.stdin.isatty())


def confirm_real_trading(real_logins, assume_yes, log) -> bool:
    """Търговия с истински пари само след изрично YES (или --yes при автоматичен старт)."""
    logins = sorted({int(x) for x in real_logins})
    if not logins:
        return False
    names = ", ".join(str(x) for x in logins)
    if os.environ.get(NO_PROMPT_ENV) == "1":  # пуснат от телефона: никой не може да напише YES
        log.warning(f"Пуснат от телефона: в реалните сметки ({names}) ботът само наблюдава. За търговия "
                    "в тях пусни бота от компютъра и потвърди с YES.")
        return False
    if assume_yes:
        log.warning(f"--yes: търговията НА ЖИВО в реални сметки ({names}) е потвърдена от командния ред.")
        return True
    if not (sys.stdin and sys.stdin.isatty()):
        log.warning(f"Реалните сметки {names} са разрешени, но няма конзола, в която да потвърдиш. "
                    "Там ботът само наблюдава. Пусни го от терминал или с --yes.")
        return False
    print(f"\n!!! ВНИМАНИЕ: ботът ще праща поръчки с ИСТИНСКИ ПАРИ в реални сметки: {names}")
    try:
        answer = input("Напиши YES (с главни букви), за да потвърдиш, или Enter за отказ: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    ok = answer.strip() == "YES"
    if ok:
        log.warning(f"Потвърдено: търговия НА ЖИВО в реални сметки {names}.")
    else:
        log.warning("Не е потвърдено - в реалните сметки ботът само наблюдава.")
    return ok


def _bot_keeps_algo_on() -> bool:
    """Включва ли ботът сам бутона Algo Trading на демо сметка (mt5_autostart.keep_on)."""
    try:
        import mt5_autostart
        return mt5_autostart.keep_on()
    except Exception:
        return False


# ---------- 08.12: пауза за новини и аварийната спирачка (и за AI бота) ----------
_NEWS = None


def brake_block(account=None):
    """GuardResult(False, "brake", ...) след голям спад от върха, иначе None. logs/brake.json го пише градът, но той може
    да не работи точно когато капиталът пада. Затова account = (AccountSession.account_key(), капитал) се сравнява и
    със записания връх: под него с BRAKE_DRAWDOWN_PERCENT нови сделки няма, без да се чака градът."""
    try:
        with open(os.path.join(config.LOG_DIR, "brake.json"), encoding="utf-8") as f:
            state = json.load(f)
        if (state.get("tripped") or {}).get("mt5"):
            return ec.GuardResult(False, "brake", "аварийната спирачка е задействана (капиталът падна от върха си) - "
                                                  "без нови сделки до 'Продължи' в телефона")
        key, equity = account or (None, 0.0)
        peak = float((state.get("peak") or {}).get(f"mt5:{key}") or 0.0)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    percent = float(getattr(config, "BRAKE_DRAWDOWN_PERCENT", 0) or 0)
    if not getattr(config, "CITY_ENABLED", False) or percent <= 0 or peak <= 0 or equity > peak * (1 - percent / 100):
        return None
    return ec.GuardResult(False, "brake", f"капиталът {equity:,.2f} е {(peak - equity) / peak * 100:.1f}% под върха си "
                                          f"{peak:,.2f} (спирачката е на {percent:g}%) - без нови сделки")


def extra_entry_block(symbol, now=None, account=None):
    """GuardResult(False, ...) ако сега не се влиза: спад от върха (brake_block) или пауза около важна новина
    (news_guard.py). Иначе None."""
    global _NEWS
    now = time.time() if now is None else now
    blocked = brake_block(account)
    if blocked is not None:
        return blocked
    try:
        if _NEWS is None:  # градът тегли календара; без града AI ботът го тегли сам
            _NEWS = news_guard.NewsGuard(fetch=not getattr(config, "CITY_ENABLED", True), backup=True)
        _NEWS.refresh(now)
        e = _NEWS.blocked(now, symbol)
    except Exception:
        return None
    if e is None:
        return None
    at = datetime.fromtimestamp(e["ts"]).strftime("%H:%M")
    return ec.GuardResult(False, "news", f"пауза за важна новина ({e['country']} {e['title']} в {at}) - "
                                         "без нова сделка около нея")


# ---------- 10.12: уикендът (само AI ботът) ----------
def _friday_after(hhmm, server_ts) -> bool:
    """Петък ли е по часовника на брокера (MT5 дава времето му като UTC) и часът hhmm или по-късно?
    Празно/грешно hhmm или без време = не."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(hhmm or ""))
    if not m or not server_ts:
        return False
    t = datetime.fromtimestamp(float(server_ts), tz=timezone.utc)
    return t.weekday() == 4 and (t.hour, t.minute) >= (int(m.group(1)), int(m.group(2)))


def weekend_entry_block(server_ts):
    """GuardResult(False, 'weekend', ...) в петък от WEEKEND_NO_NEW_FROM (часовникът на брокера): сделка,
    отворена толкова късно, почти винаги остава отворена до затварянето на пазара. Иначе None."""
    at = str(getattr(config, "WEEKEND_NO_NEW_FROM", "") or "").strip()
    if _friday_after(at, server_ts):
        return ec.GuardResult(False, "weekend", f"петък след {at}: без нови сделки преди уикенда (позицията "
                                                "щеше да остане отворена до понеделник)")
    return None


def weekend_close_due(server_ts) -> bool:
    """Петък от WEEKEND_CLOSE_AT (часовникът на брокера): AI ботът затваря позициите си преди уикенда."""
    return _friday_after(getattr(config, "WEEKEND_CLOSE_AT", ""), server_ts)


class AccountSession:
    """Една MT5 сметка в текущия процес (Python пакетът MetaTrader5 държи
    една връзка към един терминал на процес). Сметката се разпознава по
    номер И сървър: един и същ номер може да съществува при два брокера."""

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
        # разходите при изпълнение (execution_costs.py)
        self.journal = None    # всяка поръчка и всеки пропуснат сигнал: logs/executions_<сметка>.csv
        self.spread = None     # спредът всяка минута: logs/spread_<сметка>_<символ>_<месец>.csv
        self.costs = None      # отчетът за телефона (refresh_costs)
        self._costs_due = 0.0
        self._costs_positions = None
        self._commission_per_lot = None
        self._week_archived = None
        self._warned = set()   # всяко предупреждение за разходите се пише в лога по веднъж
        self._weekend_retry = 0.0      # 10.12: затварянето преди уикенда - кога е следващият опит
        self._weekend_warned = set()   # всеки неуспех се пише в лога по веднъж

    @property
    def identity(self):
        return (self.login, self.server)

    def account_key(self) -> str:
        return f"{self.login}_{re.sub(r'[^A-Za-z0-9._-]', '_', self.server or '')}"

    # ---------- коя сметка е логната ----------
    def refresh(self) -> bool:
        """True, ако в момента може да се търгува. Засича смяна на сметката."""
        term = mt5.terminal_info()
        if term is None:
            return self._set("offline", "няма връзка с терминала MT5 (затворен ли е?)")
        if not term.connected:
            return self._set("offline", "MT5 няма връзка със сървъра на брокера")
        info = mt5.account_info()
        if info is None:
            return self._set("offline", "в MT5 няма активна сметка")
        # Типът (демо/реална) се проверява всеки път, не само при нов номер.
        if (info.login, info.server) != self.identity or account_kind(info) != self.kind:
            self._on_new_login(info)
        if not self._pin_ok():
            pin = f"{self.pinned_login}" + (f" на {self.pinned_server}" if self.pinned_server else "")
            return self._set("paused", f"MT5 е на сметка {info.login} ({info.server}), а ботът е закачен за {pin} - "
                                       "не търгувам, докато не я върнеш (ботът никога не сменя сметката сам)")
        if self.symbol is None:
            try:
                symbol = resolve_symbol(self.preferred_symbol)
            except RuntimeError as e:
                return self._set("paused", str(e))
            if not mt5.symbol_select(symbol, True):  # без това цените на символа може да не идват
                return self._set("paused", f"не мога да добавя {symbol} в Market Watch ({mt5.last_error()})")
            self.symbol = symbol
            if symbol != self.preferred_symbol:
                self.log.info(f"При този брокер символът се казва {symbol}.")
        self._check_algo_trading(term)
        self.risk.track_day()  # дневният лимит започва от началото на деня, не от първия сигнал
        return self._set("ok", "")

    def _check_algo_trading(self, term):
        """Казва веднага (а не чак при първата поръчка), ако сметката трябва да праща поръчки, а
        бутонът Algo Trading в MT5 е изключен: тогава брокерът отказва всяка поръчка (10027)."""
        off = self.live_allowed() and not term.trade_allowed
        if off and not self._algo_off_warned:
            if self.kind == "demo" and _bot_keeps_algo_on():  # 03.12: "включи го" подканяше към клик
                self.log.warning("Бутонът 'Algo Trading' в MT5 е изключен - поръчките ще бъдат отказвани (10027). "
                                 "Ботът ще го включи сам; ако си на компютъра и бутонът е червен, един клик "
                                 "го включва веднага. Зелен ли е, не го пипай.")
            else:
                self.log.warning("Бутонът 'Algo Trading' в MT5 е изключен - поръчките ще бъдат отказвани (10027). "
                                 "Включи го (лентата с бутони горе в MT5).")
        elif self._algo_off_warned and not off and term.trade_allowed:
            self.log.info("Бутонът 'Algo Trading' в MT5 вече е включен.")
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
        kind = {"demo": "демо", "contest": "състезателна", "real": "РЕАЛНА"}[self.kind]
        text = f"сметка {info.login} ({kind}, {info.server}) | Баланс={info.balance} {info.currency}"
        if old is None:
            self.log.info(f"Свързан към {text}")
        else:
            self.log.warning(f"Смяна на сметката в MT5: {old[0]} ({old[1]}) -> {text}. Продължавам с новата; "
                             "първият сигнал е при затварянето на текущата свещ.")
        if self._pin_ok():
            self.log.info(f"Режим за сметка {info.login}: {self.mode_text()}")

    def consume_login_change(self) -> bool:
        changed, self._login_changed = self._login_changed, False
        return changed

    def _set(self, state, reason) -> bool:
        if (state, reason) != (self.state, self.reason):
            if state == "ok":
                if self.state in ("offline", "paused"):
                    self.log.info("Сметката е отново готова за търговия.")
            elif reason:
                self.log.warning(reason[0].upper() + reason[1:] + ".")
            self.state, self.reason = state, reason
        return state == "ok"

    # ---------- режим ----------
    def live_allowed(self) -> bool:
        """Поръчки се изпращат на демо; реална сметка изисква изрично разрешение и потвърждение."""
        if self.dry_run:
            return False
        if self.kind == "demo":
            return True
        if self.kind == "real":
            return self.login in self.real_logins_allowed and self.real_confirmed
        return False

    def mode_text(self) -> str:
        if self.dry_run:
            return "DRY RUN (само логва, без поръчки)"
        if self.live_allowed():
            return "НА ЖИВО (праща поръчки)" + (" - РЕАЛНА СМЕТКА" if self.kind == "real" else "")
        if self.kind == "contest":
            return "НАБЛЮДЕНИЕ: състезателна сметка; поръчки се изпращат само на демо"
        if self.login in self.real_logins_allowed:
            return "НАБЛЮДЕНИЕ: реална сметка, търговията не е потвърдена с YES при старта"
        return "НАБЛЮДЕНИЕ: реална сметка, която не е разрешена (виж README: реални сметки)"

    # ---------- сделка ----------
    def execute(self, sig: Signal, *, threshold, sl_mult, tp_mult, deviation, magic,
                max_delay=None, bar_seconds=None, comment="ai-signal", max_entry_deviation_atr=None) -> dict:
        """Изпълнява сигнала в тази сметка със собствен лот, лимити и проверки."""
        if not self.refresh():
            return {"status": "skipped", "text": self.reason}
        if self._login_changed:  # сигналът е изчислен преди смяната на сметката
            return {"status": "skipped", "text": "сметката в MT5 току-що се смени - започвам от следващата свещ"}
        if stop_requested():
            return {"status": "skipped", "text": "има файл STOP"}
        if max_delay is not None:
            delay = time.time() - sig.created_at
            if delay > max_delay:
                text = f"сигналът пристигна след {delay:.0f} s (лимит {max_delay} s) - цената вече е друга, пропускам"
                self.log.warning(text[0].upper() + text[1:] + ".")
                return {"status": "skipped", "text": text}

        side = trade_side(sig, threshold)
        if side is None:
            text = f"няма достатъчно уверен сигнал (праг {threshold}) - без сделка тази свещ"
            self.log.info(text[0].upper() + text[1:] + ".")
            return {"status": "no_trade", "text": text}
        if self.risk.daily_loss_limit_hit():
            text = f"достигнат дневен лимит на загуба ({self.risk.max_daily_loss_percent}%) - без нови сделки днес"
            self.log.warning(text[0].upper() + text[1:] + ".")
            return {"status": "skipped", "text": text}

        live = self.live_allowed()
        if not live and not self.dry_run:
            self.log.warning(f"Сметка {self.login}: {self.mode_text()} - само проверявам поръчката.")
        sl_dist, tp_dist = sig.atr * sl_mult, sig.atr * tp_mult
        min_gap = 0.75 * bar_seconds if bar_seconds else 0
        try:
            # Проверката за позиции и поръчката са под една ключалка: два процеса в една
            # сметка не могат да видят "0 позиции" едновременно и да купят двойно.
            with account_lock(self.account_key()) as shared:
                if not self.risk.can_open_position(self.symbol):
                    text = "вече има отворена позиция (или лимитът е достигнат) - изчаквам"
                    self.log.info(text[0].upper() + text[1:] + ".")
                    return {"status": "skipped", "text": text}
                # Часовникът на сървъра на ТАЗИ сметка (не на компютъра): еднакъв за всички процеси.
                tick = mt5.symbol_info_tick(self.symbol)
                now_srv = float(tick.time) if tick is not None else None
                if max_entry_deviation_atr is not None:
                    if (tick is None or sig.close is None or sig.atr is None or sig.atr <= 0
                            or max_entry_deviation_atr < 0):
                        text = "не мога да проверя колко се е отдалечила цената от сигнала - пропускам"
                        self.log.warning(text[0].upper() + text[1:] + ".")
                        return {"status": "skipped", "text": text}
                    live_entry = float(tick.ask if side == 1 else tick.bid)
                    max_deviation = float(sig.atr) * float(max_entry_deviation_atr)
                    actual_deviation = abs(live_entry - float(sig.close))
                    if actual_deviation > max_deviation:
                        text = (f"цената се е отдалечила {actual_deviation:.5f} от сигнала "
                                f"(лимит {max_deviation:.5f}) - пропускам входа")
                        self.log.info(text[0].upper() + text[1:] + ".")
                        return {"status": "skipped", "text": text}
                last = shared.get("last_trade_server_time")
                if live and now_srv is not None and last is not None and 0 <= now_srv - float(last) < min_gap:
                    text = (f"в тази сметка вече има сделка отпреди {(now_srv - float(last)) / 60:.0f} мин "
                            f"(по сигнал за свещ {shared.get('bar')}) - повторен сигнал, пропускам")
                    self.log.warning(text[0].upper() + text[1:] + ".")
                    return {"status": "skipped", "text": text}
                # Разходите (execution_costs.py): rollover, спред, разход спрямо целта, сделки за деня.
                ctx = self._order_context(sig, bar_seconds)
                info = mt5.account_info()
                account = (self.account_key(), float(info.equity)) if info is not None else None
                guard = extra_entry_block(self.symbol, account=account) or self._entry_guard(tick, tp_dist, magic)
                if guard.ok:  # 10.12: петък вечер - без нова сделка преди уикенда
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
                    self._costs_due = 0.0  # отчетът за телефона се обновява веднага
                return result
        except TimeoutError as e:
            text = f"{e} - пропускам"
            self.log.warning(text[0].upper() + text[1:] + ".")
            return {"status": "skipped", "text": text}

    # ---------- 10.12: уикендът ----------
    def weekend_close(self, magic, deviation=None, now=None) -> int:
        """now: времето на брокера (по подразбиране от последната цена). В петък от WEEKEND_CLOSE_AT затваря позициите на AI бота (само този magic: на града, Telegram и
        ръчните не ги пипа) в тази сметка, за да не стоят през уикенда. Само когато сметката праща
        истински поръчки. Грешка тук никога не спира бота. -> броя затворени."""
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
                        self.log.info(f"Уикенд: затворих {side} {p.volume:g} {p.symbol} (тикет {p.ticket}) @ "
                                      f"{res['price']} - AI ботът не държи позиции от петък вечер до понеделник.")
                    else:
                        self._weekend_retry = mono + 60
                        key = (p.ticket, res.get("retcode"))
                        if key not in self._weekend_warned:
                            self._weekend_warned.add(key)
                            self.log.warning(f"Уикенд: {side} {p.volume:g} {p.symbol} (тикет {p.ticket}) не се "
                                             f"затвори: {res['text']}. Опитвам пак всяка минута до затварянето.")
            if closed:
                self._costs_due = 0.0  # отчетът за телефона се обновява веднага
            return closed
        except TimeoutError as e:
            self._weekend_retry = time.monotonic() + 30
            self._warn_once("weekend_lock", f"Уикенд: {e} - нов опит след 30 s.")
        except Exception as e:  # noqa: BLE001  (затварянето преди уикенда не бива да спре бота)
            self._weekend_retry = time.monotonic() + 60
            self._warn_once("weekend_error", f"Уикенд: затварянето не мина ({e}). Нов опит след минута.")
        return 0

    # ---------- разходи при изпълнение (execution_costs.py) ----------
    def _warn_once(self, key, text):
        if key not in self._warned:
            self._warned.add(key)
            self.log.warning(text)

    def _symbol_money(self):
        """(точка, пари за движение 1.0 в цената при 1 лот) за символа, или (None, 0.0)."""
        info = mt5.symbol_info(self.symbol) if self.symbol else None
        if info is None:
            return None, 0.0
        point = info.point or info.trade_tick_size or None
        mpp = info.trade_tick_value / info.trade_tick_size if info.trade_tick_size else 0.0
        return point, mpp

    def commission_per_lot(self) -> float:
        """Комисиона на лот (отваряне + затваряне): научена от сделките, иначе от config.py."""
        if self._commission_per_lot is not None:
            return self._commission_per_lot
        return float(getattr(config, "COMMISSION_PER_LOT", 0.0) or 0.0)

    def _history(self, lo, hi):
        """Сделките с време (по брокера) между lo и hi. MT5 тълкува границите различно според
        версията, затова питаме с ден резерв и филтрираме сами. None при грешка."""
        deals = mt5.history_deals_get(int(lo) - 2 * 86400, int(hi) + 2 * 86400)
        if deals is None:
            self._warn_once("history", f"MT5 не върна историята на сделките ({mt5.last_error()}) - отчетът за "
                                       "разходите и лимитът сделки на ден ще се обновят по-късно.")
            return None
        return [d for d in deals if lo <= d.time <= hi]

    def trades_today(self, server_now, magic) -> int:
        """Колко позиции е отворил ботът (този magic) от полунощ по часовника на брокера."""
        day0 = int(server_now) // 86400 * 86400
        deals = self._history(day0, server_now + 3600)
        if not deals:
            return 0
        return len({d.position_id for d in deals if d.entry == 0 and d.magic == magic})

    def _order_context(self, sig, bar_seconds, source="ai"):
        """Какво знаем за сигнала: влиза в дневника заедно с поръчката."""
        try:
            bar_close = sig.bar_time.timestamp() + bar_seconds if bar_seconds else None
        except (AttributeError, TypeError, ValueError):
            bar_close = None
        return {"login": self.login, "server": self.server, "source": source, "signal": str(sig.bar_time),
                "signal_price": getattr(sig, "close", None), "created_at": sig.created_at, "bar_close": bar_close,
                "typical": self.spread.typical() if self.spread is not None else None}

    def _entry_guard(self, tick, tp_dist, magic):
        """Проверките преди сделка (execution_costs.check_entry)."""
        if tick is None:
            return ec.GuardResult(True, "", "")  # без цена send_order сам ще откаже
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
            self._warn_once("journal", f"Дневникът на поръчките не се записа ({e}). Ботът продължава нормално.")

    def sample_spread(self):
        """Спредът в момента -> SpreadTracker (по ред на минута в logs/spread_*.csv). Вика се на няколко
        секунди (account_worker.py, live_bot.py). Грешка тук никога не спира търговията."""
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
            self._warn_once("spread", f"Не мога да запиша спреда ({e}). Ботът продължава нормално.")

    def refresh_costs(self, force=False):
        """Отчетът за разходите (последните COST_REPORT_DAYS дни) за телефона: на няколко минути,
        веднага след сделка и щом се смени броят на отворените позиции (затворил SL или TP)."""
        if self.state != "ok" or self.symbol is None or self.journal is None:
            return
        self.journal.flush()  # редове, чакащи файлът да се освободи (отворен в Excel)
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
            self._warn_once("costs", f"Не мога да сметна отчета за разходите ({e}). Ботът продължава нормално.")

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
        # Сега по часовника на брокера: последната цена (може да е отпреди малко) или часовникът на
        # компютъра + часовата зона на брокера, което е по-късно.
        server_now = max(float(tick.time) if tick is not None else 0.0,
                         time.time() + offset if offset is not None else 0.0) or time.time()
        days = max(1, int(getattr(config, "COST_REPORT_DAYS", 7)))
        this_week, prev_week = ec.week_bounds(server_now)
        lo = min(server_now - days * 86400, prev_week) - 7 * 86400  # позиции, отворени по-рано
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
        """Седмичният отчет в logs/reports/ (CSV по сделки + JSON) веднъж, в началото на новата седмица."""
        label = ec.week_label(prev_week)
        if self._week_archived == label:
            return
        folder = getattr(config, "REPORTS_DIR", os.path.join(config.LOG_DIR, "reports"))
        base = os.path.join(folder, f"costs_{self.account_key()}_{label}")
        if not os.path.exists(base + ".json"):
            week = ec.summarize(deals, rows, start=prev_week, end=this_week, **common)
            if week["trades"] or week["orders"]["done"] or week["orders"]["rejected"] or any(week["skips"].values()):
                ec.write_week_archive(folder, self.account_key(), label, week)
                self.log.info(f"Седмичният отчет за разходите ({label}): {base}.csv")
        self._week_archived = label

    def _phone_costs(self, summary, point, mpp, server_now, days):
        """Само това, което показва телефонът (logs/status.json се пише на всеки 5 s)."""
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
