"""
data_utils.py
-------------
Connection to a locally installed and logged-in MetaTrader 5 terminal + fetching
historical bars. The MetaTrader5 package talks to the terminal through a local
Windows API, so it works ONLY on Windows, with MT5 installed.
"""

import os
import time

import MetaTrader5 as mt5
import pandas as pd

# How many seconds we wait for MT5 to connect to the broker's server (e.g. if it was just started).
CONNECT_WAIT_SECONDS = 20
INITIALIZE_TIMEOUT_MS = 15_000


def wait_for_server(timeout=CONNECT_WAIT_SECONDS) -> bool:
    """True if MT5 is connected to the broker's server (waits up to timeout seconds)."""
    deadline = time.monotonic() + timeout
    while True:
        info = mt5.terminal_info()
        if info is not None and info.connected:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def connect(account=None, password=None, server=None, path=None, portable=False):
    """
    Opens a connection to the terminal. If account/password/server are given,
    it logs in with them; otherwise it attaches to the terminal that is already open
    and logged in (without changing the account in it). path chooses which
    terminal64.exe, if the computer has several MT5 installations.
    """
    kwargs = {}
    if path:
        if not os.path.isfile(path):
            raise RuntimeError(
                f"The path to MT5 points to a file that does not exist: {path}\n"
                "Correct the path to terminal64.exe (MT5_PATH in .env or terminal in accounts.toml)."
            )
        kwargs["path"] = path
    if portable:
        kwargs["portable"] = True
    if account:
        kwargs["login"] = int(account)
    if password:
        kwargs["password"] = password
    if server:
        kwargs["server"] = server

    if path:
        _before_launch(path, portable)  # so that MT5 starts with Algo Trading on (mt5_autostart.py)
    if not mt5.initialize(timeout=INITIALIZE_TIMEOUT_MS, **kwargs):
        code, desc = mt5.last_error()
        if code == -6:  # Authorization failed: the account does not accept the login
            hint = ("MT5 cannot log into the account. In MT5: File -> Login to Trade Account. "
                    "If the demo account has expired, open a new one: File -> Open an Account.")
        elif code == -10003:
            hint = ("Python cannot reach the terminal's IPC channel. Check the exact path to terminal64.exe and that "
                    "MT5 and Python "
                    "run under the same Windows user, in the same session and with the same level of rights. "
                    "Close MT5 and the bot and open them again in the same session.")
        elif code in (-10004, -10005):
            hint = ("The IPC connection to MT5 was lost or did not answer. Check whether the terminal is open and is "
                    "not restarting; "
                    "start the terminal and Python under the same Windows user and with the same level of rights.")
        else:
            hint = "Check whether MT5 is installed and open, the chosen terminal64.exe and the login to the account."
        try:
            mt5.shutdown()
        except Exception:
            pass
        raise RuntimeError(f"MT5 initialize() failed ({code}): {desc}. {hint}")

    # Without a connection to the server MT5 gives only the old bars saved on disk,
    # and the bot would work with old data without you noticing.
    if not wait_for_server():
        mt5.shutdown()
        raise RuntimeError(
            "MetaTrader 5 is open, but it is NOT connected to the broker's server "
            "(MT5 shows no connection at the bottom right), so there is no new data.\n"
            "Log into the account: File -> Login to Trade Account. If the demo account has expired, "
            "open a new one: File -> Open an Account. The reason is shown in MT5, in the Journal tab."
        )

    info = mt5.account_info()
    if info is None:
        mt5.shutdown()
        raise RuntimeError(
            "I am connected to the terminal, but there is no active account. "
            "Log in by hand in MT5 at least once and check MT5_ACCOUNT/MT5_PASSWORD/MT5_SERVER in .env."
        )
    if path:
        remember_terminal(path, info)
    return info


def _before_launch(path, portable):
    try:
        import mt5_autostart
        mt5_autostart.before_launch(path, portable)
    except Exception as e:  # a convenience: an error here does not stop the connection to MT5
        import logging
        logging.getLogger(__name__).warning(f"MT5: could not prepare Algo Trading for the start ({e}).")


def remember_terminal(path, info):
    """Which account is in the terminal (demo/real): needed for the next start of MT5."""
    try:
        import mt5_autostart
        term = mt5.terminal_info()
        mt5_autostart.remember(path, info.login, info.server, account_kind(info),
                               getattr(term, "data_path", None) if term is not None else None)
    except Exception:
        pass


def connect_from_env():
    """Connects with the data from .env (MT5_ACCOUNT, MT5_PASSWORD, MT5_SERVER, MT5_PATH).
    Missing or commented-out lines are simply skipped."""
    return connect(
        account=os.getenv("MT5_ACCOUNT"),
        password=os.getenv("MT5_PASSWORD"),
        server=os.getenv("MT5_SERVER"),
        path=os.getenv("MT5_PATH"),
    )


def is_connected() -> bool:
    info = mt5.terminal_info()
    return info is not None and bool(info.connected)


def account_kind(info) -> str:
    """'demo', 'contest' or 'real'. An unknown type counts as real (safer)."""
    mode = getattr(info, "trade_mode", None)
    if mode == mt5.ACCOUNT_TRADE_MODE_DEMO:
        return "demo"
    if mode == mt5.ACCOUNT_TRADE_MODE_CONTEST:
        return "contest"
    return "real"


# What brokers call gold when it is not exactly "XAUUSD".
SYMBOL_ALIASES = {"XAUUSD": ("GOLD",)}
MAX_SYMBOL_SUFFIX = 4  # XAUUSDm, XAUUSD.a, XAUUSD.pro, GOLD#...


def _symbol_matches(name: str, base: str) -> bool:
    if not name.upper().startswith(base.upper()):
        return False
    suffix = name[len(base):]
    # A suffix such as "m", ".a", "#", "_i" is the same instrument. Capital letters right
    # after the name (e.g. GOLDEUR) mean another instrument (gold in euro): we do not take those.
    return suffix == "" or (len(suffix) <= MAX_SYMBOL_SUFFIX and not ("A" <= suffix[0] <= "Z"))


def resolve_symbol(preferred: str) -> str:
    """
    The exact name of the symbol at this broker. If preferred exists, that one.
    Otherwise it looks for XAUUSD/GOLD + a short suffix. With 0 or more than 1 candidates it
    raises RuntimeError with the list, so you can choose by hand (symbol = "..." in accounts.toml).
    """
    if mt5.symbol_info(preferred) is not None:
        return preferred
    symbols = mt5.symbols_get()
    if symbols is None:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Cannot read the broker's symbols ({code}): {desc}")
    bases = (preferred,) + SYMBOL_ALIASES.get(preferred.upper(), ())
    found = [s for s in symbols if any(_symbol_matches(s.name, b) for b in bases)]
    if len(found) > 1:  # with several, we prefer the ones visible in Market Watch
        visible = [s for s in found if getattr(s, "visible", False)]
        if len(visible) == 1:
            found = visible
    if len(found) == 1:
        return found[0].name
    if not found:
        raise RuntimeError(
            f"Cannot find {preferred} (or {', '.join(bases[1:]) or 'a similar name'}) at this broker. "
            "See the exact name in Market Watch and write it as symbol = \"...\" in accounts.toml."
        )
    names = ", ".join(s.name for s in found)
    raise RuntimeError(
        f"There are several symbols for {preferred}: {names}. Choose one and write it as "
        "symbol = \"...\" in accounts.toml (or SYMBOL in config.py)."
    )


def get_rates(symbol: str, timeframe, n_bars: int = 2000, include_current: bool = False) -> pd.DataFrame:
    """
    Returns a DataFrame with the columns open/high/low/close/tick_volume, indexed by time.

    By default it returns only CLOSED bars. The newest bar in MT5 (position 0)
    is still forming: high/low/close change until it closes. The model is
    trained on closed bars, so the live signal must come from them too.
    """
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(
            f"The symbol '{symbol}' cannot be selected. Check its exact name in Market Watch "
            f"(brokers write it differently, e.g. XAUUSD / XAUUSDm / GOLD)."
        )

    start_pos = 0 if include_current else 1
    rates = mt5.copy_rates_from_pos(symbol, timeframe, start_pos, n_bars)
    if rates is None or len(rates) == 0:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Could not get the data for {symbol} ({code}): {desc}")

    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df.set_index("time", inplace=True)
    return df[["open", "high", "low", "close", "tick_volume"]]


def current_bar_time(symbol: str, timeframe) -> pd.Timestamp:
    """When the current (not yet closed) bar opened. When this value
    changes, the previous bar has just closed."""
    rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, 1)
    if rates is None or len(rates) == 0:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Could not get the current bar for {symbol} ({code}): {desc}")
    return pd.to_datetime(int(rates[-1]["time"]), unit="s")


def disconnect():
    mt5.shutdown()
