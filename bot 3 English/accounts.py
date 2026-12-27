"""
accounts.py
-----------
Reads and checks accounts.toml: which MT5 terminals/accounts trade on the same
signal (sync_bot.py). The check is strict: better for the bot to refuse to
start with a clear message than to trade in the wrong account or with the wrong risk.
"""

import json
import os
import re
import tomllib
from dataclasses import dataclass
from datetime import datetime

DEFAULT_KEYS = {"mode", "risk_percent", "max_daily_loss_percent", "max_open_positions"}
ACCOUNT_KEYS = DEFAULT_KEYS | {"name", "terminal", "login", "server", "symbol", "allow_real", "portable",
                               "enabled", "signal_source"}
MODES = ("dry_run", "live")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAX_RISK_PERCENT = 5.0
MAX_DAILY_LOSS_PERCENT = 20.0
MAX_POSITIONS = 5


class AccountsError(Exception):
    pass


@dataclass
class AccountSpec:
    name: str
    terminal: str
    login: int | None = None        # pin to this account (otherwise it follows the one logged in to MT5)
    server: str | None = None       # and to this broker server (optional)
    symbol: str | None = None       # the exact name at the broker (otherwise it is found automatically)
    mode: str = "dry_run"
    allow_real: bool = False
    portable: bool = False
    enabled: bool = True
    signal_source: bool = False
    risk_percent: float = 1.0
    max_daily_loss_percent: float = 3.0
    max_open_positions: int = 1

    def as_dict(self):
        return dict(self.__dict__)


def _number(value, where, key, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AccountsError(f"{where}: {key} трябва да е число, а е {value!r}")
    if not (lo < value <= hi):
        raise AccountsError(f"{where}: {key} = {value} е извън разрешеното (над {lo} и до {hi})")
    return float(value)


def _parse_account(raw, defaults, index):
    where = f"[[account]] #{index}"
    if not isinstance(raw, dict):
        raise AccountsError(f"{where}: трябва да е таблица [[account]]")
    if isinstance(raw.get("name"), str):
        where = f"сметка '{raw['name']}'"
    unknown = set(raw) - ACCOUNT_KEYS
    if unknown:
        raise AccountsError(f"{where}: непознати настройки {sorted(unknown)} (позволени: {sorted(ACCOUNT_KEYS)})")
    data = {**defaults, **raw}

    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise AccountsError(f"{where}: name е задължително - до 32 латински букви, цифри, - или _ (напр. \"demo1\")")
    terminal = data.get("terminal")
    if not isinstance(terminal, str) or not terminal.strip():
        raise AccountsError(f"{where}: terminal е задължително - пълният път до terminal64.exe")

    login = data.get("login")
    if login is not None and (isinstance(login, bool) or not isinstance(login, int) or login <= 0):
        raise AccountsError(f"{where}: login трябва да е номерът на сметката (цяло положително число)")
    server = data.get("server")
    if server is not None and (not isinstance(server, str) or not server.strip()):
        raise AccountsError(f"{where}: server трябва да е името на сървъра от MT5, напр. \"MetaQuotes-Demo\"")
    symbol = data.get("symbol")
    if symbol is not None and (not isinstance(symbol, str) or not symbol.strip()):
        raise AccountsError(f"{where}: symbol трябва да е име на символ, напр. \"XAUUSD\"")

    mode = data.get("mode", "dry_run")
    if mode not in MODES:
        raise AccountsError(f"{where}: mode трябва да е \"dry_run\" или \"live\", а е {mode!r}")
    flags = {}
    for key in ("allow_real", "portable", "enabled", "signal_source"):
        value = data.get(key, key == "enabled")
        if not isinstance(value, bool):
            raise AccountsError(f"{where}: {key} трябва да е true или false (без кавички)")
        flags[key] = value
    if flags["allow_real"] and login is None:
        raise AccountsError(f"{where}: allow_real = true изисква login = <номерът на реалната сметка>")

    positions = data.get("max_open_positions", 1)
    if isinstance(positions, bool) or not isinstance(positions, int) or not (1 <= positions <= MAX_POSITIONS):
        raise AccountsError(f"{where}: max_open_positions трябва да е цяло число от 1 до {MAX_POSITIONS}")

    return AccountSpec(
        name=name, terminal=terminal.strip(), login=login, server=server.strip() if server else None,
        symbol=symbol.strip() if symbol else None,
        mode=mode, **flags,
        risk_percent=_number(data.get("risk_percent", 1.0), where, "risk_percent", 0, MAX_RISK_PERCENT),
        max_daily_loss_percent=_number(data.get("max_daily_loss_percent", 3.0), where,
                                       "max_daily_loss_percent", 0, MAX_DAILY_LOSS_PERCENT),
        max_open_positions=positions,
    )


def load_accounts(path, check_paths=True) -> list[AccountSpec]:
    """All accounts from the file (the disabled ones too). Raises AccountsError with a clear reason."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise AccountsError(f"Няма файл {path}. Копирай accounts.example.toml като accounts.toml.")
    except tomllib.TOMLDecodeError as e:
        raise AccountsError(
            f"{os.path.basename(path)} не е валиден TOML: {e}. Ако е заради път за Windows в двойни "
            "кавички, сложи го в единични: terminal = 'C:\\Program Files\\MetaTrader 5\\terminal64.exe'")

    unknown = set(data) - {"defaults", "account"}
    if unknown:
        raise AccountsError(f"Непознати секции {sorted(unknown)}: позволени са само [defaults] и [[account]]")
    defaults = data.get("defaults", {})
    if not isinstance(defaults, dict):
        raise AccountsError("[defaults] трябва да е таблица")
    bad = set(defaults) - DEFAULT_KEYS
    if bad:
        raise AccountsError(f"[defaults]: непознати настройки {sorted(bad)} (позволени: {sorted(DEFAULT_KEYS)})")
    raw_accounts = data.get("account", [])
    if not isinstance(raw_accounts, list) or not raw_accounts:
        raise AccountsError("Няма нито една сметка: добави поне една секция [[account]]")

    accounts = [_parse_account(raw, defaults, i + 1) for i, raw in enumerate(raw_accounts)]

    names = [a.name.lower() for a in accounts]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise AccountsError(f"Повтарящо се име на сметка: {dup}")
    enabled = [a for a in accounts if a.enabled]
    if not enabled:
        raise AccountsError("Всички сметки са с enabled = false - няма какво да търгува")

    seen_terminals, seen_logins = {}, {}
    for a in enabled:
        if check_paths and not os.path.isfile(a.terminal):
            raise AccountsError(f"сметка '{a.name}': няма файл {a.terminal} - провери пътя до terminal64.exe")
        key = os.path.normcase(os.path.abspath(a.terminal))
        if key in seen_terminals:
            raise AccountsError(
                f"'{seen_terminals[key]}' и '{a.name}' сочат към един и същ терминал. Всяка сметка трябва "
                "да е в отделна инсталация на MT5, иначе двата процеса ще търгуват в една и съща сметка.")
        seen_terminals[key] = a.name
        if a.login is not None:
            if a.login in seen_logins:
                raise AccountsError(f"Сметка {a.login} е и в '{seen_logins[a.login]}', и в '{a.name}' - "
                                    "така ще търгува двойно")
            seen_logins[a.login] = a.name
    sources = [a.name for a in enabled if a.signal_source]
    if len(sources) > 1:
        raise AccountsError(f"signal_source = true е позволено само за една сметка, а е за {sources}")
    return accounts


def _toml_string(value: str) -> str:
    """A Windows path in single quotes (no escaping). If it contains ', a JSON string (valid in TOML too)."""
    return f"'{value}'" if "'" not in value and "\n" not in value else json.dumps(value)


def write_default_accounts(path, terminal_path, login, server, kind):
    """accounts.toml with one terminal (the one that is open at the moment), DRY RUN only."""
    text = (
        f"# Създаден автоматично от sync_bot.py на {datetime.now():%Y-%m-%d %H:%M}.\n"
        "# Всички възможни настройки и пример с няколко сметки: accounts.example.toml\n"
        "\n"
        "[defaults]\n"
        "mode = \"dry_run\"              # \"live\" = праща поръчки (и DRY_RUN = False в config.py)\n"
        "risk_percent = 1.0\n"
        "max_daily_loss_percent = 3.0\n"
        "max_open_positions = 1\n"
        "\n"
        "[[account]]\n"
        "name = \"main\"\n"
        f"terminal = {_toml_string(terminal_path)}\n"
        "signal_source = true\n"
        f"# В момента на създаване MT5 беше на сметка {login} ({kind}, {server}).\n"
        "# Без login ботът следва сметката, в която си влязъл/влязла в MT5.\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
