"""
notifier.py
-----------
08.12: Известия без Claude. Всяко важно събитие (аварийната спирачка, батерията, сутрешният и вечерният
отчет, седмичният отчет) се записва в logs/notifications.json - телефонът ги показва в "Известия".
Ако в .env има TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID, отива и като съобщение в Telegram (на фонова нишка,
без да бави търговията). Токенът се взима от @BotFather в Telegram; chat id-то ботът намира сам
(telegram_setup), щом му пишеш веднъж.
"""
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request

import config

NOTES_FILE = None  # None = logs/notifications.json в config.LOG_DIR


def notes_path():
    return NOTES_FILE or os.path.join(config.LOG_DIR, "notifications.json")
KEEP = 60
log = logging.getLogger("notifier")
_lock = threading.Lock()
_recent = {}


def env_value(name, path=None):
    """Стойност от .env (без външни пакети); празно, ако я няма."""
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
    except Exception as e:  # без интернет / грешен токен: известието остава в телефона
        log.warning(f"Telegram: съобщението не се изпрати ({str(e)[:150]}).")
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
    """Записва известието (телефонът го показва) и го праща в Telegram, ако е настроен.
    Едно и също известие не се повтаря по-често от веднъж на dedupe_seconds. key: кое е "едно и също"
    (по подразбиране текстът; 08.12: "не търгува от 10m", "11m"... е едно известие, а не ново всяка минута)."""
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
            log.warning(f"notifications.json не се записа ({e}).")
    if telegram and getattr(config, "TELEGRAM_NOTIFY", True) and all(telegram_creds()):
        msg = f"{title}\n{text}" if title else text
        threading.Thread(target=send_telegram, args=(f"AI Forest: {msg}",), daemon=True).start()
    return True


def recent(limit=20):
    return list(reversed(_read_notes()))[:limit]


def telegram_setup(token, env_path=None):
    """Проверява токена от @BotFather и намира chat id-то от последното съобщение до бота.
    Връща (ok, текст); при успех записва TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env."""
    token = str(token or "").strip()
    if not token or ":" not in token or len(token) > 100:
        return False, "Това не прилича на токен от @BotFather (напр. 123456789:AA...)."
    try:
        me = _get(f"https://api.telegram.org/bot{token}/getMe")
    except Exception:
        return False, "Telegram не прие токена (или няма интернет)."
    if not me.get("ok"):
        return False, "Telegram не прие токена."
    try:
        upd = _get(f"https://api.telegram.org/bot{token}/getUpdates")
    except Exception:
        upd = {}
    chats = [u.get("message", {}).get("chat", {}).get("id") for u in upd.get("result", []) if u.get("message")]
    chats = [c for c in chats if c]
    if not chats:
        name = me.get("result", {}).get("username", "бота")
        return False, f"Токенът е верен. Сега отвори @{name} в Telegram, натисни Start и пак запиши."
    chat = str(chats[-1])
    save_env({"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": chat}, env_path)
    send_telegram("AI Forest: известията работят. Тук ще идват отчетите и предупрежденията.", token, chat)
    return True, "Готово: известията ще идват в Telegram."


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
