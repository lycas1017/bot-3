"""
An artificial MetaTrader5 for the tests (tests/). The real package works only on Windows with
MT5 open, so the tests put tests/fake at the start of sys.path and the bot
imports this file instead. The state is in module variables that the tests
set directly (reset(), set_tick(), close_position() ...).

The market can "run" by itself: with MARKET_CLOCK != None the broker's time is
MARKET_CLOCK() (seconds, the broker's clock), the price changes with time and the
H1 bars are built from it. That way separate processes (sync_bot.py with account_worker)
see one and the same market if they are given the same scenario (FAKE_MT5_SCENARIO).
"""

import json
import math
import os
import time
from types import SimpleNamespace

import numpy as np

# ---------- constants (the values are as in the real package) ----------
TIMEFRAME_M1, TIMEFRAME_M2, TIMEFRAME_M3, TIMEFRAME_M4, TIMEFRAME_M5 = 1, 2, 3, 4, 5
TIMEFRAME_M6, TIMEFRAME_M10, TIMEFRAME_M12, TIMEFRAME_M15, TIMEFRAME_M20, TIMEFRAME_M30 = 6, 10, 12, 15, 20, 30
TIMEFRAME_H1, TIMEFRAME_H2, TIMEFRAME_H3, TIMEFRAME_H4 = 0x4001, 0x4002, 0x4003, 0x4004
TIMEFRAME_H6, TIMEFRAME_H8, TIMEFRAME_H12, TIMEFRAME_D1 = 0x4006, 0x4008, 0x400C, 0x4018
TIMEFRAME_W1, TIMEFRAME_MN1 = 0x8001, 0xC001

ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
ORDER_TIME_GTC = 0
TRADE_RETCODE_REQUOTE = 10004
TRADE_RETCODE_REJECT = 10006
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_DONE_PARTIAL = 10010
TRADE_RETCODE_TRADE_DISABLED = 10017
TRADE_RETCODE_MARKET_CLOSED = 10018
TRADE_RETCODE_CLIENT_DISABLES_AT = 10027
ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_CONTEST, ACCOUNT_TRADE_MODE_REAL = 0, 1, 2
SYMBOL_TRADE_MODE_DISABLED, SYMBOL_TRADE_MODE_LONGONLY, SYMBOL_TRADE_MODE_SHORTONLY = 0, 1, 2
SYMBOL_TRADE_MODE_CLOSEONLY, SYMBOL_TRADE_MODE_FULL = 3, 4
POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
DEAL_TYPE_BUY, DEAL_TYPE_SELL, DEAL_TYPE_BALANCE = 0, 1, 2
DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
DEAL_REASON_CLIENT, DEAL_REASON_MOBILE, DEAL_REASON_WEB, DEAL_REASON_EXPERT = 0, 1, 2, 3
DEAL_REASON_SL, DEAL_REASON_TP, DEAL_REASON_SO = 4, 5, 6
ACCOUNT_MARGIN_MODE_RETAIL_NETTING, ACCOUNT_MARGIN_MODE_EXCHANGE, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0, 1, 2

_RETCODE_TEXT = {TRADE_RETCODE_DONE: "Request executed", TRADE_RETCODE_CLIENT_DISABLES_AT: "AutoTrading disabled by client",
                 TRADE_RETCODE_MARKET_CLOSED: "Market closed", TRADE_RETCODE_REJECT: "Request rejected",
                 TRADE_RETCODE_TRADE_DISABLED: "Trade disabled"}

# ---------- state ----------
INITIALIZED = False
TERMINAL = ACCOUNT = None
SYMBOLS, TICKS = {}, {}
POSITIONS, DEALS = [], []
SENT, CHECKED, HISTORY_CALLS = [], [], []
SEND_RETCODE = TRADE_RETCODE_DONE
SEND_RETCODE_BY_SYMBOL = {}  # symbol -> a refusal code for it only (e.g. 10017 for an index on the demo server)
CHECK_RETCODE_BY_SYMBOL = {}  # symbol -> a code with which order_check (the test before the order) refuses it
SLIPPAGE = 0.0           # how much worse (in price) every order is filled
COMMISSION_PER_LOT = 0.0  # commission per side (opening or closing), negative in the deals
FILL_PRICE_ZERO = False   # some brokers return price = 0 in the result; the price is in the deal
HISTORY_NONE = False      # history_deals_get() returns None (an error)
MARKET_CLOCK = None       # function -> the broker's clock [s] (the market "runs" by itself)
RATES = None              # numpy array with the bars (copy_rates_from_pos), if set
M1_RATES = {}             # symbol -> numpy array with 1-min bars; given only up to the time of the price
_next_ticket = [1000]


def _ticket():
    _next_ticket[0] += 1
    return _next_ticket[0]


def reset(*, demo=True, balance=100000.0, bid=3589.50, ask=3589.80, trade_allowed=True, connected=True,
          server_time=1795680000, login=100200300, server="MetaQuotes-Demo"):
    """Initial state: a demo account, XAUUSD with a 0.01 point and 100 ounces per lot."""
    global INITIALIZED, TERMINAL, ACCOUNT, SYMBOLS, TICKS, POSITIONS, DEALS, SENT, CHECKED, HISTORY_CALLS
    global SEND_RETCODE, SLIPPAGE, COMMISSION_PER_LOT, FILL_PRICE_ZERO, HISTORY_NONE, MARKET_CLOCK, RATES, M1_RATES
    global SEND_RETCODE_BY_SYMBOL, CHECK_RETCODE_BY_SYMBOL
    INITIALIZED = False
    TERMINAL = SimpleNamespace(connected=connected, trade_allowed=trade_allowed, path=r"C:\Program Files\MetaTrader 5")
    ACCOUNT = SimpleNamespace(login=login, server=server, balance=balance, equity=balance, profit=0.0,
                              margin_free=balance, currency="USD", margin_mode=ACCOUNT_MARGIN_MODE_RETAIL_HEDGING,
                              trade_mode=ACCOUNT_TRADE_MODE_DEMO if demo else ACCOUNT_TRADE_MODE_REAL)
    SYMBOLS = {"XAUUSD": SimpleNamespace(name="XAUUSD", digits=2, point=0.01, trade_tick_size=0.01,
                                         trade_tick_value=1.0, trade_tick_value_loss=1.0, trade_tick_value_profit=1.0,
                                         volume_min=0.01, volume_max=100.0, volume_step=0.01, filling_mode=2,
                                         visible=True, spread=30, trade_mode=SYMBOL_TRADE_MODE_FULL)}
    TICKS = {}
    POSITIONS, DEALS, SENT, CHECKED, HISTORY_CALLS = [], [], [], [], []
    SEND_RETCODE = TRADE_RETCODE_DONE
    SEND_RETCODE_BY_SYMBOL = {}
    CHECK_RETCODE_BY_SYMBOL = {}
    SLIPPAGE = COMMISSION_PER_LOT = 0.0
    FILL_PRICE_ZERO = HISTORY_NONE = False
    MARKET_CLOCK = RATES = None
    M1_RATES = {}
    set_tick(bid, ask, server_time)


def set_tick(bid, ask, server_time=None, symbol="XAUUSD"):
    old = TICKS.get(symbol)
    t = int(server_time if server_time is not None else (old.time if old else 1795680000))
    msc = t * 1000 + ((old.time_msc % 1000 + 1) % 1000 if old and old.time == t else 0)
    TICKS[symbol] = SimpleNamespace(bid=float(bid), ask=float(ask), last=0.0, time=t, time_msc=msc, volume=0)


# ---------- a market that runs by itself (for the test with several processes) ----------
def _scenario():
    path = os.environ.get("FAKE_MT5_SCENARIO")
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _scenario_price(sc, t):
    """The price at the moment t (the broker's clock): a smooth wave + a slow trend."""
    base = sc.get("base", 3600.0)
    return base + 25 * math.sin(t / 3600 / 7.0) + 6 * math.sin(t / 3600 * 1.3) + 0.0004 * (t % 86400)


def _scenario_clock(sc):
    """The broker's time: begins at start and runs speed times faster than the real one."""
    return sc["server_start"] + (time.time() - sc["real_start"]) * sc.get("speed", 1.0)


def _sync_scenario():
    sc = _scenario()
    if sc is None:
        return
    t = int(_scenario_clock(sc))
    mid = _scenario_price(sc, t)
    hour = (t // 3600) % 24
    spread = sc.get("spread", 0.20) * (sc.get("rollover_mult", 8.0) if hour == 0 else 1.0)
    old = TICKS.get("XAUUSD")
    if old is None or old.time != t:
        set_tick(round(mid - spread / 2, 2), round(mid + spread / 2, 2), t)
    if sc.get("trade_allowed") is not None and TERMINAL is not None:
        TERMINAL.trade_allowed = bool(sc["trade_allowed"])
    tick = TICKS["XAUUSD"]
    for p in list(POSITIONS):  # SL/TP on the server: closes at the current price (may be worse than the level)
        buy = p.type == POSITION_TYPE_BUY
        px = tick.bid if buy else tick.ask
        if p.sl and (px <= p.sl if buy else px >= p.sl):
            close_position(p.ticket, px, reason=DEAL_REASON_SL, comment=f"[sl {p.sl:.2f}]")
        elif p.tp and (px >= p.tp if buy else px <= p.tp):
            close_position(p.ticket, px, reason=DEAL_REASON_TP, comment=f"[tp {p.tp:.2f}]")


def _scenario_rates(start_pos, count):
    sc = _scenario()
    t = int(_scenario_clock(sc))
    cur = t // 3600 * 3600
    rows = []
    for i in range(start_pos + count - 1, start_pos - 1, -1):
        open_t = cur - i * 3600
        pts = [_scenario_price(sc, open_t + k * 300) for k in range(13 if i else (t - open_t) // 300 + 1)]
        rows.append((open_t, pts[0], max(pts), min(pts), pts[-1], 100 + (open_t // 3600) % 50, 30, 0))
    return np.array(rows, dtype=[("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"),
                                 ("close", "<f8"), ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")])


reset()


# ---------- API ----------
def initialize(*args, **kw):
    global INITIALIZED
    INITIALIZED = True
    return True


def shutdown():
    global INITIALIZED
    INITIALIZED = False


def last_error():
    return (1, "Success")


def terminal_info():
    _sync_scenario()
    return TERMINAL


def account_info():
    return ACCOUNT


def symbol_info(symbol):
    return SYMBOLS.get(symbol)


def symbol_info_tick(symbol):
    _sync_scenario()
    return TICKS.get(symbol)


def symbol_select(symbol, enable=True):
    return symbol in SYMBOLS


def symbols_get(group=None):
    return tuple(SYMBOLS.values())


def positions_get(symbol=None, ticket=None):
    return tuple(p for p in POSITIONS if (symbol is None or p.symbol == symbol) and (ticket is None or p.ticket == ticket))


def positions_total():
    return len(POSITIONS)


def make_m1(times, closes, spread=30, rng=0.1):
    """1-min bars for M1_RATES: the broker's time and the close price (high/low around it)."""
    rows = [(int(t), c, c + rng, c - rng, c, 50, spread, 0) for t, c in zip(times, closes)]
    return np.array(rows, dtype=[("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"),
                                 ("close", "<f8"), ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")])


def mark_positions(symbol="XAUUSD"):
    """The current price and the positions' profit at the last price; SL/TP are executed at the broker."""
    tick = TICKS[symbol]
    info = SYMBOLS[symbol]
    mpp = info.trade_tick_value / info.trade_tick_size
    for p in list(POSITIONS):
        if p.symbol != symbol:
            continue
        buy = p.type == POSITION_TYPE_BUY
        px = tick.bid if buy else tick.ask
        p.price_current = px
        p.profit = round((px - p.price_open) * (1 if buy else -1) * mpp * p.volume, 2)
        if p.sl and (px <= p.sl if buy else px >= p.sl):
            close_position(p.ticket, px, reason=DEAL_REASON_SL, comment=f"[sl {p.sl:.2f}]")
        elif p.tp and (px >= p.tp if buy else px <= p.tp):
            close_position(p.ticket, px, reason=DEAL_REASON_TP, comment=f"[tp {p.tp:.2f}]")


def copy_rates_from_pos(symbol, timeframe, start_pos, count):
    if timeframe == TIMEFRAME_M1 and symbol in M1_RATES:
        now = TICKS[symbol].time if symbol in TICKS else None
        arr = M1_RATES[symbol]
        if now is not None:
            arr = arr[arr["time"] <= now]
        end = len(arr) - start_pos
        return arr[max(0, end - count):end]
    if _scenario() is not None:
        return _scenario_rates(start_pos, count)
    if RATES is None:
        return None
    end = len(RATES) - start_pos
    return RATES[max(0, end - count):end]


LEVERAGE = 100


def order_calc_margin(action, symbol, volume, price):
    """The margin as at the broker: volume x contract size x price / leverage (1:100)."""
    info = SYMBOLS.get(symbol)
    if info is None or not price:
        return None
    return float(volume) * getattr(info, "trade_contract_size", 100.0) * float(price) / LEVERAGE


def order_check(request):
    CHECKED.append(dict(request))
    code = CHECK_RETCODE_BY_SYMBOL.get(request.get("symbol"), 0)
    return SimpleNamespace(retcode=code, comment="Done" if code == 0 else _RETCODE_TEXT.get(code, "No money"))


def _deal(*, order, position_id, typ, entry, volume, price, magic, reason, time_s, profit=0.0, commission=0.0,
          swap=0.0, fee=0.0, symbol="XAUUSD", comment=""):
    d = SimpleNamespace(ticket=_ticket(), order=order, time=int(time_s), time_msc=int(time_s) * 1000, type=typ,
                        entry=entry, magic=magic, position_id=position_id, reason=reason, volume=float(volume),
                        price=float(price), commission=float(commission), swap=float(swap), profit=float(profit),
                        fee=float(fee), symbol=symbol, comment=comment, external_id="")
    DEALS.append(d)
    return d


def order_send(request):
    SENT.append(dict(request))
    tick = TICKS[request["symbol"]]
    info = SYMBOLS.get(request["symbol"])
    if TERMINAL is not None and not TERMINAL.trade_allowed:
        code = TRADE_RETCODE_CLIENT_DISABLES_AT
    elif info is not None and getattr(info, "trade_mode", SYMBOL_TRADE_MODE_FULL) == SYMBOL_TRADE_MODE_DISABLED:
        code = TRADE_RETCODE_TRADE_DISABLED
    else:
        code = SEND_RETCODE_BY_SYMBOL.get(request["symbol"], SEND_RETCODE)
    if request.get("position") and code == TRADE_RETCODE_DONE:  # closing a position
        pos = next(p for p in POSITIONS if p.ticket == request["position"])
        px = tick.bid if pos.type == POSITION_TYPE_BUY else tick.ask
        close_position(pos.ticket, px, reason=DEAL_REASON_EXPERT, comment=request.get("comment", ""))
        return SimpleNamespace(retcode=code, deal=DEALS[-1].ticket, order=_ticket(), volume=pos.volume, price=px,
                               bid=tick.bid, ask=tick.ask, comment="Request executed", request_id=1,
                               retcode_external=0, request=request)
    if code not in (TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL):
        return SimpleNamespace(retcode=code, deal=0, order=0, volume=0.0, price=0.0, bid=tick.bid, ask=tick.ask,
                               comment=_RETCODE_TEXT.get(code, "error"), request_id=1, retcode_external=0,
                               request=request)
    is_buy = request["type"] == ORDER_TYPE_BUY
    fill = (tick.ask + SLIPPAGE) if is_buy else (tick.bid - SLIPPAGE)
    fill = round(fill, 2)
    order = _ticket()
    deal = _deal(order=order, position_id=order, typ=DEAL_TYPE_BUY if is_buy else DEAL_TYPE_SELL, entry=DEAL_ENTRY_IN,
                 volume=request["volume"], price=fill, magic=request.get("magic", 0), reason=DEAL_REASON_EXPERT,
                 time_s=tick.time, commission=-COMMISSION_PER_LOT * request["volume"], comment=request.get("comment", ""))
    POSITIONS.append(SimpleNamespace(ticket=order, identifier=order, symbol=request["symbol"],
                                     type=POSITION_TYPE_BUY if is_buy else POSITION_TYPE_SELL,
                                     volume=float(request["volume"]), price_open=fill, price_current=fill,
                                     sl=float(request.get("sl", 0.0)), tp=float(request.get("tp", 0.0)), profit=0.0,
                                     swap=0.0, time=tick.time, magic=request.get("magic", 0)))
    return SimpleNamespace(retcode=code, deal=deal.ticket, order=order, volume=float(request["volume"]),
                           price=0.0 if FILL_PRICE_ZERO else fill, bid=tick.bid, ask=tick.ask,
                           comment=_RETCODE_TEXT[TRADE_RETCODE_DONE], request_id=1, retcode_external=0, request=request)


def close_position(ticket, price, *, reason=DEAL_REASON_TP, time_s=None, swap=0.0, volume=None, comment=""):
    """Closes a position (SL/TP on the server or by hand) and records the exit deal with the profit."""
    pos = next(p for p in POSITIONS if p.ticket == ticket)
    vol = pos.volume if volume is None else volume
    info = SYMBOLS[pos.symbol]
    mpp = info.trade_tick_value / info.trade_tick_size
    sign = 1 if pos.type == POSITION_TYPE_BUY else -1
    profit = round((price - pos.price_open) * sign * mpp * vol, 2)
    _deal(order=_ticket(), position_id=pos.identifier, typ=DEAL_TYPE_SELL if sign == 1 else DEAL_TYPE_BUY,
          entry=DEAL_ENTRY_OUT, volume=vol, price=price, magic=pos.magic, reason=reason,
          time_s=time_s if time_s is not None else TICKS[pos.symbol].time, profit=profit,
          commission=-COMMISSION_PER_LOT * vol, swap=swap, comment=comment)
    if vol >= pos.volume - 1e-9:
        POSITIONS.remove(pos)
    else:
        pos.volume -= vol
    return profit


def _secs(v):
    if v is None:
        return None
    if hasattr(v, "timestamp"):
        return int(v.timestamp())
    return int(v)


def history_deals_get(date_from=None, date_to=None, group=None, ticket=None, position=None):
    HISTORY_CALLS.append((date_from, date_to, ticket, position))
    if HISTORY_NONE:
        return None
    if ticket is not None:
        return tuple(d for d in DEALS if d.ticket == ticket)
    if position is not None:
        return tuple(d for d in DEALS if d.position_id == position)
    lo, hi = _secs(date_from), _secs(date_to)
    return tuple(d for d in DEALS if (lo is None or d.time >= lo) and (hi is None or d.time <= hi))
