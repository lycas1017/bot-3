"""
notifier.py
-----------
8 Dec: Notifications without Claude. Every important event (the emergency brake, the battery, the morning and
evening reports, the weekly report) is written to logs/notifications.json; the phone shows them in "Notifications".
If .env has TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, it also goes out as a Telegram message (on a background
thread, without slowing down trading). The token comes from @BotFather in Telegram; the bot finds the chat id
by itself (telegram_setup) once you write to it.
"""
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request

import config

NOTES_FILE = None  # None = logs/notifications.json in config.LOG_DIR


def notes_path():
    return NOTES_FILE or os.path.join(config.LOG_DIR, "notifications.json")
KEEP = 60
log = logging.getLogger("notifier")
_lock = threading.Lock()
_recent = {}


def env_value(name, path=None):
    """A value from .env (no external packages); empty if it is not there."""
    v = os.environ.get(name)
    if v:
        return v.strip()
    try:
        with open(path or config.ENV_FILE, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, _, val = line.partition("=")
                if k.strip() == name:
                    return val.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def telegram_creds():
    return env_value("TELEGRAM_BOT_TOKEN"), env_value("TELEGRAM_CHAT_ID")


def _post(url, data, timeout=15.0):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "AI Forest bot"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _get(url, timeout=15.0):
    req = urllib.request.Request(url, headers={"User-Agent": "AI Forest bot"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def send_telegram(text, token=None, chat=None):
    token, chat = (token, chat) if token and chat else telegram_creds()
    if not (token and chat):
        return False
    try:
        r = _post(f"https://api.telegram.org/bot{token}/sendMessage",
                  {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"})
        return bool(r.get("ok"))
    except Exception as e:  # no internet / wrong token: the notification stays on the phone
        log.warning(f"Telegram: the message was not sent ({str(e)[:150]}).")
        return False


def _read_notes():
    try:
        with open(notes_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d.get("notes", []) if isinstance(d, dict) else []
    except (OSError, ValueError):
        return []


def _write_notes(notes):
    os.makedirs(config.LOG_DIR, exist_ok=True)
    tmp = f"{notes_path()}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "notes": notes[-KEEP:]}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, notes_path())


def notify(text, kind="alert", title=None, now=None, telegram=True, dedupe_seconds=600, key=None):
    """Records the notification (the phone shows it) and sends it to Telegram, if it is set up.
    The same notification is not repeated more often than once per dedupe_seconds. key: what counts as "the same"
    (the text by default; 8 Dec: "not trading for 10m", "11m"... is one notification, not a new one every minute)."""
    now = time.time() if now is None else now
    key = (kind, key if key is not None else text)
    with _lock:
        last = _recent.get(key)
        if last is not None and now - last < dedupe_seconds:
            return False
        _recent[key] = now
        try:
            notes = _read_notes()
            notes.append({"ts": int(now), "kind": kind, "title": title or "", "text": text})
            _write_notes(notes)
        except OSError as e:
            log.warning(f"notifications.json was not written ({e}).")
    if telegram and getattr(config, "TELEGRAM_NOTIFY", True) and all(telegram_creds()):
        msg = f"{title}\n{text}" if title else text
        threading.Thread(target=send_telegram, args=(f"AI Forest: {msg}",), daemon=True).start()
    return True


def recent(limit=20):
    return list(reversed(_read_notes()))[:limit]


def telegram_setup(token, env_path=None):
    """Checks the token from @BotFather and finds the chat id from the last message to the bot.
    Returns (ok, text); on success it saves TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env."""
    token = str(token or "").strip()
    if not token or ":" not in token or len(token) > 100:
        return False, "This does not look like a token from @BotFather (e.g. 123456789:AA...)."
    try:
        me = _get(f"https://api.telegram.org/bot{token}/getMe")
    except Exception:
        return False, "Telegram did not accept the token (or there is no internet)."
    if not me.get("ok"):
        return False, "Telegram did not accept the token."
    try:
        upd = _get(f"https://api.telegram.org/bot{token}/getUpdates")
    except Exception:
        upd = {}
    chats = [u.get("message", {}).get("chat", {}).get("id") for u in upd.get("result", []) if u.get("message")]
    chats = [c for c in chats if c]
    if not chats:
        name = me.get("result", {}).get("username", "the bot")
        return False, f"The token is correct. Now open @{name} in Telegram, press Start and save again."
    chat = str(chats[-1])
    save_env({"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": chat}, env_path)
    send_telegram("AI Forest: the notifications work. The reports and the warnings will come here.", token, chat)
    return True, "Done: the notifications will come in Telegram."


def save_env(values, env_path=None):
    path = env_path or config.ENV_FILE
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    done = set()
    out = []
    for line in lines:
        k = line.split("=", 1)[0].strip() if "=" in line and not line.strip().startswith("#") else None
        if k in values:
            out.append(f"{k}={values[k]}")
            done.add(k)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    for k, v in values.items():
        os.environ[k] = v
