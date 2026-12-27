"""
menu_text.py
------------
The menu (the phone panel) is in Bulgarian and the code is in English. They meet only here: menu_bg.json has the
pairs "English": "Bulgarian".

  "menu"      the buttons, titles and sentences of the pages: @[like this] in a page, T("like this") in the code
  "messages"  what the bot itself writes (log, reasons, results); {1}, {2}... stand for the parts that change

To change a word in the menu, change the Bulgarian text in menu_bg.json and restart the phone server. A text without
a pair is shown in English, so a missing or broken menu_bg.json never stops the phone.
"""

import functools
import json
import logging
import os
import re

MENU_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "menu_bg.json")
PLACE = re.compile(r"@\[([^\]]+)\]")
PART = re.compile(r"\{(\d+)\}")
JOINTS = (" | ", "; ", ", ")  # how the bot puts several messages in one line
MAX_DEPTH = 6                 # a message in a message in a message...


def load(path=None):
    """(menu, messages) from the file; two empty dicts if it cannot be read."""
    try:
        with open(path or MENU_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return dict(data["menu"]), dict(data["messages"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        logging.getLogger("phone").warning(f"menu_bg.json cannot be read ({e}): the menu is in English.")
        return {}, {}


MENU, MESSAGES = load()


def T(text):
    """A text of the menu, in the language of the menu."""
    return MENU.get(text, text)


def fill(page):
    """A page with its texts: every @[English] becomes the Bulgarian one."""
    return PLACE.sub(lambda m: T(m.group(1)), page)


@functools.lru_cache(maxsize=1)
def _patterns():
    """[(regex, numbers of the parts, Bulgarian text)]: the most specific messages first."""
    out = []
    for english, bulgarian in MESSAGES.items():
        words = PART.split(english)  # text, number, text, number, text...
        if len(words) == 1 or len(re.findall(r"[A-Za-z]", "".join(words[::2]))) < 4:
            continue  # without parts it is found directly; "{1}: {2}" would match everything
        regex = "".join(re.escape(w) if i % 2 == 0 else "(.*?)" for i, w in enumerate(words))
        out.append((len("".join(words[::2])), re.compile(regex, re.S), words[1::2], bulgarian))
    out.sort(key=lambda x: -x[0])
    return [x[1:] for x in out]


def _english(text):
    """How many English words are left."""
    return len(re.findall(r"[A-Za-z]{3,}", text))


def _ways(message, depth):
    """The possible translations of a message that is not in the file word for word."""
    for regex, numbers, bulgarian in _patterns():
        m = regex.fullmatch(message)
        if m:
            parts = {n: say(text, depth + 1) for n, text in zip(numbers, m.groups())}
            yield PART.sub(lambda p: parts.get(p.group(1), p.group()), bulgarian)
    if " " in message:  # a reason written as a sentence: "The price has moved... - skipping."
        dot = "." if message.endswith(".") else ""
        bare = message.removesuffix(".")
        for plain in (bare, bare[:1].lower() + bare[1:]):
            text = say(plain, depth + 1) if plain != message else plain
            if text != plain:
                yield (text[:1].upper() if message[:1].isupper() else text[:1]) + text[1:] + dot
    for joint in JOINTS:
        if joint in message:
            yield joint.join(say(x, depth + 1) for x in message.split(joint))
    name, colon, text = message.partition(": ")  # "main: skipped: the price has moved..."
    if text:
        yield say(name, depth + 1) + colon + say(text, depth + 1)


@functools.lru_cache(maxsize=4096)
def say(message, depth=0):
    """A message that the bot wrote in English, as the menu shows it. Its changing parts (numbers, names, another
    message) are taken out, go through the same way and are put in the Bulgarian sentence. If it can be read in several
    ways, the one that leaves the fewest English words counts."""
    if message in MESSAGES:
        return MESSAGES[message]
    best, left = message, _english(message)
    if depth < MAX_DEPTH and left:
        for shown in _ways(message, depth):
            if _english(shown) < left:
                best, left = shown, _english(shown)
            if not left:
                break
    return best
