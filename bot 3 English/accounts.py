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


def _number(value, where, key, lo, hi, zero_is_off=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AccountsError(f"{where}: {key} must be a number, but it is {value!r}")
    if not (lo < value <= hi) and not (zero_is_off and value == 0):
        raise AccountsError(f"{where}: {key} = {value} is outside the allowed range (above {lo} and up to {hi})")
    return float(value)


def _parse_account(raw, defaults, index):
    where = f"[[account]] #{index}"
    if not isinstance(raw, dict):
        raise AccountsError(f"{where}: must be a table [[account]]")
    if isinstance(raw.get("name"), str):
        where = f"account '{raw['name']}'"
    unknown = set(raw) - ACCOUNT_KEYS
    if unknown:
        raise AccountsError(f"{where}: unknown settings {sorted(unknown)} (allowed: {sorted(ACCOUNT_KEYS)})")
    data = {**defaults, **raw}

    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise AccountsError(f"{where}: name is required - up to 32 Latin letters, digits, - or _ (e.g. \"demo1\")")
    terminal = data.get("terminal")
    if not isinstance(terminal, str) or not terminal.strip():
        raise AccountsError(f"{where}: terminal is required - the full path to terminal64.exe")

    login = data.get("login")
    if login is not None and (isinstance(login, bool) or not isinstance(login, int) or login <= 0):
        raise AccountsError(f"{where}: login must be the account number (a positive whole number)")
    server = data.get("server")
    if server is not None and (not isinstance(server, str) or not server.strip()):
        raise AccountsError(f"{where}: server must be the server name from MT5, e.g. \"MetaQuotes-Demo\"")
    symbol = data.get("symbol")
    if symbol is not None and (not isinstance(symbol, str) or not symbol.strip()):
        raise AccountsError(f"{where}: symbol must be a symbol name, e.g. \"XAUUSD\"")

    mode = data.get("mode", "dry_run")
    if mode not in MODES:
        raise AccountsError(f"{where}: mode must be \"dry_run\" or \"live\", but it is {mode!r}")
    flags = {}
    for key in ("allow_real", "portable", "enabled", "signal_source"):
        value = data.get(key, key == "enabled")
        if not isinstance(value, bool):
            raise AccountsError(f"{where}: {key} must be true or false (without quotes)")
        flags[key] = value
    if flags["allow_real"] and login is None:
        raise AccountsError(f"{where}: allow_real = true requires login = <the number of the real account>")

    positions = data.get("max_open_positions", 1)
    if isinstance(positions, bool) or not isinstance(positions, int) or not (1 <= positions <= MAX_POSITIONS):
        raise AccountsError(f"{where}: max_open_positions must be a whole number from 1 to {MAX_POSITIONS}")

    return AccountSpec(
        name=name, terminal=terminal.strip(), login=login, server=server.strip() if server else None,
        symbol=symbol.strip() if symbol else None,
        mode=mode, **flags,
        risk_percent=_number(data.get("risk_percent", 1.0), where, "risk_percent", 0, MAX_RISK_PERCENT),
        max_daily_loss_percent=_number(data.get("max_daily_loss_percent", 3.0), where,
                                       "max_daily_loss_percent", 0, MAX_DAILY_LOSS_PERCENT, zero_is_off=True),
        max_open_positions=positions,
    )


def load_accounts(path, check_paths=True) -> list[AccountSpec]:
    """All accounts from the file (the disabled ones too). Raises AccountsError with a clear reason."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise AccountsError(f"There is no file {path}. Copy accounts.example.toml as accounts.toml.")
    except tomllib.TOMLDecodeError as e:
        raise AccountsError(
            f"{os.path.basename(path)} is not valid TOML: {e}. If it is because of a Windows path in double "
            "quotes, put it in single ones: terminal = 'C:\\Program Files\\MetaTrader 5\\terminal64.exe'")

    unknown = set(data) - {"defaults", "account"}
    if unknown:
        raise AccountsError(f"Unknown sections {sorted(unknown)}: only [defaults] and [[account]] are allowed")
    defaults = data.get("defaults", {})
    if not isinstance(defaults, dict):
        raise AccountsError("[defaults] must be a table")
    bad = set(defaults) - DEFAULT_KEYS
    if bad:
        raise AccountsError(f"[defaults]: unknown settings {sorted(bad)} (allowed: {sorted(DEFAULT_KEYS)})")
    raw_accounts = data.get("account", [])
    if not isinstance(raw_accounts, list) or not raw_accounts:
        raise AccountsError("There is no account at all: add at least one section [[account]]")

    accounts = [_parse_account(raw, defaults, i + 1) for i, raw in enumerate(raw_accounts)]

    names = [a.name.lower() for a in accounts]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise AccountsError(f"Repeated account name: {dup}")
    enabled = [a for a in accounts if a.enabled]
    if not enabled:
        raise AccountsError("All accounts have enabled = false - there is nothing to trade")

    seen_terminals, seen_logins = {}, {}
    for a in enabled:
        if check_paths and not os.path.isfile(a.terminal):
            raise AccountsError(f"account '{a.name}': there is no file {a.terminal} - check the path to terminal64.exe")
        key = os.path.normcase(os.path.abspath(a.terminal))
        if key in seen_terminals:
            raise AccountsError(
                f"'{seen_terminals[key]}' and '{a.name}' point to the same terminal. Every account must "
                "be in its own MT5 installation, otherwise both processes will trade in the same account.")
        seen_terminals[key] = a.name
        if a.login is not None:
            if a.login in seen_logins:
                raise AccountsError(f"Account {a.login} is both in '{seen_logins[a.login]}' and in '{a.name}' - "
                                    "it would trade twice")
            seen_logins[a.login] = a.name
    sources = [a.name for a in enabled if a.signal_source]
    if len(sources) > 1:
        raise AccountsError(f"signal_source = true is allowed for only one account, but it is set for {sources}")
    return accounts


def _toml_string(value: str) -> str:
    """A Windows path in single quotes (no escaping). If it contains ', a JSON string (valid in TOML too)."""
    return f"'{value}'" if "'" not in value and "\n" not in value else json.dumps(value)


def write_default_accounts(path, terminal_path, login, server, kind):
    """accounts.toml with one terminal (the one that is open at the moment), DRY RUN only."""
    text = (
        f"# Created automatically by sync_bot.py on {datetime.now():%Y-%m-%d %H:%M}.\n"
        "# All possible settings and an example with several accounts: accounts.example.toml\n"
        "\n"
        "[defaults]\n"
        "mode = \"dry_run\"              # \"live\" = sends orders (and DRY_RUN = False in config.py)\n"
        "risk_percent = 1.0\n"
        "max_daily_loss_percent = 3.0\n"
        "max_open_positions = 1\n"
        "\n"
        "[[account]]\n"
        "name = \"main\"\n"
        f"terminal = {_toml_string(terminal_path)}\n"
        "signal_source = true\n"
        f"# When this file was created, MT5 was on account {login} ({kind}, {server}).\n"
        "# Without login the bot follows the account you are logged into in MT5.\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
