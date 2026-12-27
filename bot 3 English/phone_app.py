"""
phone_app.py
------------
The bot on the phone. A small web server on this computer: from the phone you can see whether the
bot is running, the accounts (balance, open positions), the last signal and the events, and you can
stop or start the bot. With Tailscale (free, on the computer and on the phone) the address is
permanent and works over any connection: Wi-Fi or mobile data. Without Tailscale, only in the
home Wi-Fi network.

The phone only watches and stops/starts. It cannot send an order, change DRY_RUN or
allow a real account: that is done only on the computer.

It starts by itself together with the bot (start_bot.cmd), without a window, and keeps running
even when you stop the bot, so that you can start it again from the phone. The first time Windows
may ask whether Python may work on the network: press "Allow access" for private networks.

    python phone_app.py              the server (usually started by start_bot.cmd)
    python phone_app.py --link       the QR code for the phone (starts the server if it is not running)
    python phone_app.py --check      checks that the server answers (report: logs/phone_check.log)
    python phone_app.py --stop       stops the server
    python phone_app.py --city       opens the 3D city in the computer's browser
    python phone_app.py --new-token  a new key: the old link on the phone stops working
"""

import argparse
import base64
import hmac
import html
import http.server
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone
from urllib.parse import urlsplit

import config
from city_page import CITY_CSP, city_html
from execution_costs import new_york_offset_hours
from menu_text import T, fill, say
from phone_status import read_status, write_json_atomic
from report_page import REPORT_CSP, report_html
from trading_core import (NO_PROMPT_ENV, acquire_instance_lock, bot_running, pid_alive, power_status,
                          release_instance_lock, remove_pid, write_pid)

LOG_FILE = os.path.join(config.LOG_DIR, "phone_app.log")


def local_offset_hours(now=None):
    """How many hours the computer's clock is ahead of UTC (Bulgaria: 2 in winter, 3 in summer). The pages
    show the times by the computer, not by the browser's time zone: on 2 Dec Chrome on the laptop
    thought it was on UTC, and the city showed 07:19 instead of 09:19."""
    off = (now or datetime.now().astimezone()).utcoffset()
    return round(off.total_seconds() / 3600, 2) if off is not None else None
CHECK_REPORT = os.path.join(config.LOG_DIR, "phone_check.log")
LOCK_NAME = "phone_app.lck"
STOP_FLAG = os.path.join(config.LOG_DIR, "phone_app.stop")
START_CMD = os.path.join(config.BASE_DIR, "start_bot.cmd")
STALE_SECONDS = 90         # the bot is running, but no new data for this long -> "not responding"
START_GRACE_SECONDS = 90   # after "Start" from the phone, how long we wait for the bot to start
MAX_BODY = 4096
CITY_FILE = os.path.join(config.LOG_DIR, "city.json")
CITY_CONTROL = os.path.join(config.LOG_DIR, "city_control.json")
CITY_MARKETS = os.path.join(config.LOG_DIR, "city_markets.json")  # the market charts (once a minute)
THREE_JS = os.path.join(config.BASE_DIR, "static", "three.module.min.js")
CITY_STALE_SECONDS = 30

log = logging.getLogger("phone")


# ---------- log ----------
def setup_logging(console=False):
    os.makedirs(config.LOG_DIR, exist_ok=True)
    handlers = [logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=512_000, backupCount=2, encoding="utf-8")]
    if console and sys.stderr is not None:  # pythonw has no console
        handlers.append(logging.StreamHandler())
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    for h in handlers:
        h.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = handlers
    root.setLevel(logging.INFO)


# ---------- key and addresses ----------
def load_token(create=True):
    """The key in the phone's address (like a password). Created at the first start."""
    try:
        with open(config.PHONE_TOKEN_FILE, encoding="ascii") as f:
            token = f.read().strip()
        if len(token) >= 20 and re.fullmatch(r"[A-Za-z0-9_-]+", token):
            return token
    except (OSError, UnicodeDecodeError):
        pass
    return new_token() if create else None


def new_token():
    token = secrets.token_urlsafe(24)
    with open(config.PHONE_TOKEN_FILE, "w", encoding="ascii") as f:
        f.write(token)
    return token


def local_addresses():
    """The IPv4 addresses at which the phone can find the computer. The first one is the main one."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))  # UDP: sends nothing, only picks the network card
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for a in found:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified) and a not in out:
            out.append(a)
    return out


def is_tailscale(addr):
    return ipaddress.ip_address(addr) in ipaddress.ip_network("100.64.0.0/10")


def phone_urls(token, port):
    return [(f"http://{a}:{port}/{token}/", a) for a in local_addresses()]


# ---------- Tailscale: a permanent address that does not depend on the network ----------
TAILSCALE_CHECK_SECONDS = 60       # how often the server checks Tailscale when it is installed
TAILSCALE_INSTALL_CHECK_SECONDS = 300
TAILSCALE_TIMEOUT = 20


def tailscale_cli():
    """tailscale.exe (or tailscale in PATH); None if Tailscale is not installed."""
    found = shutil.which("tailscale")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), r"C:\Program Files"):
        if base:
            path = os.path.join(base, "Tailscale", "tailscale.exe")
            if os.path.isfile(path):
                return path
    return None


def tailscale_info():
    """Tailscale on this computer. None = not installed. Otherwise a dict: state ("Running",
    "NeedsLogin", "Stopped", ..., "unknown"), name (the permanent name, e.g. pc.tail1234.ts.net),
    ip (100.x.y.z), magicdns, phones (the phones in the same Tailscale profile: name, os, online)."""
    cli = tailscale_cli()
    if cli is None:
        return None
    try:
        r = subprocess.run([cli, "status", "--json"], capture_output=True, timeout=TAILSCALE_TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = parse_json_object(r.stdout)
    except Exception as e:
        log.warning(f"Cannot read the state of Tailscale: {e}")
        return {"state": "unknown"}
    if not isinstance(data, dict):
        return {"state": "unknown"}
    me = data.get("Self") or {}
    tailnet = data.get("CurrentTailnet") or {}
    ips = [str(a) for a in (me.get("TailscaleIPs") or data.get("TailscaleIPs") or []) if ":" not in str(a)]
    phones = []
    for peer in (data.get("Peer") or {}).values():
        if isinstance(peer, dict) and str(peer.get("OS", "")).lower() in ("ios", "android"):
            name = peer.get("HostName") or str(peer.get("DNSName") or "").split(".")[0] or "?"
            phones.append({"name": str(name), "os": str(peer.get("OS")), "online": bool(peer.get("Online"))})
    return {"state": str(data.get("BackendState") or "unknown"), "name": str(me.get("DNSName") or "").rstrip("."),
            "ip": ips[0] if ips else None, "magicdns": bool(tailnet.get("MagicDNSEnabled")), "phones": phones}


def stable_hosts(ts):
    """The computer's permanent addresses in Tailscale (the name first). Empty if Tailscale is not running."""
    if not ts or ts.get("state") != "Running":
        return []
    hosts = []
    if ts.get("magicdns") and ts.get("name"):
        hosts.append(ts["name"])
    if ts.get("ip"):
        hosts.append(ts["ip"])
    return hosts


def stable_url(token, port, ts):
    """The address for the phone that works everywhere and does not change (None without a running Tailscale)."""
    hosts = stable_hosts(ts)
    return f"http://{hosts[0]}:{port}/{token}/" if hosts else None


def tailscale_lines(ts, port):
    """The Tailscale report (without the key)."""
    if ts is None:
        return ["Tailscale: not installed. Without it the phone sees the bot only in the home Wi-Fi network, and the "
                "address changes if the router gives the computer another IP. For everywhere: tailscale.com/download "
                "on the computer and Tailscale on the phone (App Store / Google Play), with one and the same profile."]
    state = ts.get("state")
    if state == "Running":
        lines = [f"Tailscale: working. Address for everywhere (Wi-Fi or mobile data, it does not change): "
                 f"{stable_url('<key>', port, ts)}"]
        phones = ts.get("phones") or []
        if phones:
            lines.append("Phone in Tailscale: " + ", ".join(
                f"{p['name']} ({'online' if p['online'] else 'off'})" for p in phones) + ".")
        else:
            lines.append("There is no phone in the Tailscale profile yet: install Tailscale on the phone and "
                         "log in with the same profile.")
        return lines
    if state in ("NeedsLogin", "NeedsMachineAuth"):
        return ["Tailscale is installed, but you are not logged in to your profile: open Tailscale on the computer "
                "and log in."]
    if state in ("Stopped", "NoState"):
        return ["Tailscale is off on the computer: turn it on (the Tailscale icon next to the clock, Connect)."]
    if state == "Starting":
        return ["Tailscale on the computer is connecting right now. Try again in a moment."]
    return [f"Tailscale: cannot tell its state ({state})."]


# ---------- the icon (PNG without extra packages) ----------
def _png(rgb):
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def icon_png(size):
    """A golden tree on a dark green background (iPhone and Android round the corners by themselves)."""
    import numpy as np
    ss = 3
    n = size * ss
    y, x = np.mgrid[0:n, 0:n]
    u, v = (x + 0.5) / n, (y + 0.5) / n

    def tier(top, bottom, half):
        t = (v - top) / (bottom - top)
        return (t >= 0) & (t <= 1) & (np.abs(u - 0.5) <= half * t)

    tree = (tier(0.20, 0.44, 0.14) | tier(0.31, 0.58, 0.21) | tier(0.44, 0.72, 0.28)
            | ((np.abs(u - 0.5) <= 0.045) & (v >= 0.71) & (v <= 0.82)))
    img = np.empty((n, n, 3), dtype=np.float32)
    img[:] = (15, 61, 36)
    img[tree] = (233, 179, 8)
    img = img.reshape(size, ss, size, ss, 3).mean(axis=(1, 3))
    return _png(np.clip(np.rint(img), 0, 255).astype(np.uint8))


_ICONS = {}


def icon(size):
    if size not in _ICONS:
        _ICONS[size] = icon_png(size)
    return _ICONS[size]


MANIFEST = {
    "name": T("AI Forest bot"), "short_name": "AI Forest", "start_url": "./", "scope": "./",
    "display": "standalone", "background_color": "#0a120e", "theme_color": "#0f3d24", "lang": "bg",
    "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
              {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}

NOT_FOUND_HTML = fill("""<!doctype html><html lang="bg"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>AI Forest</title></head>
<body style="font:16px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;padding:24px;max-width:520px;margin:auto">
<h1 style="font-size:20px">@[This link is no longer valid]</h1>
<p>@[If the key was changed, scan the new QR code: 'AI Forest - phone' on the desktop of the computer.]</p>
</body></html>""")


# ---------- the page on the phone ----------
APP_HTML = fill(r"""<!doctype html>
<html lang="bg">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0f3d24">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="AI Forest">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" href="icon-192.png">
<link rel="apple-touch-icon" href="icon-192.png">
<title>AI Forest</title>
<style>
:root{--bg:#f2f5f3;--card:#fff;--text:#13201a;--muted:#5b6c62;--line:#e1e8e3;--ok:#15803d;--ok-bg:#dcfce7;--bad:#b91c1c;--bad-bg:#fee2e2;--warn:#a16207;--warn-bg:#fef3c7;--off:#4b5563;--off-bg:#e7eae9;--buy:#15803d;--sell:#b91c1c;--hold:#6b7280;--on-btn:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#09110d;--card:#121c16;--text:#e6eee8;--muted:#94a69b;--line:#22322a;--ok:#4ade80;--ok-bg:#133420;--bad:#f87171;--bad-bg:#3b1818;--warn:#fbbf24;--warn-bg:#3a2d0d;--off:#a7aeb6;--off-bg:#252b2f;--buy:#4ade80;--sell:#f87171;--hold:#9ca3af;--on-btn:#09110d}}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);-webkit-text-size-adjust:100%}
body{font:16px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;padding:calc(env(safe-area-inset-top) + 10px) 12px calc(100px + env(safe-area-inset-bottom))}
main{max-width:560px;margin:0 auto}
h1{font-size:22px;line-height:1.2;margin:0}
h2{font-size:17px;margin:0}
p{margin:6px 0}
.top{display:flex;align-items:center;justify-content:space-between;padding:2px 2px 12px}
.brand{display:flex;align-items:center;gap:9px;font-weight:700;font-size:18px}
.brand img{border-radius:8px}
.conn{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--muted)}
.city-link{margin-left:auto;margin-right:10px;padding:5px 11px;border-radius:999px;border:1px solid rgba(34,211,238,.5);
color:#22d3ee;text-decoration:none;font-weight:700;font-size:13px;letter-spacing:.04em;background:rgba(34,211,238,.08)}
.conn .dot{width:8px;height:8px;border-radius:50%;background:var(--muted)}
.conn.ok .dot{background:var(--ok)}
.conn.bad{color:var(--bad)}
.conn.bad .dot{background:var(--bad)}
.banner{background:var(--bad-bg);color:var(--bad);border-radius:12px;padding:10px 12px;margin:0 0 12px;font-size:14px}
.banner.move{background:var(--ok-bg);color:var(--text)}
.banner.warn{background:var(--warn-bg);color:var(--warn)}
.banner.move p{margin:0 0 8px}
.banner.move a{display:inline-block;background:var(--ok);color:var(--on-btn);font-weight:700;text-decoration:none;
  border-radius:10px;padding:8px 14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 16px;margin:0 0 12px}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px}
.hero-row{display:flex;align-items:center;gap:12px}
.big-dot{width:14px;height:14px;border-radius:50%;background:var(--off);flex:none}
.tone-ok .big-dot{background:var(--ok);box-shadow:0 0 0 5px var(--ok-bg)}
.tone-bad .big-dot{background:var(--bad);box-shadow:0 0 0 5px var(--bad-bg)}
.tone-warn .big-dot{background:var(--warn);box-shadow:0 0 0 5px var(--warn-bg)}
.sub{margin:10px 0;color:var(--muted)}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:14px}
.chip{display:inline-block;font-size:12px;font-weight:650;padding:3px 9px;border-radius:999px;white-space:nowrap;background:var(--off-bg);color:var(--off)}
.chip.ok,.chip.buy{background:var(--ok-bg);color:var(--ok)}
.chip.bad,.chip.sell{background:var(--bad-bg);color:var(--bad)}
.chip.warn{background:var(--warn-bg);color:var(--warn)}
.muted{color:var(--muted)}
.small{font-size:13px}
.note{font-size:14px;padding:8px 10px;border-radius:10px;background:var(--off-bg)}
.warnline{background:var(--warn-bg);color:var(--warn)}
.sig-row{display:flex;align-items:baseline;gap:12px;margin:2px 0 8px}
.sig-side{font-size:34px;font-weight:800;letter-spacing:.5px}
.sig-conf{font-size:20px;font-weight:650;color:var(--muted);font-variant-numeric:tabular-nums}
.side-buy{color:var(--buy)}
.side-sell{color:var(--sell)}
.side-hold{color:var(--hold)}
.probs{display:grid;gap:6px;margin:4px 0 8px}
.prob{display:grid;grid-template-columns:44px 1fr 44px;align-items:center;gap:8px;font-size:13px}
.prob-val{text-align:right;font-variant-numeric:tabular-nums}
.track{display:block;height:8px;border-radius:99px;background:var(--off-bg);overflow:hidden}
.fill{display:block;height:100%;border-radius:99px}
.bg-buy{background:var(--buy)}
.bg-sell{background:var(--sell)}
.bg-hold{background:var(--hold)}
.bg-ok{background:var(--ok)}
.bg-warn{background:var(--warn)}
.bg-bad{background:var(--bad)}
.result{font-size:14px;padding:7px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
.res-done{color:var(--ok)}
.res-dry_run{color:var(--warn)}
.res-error{color:var(--bad)}
.title{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px 12px;margin:12px 0 8px}
.cell{display:flex;flex-direction:column;gap:1px;min-width:0}
.val{font-size:17px;font-weight:650;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.up{color:var(--buy)}
.down{color:var(--sell)}
.limit{display:grid;gap:5px;margin:4px 0 2px}
.limit .track{height:6px}
.sub-h{font-size:14px;margin:14px 0 4px;color:var(--muted);font-weight:650}
.pos{padding:8px 0;border-top:1px solid var(--line)}
.pos-l1{display:flex;align-items:center;gap:8px;font-weight:650}
.pos-pl{margin-left:auto;font-variant-numeric:tabular-nums}
.ev{padding:8px 0;border-top:1px solid var(--line)}
.ev-top{display:flex;gap:8px;font-size:12px;color:var(--muted)}
.ev-acct{font-weight:650}
.ev-text{font-size:14px;overflow-wrap:anywhere}
.lvl-warning .ev-text{color:var(--warn)}
.lvl-error .ev-text,.lvl-critical .ev-text{color:var(--bad)}
.link{background:none;border:0;color:var(--ok);font:inherit;font-size:14px;font-weight:650;padding:10px 0 2px;cursor:pointer}
.foot{font-size:12px;color:var(--muted);text-align:center;margin:6px 8px 16px}
.bar{position:fixed;left:0;right:0;bottom:0;padding:12px 12px calc(12px + env(safe-area-inset-bottom));background:linear-gradient(to top,var(--bg) 75%,transparent)}
.btn{display:block;width:100%;max-width:560px;margin:0 auto;border:0;border-radius:14px;padding:15px;font:inherit;font-weight:700;font-size:17px;background:var(--off-bg);color:var(--muted)}
.btn-stop{background:var(--bad);color:var(--on-btn)}
.btn-start{background:var(--ok);color:var(--on-btn)}
.btn:active{opacity:.85}
.toast{position:fixed;left:16px;right:16px;bottom:calc(88px + env(safe-area-inset-bottom));max-width:520px;margin:0 auto;background:var(--text);color:var(--bg);padding:12px 14px;border-radius:12px;font-size:14px;text-align:center;box-shadow:0 8px 28px rgba(0,0,0,.25)}
.cost-row{display:grid;grid-template-columns:92px 1fr 88px;align-items:center;gap:8px;font-size:13px;margin:5px 0}
.cost-val{text-align:right;font-variant-numeric:tabular-nums}
.spark{display:flex;align-items:flex-end;gap:2px;height:56px;margin:8px 0 3px}
.spark span{flex:1;min-width:0;height:4%;background:var(--hold);border-radius:2px 2px 0 0;opacity:.55}
.spark span.roll{background:var(--warn);opacity:1}
.spark span.now{background:var(--text);opacity:1}
.spark span.none{height:2px;background:var(--off-bg);opacity:1}
.spark-axis{display:flex;justify-content:space-between;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
.tg{display:flex;flex-direction:column;gap:8px;margin-top:10px}
.tg input{font:inherit;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:transparent;color:var(--text)}
[hidden]{display:none!important}
</style>
</head>
<body>
<main>
<header class="top">
  <div class="brand"><img src="icon-192.png" alt="" width="30" height="30"><span>AI Forest</span></div>
  <a class="city-link" href="city">@[City] ▸</a>
  <a class="city-link" style="margin-left:0" href="tests">@[Tests] ▸</a>
  <div class="conn" id="conn"><span class="dot"></span><span id="connText">@[connecting...]</span></div>
</header>
<div id="offline" class="banner" role="alert" hidden></div>
<div id="power" class="banner" role="status" hidden></div>
<div id="move" class="banner move" hidden></div>
<section class="card hero" id="hero" aria-live="polite"><div class="hero-row"><span class="big-dot"></span><h1>@[Loading...]</h1></div></section>
<section class="card" id="signal" hidden></section>
<section class="card" id="forest" hidden></section>
<div id="accounts"></div>
<section class="card" id="events" hidden></section>
<p class="foot" id="foot"></p>
</main>
<div class="bar">
  <button type="button" id="btnStop" class="btn btn-stop" hidden>@[Stop the bot]</button>
  <button type="button" id="btnStart" class="btn btn-start" hidden>@[Start the bot]</button>
  <button type="button" id="btnWait" class="btn" disabled hidden>@[Please wait...]</button>
</div>
<div id="toast" class="toast" role="status" hidden></div>
<script nonce="__NONCE__">
"use strict";
const KIND = {demo: "@[demo]", contest: "@[contest]", real: "@[real]"};
const STATES = {
  running: {title: "@[The bot is running]", tone: "ok"},
  stopping: {title: "@[The bot is stopping...]", tone: "warn"},
  starting: {title: "@[The bot is starting...]", tone: "warn"},
  waiting_yes: {title: "@[Waiting for a confirmation on the computer]", tone: "warn"},
  stopped: {title: "@[The bot is stopped]", tone: "off"},
  stale: {title: "@[The bot is not answering]", tone: "bad"},
};
const EVENTS_SHORT = 8;
const STALE_MS = 20000;
let data = null, busy = false, offline = false, oldLink = false, showAllEvents = false, timer = null, toastTimer = null;
let pageRev = null;  // the page version: changed (a bot update) = reload

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}
function chip(text, tone) { return el("span", "chip " + (tone || ""), text); }
function num(v, d) { return Number(v).toLocaleString("bg-BG", {minimumFractionDigits: d, maximumFractionDigits: d}); }
function money(v, cur) { return v === null || v === undefined ? "-" : num(v, 2) + (cur ? " " + cur : ""); }
function signed(v, cur) { return (v > 0 ? "+" : "") + money(v, cur); }
function price(v) { return v ? Number(v).toLocaleString("bg-BG", {maximumFractionDigits: 5}) : "-"; }
function pct(v, d) { return num((v || 0) * 100, d === undefined ? 0 : d) + "%"; }
function tone(v) { return v > 0 ? "up" : v < 0 ? "down" : ""; }
function now() { return data ? data.server_time + (Date.now() - data._received) / 1000 : Date.now() / 1000; }
function ago(sec) {
  if (sec === null || sec === undefined || !isFinite(sec)) return "";
  sec = Math.max(0, Math.round(sec));
  if (sec < 60) return "@[ago] " + sec + " @[sec]";
  if (sec < 3600) return "@[ago] " + Math.round(sec / 60) + " @[min]";
  if (sec < 86400) return "@[ago] " + Math.round(sec / 3600) + " @[h]";
  return "@[ago] " + Math.round(sec / 86400) + " @[days]";
}
// The times follow the computer's clock (local_offset_hours), not the browser's time zone.
function pcOffset() { return data && known(data.local_offset_hours) ? data.local_offset_hours : null; }
function pcDate(t) { const o = pcOffset(); return o === null ? new Date(t * 1000) : new Date((t + o * 3600) * 1000); }
function pcOpts(o) { return pcOffset() === null ? o : Object.assign({timeZone: "UTC"}, o); }
function clock(t) { return pcDate(t).toLocaleTimeString("bg-BG", pcOpts({hour: "2-digit", minute: "2-digit"})); }
function barTime(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(s || "");
  return m ? m[3] + "." + m[2] + " " + m[4] + ":" + m[5] : (s || "-");
}

function renderHero() {
  const hero = document.getElementById("hero");
  const s = STATES[data.state] || STATES.stopped;
  const bot = data.bot || {};
  hero.replaceChildren();
  hero.className = "card hero tone-" + s.tone;
  const row = el("div", "hero-row");
  row.append(el("span", "big-dot"), el("h1", "", s.title));
  hero.append(row);
  let sub = "";
  if (data.state === "running") sub = bot.dry_run === false
    ? "@[LIVE: the accounts in live mode send orders.]"
    : "@[DRY RUN: only records what it would do, no orders.]";
  else if (data.state === "stopped") sub = (data.error
      ? "@[The bot did not start:] " + data.error + (/[.!?]$/.test(data.error) ? " " : ". ") : "")
    + (data.can_start
      ? "@[Press 'Start the bot' to start it on the computer.]"
      : "@[Start it from the computer ('AI Forest - start').]");
  else if (data.state === "waiting_yes") sub = "@[A real account is allowed: in the bot's window on the computer] "
    + "@[type YES and Enter (only Enter = the real accounts are only watched). Until then the bot does not trade.]";
  else if (data.state === "starting") sub = "@[The bot's window is opening on the computer.]";
  else if (data.state === "stopping") sub = "@[It is stopping calmly. The open positions stay.]";
  else if (data.state === "stale") sub = data.age === null
    ? "@[It is running, but it sends no data for the phone.]"
    : "@[No new data] " + ago(data.age) + ". @[Check the computer.]";
  hero.append(el("p", "sub", sub));
  if (bot.symbol) {
    const meta = el("div", "meta");
    meta.append(chip(bot.dry_run === false ? "LIVE" : "DRY RUN", bot.dry_run === false ? "bad" : "warn"));
    const strategyLabel = {fibonacci: "Fibonacci pullback", bollinger: "Bollinger", structure_breakout: "@[H1 breakout]"}[bot.strategy]
      || "@[ML threshold] " + pct(bot.threshold);
    meta.append(el("span", "", bot.symbol + " · " + (bot.timeframe || "") + " · " + strategyLabel));
    hero.append(meta);
  }
  if (bot.current_bar && data.state === "running") {
    hero.append(el("p", "muted small", "@[Current bar:] " + barTime(bot.current_bar)
      + " @[(the broker's time). The signal comes at its close.]"));
  }
}

function renderSignal() {
  const box = document.getElementById("signal");
  const bot = data.bot;
  box.hidden = !bot;
  box.replaceChildren();
  if (!bot) return;
  const ls = bot.last_signal;
  const head = el("div", "card-head");
  head.append(el("h2", "", "@[Last signal]"));
  if (ls) head.append(el("span", "muted small", ago(now() - ls.time)));
  box.append(head);
  if (!ls) {
    box.append(el("p", "muted", "@[No signal since this start yet. The bot calculates a signal at the close of every bar.]"));
    return;
  }
  const side = String(ls.side || "").toLowerCase();
  const big = el("div", "sig-row");
  const isRuleSignal = ls.strategy && ls.strategy !== "ml";
  const ruleLabel = ls.side === "HOLD" ? "@[no setup]" : "@[setup]";
  big.append(el("span", "sig-side side-" + side, ls.side),
    el("span", "sig-conf", isRuleSignal ? ruleLabel : pct(ls.confidence)));
  box.append(big);
  const probs = el("div", "probs");
  for (const k of ["BUY", "SELL", "HOLD"]) {
    if (isRuleSignal || !ls.probs || !(k in ls.probs)) continue;
    const r = el("div", "prob");
    const track = el("span", "track");
    const fill = el("span", "fill bg-" + k.toLowerCase());
    fill.style.width = Math.max(0, Math.min(100, ls.probs[k] * 100)).toFixed(1) + "%";
    track.append(fill);
    r.append(el("span", "", k), track, el("span", "prob-val", pct(ls.probs[k])));
    probs.append(r);
  }
  box.append(probs);
  box.append(el("p", "muted small", "@[Bar] " + barTime(ls.bar) + " · @[from account] " + ls.source));
  if (!ls.traded && isRuleSignal && ls.reason) {
    box.append(el("p", "note", ls.reason));
  } else if (!ls.traded) {
    box.append(el("p", "note", "@[Below the threshold] " + pct(ls.threshold) + ": @[no trade.]"));
    return;
  }
  for (const res of ls.results || []) {
    const line = el("div", "result res-" + (res.status || "error"));
    line.append(el("b", "", res.account + ": "), document.createTextNode(res.text));
    box.append(line);
  }
}

function cell(grid, label, value, cls) {
  const c = el("div", "cell");
  c.append(el("span", "muted small", label), el("span", "val " + (cls || ""), value));
  grid.append(c);
}

function connChip(a) {
  const st = a.status || {};
  if (!a.enabled) return chip("@[disabled]", "");
  if (!data.running || (data.bot && data.bot.running === false)) return chip("@[stopped]", "");
  if (!a.alive) return chip(a.gave_up ? "@[stopped after errors]" : "@[restarting]", "bad");
  if (st.state === "ok") return chip("@[connected]", "ok");
  if (st.state === "paused") return chip("@[paused]", "warn");
  return chip("@[no connection]", "bad");
}

function renderAccounts() {
  const box = document.getElementById("accounts");
  box.replaceChildren();
  const bot = data.bot;
  if (!bot || !bot.accounts) return;
  const t = now();
  for (const a of bot.accounts) {
    const st = a.status || {};
    const card = el("section", "card");
    const head = el("div", "card-head");
    const title = el("div", "title");
    title.append(el("h2", "", a.name));
    if (st.kind) title.append(chip(KIND[st.kind] || st.kind, st.kind === "real" ? "bad" : ""));
    if (a.signal_source) title.append(chip("@[source]", ""));
    head.append(title, connChip(a));
    card.append(head);
    if (!a.enabled) {
      card.append(el("p", "muted small", "@[Disabled in accounts.toml (enabled = false).]"));
      box.append(card);
      continue;
    }
    if (st.login) card.append(el("p", "muted small", st.login + " · " + st.server));
    if (st.reason && st.state !== "ok") card.append(el("p", "note warnline", st.reason));
    if (st.mode) card.append(el("p", "small", st.mode));
    const s = a.snapshot;
    if (!s) {
      if (a.alive) card.append(el("p", "muted small", "@[No data about the balance yet.]"));
      box.append(card);
      continue;
    }
    const grid = el("div", "grid");
    cell(grid, "@[Balance]", money(s.balance, s.currency));
    cell(grid, "@[Equity]", money(s.equity, s.currency));
    cell(grid, "@[Floating profit]", signed(s.profit, s.currency), tone(s.profit));
    let day = null;
    if (s.day_start_equity) {
      day = (s.equity - s.day_start_equity) / s.day_start_equity;
      cell(grid, "@[Today]", (day > 0 ? "+" : "") + pct(day, 2), tone(day));
    }
    card.append(grid);
    if (day !== null && a.max_daily_loss_percent) {
      const used = Math.max(0, Math.min(1, -day * 100 / a.max_daily_loss_percent));
      const lim = el("div", "limit");
      const track = el("span", "track");
      const fill = el("span", "fill " + (used >= 1 ? "bg-bad" : used > 0.6 ? "bg-warn" : "bg-ok"));
      fill.style.width = (used * 100).toFixed(0) + "%";
      track.append(fill);
      lim.append(track, el("span", "muted small", "@[Daily loss limit] " + num(a.max_daily_loss_percent, 1) + "%"
        + (used >= 1 ? ": @[reached, no new trades today]" : ": @[used] " + pct(used))));
      card.append(lim);
    }
    if (bot.dry_run === false && s.algo_trading === false) {
      card.append(el("p", "note warnline", st.kind === "demo"
        ? "@[Algo Trading in MT5 is off: the orders are refused. The bot will turn it on by itself (a restart of MT5).] "
          + "@[If you are at the computer and the button is red, one click turns it on.]"
        : "@[The Algo Trading button in MT5 is off: the orders will be refused.]"));
    } else if (bot.dry_run === false && s.algo_trading === true && st.kind === "demo") {
      card.append(el("p", "muted small", "@[Algo Trading is on and the bot keeps it that way. Do not press the green] "
        + "@[button in MT5: the click turns it off.]"));
    }
    if (t - s.time > 60) card.append(el("p", "muted small", "@[Data from] " + ago(t - s.time) + "."));
    const pos = s.positions || [];
    card.append(el("h3", "sub-h", pos.length ? "@[Open positions] (" + pos.length + ")" : "@[No open positions]"));
    for (const p of pos.slice().reverse()) {
      const r = el("div", "pos");
      const l1 = el("div", "pos-l1");
      l1.append(chip(p.side, p.side === "BUY" ? "buy" : "sell"), el("span", "", num(p.volume, 2) + " " + p.symbol),
                el("span", "pos-pl " + tone(p.profit), signed(p.profit)));
      r.append(l1, el("div", "muted small", price(p.price_open) + " → " + price(p.price_current)
        + " · SL " + price(p.sl) + " · TP " + price(p.tp) + (p.bot ? " · @[bot]" : " · @[by hand]")));
      card.append(r);
    }
    box.append(card);
    renderCosts(a, box);
  }
}

// ---------- execution costs (execution_costs.py) ----------
const COST_NAMES = {spread: "@[Spread]", slippage: "@[Slippage]", commission: "@[Commission]", swap: "@[Swap]"};
const COST_LEAK = {spread: "@[the spread]", slippage: "@[the slippage]", commission: "@[the commission]", swap: "@[the swap]"};
const SKIP_NAMES = {rollover: "@[around midnight (rollover)]", spread: "@[with a wide spread]", cost: "@[with a cost too high for the target]",
                    daily_cap: "@[above the limit of trades for the day]", lot: "@[with lot 0 (small balance)]", news: "@[because of important news]", brake: "@[because of the emergency brake]",
                    weekend: "@[on Friday evening (before the weekend)]", stops: "@[with a stop too close to the price]"};
function known(v) { return v !== null && v !== undefined && isFinite(v); }
function dayTime(t) {
  return pcDate(t).toLocaleString("bg-BG", pcOpts({day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"}));
}

function renderCosts(a, box) {
  const s = a.snapshot, c = s && s.costs;
  if (!c) return;
  const cur = c.currency || s.currency || "";
  const card = el("section", "card");
  const head = el("div", "card-head");
  const title = el("div", "title");
  title.append(el("h2", "", "@[Costs for] " + c.days + " @[days]"));
  if ((data.bot.accounts || []).filter((x) => x.enabled).length > 1) title.append(chip(a.name, ""));
  head.append(title);
  if (known(c.updated)) head.append(el("span", "muted small", ago(now() - c.updated)));
  card.append(head);

  if (!c.trades) {
    card.append(el("p", "muted", "@[No closed trades yet for] " + c.days + " @[days. The bot records the spread every] "
      + "@[minute; the costs will appear here after the first trades.]"));
  } else {
    const grid = el("div", "grid");
    cell(grid, "@[Trades]", c.trades + " (" + c.wins + " @[in profit)]");
    cell(grid, "@[Result]", signed(c.net, cur), tone(c.net));
    cell(grid, "@[Without the costs (approx.)]", signed(c.before, cur), tone(c.before));
    cell(grid, "@[Costs]", money(c.total_costs, cur));
    card.append(grid);
    const vals = ["spread", "slippage", "commission", "swap"].map((k) => Math.max(0, (c.costs || {})[k] || 0));
    const top = Math.max(...vals, 0.0001);
    ["spread", "slippage", "commission", "swap"].forEach((k, i) => {
      const row = el("div", "cost-row");
      const track = el("span", "track");
      const fill = el("span", "fill " + (k === c.biggest ? "bg-bad" : "bg-warn"));
      fill.style.width = (vals[i] / top * 100).toFixed(1) + "%";
      track.append(fill);
      row.append(el("span", "", COST_NAMES[k]), track, el("span", "cost-val", money((c.costs || {})[k] || 0)));
      card.append(row);
    });
    if (c.biggest && c.total_costs > 0) {
      card.append(el("p", "note", "@[Biggest leak:] " + COST_LEAK[c.biggest] + ", " + pct(c.costs[c.biggest] / c.total_costs)
        + " @[of the costs. On average] " + money(c.total_costs / c.trades, cur) + " @[costs per trade.]"));
    }
    if (c.unmatched) card.append(el("p", "muted small", "@[For] " + c.unmatched + (c.unmatched === 1 ? " @[trade]" : " @[trades]")
      + " @[have no record in the order journal (they are older than it): their spread and slippage are not known.]"));
  }

  const o = c.orders || {};
  if (o.rejected) card.append(el("p", "note warnline", "@[The broker refused] " + o.rejected + (o.rejected === 1 ? " @[order]" : " @[orders]")
    + (o.last_problem ? ". @[The last one:] " + o.last_problem : "") + (/[.!?]$/.test(o.last_problem || "") ? "" : ".")));
  const skips = Object.entries(c.skips || {}).filter((e) => e[1] > 0);
  if (skips.length) card.append(el("p", "small", "@[Skipped signals:] "
    + skips.map((e) => e[1] + " " + (SKIP_NAMES[e[0]] || e[0])).join(" · ") + "."));
  const tm = c.timing || {};
  if (o.done && known(tm.close_to_send_s)) {
    card.append(el("p", "muted small", "@[The orders leave on average] " + num(tm.close_to_send_s, 1)
      + " @[s after the close of the bar]" + (known(tm.send_to_fill_ms) ? ", @[the broker fills them in] "
        + num(tm.send_to_fill_ms, tm.send_to_fill_ms < 10 ? 1 : 0) + " ms" : "")
      + (known(tm.slippage_points) ? ", @[slippage on average] " + num(tm.slippage_points, 1) + " @[pts.]" : ".")));
  }

  const sp = c.spread || {};
  card.append(el("h3", "sub-h", "@[Spread by hour]"));
  if (!sp.minutes) {
    card.append(el("p", "muted small", "@[No spread recorded yet. The bot records it every minute while the market is open.]"));
  } else {
    const bars = el("div", "spark");
    const hours = sp.by_hour || [];
    const peak = Math.max(...hours.filter(known), 0.0001);
    const roll = new Set(((c.guards || {}).rollover_hours) || []);
    const hourNow = pcOffset() === null ? new Date().getHours() : pcDate(now()).getUTCHours();
    for (let h = 0; h < 24; h++) {
      const v = hours[h];
      const b = el("span", known(v) ? (roll.has(h) ? "roll" : "") : "none");
      if (known(v)) b.style.height = Math.max(4, v / peak * 100).toFixed(0) + "%";
      if (sp.hours === "local" && h === hourNow && known(v)) b.classList.add("now");
      b.title = h + ":00 · " + (known(v) ? num(v, 1) + " @[pts.]" : "@[no data]");
      bars.append(b);
    }
    card.append(bars);
    const axis = el("div", "spark-axis");
    for (const h of ["0:00", "6:00", "12:00", "18:00", "23:00"]) axis.append(el("span", "", h));
    card.append(axis);
    let line = (sp.hours === "local" ? "@[By the computer's clock]" : "@[By the broker's clock]")
      + (roll.size ? "; @[orange = around rollover]" : "") + ". @[Usual spread:] "
      + (known(sp.typical) ? num(sp.typical, 0) + " @[pts.]" : "@[still learning it (about an hour)]")
      + (known(sp.now) ? ", @[now] " + num(sp.now, 0) + " @[pts.]" : (known(sp.typical) ? "" : "."));
    if (known(sp.point)) line += " @[One point is] " + price(sp.point) + " @[of the price]"
      + (sp.money_per_point_lot ? ", " + money(sp.money_per_point_lot, cur) + " @[per 1 lot.]" : ".");
    card.append(el("p", "muted small", line));
  }

  const g = c.guards || {};
  if (g.rollover_now) card.append(el("p", "note warnline", "@[It is around rollover now: the bot does not open new trades.]"));
  if (g.text) card.append(el("p", "muted small", "@[Checks before a trade:] " + g.text
    + (g.max_trades ? " (@[today:] " + (g.trades_today || 0) + ")" : "") + "."));

  const last = c.last || [];
  if (last.length) {
    card.append(el("h3", "sub-h", "@[Last trades]"));
    for (const t of last) {
      const r = el("div", "pos");
      const l1 = el("div", "pos-l1");
      l1.append(chip(t.side, t.side === "BUY" ? "buy" : "sell"), el("span", "", num(t.volume, 2) + " @[lots] · " + t.exit),
                el("span", "pos-pl " + tone(t.net), signed(t.net, cur)));
      const parts = [];
      if (known(t.spread)) parts.push("@[spread] " + money(t.spread));
      if (known(t.slippage) && Math.abs(t.slippage) >= 0.005) parts.push("@[slippage] " + money(t.slippage));
      if (t.commission) parts.push("@[commission] " + money(t.commission));
      if (t.swap) parts.push("@[swap] " + money(t.swap));
      const when = known(t.t) ? dayTime(t.t) : "";
      r.append(l1, el("div", "muted small", [when, t.source === "telegram" ? "Telegram" : "", parts.join(" · ")]
        .filter(Boolean).join(" · ")));
      card.append(r);
    }
  }
  box.append(card);
}

function renderEvents() {
  const box = document.getElementById("events");
  const ev = (data && data.bot && data.bot.events) || [];
  box.hidden = !(data && data.bot);
  box.replaceChildren();
  const head = el("div", "card-head");
  head.append(el("h2", "", "@[Events]"));
  box.append(head);
  if (!ev.length) {
    box.append(el("p", "muted", "@[No events.]"));
    return;
  }
  const list = ev.slice().reverse();
  for (const e of showAllEvents ? list : list.slice(0, EVENTS_SHORT)) {
    const r = el("div", "ev lvl-" + String(e.level || "INFO").toLowerCase());
    const top = el("div", "ev-top");
    top.append(el("span", "", clock(e.t)), el("span", "ev-acct", e.account));
    r.append(top, el("div", "ev-text", e.text));
    box.append(r);
  }
  if (list.length > EVENTS_SHORT) {
    const b = el("button", "link", showAllEvents ? "@[Show less]" : "@[Show all] (" + list.length + ")");
    b.type = "button";
    b.addEventListener("click", () => { showAllEvents = !showAllEvents; renderEvents(); });
    box.append(b);
  }
}

function renderChrome() {
  // no answer for over 20 s (phone asleep, network hanging): the data is old, the buttons are hidden
  const off = offline || (!!data && Date.now() - data._received > STALE_MS);
  const conn = document.getElementById("conn");
  const txt = document.getElementById("connText");
  conn.className = "conn " + (oldLink || off ? "bad" : data ? "ok" : "");
  txt.textContent = oldLink ? "@[old link]" : off ? "@[no connection]" : data ? "@[online]" : "@[connecting...]";
  const banner = document.getElementById("offline");
  banner.hidden = !(off || oldLink);
  banner.textContent = oldLink
    ? "@[This link is no longer valid (the key was changed). Scan the new QR code: 'AI Forest - phone' on the computer.]"
    : "@[No connection to the computer. The computer must be on. With the permanent address: Tailscale on the phone must be] "
      + "@[on. With the home address: the phone must be in the same Wi-Fi network.]"
      + (data ? " @[Showing the last data.]" : "");
  // laptop on battery: when it runs out, Windows puts it to sleep and the bot stops (30 Nov was missed that way)
  const pw = document.getElementById("power"), p = data && data.power;
  const onBattery = !!p && p.ac === false && !off && !oldLink;
  pw.hidden = !onBattery;
  if (onBattery) {
    pw.className = "banner" + (p.pct != null && p.pct <= 20 ? "" : " warn");
    pw.textContent = "@[The laptop is on battery]" + (p.pct != null ? " (" + p.pct + "%)" : "") + ". @[Plug in the charger:] "
      + "@[when the battery runs out, Windows puts the computer to sleep and the bot stops trading.]";
  }
  document.getElementById("foot").textContent = data
    ? "@[Computer] " + data.host + " · @[updated] " + clock(data.server_time)
      + ". @[The phone only watches and stops or starts the bot. The mode and the real accounts are changed only on the computer.]"
    : "";
  const stop = document.getElementById("btnStop"), start = document.getElementById("btnStart"),
        wait = document.getElementById("btnWait");
  const live = !!data && !off && !oldLink && !busy;
  stop.hidden = !(live && data.can_stop);
  start.hidden = !(live && data.can_start);
  const pending = !!data && (data.state === "starting" || data.state === "stopping");
  wait.hidden = !stop.hidden || !start.hidden || !(busy || pending || off || oldLink);
  wait.textContent = busy || pending ? "@[Please wait...]" : "@[No connection]";
}

function renderMove() {
  // opened through the home address while there is a permanent one (Tailscale): offer to switch to it
  const box = document.getElementById("move");
  const url = data && data.stable_url;
  const show = !!url && !oldLink && !(data.stable_hosts || []).includes(location.hostname);
  box.hidden = !show;
  if (!show) return;
  const a = el("a", "", "@[Open the permanent address]");
  a.href = url;
  box.replaceChildren(
    el("p", "", "@[There is a permanent address that works everywhere (Wi-Fi or mobile data) and does not change.] "
      + "@[Open it and put it on the home screen instead of this one. Tailscale on the phone must be on.]"), a);
}

// ---------- 8 Dec: reports and notifications, news, emergency brake, Telegram ----------
let showAllNotes = false;
function renderForest() {
  const box = document.getElementById("forest"), f = data && data.forest;
  box.hidden = !f;
  if (!f) return;
  box.replaceChildren();
  const head = el("div", "card-head");
  head.append(el("h2", "", "@[Reports and notifications]"));
  box.append(head);
  const br = f.brake || {};
  if (br.tripped && Object.keys(br.tripped).length) {
    const b = el("p", "note warnline", "@[Emergency brake: the equity fell by more than] " + br.percent
      + "% @[from its peak. All trades of the bots are closed and there are no new ones until you press 'Continue'.]");
    const btn = el("button", "btn btn-start", "@[Continue trading]");
    btn.type = "button";
    btn.addEventListener("click", () => post("brake/resume", {}, "@[Continue trading after the brake?]"));
    box.append(b, btn);
  } else if (br.accounts) {
    const parts = Object.entries(br.accounts).map(([k, a]) => (k === "mt5" ? "MT5" : "Alpaca") + " " + num(a.drop, 1) + "%");
    if (parts.length) box.append(el("p", "muted", "@[Drop from the peak:] " + parts.join(" · ") + " (@[the brake is at] " + br.percent + "%)."));
  }
  const cityStop = f.city_stop || {};
  if (cityStop.mt5) {
    const pnl = Number.isFinite(cityStop.pnl) ? " @[The result of City today is] " + signed(cityStop.pnl, "USD") + "." : "";
    const workers = cityStop.max_loss_workers ? " " + cityStop.max_loss_workers + " @[robots with their own limit stay stopped.]" : "";
    box.append(el("p", "note warnline", "@[The daily limit has stopped MT5 City and is separate from the drawdown brake.]" + pnl + workers));
    if (br.tripped && br.tripped.mt5) {
      box.append(el("p", "muted small", "@[First release the active drawdown brake; the daily City stop is separate.]"));
    } else if (cityStop.fresh && cityStop.kind === "demo" && cityStop.server === "MetaQuotes-Demo") {
      const btn = el("button", "btn btn-start", "@[Allow City MT5 again (demo)]");
      btn.type = "button";
      btn.addEventListener("click", () => post("city/resume", {},
        "@[The daily limit of City is reached. Start a new daily base from the current balance of the demo account?] "
        + "@[This allows an additional risk of up to] " + num(cityStop.loss_limit_percent, 1) + "% @[of the base.] "
        + "@[The robots stopped by their own limit will stay stopped.]"));
      box.append(btn);
    } else {
      box.append(el("p", "muted small", "@[City cannot be started again until its status is up to date and connected to MetaQuotes-Demo.]"));
    }
  }
  if (f.battery_hold) box.append(el("p", "note warnline", "@[The battery is running out: the options are closed, no new trades until the charger is plugged in.]"));
  const nw = f.news || {};
  const nx = (nw.next || []).filter((e) => e.ts > now() - 1800).slice(0, 3);
  box.append(el("p", "muted", nx.length
    ? "@[Pause for news:] " + nx.map((e) => clock(e.ts) + " " + e.country + " " + e.title).join(" · ")
    : "@[Important news soon: none.]"));
  if (nw.source === "rules") box.append(el("p", "note", "@[The news calendar is not being updated: using the built-in dates of the Fed and NFP.]"));
  const notes = f.notes || [];
  for (const n of showAllNotes ? notes : notes.slice(0, 3)) {
    const r = el("div", "ev lvl-" + (n.kind === "report" ? "info" : "warning"));
    const top = el("div", "ev-top");
    top.append(el("span", "", clock(n.ts)), el("span", "ev-acct", n.title || (n.kind === "report" ? "@[Report]" : "@[Notification]")));
    r.append(top, el("div", "ev-text", n.text));
    box.append(r);
  }
  if (notes.length > 3) {
    const b = el("button", "link", showAllNotes ? "@[Show less]" : "@[Show all] (" + notes.length + ")");
    b.type = "button";
    b.addEventListener("click", () => { showAllNotes = !showAllNotes; renderForest(); });
    box.append(b);
  }
  if (!f.telegram) {
    const form = el("div", "tg");
    form.append(el("p", "muted", "@[The reports and the warnings in Telegram too: create a bot with @BotFather, press Start in it and paste the token here.]"));
    const inp = el("input", "");
    inp.type = "password"; inp.placeholder = "@[Token from @BotFather]"; inp.autocomplete = "off";
    const btn = el("button", "btn", "@[Connect Telegram]");
    btn.type = "button";
    btn.addEventListener("click", () => { if (inp.value.trim()) post("telegram", {token: inp.value.trim()}); });
    form.append(inp, btn);
    box.append(form);
  }
}

async function post(path, body, question) {
  if (question && !window.confirm(question)) return;
  busy = true;
  renderChrome();
  try {
    const r = await fetchWithTimeout("api/" + path,
      {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})}, 20000);
    const j = await r.json();
    toast(j.message || (j.ok ? "@[Done.]" : "@[It did not work.]"));
  } catch (e) {
    toast("@[No connection to the computer.]");
  }
  busy = false;
  await refresh();
  schedule();
}

function render() {
  if (data) {
    renderHero();
    renderSignal();
    renderForest();
    renderAccounts();
    renderEvents();
  }
  renderMove();
  renderChrome();
}

async function fetchWithTimeout(url, opts, ms) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), ms);
  try {
    return await fetch(url, Object.assign({}, opts, {signal: ctl.signal}));
  } finally {
    clearTimeout(t);
  }
}

async function refresh() {
  try {
    const r = await fetchWithTimeout("api/status", {cache: "no-store"}, 8000);
    if (r.status === 404) {
      oldLink = true;
      offline = false;
    } else {
      if (!r.ok) throw new Error("HTTP " + r.status);
      const j = await r.json();
      if (j.page_rev) {
        if (pageRev && j.page_rev !== pageRev) { location.reload(); return; }
        pageRev = j.page_rev;
      }
      j._received = Date.now();
      data = j;
      offline = false;
      oldLink = false;
    }
  } catch (e) {
    offline = true;
  }
  render();
}

function schedule() {
  clearTimeout(timer);
  timer = setTimeout(async () => { await refresh(); schedule(); }, document.hidden ? 30000 : 5000);
}

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 4500);
}

async function act(kind) {
  const question = kind === "stop"
    ? "@[Stop the bot? The open positions stay.]"
    : "@[Start the bot on the computer?]";
  if (!window.confirm(question)) return;
  busy = true;
  renderChrome();
  try {
    const r = await fetchWithTimeout("api/" + kind,
      {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"}, 15000);
    const j = await r.json();
    toast(j.message || (j.ok ? "@[Done.]" : "@[It did not work.]"));
  } catch (e) {
    toast("@[No connection to the computer.]");
  }
  busy = false;
  await refresh();
  schedule();
}

document.getElementById("btnStop").addEventListener("click", () => act("stop"));
document.getElementById("btnStart").addEventListener("click", () => act("start"));
document.addEventListener("visibilitychange", () => { if (!document.hidden) { refresh(); schedule(); } });
setInterval(() => { if (data && !document.hidden) renderChrome(); }, 5000);
refresh();
schedule();
</script>
</body>
</html>
""")


# ---------- the server ----------
def cmd_line(cmd_file):
    """cmd.exe /s /c ""path"": the quotes stay even with ( ) & ^ in the path."""
    return f'cmd.exe /d /s /c ""{cmd_file}""'


def launch_bot(cmd_file, env=None):
    """Starts start_bot.cmd in a new window on the computer (Windows only)."""
    flags = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(cmd_line(cmd_file), cwd=config.BASE_DIR, creationflags=flags, close_fds=True, env=env)


def phone_start_env():
    """A bot started from the phone does not ask for YES: nobody is at the computer to type it.
    The real accounts then only watch, the demo accounts work normally."""
    return {**os.environ, NO_PROMPT_ENV: "1"}


class PhoneServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let another program use the same port

    def __init__(self, address, token, starter=None, family=socket.AF_INET):
        self.address_family = family
        super().__init__(address, Handler)
        self.token = token
        self.starter = starter
        self.start_requested = 0.0
        self.action_lock = threading.Lock()
        self.host = socket.gethostname()
        self.ts = None  # Tailscale (refreshed by _watch_tailscale)
        self.city_seen = 0.0  # when the 3D city in the computer's browser last asked for data (is it open)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:  # both IPv4 and IPv6 on the same port
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def can_launch(self):
        if self.starter is None:
            return False
        return (os.name == "nt" or self.starter is not launch_bot) and os.path.exists(START_CMD)

    def handle_error(self, request, client_address):  # no console: the errors go to the log
        log.exception(f"Error in a request from {client_address[0]}")

    # ---------- what the phone sees ----------
    def status(self):
        bot = read_status()
        running = bot_running()
        now = time.time()
        updated = bot.get("updated") if bot else None
        age = now - updated if isinstance(updated, (int, float)) else None
        phase = (bot or {}).get("phase") or ("running" if (bot or {}).get("running") else "stopped")
        stop_pending = os.path.exists(config.STOP_FILE)
        failed_after_request = (phase == "error" and isinstance(updated, (int, float))
                                and updated >= self.start_requested > 0)
        starting = (not running and not failed_after_request
                    and now - self.start_requested < START_GRACE_SECONDS)
        error = None
        if running:
            if stop_pending:
                state = "stopping"
            elif phase == "waiting_yes":
                state = "waiting_yes"
            elif age is not None and age <= START_GRACE_SECONDS and (phase == "starting" or not bot.get("running")):
                state = "starting"  # the new bot has not written its first status yet
            elif phase == "running" and bot.get("running") and age is not None and age <= STALE_SECONDS:
                state = "running"
            else:
                state = "stale"
        elif starting:
            state = "starting"
        else:
            state = "stopped"
            if phase == "error":
                error = bot.get("error")
        port = self.server_address[1]
        return {"version": 1, "state": state, "running": running, "age": age, "server_time": now, "error": error,
                "local_offset_hours": local_offset_hours(), "page_rev": page_rev("app"), "host": self.host, "can_stop": running and not stop_pending and state != "waiting_yes",
                "can_start": not running and not starting and self.can_launch(), "bot": bot,
                "stable_url": stable_url(self.token, port, self.ts), "stable_hosts": stable_hosts(self.ts),
                "power": power_status(), "forest": forest_status()}

    def request_stop(self):
        with self.action_lock:
            if not bot_running():
                return {"ok": False, "message": "The bot is already stopped."}
            open(config.STOP_FILE, "w").close()
            log.info("Phone: stopping the bot (the STOP file).")
            return {"ok": True, "message": "Stopping the bot. The open positions stay."}

    def city_payload(self):
        return city_payload(self.status())

    def brake_resume(self):
        """8 Dec: 'Continue' after the emergency brake: the city reads it from city_control.json."""
        with self.action_lock:
            ctl = _read_json(CITY_CONTROL) or {}
            ctl["brake_resume"] = time.time()
            os.makedirs(config.LOG_DIR, exist_ok=True)
            write_json_atomic(CITY_CONTROL, ctl)
        log.info("Phone: continue after the emergency brake.")
        return {"ok": True, "message": "Trading goes on. The peak is counted from the current equity."}

    def city_resume(self):
        """Explicitly resumes the daily City MT5 stop; CityEngine checks the pinned demo account."""
        with self.action_lock:
            city = _read_json(CITY_FILE) or {}
            updated = city.get("updated") if isinstance(city, dict) else None
            age = time.time() - updated if isinstance(updated, (int, float)) else None
            if not isinstance(city, dict) or not city.get("running") or age is None or not 0 <= age <= CITY_STALE_SECONDS:
                return {"ok": False, "message": "There is no up-to-date status of City. The trading was not resumed."}
            halted = ((city.get("totals") or {}).get("halted") or {}).get("mt5")
            if not halted:
                return {"ok": False, "message": "The daily stop of MT5 City is no longer active."}
            mt5 = (city.get("brokers") or {}).get("mt5") or {}
            if mt5.get("kind") != "demo" or mt5.get("server") != "MetaQuotes-Demo":
                return {"ok": False, "message": "Resuming is allowed only for the connected MetaQuotes-Demo account."}
            if (((city.get("brake") or {}).get("tripped") or {}).get("mt5")):
                return {"ok": False, "message": "First release the active drawdown brake; the daily City stop stays "
                                                "separate."}
            ctl = _read_json(CITY_CONTROL) or {}
            ctl["resume_mt5"] = time.time()
            os.makedirs(config.LOG_DIR, exist_ok=True)
            write_json_atomic(CITY_CONTROL, ctl)
        log.warning("Phone: an explicit request for a new daily limit of MT5 City (demo); City will check the pinned "
                    "account.")
        return {"ok": True, "message": "The request is sent. City will confirm MetaQuotes-Demo and set a new daily "
                                       "base; the robots with their own stop stay stopped."}

    def telegram(self, data):
        """8 Dec: the Telegram bot token from the phone: checks it and saves it together with the chat id to .env."""
        import notifier
        if not data or not isinstance(data.get("token"), str):
            return {"ok": False, "message": "Empty request."}
        now = time.time()
        self.tg_tries = [t for t in getattr(self, "tg_tries", []) if now - t < 600]
        if len(self.tg_tries) >= 6:
            return {"ok": False, "message": "Too many attempts. Try again in 10 minutes."}
        self.tg_tries.append(now)
        with self.action_lock:
            ok, msg = notifier.telegram_setup(data["token"])
        log.info(f"Phone: Telegram - {'connected' if ok else 'not connected'}.")
        return {"ok": ok, "message": msg}

    def city_pause(self, data):
        """Pausing a robot from the phone: only no new trades (it finishes the open one)."""
        if not data or not re.fullmatch(r"[a-z0-9-]{1,40}", str(data.get("id", ""))):
            return {"ok": False, "message": "Unknown robot."}
        wid, paused = str(data["id"]), bool(data.get("paused"))
        with self.action_lock:
            ctl = _read_json(CITY_CONTROL) or {}
            cur = set(ctl.get("paused") or [])
            (cur.add if paused else cur.discard)(wid)
            ctl["paused"] = sorted(cur)
            if not paused and isinstance(ctl.get("benched"), dict):
                ctl["benched"].pop(wid, None)  # 8 Dec: started from the phone: no longer "paused for losing"
            os.makedirs(config.LOG_DIR, exist_ok=True)
            write_json_atomic(CITY_CONTROL, ctl)
        log.info(f"Phone: {'pause' if paused else 'goes on'} - robot {wid}.")
        return {"ok": True, "message": "Pause: no new trades until you continue it." if paused
                else "The robot goes on."}

    def save_alpaca(self, data, client):
        """The Alpaca paper keys from the phone: checks them with Alpaca and saves them to .env."""
        from scalp_brokers import KEY_RE, AlpacaClient, HttpError, mask_key, save_alpaca_keys
        if not data:
            return {"ok": False, "message": "Empty request."}
        kid, sec = str(data.get("key_id", "")).strip(), str(data.get("secret", "")).strip()
        if not (KEY_RE.fullmatch(kid) and KEY_RE.fullmatch(sec)):
            return {"ok": False, "message": "The keys look incomplete: copy them whole (Key ID and Secret)."}
        now = time.time()
        self.key_tries = [t for t in getattr(self, "key_tries", []) if now - t < 600]
        if len(self.key_tries) >= 6:
            return {"ok": False, "message": "Too many attempts. Try again in 10 minutes."}
        self.key_tries.append(now)
        with self.action_lock:
            try:
                acc = AlpacaClient(kid, sec, paper=True).account() or {}
            except HttpError as e:
                if e.code in (401, 403):
                    return {"ok": False, "message": "Alpaca did not accept the keys. Keys from Paper Trading "
                                                    "are needed."}
                return {"ok": False, "message": f"Alpaca is not answering ({e.text}). Try again in a moment."}
            save_alpaca_keys(kid, sec)
        log.info(f"Phone {client}: saved keys for Alpaca paper ({mask_key(kid)}).")
        eq = acc.get("equity")
        return {"ok": True, "message": f"Done: paper account{' with equity ' + str(eq) + ' USD' if eq else ''}. "
                                       "The option robots move to Alpaca within a minute."}

    def request_start(self):
        with self.action_lock:
            if bot_running():
                return {"ok": False, "message": "The bot is already running."}
            if time.time() - self.start_requested < START_GRACE_SECONDS:
                return {"ok": False, "message": "The bot is already starting. Wait a moment."}
            if not self.can_launch():
                return {"ok": False, "message": "It cannot be done from here: start it from the computer (\"AI Forest "
                                                "- start\")."}
            try:
                self.starter(START_CMD, env=phone_start_env())
            except Exception as e:
                log.exception("Phone: cannot start the bot")
                return {"ok": False, "message": f"Cannot start the bot: {e}"}
            self.start_requested = time.time()
            log.info("Phone: starting the bot (start_bot.cmd).")
            return {"ok": True, "message": "Starting the bot. Its window will appear on the computer."}


BOT_TEXTS = ("text", "reason", "mode", "exit", "error", "last_problem", "message")


def in_menu_language(data):
    """The texts that the bot wrote in English, as the menu shows them (menu_bg.json). Only for the phone panel:
    the log, the files and the 3D city stay in English."""
    if isinstance(data, dict):
        return {k: say(v) if k in BOT_TEXTS and isinstance(v, str) else in_menu_language(v) for k, v in data.items()}
    return [in_menu_language(x) for x in data] if isinstance(data, list) else data


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _city_positions(rows):
    return [{"symbol": p.get("symbol"), "side": p.get("side"), "volume": p.get("volume"), "price_open": p.get("price_open"),
             "profit": round(float(p.get("profit") or 0) + float(p.get("swap") or 0), 2), "time": p.get("time")}
            for p in rows]


LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_REVS = {}


def page_rev(kind):
    """The page version ("city" or "app"). The open page compares it on every request and
    reloads by itself if it differs: after an update (and the daily restart) no F5 is needed."""
    if kind not in _REVS:
        text = city_html("rev") if kind == "city" else APP_HTML
        _REVS[kind] = format(zlib.crc32(text.encode("utf-8")), "08x")
    return _REVS[kind]


def forest_status():
    """8 Dec: the notifications, the news, the brake and Telegram for the "Reports and notifications" card."""
    try:
        import notifier
        notes = notifier.recent(12)
        tg = all(notifier.telegram_creds())
    except Exception:
        notes, tg = [], False
    city = _read_json(CITY_FILE) or {}
    totals = city.get("totals") or {}
    city_mt5 = (city.get("brokers") or {}).get("mt5") or {}
    workers = city.get("workers") or []
    updated = city.get("updated")
    city_fresh = isinstance(updated, (int, float)) and 0 <= time.time() - updated <= CITY_STALE_SECONDS
    city_stop = {"mt5": bool(((totals.get("halted") or {}).get("mt5"))), "fresh": city_fresh,
                 "pnl": totals.get("pnl"), "trades": totals.get("trades"),
                 "loss_limit_percent": float(getattr(config, "CITY_TOTAL_MAX_LOSS_PERCENT", 2.0)),
                 "kind": city_mt5.get("kind"), "server": city_mt5.get("server"),
                 "max_loss_workers": sum(1 for w in workers if w.get("broker") == "mt5"
                                          and w.get("clocked_out") == "max_loss")}
    return {"notes": notes, "telegram": tg, "news": city.get("news") or {}, "brake": city.get("brake") or {},
            "city_stop": city_stop, "battery_hold": bool(city.get("battery_hold"))}


def city_payload(phone_state):
    """What the 3D city sees: city.json from city_bot.py + the AI bot and Telegram from status.json."""
    now = time.time()
    city = _read_json(CITY_FILE)
    updated = city.get("updated") if isinstance(city, dict) else None
    age = now - updated if isinstance(updated, (int, float)) else None
    alive = bool(city and city.get("running") and age is not None and age <= CITY_STALE_SECONDS)
    bot = phone_state.get("bot") or {}
    accounts = bot.get("accounts") or []
    acc = next((a for a in accounts if a.get("signal_source")), accounts[0] if accounts else {}) or {}
    snap = acc.get("snapshot") or {}
    rows = snap.get("positions") or []
    ai_rows = [p for p in rows if p.get("magic") == config.MAGIC_NUMBER or (p.get("magic") is None and p.get("bot"))]
    tg_rows = [p for p in rows if p.get("magic") == getattr(config, "TELEGRAM_MAGIC", None)]
    state = phone_state.get("state")
    status = {"running": "running", "stopped": "stopped_bot"}.get(state, "warming")
    text = {"running": "running, watching every closed H1 bar", "stopped": "stopped", "starting": "starting",
            "waiting_yes": "waiting for YES on the computer", "stopping": "stopping",
            "stale": "not answering"}.get(state, state or "")
    ai_pos = _city_positions(ai_rows)
    ai = {"status": status, "status_text": text, "pnl": round(sum(p["profit"] for p in ai_pos), 2),
          "currency": snap.get("currency") or "USD", "equity": snap.get("equity"), "login": snap.get("login"),
          "last_signal": bot.get("last_signal"), "positions": ai_pos,
          "events": [{"t": e.get("t"), "text": e.get("text")} for e in (bot.get("events") or [])[-8:]]}
    channel = getattr(config, "TELEGRAM_CHANNEL", "")
    tg_pos = _city_positions(tg_rows)
    tg = {"status": ("running" if state == "running" else "stopped_bot") if channel else "disabled",
          "status_text": (f"watching the channel {channel}" if state == "running" else "the bot is stopped")
          if channel else "off (no channel in config.py: TELEGRAM_CHANNEL)",
          "pnl": round(sum(p["profit"] for p in tg_pos), 2), "currency": snap.get("currency") or "USD", "positions": tg_pos}
    try:
        from scalp_brokers import alpaca_keys, mask_key
        keys = alpaca_keys()
    except Exception:
        keys, mask_key = None, None
    if isinstance(city, dict):
        city = {**city, "city_total_loss_limit_percent": float(getattr(config, "CITY_TOTAL_MAX_LOSS_PERCENT", 2.0))}
    return {"version": 1, "server_time": now, "et_offset_hours": new_york_offset_hours(datetime.now(timezone.utc)),
            "local_offset_hours": local_offset_hours(), "page_rev": page_rev("city"), "city": city, "age": age, "alive": alive, "ai": ai, "telegram": tg,
            "setup": {"alpaca_keys": bool(keys), "key": mask_key(keys[0]) if keys else ""}}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "AIForest"
    sys_version = ""
    timeout = 20
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # the standard log writes the key from the address and wants a console
        pass

    def _route(self):
        """The path after the key, or None with a wrong key (or an invalid address)."""
        try:
            parts = urlsplit(self.path).path.split("/")
        except ValueError:
            return None
        if len(parts) < 2 or not hmac.compare_digest(parts[1].encode(), self.server.token.encode()):
            return None
        return "/" + "/".join(parts[2:]) if len(parts) > 2 else ""

    def _drain(self) -> bool:
        """Reads the request body, so that the next request on the same connection is not mixed up.
        False (and the connection is closed) if the body has no length or is too large."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return False
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return False
        self.body = self.rfile.read(length) if length else b""
        return True

    def _json_body(self):
        try:
            data = json.loads(self.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError, AttributeError):
            return None
        return data if isinstance(data, dict) else None

    def _send(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (extra or {}):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code=200):
        self._send(code, json.dumps(data, ensure_ascii=False, default=str), "application/json; charset=utf-8")

    def _answer(self, result):
        """What the phone shows after a tap on a button."""
        self._json(in_menu_language(result))

    def _not_found(self):
        time.sleep(0.3)  # slow for guessing the key
        self._send(404, NOT_FOUND_HTML, "text/html; charset=utf-8")

    def do_GET(self):
        if not self._drain():
            return self._send(413, "", "text/plain")
        route = self._route()
        if route is None:
            return self._not_found()
        if route == "":
            return self._send(301, "", "text/plain", {"Location": f"/{self.server.token}/"})
        if route == "/":
            nonce = secrets.token_urlsafe(16)
            csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src 'self'; "
                   "connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
                   "frame-ancestors 'none'")
            log.info(f"Phone {self.client_address[0]}: opened the app.")
            return self._send(200, APP_HTML.replace("__NONCE__", nonce), "text/html; charset=utf-8",
                              {"Content-Security-Policy": csp})
        if route == "/api/status":
            st = self.server.status()  # the reports and notifications in "forest" stay in English, as in Telegram
            return self._json({**in_menu_language({**st, "forest": None}), "forest": st["forest"]})
        if route == "/tests":
            return self._send(200, report_html(), "text/html; charset=utf-8",
                              {"Content-Security-Policy": REPORT_CSP})
        if route == "/city":
            nonce = secrets.token_urlsafe(16)
            return self._send(200, city_html(nonce), "text/html; charset=utf-8",
                              {"Content-Security-Policy": CITY_CSP.format(nonce=nonce)})
        if route == "/api/city":
            if self.client_address[0] in LOOPBACK:
                self.server.city_seen = time.time()
            return self._json(self.server.city_payload())
        if route == "/api/city/seen":  # is the city open on the computer (for --city --if-closed)
            seen = self.server.city_seen
            return self._json({"age": round(time.time() - seen, 1) if seen else None})
        if route == "/api/city/markets":
            return self._json(_read_json(CITY_MARKETS) or {"version": 1, "markets": []})
        if route == "/three.module.min.js":
            try:
                with open(THREE_JS, "rb") as f:
                    js = f.read()
            except OSError:
                return self._not_found()
            return self._send(200, js, "text/javascript; charset=utf-8", {"Cache-Control": "private, max-age=604800"})
        if route == "/manifest.webmanifest":
            return self._send(200, json.dumps(MANIFEST, ensure_ascii=False), "application/manifest+json")
        if route in ("/icon-192.png", "/icon-512.png"):
            return self._send(200, icon(192 if "192" in route else 512), "image/png")
        return self._not_found()

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._drain():
            return self._send(413, "", "text/plain")
        route = self._route()
        if route is None:
            return self._not_found()
        if route == "/api/stop":
            return self._answer(self.server.request_stop())
        if route == "/api/start":
            return self._answer(self.server.request_start())
        if route == "/api/city/pause":
            return self._answer(self.server.city_pause(self._json_body()))
        if route == "/api/brake/resume":
            return self._answer(self.server.brake_resume())
        if route == "/api/city/resume":
            return self._answer(self.server.city_resume())
        if route == "/api/telegram":
            return self._answer(self.server.telegram(self._json_body()))
        if route == "/api/alpaca-keys":
            return self._answer(self.server.save_alpaca(self._json_body(), self.client_address[0]))
        return self._not_found()


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def make_server(host, port, token, starter):
    """IPv4 and IPv6 together if possible (the Tailscale name leads to an IPv6 address too), otherwise only IPv4."""
    if host in ("", "0.0.0.0", "::") and socket.has_dualstack_ipv6():
        try:
            return PhoneServer(("::", port), token, starter, family=socket.AF_INET6)
        except OSError:
            pass
    return PhoneServer((host or "0.0.0.0", port), token, starter)


def _watch_tailscale(srv):
    """Watches Tailscale: as soon as it works (or changes), the phone gets the permanent address."""
    port, last = srv.server_address[1], None
    while True:
        try:
            ts = tailscale_info()
            srv.ts = ts
            key = ((ts or {}).get("state"), stable_url("<key>", port, ts))
            if key != last:
                for line in tailscale_lines(ts, port):
                    log.info(line)
                if last is not None and key[1]:  # Tailscale has just started: a new QR code with the permanent address
                    write_link_page(srv.token, port, ts=ts)
                last = key
        except Exception:
            log.exception("Error while checking Tailscale")
            ts = None
        time.sleep(TAILSCALE_CHECK_SECONDS if ts is not None else TAILSCALE_INSTALL_CHECK_SECONDS)


def _watch_stop(srv):
    while True:
        time.sleep(1)
        if os.path.exists(STOP_FLAG):
            _remove(STOP_FLAG)
            log.info("Stopping the phone server on request (phone_app.py --stop).")
            srv.shutdown()
            return


def serve(port=None, starter=launch_bot, on_ready=None, console=False) -> int:
    setup_logging(console)
    port = config.PHONE_PORT if port is None else port
    if not acquire_instance_lock(wait=2.0, name=LOCK_NAME):
        log.info("The phone server is already running - not starting a second one.")
        return 0
    token = load_token()
    _remove(STOP_FLAG)
    try:
        srv = make_server(config.PHONE_HOST, port, token, starter)
    except OSError as e:
        log.error(f"Cannot open port {port}: {e}. Is another program using it? Change PHONE_PORT in config.py.")
        release_instance_lock(LOCK_NAME)
        return 2
    port = srv.server_address[1]
    write_pid("phone_app")
    try:
        write_link_page(token, port)
    except Exception as e:
        log.warning(f"Cannot make the page with the QR code: {e}")
    threading.Thread(target=_watch_stop, args=(srv,), daemon=True).start()
    threading.Thread(target=_watch_tailscale, args=(srv,), daemon=True).start()
    addrs = local_addresses()
    log.info(f"The phone server is running on port {port}. Addresses of the computer: "
             f"{', '.join(addrs) or 'no network'}. "
             "The QR code: \"AI Forest - phone\" on the desktop.")
    if on_ready:
        on_ready(srv)
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()
        remove_pid("phone_app")
        release_instance_lock(LOCK_NAME)
        log.info("The phone server stopped.")
    return 0


# ---------- the page with the QR code (on the computer) ----------
def qr_svg(text):
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    svg = img.to_string(encoding="unicode")
    svg = svg if isinstance(svg, str) else svg.decode("utf-8")
    return re.sub(r'^(<svg[^>]*?)\s(?:width|height)="[^"]*"\s(?:width|height)="[^"]*"', r"\1", svg, count=1)


def _qr_figure(url, label):
    svg = qr_svg(url)
    qr = (f'<div class="qr">{svg}</div>' if svg else
          '<p class="warn">@[There is no qrcode package (python install_requirements.py). Type the address by '
          'hand.]</p>')
    return f'<figure>{qr}<figcaption><b>{html.escape(label)}</b><br><code>{html.escape(url)}</code></figcaption></figure>'


def write_link_page(token, port, warning_lines=None, ts=False):
    """The page with the QR codes (phone_link.html). ts=False: Tailscale is checked here."""
    if ts is False:
        ts = tailscale_info()
    stable = stable_url(token, port, ts)
    lan = [(u, a) for u, a in phone_urls(token, port) if not is_tailscale(a)]
    warning = ""
    if warning_lines:
        warning = ('<div class="warn"><b>@[First this:]</b><br>'
                   + "<br>".join(html.escape(say(x)) for x in warning_lines) + "</div>")
    sections = []
    if stable:
        phones = ts.get("phones") or []
        if phones:
            phone_note = "@[Phone in Tailscale:] " + ", ".join(
                f"{p['name']} ({'@[reachable]' if p['online'] else '@[switched off]'})" for p in phones) + "."
        else:
            phone_note = say("There is no phone in the Tailscale profile yet: install Tailscale on the phone and "
                             "log in with the same profile.")
        hosts = stable_hosts(ts)
        fallback = ""
        if len(hosts) > 1:
            fallback = (f'<p class="muted">@[If the name does not open, the same with a number:] '
                        f'<code>{html.escape(f"http://{hosts[1]}:{port}/{token}/")}</code></p>')
        sections.append(
            '<section class="main"><h2>@[Everywhere]</h2>'
            '<p>@[It works over the home Wi-Fi, mobile data or any other network. The address does not change, '
            'even if the router gives the computer another IP. Tailscale must be on on the phone, with the same '
            'profile.]</p>'
            + _qr_figure(stable, "@[Permanent address (Tailscale)]")
            + f"<p>{html.escape(phone_note)}</p>{fallback}</section>")
    else:
        note = "".join(f'<p class="muted">{html.escape(say(x))}</p>' for x in tailscale_lines(ts, port)) if ts else ""
        sections.append(
            '<section class="setup"><h2>@[To make it work everywhere]</h2>'
            "<p>@[Now the phone sees the bot only in the home Wi-Fi network, and the address depends on the IP that "
            "the router gives the computer. With Tailscale (free, encrypted, the computer is not opened to the "
            "internet) the address becomes permanent and works over mobile data too:]</p><ol>"
            "<li>@[On the computer:] <b>tailscale.com/download</b>, "
            "@[install it and log in (a Google, Apple or Microsoft profile).]</li>"
            "<li>@[On the phone:] <b>Tailscale</b> @[from the App Store / Google Play, log in with] "
            "<b>@[the same profile]</b> @[and allow the VPN.]</li>"
            "<li>@[Open 'AI Forest - phone' again (or wait a minute and refresh this page): "
            "the code 'Everywhere' will appear here.]</li></ol>" + note + "</section>")
    if lan:
        url, _ = lan[0]
        others = "".join(f"<li><code>{html.escape(u)}</code></li>" for u, _ in lan[1:])
        sections.append(
            f'<section><h2>{"@[Only at home]" if stable else "@[For now: only at home]"}</h2>'
            "<p>@[The phone must be in the same Wi-Fi network as the computer. This address changes if the router "
            "gives the computer another IP.]</p>" + _qr_figure(url, "@[In the home Wi-Fi network]")
            + (f"<p>@[If it does not work, try one of these:]</p><ul>{others}</ul>" if others else "") + "</section>")
    elif not stable:
        sections.append('<p class="warn">@[The computer has no network at the moment. Connect it to Wi-Fi or a cable '
                        'and start this again.]</p>')
    add_home = "@[the permanent address]" if stable else "@[it]"
    page = f"""<!doctype html>
<html lang="bg"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>@[AI Forest on the phone]</title>
<style>
body{{font:16px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:#f2f5f3;color:#13201a;margin:0;padding:24px}}
main{{max-width:760px;margin:0 auto;background:#fff;border:1px solid #e1e8e3;border-radius:18px;padding:24px 28px}}
h1{{margin:0 0 6px;font-size:26px}} h2{{margin:0 0 6px;font-size:20px}} .lead{{font-size:18px;margin:0 0 18px}}
section{{border:1px solid #e1e8e3;border-radius:14px;padding:16px 18px;margin:0 0 16px}}
section.main{{border-color:#86efac;background:#f0fdf4}} section.setup{{border-color:#93c5fd;background:#eff6ff}}
figure{{display:inline-block;margin:6px 24px 6px 0;vertical-align:top;text-align:center}}
.qr{{background:#fff;padding:10px;border:1px solid #e1e8e3;border-radius:12px;width:260px;height:260px}}
.qr svg{{width:100%;height:100%}} figcaption{{margin-top:8px;font-size:14px;max-width:280px;word-break:break-all}}
code{{font-size:13px;background:#f2f5f3;padding:2px 5px;border-radius:5px;word-break:break-all}}
li{{margin:6px 0}} .warn{{background:#fef3c7;color:#854d0e;padding:10px 12px;border-radius:10px;margin:0 0 16px}}
.muted{{color:#5b6c62;font-size:14px}}
</style></head><body><main>
<h1>@[AI Forest on the phone]</h1>
<p class="lead">@[Point the phone's camera at the code and tap the link that appears.]</p>
{warning}
{''.join(sections)}
<ol>
<li>@[When the page opens, put] {add_home} @[on the home screen and it will open like an app:]
@[iPhone (Safari): the share button, then 'Add to Home Screen';]
@[Android (Chrome): the menu with the three dots, then 'Add to Home screen'.]</li>
<li>@[If the phone cannot open the page: on the computer Windows Security, Firewall and network protection,]
@[Allow an app through firewall, Change settings and allow Python (pythonw.exe) for Private. Tailscale is a private]
@[(Private) network; if the home Wi-Fi is marked as Public, tick Public too for the home address.]</li>
<li>@[The phone only watches and stops or starts the bot. It cannot trade, change DRY RUN or allow a real account.]</li>
<li>@[The address contains a key that is like a password: do not show it to other people. A new key (the old link stops):]
<code>python phone_app.py --new-token</code>.</li>
</ol>
<p class="muted">@[The server is running on port] {port} @[on the computer] {html.escape(socket.gethostname())}. @[The page was made]
@[on] {datetime.now():%d.%m.%Y %H:%M}.</p>
</main></body></html>
"""
    with open(config.PHONE_LINK_FILE, "w", encoding="utf-8") as f:
        f.write(fill(page))
    return config.PHONE_LINK_FILE


# ---------- the Windows firewall ----------
FIREWALL_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$progs = @(__PROGS__)
$rules = @()
$total = 0
foreach ($f in (Get-NetFirewallApplicationFilter)) {
  $total++
  $p = [string]$f.Program
  if (-not $p) { continue }
  $full = [Environment]::ExpandEnvironmentVariables($p).ToLower()
  if ($progs -contains $full) {
    foreach ($r in ($f | Get-NetFirewallRule)) {
      $rules += [pscustomobject]@{Name=[string]$r.DisplayName; Program=$full; Enabled=[string]$r.Enabled;
        Direction=[string]$r.Direction; Action=[string]$r.Action; Profile=[string]$r.Profile}
    }
  }
}
$profiles = @(Get-NetConnectionProfile | ForEach-Object {
  [pscustomobject]@{Name=[string]$_.Name; Alias=[string]$_.InterfaceAlias; Category=[string]$_.NetworkCategory} })
$fw = @(Get-NetFirewallProfile | ForEach-Object {
  [pscustomobject]@{Name=[string]$_.Name; Enabled=[string]$_.Enabled; DefaultInbound=[string]$_.DefaultInboundAction} })
[pscustomobject]@{rules=$rules; profiles=$profiles; firewall=$fw; total=$total} | ConvertTo-Json -Depth 4 -Compress
"""
CATEGORY = {"Private": "Private", "Public": "Public", "DomainAuthenticated": "Domain"}


def parse_json_object(raw):
    """The JSON object from a program's output (it may start with a BOM or have other lines)."""
    text = raw.decode("utf-8-sig", errors="replace").replace("\ufeff", "")
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1]) if 0 <= start < end else None


def server_program():
    """The program that runs the phone server (pythonw.exe if there is one)."""
    return pythonw() or sys.executable


def firewall_status():
    """The firewall rules for Python and the kind of network. None if it cannot be checked."""
    if os.name != "nt":
        return None
    progs = sorted({os.path.normcase(os.path.abspath(p)).lower() for p in (server_program(), sys.executable)})
    script = FIREWALL_PS.replace("__PROGS__", ",".join("'" + p.replace("'", "''") + "'" for p in progs))
    try:
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")  # no trouble with quotes and Cyrillic
        ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                          "powershell.exe")
        r = subprocess.run([ps if os.path.exists(ps) else "powershell", "-NoProfile", "-NonInteractive",
                            "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded], capture_output=True,
                           timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = parse_json_object(r.stdout)
    except Exception:
        log.exception("The check of the firewall did not succeed")
        return None
    if not isinstance(data, dict):
        return None
    for key in ("rules", "profiles", "firewall"):  # ConvertTo-Json turns a single element into an object, not a list
        value = data.get(key)
        data[key] = [] if value is None else (value if isinstance(value, list) else [value])
    data["program"] = os.path.normcase(os.path.abspath(server_program())).lower()
    return data


def _covers(rule, category):
    prof = str(rule.get("Profile", ""))
    return prof == "Any" or category in [x.strip() for x in prof.split(",")]


def firewall_verdict(data):
    """("ok" | "blocked" | "no_rule" | "unknown", [lines with an explanation])."""
    if not data:
        return "unknown", ["Firewall: could not check it. If the phone does not open the page, see "
                           "the steps on the page with the QR code."]
    if not data.get("total"):  # not a single rule can be read: so the check failed, not that there are none
        return "unknown", ["Firewall: could not read its rules."]
    profiles = [p for p in data["profiles"] if p.get("Category")]
    if not profiles:
        return "unknown", ["Firewall: the computer is not connected to a network at the moment."]
    fw = {f.get("Name"): f for f in data["firewall"]}
    rules = [r for r in data["rules"] if r.get("Program") == data["program"] and r.get("Direction") == "Inbound"
             and r.get("Enabled") == "True"]
    lines, worst = [], "ok"
    order = {"ok": 0, "unknown": 1, "no_rule": 2, "blocked": 3}
    for p in profiles:
        cat = CATEGORY.get(p["Category"], p["Category"])
        kind = {"Private": "private", "Public": "public", "Domain": "domain"}.get(cat, cat)
        name = p.get("Name") or p.get("Alias") or "?"
        prof = fw.get(cat, {})
        if prof.get("Enabled") == "False" or prof.get("DefaultInbound") == "Allow":
            verdict, text = "ok", "the firewall does not stop incoming connections"
        elif any(r.get("Action") == "Block" and _covers(r, cat) for r in rules):
            verdict, text = "blocked", "Python is BLOCKED - the phone will not connect"
        elif any(r.get("Action") == "Allow" and _covers(r, cat) for r in rules):
            verdict, text = "ok", "Python is allowed"
        else:
            verdict, text = "no_rule", "Python is not allowed yet - the phone will not connect"
        lines.append(f"Firewall, network \"{name}\" ({kind}, {p.get('Alias', '')}): {text}.")
        if order[verdict] > order[worst]:
            worst = verdict
    if worst in ("blocked", "no_rule"):
        public = any(CATEGORY.get(p["Category"]) == "Public" for p in profiles)
        lines.append("How to fix it (on the computer, once): Windows Security, Firewall & network protection, "
                     "Allow an app through firewall, Change settings. Find Python (pythonw.exe) and tick "
                     "Private (if it is not there: Allow another app, Browse, " + data["program"] + ").")
        if public:
            lines.append("The network is marked as Public: it is better to make it private (Settings, "
                         "Network & internet, Wi-Fi, the name of the network, Network profile type: Private).")
    return worst, lines


# ---------- control from the computer ----------
def panel_running() -> bool:
    return bot_running(name=LOCK_NAME)


# The files the phone page depends on. A changed file = the server needs a restart.
PANEL_CODE = ("phone_app.py", "report_page.py", "menu_text.py", "menu_bg.json", "phone_status.py", "trading_core.py",
              "execution_costs.py", "config.py", "city_page.py", "scalp_brokers.py", "scalp_strategies.py", "notifier.py",
              "news_guard.py")


def panel_outdated() -> bool:
    """True if the running server was started before the last change of its code: then it shows the
    old page until it is restarted (sync_bot.py restarts it by itself at start).
    The PID file is written when the server starts, so its time is when it started."""
    path = config.pid_file("phone_app")
    try:
        started = os.path.getmtime(path)
        with open(path) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    if not pid_alive(pid):
        return False  # the PID file is from a previous start: the new server is still starting
    changed = 0.0
    for name in PANEL_CODE:
        try:
            changed = max(changed, os.path.getmtime(os.path.join(config.BASE_DIR, name)))
        except OSError:
            pass
    return changed > started


def pythonw():
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return exe if os.path.exists(exe) else None


def launch_panel(port=None):
    """Starts the server in the background, without a window."""
    script = [os.path.join(config.BASE_DIR, "phone_app.py")]
    if port is not None and port != config.PHONE_PORT:
        script += ["--port", str(port)]
    kw = dict(cwd=config.BASE_DIR, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL)
    if os.name != "nt":
        subprocess.Popen([sys.executable, *script], start_new_session=True, **kw)
        return
    exe = pythonw()
    flags = (subprocess.DETACHED_PROCESS if exe else subprocess.CREATE_NO_WINDOW) | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([exe or sys.executable, *script], creationflags=flags | 0x01000000, **kw)  # outside VS Code
    except OSError:
        subprocess.Popen([exe or sys.executable, *script], creationflags=flags, **kw)


def ping(port, token, timeout=3.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/{token}/api/status", timeout=timeout) as r:
        return json.load(r)


def wait_up(port, token, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            return ping(port, token)
        except Exception:
            time.sleep(0.5)
    return None


def open_file(path):
    if os.name == "nt":
        os.startfile(path)
    else:
        import webbrowser
        webbrowser.open("file://" + os.path.abspath(path))


def stop_panel(seconds=15.0) -> bool:
    """Stops the phone server. True if it is no longer running."""
    if not panel_running():
        return True
    open(STOP_FLAG, "w").close()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not panel_running():
            return True
        time.sleep(0.3)
    return False


def check(port) -> int:
    lines = []

    def say(text):
        print(text, flush=True)
        lines.append(text)

    token = load_token(create=False)
    if token is None:
        say("The phone server has not been started yet (there is no key). Run: python phone_app.py --link")
        code = 1
    else:
        try:
            data = ping(port, token, timeout=5)
            bot = data.get("bot") or {}
            say(f"The phone server is running on port {port}. The bot: {data['state']}.")
            say(f"Accounts in the status: {', '.join(a['name'] for a in bot.get('accounts', [])) or 'none'}; "
                f"events: {len(bot.get('events', []))}.")
            for url, addr in phone_urls("<key>", port):
                if not is_tailscale(addr):
                    say(f"Address at home (the same Wi-Fi network): {url}")
            for line in tailscale_lines(tailscale_info(), port):
                say(line)
            verdict, lines_fw = firewall_verdict(firewall_status())
            for line in lines_fw:
                say(line)
            code = 0 if verdict in ("ok", "unknown") else 4
        except Exception as e:
            say(f"The phone server is not answering on port {port} ({e}). Run: python phone_app.py --link")
            code = 1
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(CHECK_REPORT, "w", encoding="utf-8") as f:
        f.write(f"phone_app.py --check, {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(lines) + "\n")
    return code


def show_link(port) -> int:
    token = load_token()
    if not panel_running():
        print("Starting the phone server...", flush=True)
        launch_panel(port)
        if wait_up(port, token) is None:
            print(f"The server did not start. See {LOG_FILE}.")
            return 1
    ts = tailscale_info()
    for line in tailscale_lines(ts, port):
        print(line, flush=True)
    print("Checking the Windows firewall...", flush=True)
    verdict, lines = firewall_verdict(firewall_status())
    for line in lines:
        print(line, flush=True)
    path = write_link_page(token, port, lines if verdict in ("blocked", "no_rule") else None, ts=ts)
    print(f"The QR code for the phone: {path}", flush=True)
    open_file(path)
    return 0


CITY_SEEN_WAIT_SECONDS = 20  # the open page asks every 2 s (hidden tab: every 8 s)


def city_seen_age(port, token):
    """How many seconds ago the 3D city in the computer's browser asked for data (None = it has not)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/{token}/api/city/seen", timeout=3) as r:
        return json.load(r).get("age")


def city_open_already(port, token, seconds=CITY_SEEN_WAIT_SECONDS, sleep=time.sleep) -> bool:
    """True if the city is already open in the computer's browser (the page asks the server)."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            age = city_seen_age(port, token)
        except Exception:
            age = None
        if age is not None and age < seconds:
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(1)


def find_chrome():
    """The path to Google Chrome on the computer or None."""
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            exe = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
            if os.path.isfile(exe):
                return exe
    return shutil.which("chrome") or shutil.which("google-chrome")


def open_in_browser(url, browser=""):
    """Opens the address: in Google Chrome (browser="chrome"), otherwise in the default browser."""
    if browser == "chrome":
        exe = find_chrome()
        if exe:
            subprocess.Popen([exe, url], close_fds=True)
            return "chrome"
        print("Google Chrome was not found: opening in the default browser.", flush=True)
    import webbrowser
    webbrowser.open(url)
    return "default"


def open_city(port, if_closed=False, browser=None) -> int:
    """The 3D city in the computer's browser (starts the server if it is not running). if_closed: only
    if it is not open already (that is how the bot opens it at start, without a second tab every day).
    browser: "chrome" or "" (CITY_BROWSER in config.py by default)."""
    browser = getattr(config, "CITY_BROWSER", "") if browser is None else browser
    token = load_token()
    if if_closed and wait_up(port, token, 30) is None and panel_running():
        print(f"The phone server is not answering. See {LOG_FILE}.")
        return 1
    if not panel_running():
        print("Starting the phone server...", flush=True)
        launch_panel(port)
        if wait_up(port, token) is None:
            print(f"The server did not start. See {LOG_FILE}.")
            return 1
    if if_closed and city_open_already(port, token):
        print("The 3D city is already open on the computer.", flush=True)
        return 0
    open_in_browser(f"http://127.0.0.1:{port}/{token}/city", browser)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="The bot on the phone: a web server for the phone on this computer")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--link", action="store_true", help="show the QR code for the phone")
    group.add_argument("--check", action="store_true", help="check that the server answers")
    group.add_argument("--stop", action="store_true", help="stop the server")
    group.add_argument("--new-token", action="store_true", help="a new key (the old link stops working)")
    group.add_argument("--city", action="store_true", help="open the 3D city in the computer's browser")
    parser.add_argument("--if-closed", action="store_true", help="with --city: only if the city is not open yet")
    parser.add_argument("--chrome", action="store_true", help="with --city: open it in Google Chrome")
    parser.add_argument("--port", type=int, default=config.PHONE_PORT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.link:
        return show_link(args.port)
    if args.city:
        return open_city(args.port, if_closed=args.if_closed, browser="chrome" if args.chrome else None)
    if args.check:
        return check(args.port)
    if args.stop:
        ok = stop_panel()
        print("The phone server is stopped." if ok else "The phone server did not stop. Stop pythonw.exe from Task "
                                                        "Manager.")
        return 0 if ok else 1
    if args.new_token:
        running = panel_running()
        if running and not stop_panel():
            print("Cannot stop the server. Stop pythonw.exe from Task Manager and try again.")
            return 1
        new_token()
        print("New key: the old link on the phone no longer works. Scan the new QR code.")
        return show_link(args.port)
    if not getattr(config, "PHONE_APP", True):
        return 0
    return serve(args.port, console=sys.stderr is not None)


if __name__ == "__main__":
    sys.exit(main())
