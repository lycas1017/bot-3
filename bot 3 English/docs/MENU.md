# The menu in Bulgarian

The code, the log and the files are in English. What you see on the phone is in Bulgarian. The two meet in two files:

- [`menu_bg.json`](../menu_bg.json): the pairs `"English": "Bulgarian"`. The only file with Bulgarian letters.
- [`menu_text.py`](../menu_text.py): puts the Bulgarian texts in the pages and in the messages.

| Part of `menu_bg.json` | Used for |
|---|---|
| `"menu"` | Buttons, titles and sentences. In the page they are written as `@[Stop the bot]` |
| `"messages"` | What the bot reports: events, reasons, results. `{1}`, `{2}`... are the parts that change |

**Changing a word:** change the Bulgarian text, not the English one, and restart the bot. In the `"menu"` part do not use
`"` or `\`, because the texts go into the JavaScript of the page.

**A new button or message:** write it in English in the code and add the pair. A text without a pair is shown in English.
`tests/test_english_version.py` fails if a text of the menu has no pair, or if Bulgarian letters appear in the code.

Not translated: the reports and notifications (they are in English in Telegram too), the backtest on the "Tests" page
(`report_page.py` shows the newest `docs/BACKTEST_*.md`), the 3D city except for the window for the Alpaca keys, and the
messages of MetaTrader, Alpaca and Python.
