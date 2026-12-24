"""
data_utils.py
-------------
Връзка с локално инсталиран и логнат MetaTrader 5 терминал + извличане на
исторически свещи. Пакетът MetaTrader5 говори с терминала през локален
Windows API, затова работи САМО на Windows, с инсталиран MT5.
"""

import os
import time

import MetaTrader5 as mt5
import pandas as pd

# Колко секунди чакаме MT5 да се свърже със сървъра на брокера (напр. ако току-що е стартиран).
CONNECT_WAIT_SECONDS = 20
INITIALIZE_TIMEOUT_MS = 15_000


def wait_for_server(timeout=CONNECT_WAIT_SECONDS) -> bool:
    """True, ако MT5 е свързан със сървъра на брокера (чака до timeout секунди)."""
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
    Отваря връзка към терминала. Ако account/password/server са подадени,
    логва се с тях; иначе се закача към вече отворения и логнат терминал
    (без да сменя сметката в него). path избира кой точно terminal64.exe,
    ако на компютъра има няколко инсталации на MT5.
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
        _before_launch(path, portable)  # MT5 да тръгне с включен Algo Trading (mt5_autostart.py)
    if not mt5.initialize(timeout=INITIALIZE_TIMEOUT_MS, **kwargs):
        code, desc = mt5.last_error()
        if code == -6:  # Authorization failed: сметката не приема входа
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

    # Без връзка със сървъра MT5 дава само старите свещи, запазени на диска,
    # и ботът би работил със стари данни, без да разбереш.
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
    except Exception as e:  # удобство: грешка тук не спира връзката с MT5
        import logging
        logging.getLogger(__name__).warning(f"MT5: не успях да подготвя Algo Trading за пускането ({e}).")


def remember_terminal(path, info):
    """Коя сметка е в терминала (демо/реална): нужно е при следващото пускане на MT5."""
    try:
        import mt5_autostart
        term = mt5.terminal_info()
        mt5_autostart.remember(path, info.login, info.server, account_kind(info),
                               getattr(term, "data_path", None) if term is not None else None)
    except Exception:
        pass


def connect_from_env():
    """Свързва се с данните от .env (MT5_ACCOUNT, MT5_PASSWORD, MT5_SERVER, MT5_PATH).
    Липсващите или закоментирани редове просто се пропускат."""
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
    """'demo', 'contest' или 'real'. Непознат тип се смята за реален (по-безопасно)."""
    mode = getattr(info, "trade_mode", None)
    if mode == mt5.ACCOUNT_TRADE_MODE_DEMO:
        return "demo"
    if mode == mt5.ACCOUNT_TRADE_MODE_CONTEST:
        return "contest"
    return "real"


# Как брокерите кръщават златото, ако не е точно "XAUUSD".
SYMBOL_ALIASES = {"XAUUSD": ("GOLD",)}
MAX_SYMBOL_SUFFIX = 4  # XAUUSDm, XAUUSD.a, XAUUSD.pro, GOLD#...


def _symbol_matches(name: str, base: str) -> bool:
    if not name.upper().startswith(base.upper()):
        return False
    suffix = name[len(base):]
    # Наставка като "m", ".a", "#", "_i" е същият инструмент. Главни букви веднага след
    # името (напр. GOLDEUR) значат друг инструмент (злато в евро) - тях не ги взимаме.
    return suffix == "" or (len(suffix) <= MAX_SYMBOL_SUFFIX and not ("A" <= suffix[0] <= "Z"))


def resolve_symbol(preferred: str) -> str:
    """
    Точното име на символа при този брокер. Ако preferred съществува - него.
    Иначе търси XAUUSD/GOLD + кратка наставка. При 0 или повече от 1 кандидата
    вдига RuntimeError със списъка, за да избереш ръчно (symbol = "..." в accounts.toml).
    """
    if mt5.symbol_info(preferred) is not None:
        return preferred
    symbols = mt5.symbols_get()
    if symbols is None:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Не мога да прочета символите на брокера ({code}): {desc}")
    bases = (preferred,) + SYMBOL_ALIASES.get(preferred.upper(), ())
    found = [s for s in symbols if any(_symbol_matches(s.name, b) for b in bases)]
    if len(found) > 1:  # при няколко предпочитаме видимите в Market Watch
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
    Връща DataFrame с колони open/high/low/close/tick_volume, индексиран по време.

    По подразбиране връща само ЗАТВОРЕНИ свещи. Най-новата свещ в MT5 (позиция 0)
    още се формира: high/low/close се менят, докато не се затвори. Моделът е
    трениран върху затворени свещи, затова и сигналът на живо трябва да идва от тях.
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
    """Кога е отворила текущата (още незатворена) свещ. Щом тази стойност се
    смени, значи предишната свещ току-що се е затворила."""
    rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, 1)
    if rates is None or len(rates) == 0:
        code, desc = mt5.last_error()
        raise RuntimeError(f"Неуспешно взимане на текущата свещ за {symbol} ({code}): {desc}")
    return pd.to_datetime(int(rates[-1]["time"]), unit="s")


def disconnect():
    mt5.shutdown()
