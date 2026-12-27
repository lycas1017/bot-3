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
                f"Пътят до MT5 сочи към несъществуващ файл: {path}\n"
                "Поправи пътя до terminal64.exe (MT5_PATH в .env или terminal в accounts.toml)."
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
            hint = ("MT5 не може да влезе в сметката. В MT5: File -> Login to Trade Account. "
                    "Ако демо сметката е изтекла, отвори нова: File -> Open an Account.")
        elif code == -10003:
            hint = ("Python не достига IPC канала на терминала. Провери точния път до terminal64.exe и че MT5 и Python "
                    "работят под един и същ Windows потребител, в една и съща сесия и с еднакво ниво на права. "
                    "Затвори и отвори отново MT5 и бота в същата сесия.")
        elif code in (-10004, -10005):
            hint = ("IPC връзката с MT5 прекъсна или не отговори. Провери дали терминалът е отворен и не се рестартира; "
                    "пусни терминала и Python под един и същ Windows потребител и с еднакво ниво на права.")
        else:
            hint = "Провери дали MT5 е инсталиран и отворен, избрания terminal64.exe и входа в сметката."
        try:
            mt5.shutdown()
        except Exception:
            pass
        raise RuntimeError(f"MT5 initialize() неуспешен ({code}): {desc}. {hint}")

    # Without a connection to the server MT5 gives only the old bars saved on disk,
    # and the bot would work with old data without you noticing.
    if not wait_for_server():
        mt5.shutdown()
        raise RuntimeError(
            "MetaTrader 5 е отворен, но НЕ е свързан със сървъра на брокера "
            "(долу вдясно в MT5 няма връзка), затова няма нови данни.\n"
            "Влез в сметката: File -> Login to Trade Account. Ако демо сметката е изтекла, "
            "отвори нова: File -> Open an Account. Причината се вижда в MT5, раздел Journal."
        )

    info = mt5.account_info()
    if info is None:
        mt5.shutdown()
        raise RuntimeError(
            "Свързан съм с терминала, но няма активна сметка. "
            "Влез ръчно в MT5 поне веднъж и провери MT5_ACCOUNT/MT5_PASSWORD/MT5_SERVER в .env."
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
        logging.getLogger(__name__).warning(f"MT5: не успях да подготвя Algo Trading за пускането ({e}).")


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
        raise RuntimeError(f"Не мога да прочета символите на брокера ({code}): {desc}")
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
            f"Не намирам {preferred} (или {', '.join(bases[1:]) or 'подобно име'}) при този брокер. "
            "Виж точното име в Market Watch и го впиши като symbol = \"...\" в accounts.toml."
        )
    names = ", ".join(s.name for s in found)
    raise RuntimeError(
        f"Има няколко символа за {preferred}: {names}. Избери един и го впиши като "
        "symbol = \"...\" в accounts.toml (или SYMBOL в config.py)."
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
            f"Символ '{symbol}' не може да се избере. Провери точното му име в Market Watch "
            f"(брокерите го изписват различно, напр. XAUUSD / XAUUSDm / GOLD)."
        )

    start_pos = 0 if include_current else 1
    rates = mt5.copy_rates_from_pos(symbol, timeframe, start_pos, n_bars)
    if rates is None or len(rates) == 0:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Неуспешно взимане на данни за {symbol} ({code}): {desc}")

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
        raise RuntimeError(f"Неуспешно взимане на текущата свещ за {symbol} ({code}): {desc}")
    return pd.to_datetime(int(rates[-1]["time"]), unit="s")


def disconnect():
    mt5.shutdown()
