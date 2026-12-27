"""
report_page.py
--------------
The "Tests" page on the phone: shows the newest docs/BACKTEST_*.md. It only reads the file: it runs no tests and does
not touch the trading.
"""
import glob
import html
import os
import re

import config
from menu_text import T, fill

REPORT_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

_HEAD = fill("""<!doctype html><html lang="bg"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@[AI Forest: tests]</title><style>
:root{color-scheme:light dark}
body{font:16px/1.5 system-ui,sans-serif;max-width:760px;margin:0 auto;padding:12px}
.wrap{overflow-x:auto}table{border-collapse:collapse;font-size:13px;margin:8px 0}
th,td{border:1px solid #8886;padding:4px 7px;text-align:left;vertical-align:top}
code,pre{font-size:13px;white-space:pre-wrap}
</style></head><body><p><a href="./">&larr; @[Back]</a></p>""")


def _inline(text):
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", text)


def render(markdown):
    """Only what the reports use: headings, tables, lists, code and paragraphs."""
    out, block, kind = [], [], None

    def flush():
        nonlocal block, kind
        if kind == "table":
            rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in block]
            rows = [r for r in rows if not all(re.fullmatch(r":?-+:?", c) for c in r)]
            body = "".join("<tr>" + "".join(f"<{t}>{_inline(c)}</{t}>" for c in r) + "</tr>"
                           for i, r in enumerate(rows) for t in ["th" if i == 0 else "td"])
            out.append(f'<div class="wrap"><table>{body}</table></div>')
        elif kind == "list":
            out.append("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in block) + "</ul>")
        elif kind == "p":
            out.append(f"<p>{_inline(' '.join(block))}</p>")
        elif kind == "code":
            out.append(f"<pre>{html.escape(chr(10).join(block))}</pre>")
        block, kind = [], None

    def add(new_kind, line):
        nonlocal kind
        if kind != new_kind:
            flush()
            kind = new_kind
        block.append(line)

    for line in markdown.splitlines():
        if line.startswith("```"):
            if kind == "code":
                flush()
            else:
                flush()
                kind = "code"
        elif kind == "code":
            block.append(line)
        elif not line.strip():
            flush()
        elif line.startswith("#"):
            flush()
            level = min(len(line) - len(line.lstrip("#")), 3)
            out.append(f"<h{level}>{_inline(line.lstrip('#').strip())}</h{level}>")
        elif line.startswith("|"):
            add("table", line)
        elif re.match(r"(-|\d+\.) ", line):
            add("list", re.sub(r"^(-|\d+\.) ", "", line))
        elif kind == "list" and line.startswith(" "):
            block[-1] += " " + line.strip()
        else:
            add("p", line.strip())
    flush()
    return "".join(out)


def report_html(folder=None):
    folder = folder or os.path.join(config.BASE_DIR, "docs")
    files = sorted(glob.glob(os.path.join(glob.escape(folder), "BACKTEST_*.md")))
    body = f"<p>{T('There is no test report yet.')}</p>"
    if files:
        try:
            with open(files[-1], encoding="utf-8-sig") as f:
                body = render(f.read())
        except (OSError, UnicodeError):
            body = f"<p>{T('The report cannot be read.')}</p>"
    return _HEAD + body + "</body></html>"
