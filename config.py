"""
config.py
---------
Всички настройки на бота на едно място. Данните за вход (акаунт/парола/сървър)
НЕ седят тук - те са в .env файла (виж .env.example), за да не увиснат
случайно в git история или чат. Кои сметки търгуват заедно (sync_bot.py) е в
accounts.toml (виж accounts.example.toml).
"""

import os

import MetaTrader5 as mt5

# Папката на проекта. model.pkl, logs/ и графиката от бектеста се пазят тук,
# независимо от коя папка е пуснат скриптът (VS Code, двоен клик, друг терминал).
BASE_DIR = os.path.dirname(os.path.realpath(__file__))  # пълният път, дори ако е пуснат през 8.3 име
ENV_FILE = os.path.join(BASE_DIR, ".env")
# По подразбиране runtime файловете остават до проекта. При ограничена среда
# AI_FOREST_RUNTIME_DIR позволява логовете/състоянието да се пазят в отделна
# разрешена папка, без промяна на ACL или преместване на изходния код.
RUNTIME_DIR = os.path.abspath(os.environ.get("AI_FOREST_RUNTIME_DIR", "").strip() or BASE_DIR)

# ============ ПАЗАР ============
# Символът, на който е трениран моделът. Брокерите го изписват различно
# ("XAUUSD", "XAUUSDm", "XAUUSD.a", "GOLD"): ботът сам намира точното име във
# всяка сметка. Ако намери повече от едно, пише ги в лога, за да избереш
# (в accounts.toml: symbol = "...").
SYMBOL = "XAUUSD"
TIMEFRAME = mt5.TIMEFRAME_H1  # M1, M5, M15, M30, H1, H4, D1 (mt5.TIMEFRAME_*)

# ============ ДАННИ / ОБУЧЕНИЕ ============
TRAIN_BARS = 6000          # брой свещи, теглени за обучение/бектест
LABEL_HORIZON = 3          # след колко свещи гледаме резултата за етикета
LABEL_THRESHOLD = 0.0015   # % движение, за да се счита за реален BUY/SELL сигнал (0.0015 = 0.15%)
TRAIN_TEST_SPLIT = 0.8     # 80% трениране / 20% тест (по време, не разбъркано!)

# ============ МОДЕЛ ============
MODEL_PATH = os.path.join(BASE_DIR, "model.pkl")
# Мин. увереност на модела, за да влезем в позиция. Моделът има 3 класа
# (BUY/HOLD/SELL), затова случайното ниво е ~0.33, а не 0.5.
PROB_THRESHOLD = 0.55  # 10.12: обратно на 0.55 (с временните 0.40 от 23.11: 7 сделки, 3 печеливши, -687 USD)

# ============ СТРАТЕГИЯ ОТ ВИДЕО ============
# "ml" = досегашният модел; "fibonacci" = Fibonacci pullback skill;
# "bollinger" = Bollinger band-touch skill (правилото е непълно във видеото).
# "structure_breakout" = собствена H1 swing-breakout хипотеза; не е копие на EA.
# 369 Time & Price не е тук: работи на 1-минутни свещи и търгува в града (роботите "... 369" в CITY_WORKERS).
BOT_STRATEGY = "bollinger"
# Bollinger остава задължителният trigger; другите само потвърждават ("ml", "ml_lean", "fibonacci": signal_engine.py).
# 24.12: "structure_breakout" е махнат: купува при нов връх, а Bollinger при дъно, затова никога не съвпадат (33 от 33
# случая сочеха обратното). Проверено върху златото от 2009 г. (docs/BACKTEST_2026-12-24.md): без потвърждение Bollinger
# губи (4 751 сделки, средно -0.06 от риска), а с това правило ботът на практика не търгува (1 сделка за 17 години;
# моделът никога не стига PROB_THRESHOLD). Остава строго нарочно: по-слабото правило значи повече губещи сделки.
BOLLINGER_CONFIRMATION_STRATEGIES = ("ml", "fibonacci")
BOLLINGER_MIN_CONFIRMERS = 1
FIBONACCI_ENTRY_ZONE = (0.50, 0.618)
FIBONACCI_STOP_MODE = "pattern"  # стоп зад свещта-потвърждение; "deep" = зад 78.6%
FIBONACCI_MAX_ENTRY_DEVIATION_ATR = 0.25  # пропусни, ако цената се е отдалечила от сигнала с > 0.25 ATR
# Инженерни стойности, не правила, посочени във видеото. 20/2 е също
# настройката, използвана от съществуващата feature engineering част.
BOLLINGER_PERIOD = 20
BOLLINGER_DEVIATIONS = 2.0
BOLLINGER_MAX_ENTRY_DEVIATION_ATR = 0.25
# Стойности за research-only breakout интерпретация; не са известни настройки
# на външния EA. Входът е пазарен след затворена свещ, не pending stop.
STRUCTURE_BREAKOUT_LOOKBACK_BARS = 200
STRUCTURE_BREAKOUT_PIVOT_STRENGTH = 2
STRUCTURE_BREAKOUT_ATR_PERIOD = 14
STRUCTURE_BREAKOUT_ENTRY_BUFFER_ATR = 0.05
STRUCTURE_BREAKOUT_MAX_ENTRY_DEVIATION_ATR = 0.25

# ============ РИСК МЕНИДЖМЪНТ ============
RISK_PERCENT = 1.0             # % от баланса, риск на ЕДНА сделка
MAX_DAILY_LOSS_PERCENT = 3.0   # спри да търгуваш за деня при тази загуба
MAX_OPEN_POSITIONS = 1         # без стакване/martingale - макс. 1 позиция едновременно
SL_ATR_MULT = 1.5              # Stop Loss = ATR * това число
TP_ATR_MULT = 3.0              # Take Profit = ATR * това число (RR ≈ 1:2)
MAGIC_NUMBER = 20260825        # уникален ID, за да разпознава ботът своите сделки

# 10.12: уикендът за AI бота (часовникът на брокера; в MetaQuotes-Demo сега съвпада със софийското; златото
# спира в петък ~23:55 и тръгва в понеделник ~01:00). На 04.12 SELL от 19:00 в петък остана през уикенда и
# удари SL при отварянето в понеделник: -1007 USD.
# Само сделките на AI бота (MAGIC_NUMBER): градът, Telegram и ръчните не се пипат. "" = изключено.
WEEKEND_NO_NEW_FROM = "18:00"  # петък от този час: AI ботът не отваря нови сделки
WEEKEND_CLOSE_AT = "22:45"     # петък от този час: AI ботът затваря отворените си позиции

# 10.12: стоповете спрямо брокера (за всички поръчки в MT5: AI бот, град, Telegram). Ако SL/TP са по-близо до
# цената от позволеното, двата се отдалечават с еднакъв множител, а лотът пада със същия (парите при SL и TP
# остават същите). Над този множител сделката се пропуска.
MAX_STOP_WIDEN = 2.0

# ============ ИЗПЪЛНЕНИЕ ============
CHECK_INTERVAL_SECONDS = 30    # на колко секунди проверява за нова свещ
DEVIATION_POINTS = 20          # допустимо slippage при пазарна поръчка

# Главен прекъсвач за изпълнението. False е зададено за заявения тест с
# демо-поръчки. В accounts.toml активната сметка е закачена към demo сървър,
# allow_real остава false, а account2 е изключена. Реалните сметки не се разрешават.
DRY_RUN = False

# ============ РЕАЛНИ СМЕТКИ ============
# По подразбиране ботът НЕ търгува в реална сметка, дори при DRY_RUN = False:
# там само наблюдава (логва какво би направил). За да разрешиш реална сметка
# за live_bot.py, впиши номера ѝ тук, напр. REAL_ACCOUNTS_ALLOWED = [12345678].
# При старт ботът ще поиска да потвърдиш с YES. Демо сметките нямат нужда от това.
# (За sync_bot.py реалните сметки се разрешават в accounts.toml.)
REAL_ACCOUNTS_ALLOWED = []

# ============ НЯКОЛКО СМЕТКИ (sync_bot.py) ============
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.toml")
# Ако сигналът стигне до дадена сметка по-късно от толкова секунди след
# изчисляването му (бавен терминал, рестарт), там сделката се пропуска,
# защото цената вече е друга.
MAX_SIGNAL_DELAY_SECONDS = 300

# Създай празен файл с име STOP в папката на бота, за да го спреш спокойно
# (всички сметки и двата бота). Файлът остава, докато не пуснеш бот отново:
# тогава се изтрива сам.
STOP_FILE = os.path.join(RUNTIME_DIR, "STOP")

# Докато ботът работи, компютърът не заспива сам (екранът пак може да изгасне и да
# се заключи). В сън ботът замръзва и пропуска сигнали. False = без тази защита.
KEEP_PC_AWAKE = True

LOG_DIR = os.path.join(RUNTIME_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "bot.log")
SYNC_LOG_FILE = os.path.join(LOG_DIR, "sync_bot.log")

# ============ СИГНАЛИ ОТ TELEGRAM (signal_copier.py) ============
# sync_bot.py чете публичната страница на канала (t.me/s/<канал>) и копира сигналите
# му ("GOLD SELL 3590 ... TP 1 : 3585 ... SL : 3601") в сметката 'main', за да видиш
# истинския резултат на канала, със загубите. Без вход в Telegram и без пароли.
# "" = изключено. Може и целият линк: "https://t.me/канал".
TELEGRAM_CHANNEL = ""
TELEGRAM_POLL_SECONDS = 20              # през колко секунди се проверява каналът
TELEGRAM_MAX_SIGNAL_AGE_SECONDS = 300   # сигнал, по-стар от 5 мин, не се копира
TELEGRAM_MAX_ENTRY_DEVIATION = 2.0      # цената може да е най-много толкова (в USD за злато) от входа
TELEGRAM_TP_INDEX = 2                   # коя цел от сигнала (TP2); ако няма толкова - последната
TELEGRAM_RISK_PERCENT = 0.25            # риск на сигнал по неговия SL (04.12: малки сделки; 03.12 беше 3%)
TELEGRAM_MAX_LOT = 0.3                  # но най-много 0.3 лота на сигнал (0 = без таван; 03.12 беше 3)
TELEGRAM_MAX_OPEN_POSITIONS = 1         # позиции от канала наведнъж (отделно от AI сделките)
TELEGRAM_MAGIC = MAGIC_NUMBER + 1       # отделен ID: сделките от канала се виждат отделно в MT5
TELEGRAM_DEMO_ONLY = True               # реална сметка - никога, дори ако AI ботът има право

# ============ ТЕЛЕФОН (phone_app.py) ============
# Ботът в телефона: отваряш адреса от телефона и виждаш сметките, сигнала и
# събитията, и може да спреш или пуснеш бота. Телефонът НЕ може да търгува, да
# смени DRY_RUN или да разреши реална сметка: това става само тук, на компютъра.
# False = без сървъра за телефона.
PHONE_APP = True
PHONE_PORT = 8765
PHONE_HOST = "0.0.0.0"  # всички мрежи на компютъра (Wi-Fi, кабел, Tailscale)
STATUS_FILE = os.path.join(LOG_DIR, "status.json")          # пише го sync_bot.py, чете го телефонът
PHONE_TOKEN_FILE = os.path.join(RUNTIME_DIR, ".phone_token")   # ключът в адреса за телефона (като парола)
PHONE_LINK_FILE = os.path.join(RUNTIME_DIR, "phone_link.html")  # QR кодът за телефона

# ============ АВТОМАТИЧНО ПУСКАНЕ (install_bot.py, mt5_autostart.py) ============
# Ботът тръгва сам с Windows и пуска MetaTrader 5 с включен бутон Algo Trading (само при ДЕМО
# сметка; при реална бутонът е само в твоите ръце). 3D градът се отваря сам в браузъра.
# Всеки ден в DAILY_REFRESH_TIME (Task Scheduler) ботът, градът и сървърът за телефона тръгват
# наново и MT5 се проверява. 15:05 е преди отварянето на борсата в САЩ (16:30, а 2-3 седмици в
# годината 15:30). "" = без дневен рестарт. Смяна: след нея пусни install_bot.py.
MT5_AUTO_ALGO = True
# Ако бутонът Algo Trading се изключи през деня (демо сметка на живо), ботът рестартира MT5 с
# включен бутон: след MT5_ALGO_GRACE_SECONDS, най-често веднъж на MT5_ALGO_COOLDOWN_MINUTES и до
# MT5_ALGO_MAX_RESTARTS_PER_DAY пъти за 24 часа (03.12: на 02-03.12 се изключваше сам по няколко
# пъти на ден). False = само веднъж при пускане, както преди. Спиране на търговията: "AI Forest -
# стоп" или паузата в телефона, а не бутонът в MT5.
# 08.12 (твое правило: "търгувай независимо от намесата ми в MT5"): рестарт най-рано 3 мин след
# предишния и до 20 пъти за 24 часа (бяха 15 мин и 8), без да чака мишката да спре (беше 120 s).
# Не се затвори ли нормално за MT5_ALGO_FORCE_CLOSE_SECONDS (16:40 го задържа отворен прозорец),
# MT5 се спира принудително; 0 = никога насила. Сделките, отворени на ръка (magic 0), остават и не
# пречат на ботовете.
MT5_KEEP_ALGO_ON = True
MT5_ALGO_GRACE_SECONDS = 30
MT5_ALGO_COOLDOWN_MINUTES = 3
MT5_ALGO_MAX_RESTARTS_PER_DAY = 20
MT5_ALGO_FORCE_CLOSE_SECONDS = 20
# Докато някой ползва компютъра (мишка/клавиатура, и през AnyDesk, през последните N секунди),
# ботът не затваря MT5 под ръката му, а чака. 0 = без това правило (08.12: изключено).
MT5_ALGO_IDLE_SECONDS = 0
CITY_OPEN_ON_START = True
CITY_BROWSER = "chrome"           # 04.12: 3D градът се отваря в Google Chrome ("" = браузърът по подразбиране)
CITY_MT5_REATTACH_SECONDS = 30     # 04.12: след загубена връзка с MT5 (рестарт от AI бота) градът чака толкова
# 08.12: роботите търгуват 24/5 (Азия 02:00, Лондон 10:00, Ню Йорк 16:30-23:00), затова рестартът е в
# дневната пауза на златото около полунощ (23:45-01:15 нови сделки няма), а не в 15:05 посред Лондон.
# Новият час се записва в Task Scheduler сам при следващия рестарт (install_bot.py --refresh).
DAILY_REFRESH_TIME = "00:20"

# ============ РАЗХОДИ ПРИ ИЗПЪЛНЕНИЕ (execution_costs.py) ============
# Между сигнала и сделката се губят пари, които бектестът не вижда: спред, приплъзване,
# закъснение, комисиона, суап и прекалено много сделки. Ботът записва спреда всяка минута
# (logs/spread_*.csv) и всяка поръчка - видяната цена срещу получената (logs/executions_*.csv),
# и пропуска сделка, когато разходът е необичайно голям. Отчетът е в телефона.

# Около rollover (17:00 в Ню Йорк = обикновено 00:00 у нас) брокерите разширяват спреда, а
# златото спира за около час. Без нови сделки от 15 мин преди до 75 мин след него (у нас
# обикновено 23:45-01:15). Лятното и зимното часово време се смятат сами. False = без проверка.
ROLLOVER_GUARD = True
ROLLOVER_SKIP_BEFORE_MINUTES = 15
ROLLOVER_SKIP_AFTER_MINUTES = 75

# Без сделка, ако спредът в момента е над толкова пъти обичайния (медианата за последните
# 24 ч, ботът я научава сам след около час работа). 0 = без тази проверка.
MAX_SPREAD_MULTIPLE = 3.0
# Горна граница на спреда в точки (за злато 1 точка = 0.01). 0 = без граница.
MAX_SPREAD_POINTS = 0

# Без сделка, ако спредът + комисионата са над този дял от разстоянието до TP (0.10 = 10%):
# при малка цел разходите изяждат печалбата. 0 = без тази проверка.
MAX_COST_SHARE_OF_TARGET = 0.10
# Комисиона на лот за отваряне + затваряне (във валутата на сметката), ако брокерът взима.
# Ботът я научава сам от сделките си; тази стойност важи само дотогава.
COMMISSION_PER_LOT = 0.0

# Най-много толкова нови сделки на ден (ден по часовника на брокера). Срещу прекалено
# много сделки: всяка плаща спред и комисиона отначало. 0 = без лимит.
MAX_TRADES_PER_DAY = 6

COST_REPORT_DAYS = 7                 # отчетът в телефона: последните толкова дни
COST_REPORT_REFRESH_MINUTES = 10     # колко често се обновява (и веднага след сделка)
REPORTS_DIR = os.path.join(LOG_DIR, "reports")  # седмичният отчет: CSV по сделки + JSON

# ============ ГРАДЪТ (city_bot.py) ============
# Роботи-скалпери в сесията на американската борса (9:30-16:00 по Ню Йорк = 16:30-23:00 у нас,
# в дни с ранно затваряне до 13:00 = 20:00 у нас). 1-минутни свещи; затваряне над нивото = BUY
# (call), под него = SELL (put). Нивото е VWAP, 50 EMA или диапазонът от първите 15 минути.
# Временно всички City кандидати са shadow сделки. Само проверените ID в CITY_LIVE_ALLOWLIST
# могат да изпращат поръчки към демо сметката. Симулациите не променят MT5 баланса.
# 3D градът е в телефона (бутон "Град") и на работния плот ("AI Forest - град").
CITY_ENABLED = True               # False = без града (AI ботът си работи както досега)
CITY_ALLOW_SIMULATION = True      # shadow режимът записва кандидатите като виртуални сделки
CITY_LIVE_ALLOWLIST = []          # празно = всички MT5 City роботи са симулация; добавяй само проверени ID
CITY_ALLOW_PAPER_OPTIONS = False  # активни поръчки само към MT5 демо, не към Alpaca paper
CITY_LOOP_SECONDS = 5             # колко често роботите проверяват
CITY_RISK_PERCENT = 0.25          # MT5: риск на сделка (% от баланса), по SL (таван)
CITY_SL_ATR = 1.5                 # MT5: стоп = 1.5 x ATR(14) на 1-мин свещи
CITY_TP_ATR = 2.5                 # MT5: цел = 2.5 x ATR
# 04.12: лотът е такъв, че целта (TP) носи около толкова USD (малко по-малко след спреда); рискът по SL
# е ~0.6 от това (при 300: ~180 USD) и никога над CITY_RISK_PERCENT. 0 = лот само по риска.
CITY_TRADE_TARGET_USD = 300       # 04.12 07:40: по-големи сделки, цел $3000 на сесия (беше 60)
# 04.12: малък ливъридж. Марджинът на една сделка е до този % от баланса (при 1:100 и 2% стойността на
# сделката е до 2 x баланса). 0 = без таван.
CITY_MAX_MARGIN_PERCENT = 5.0     # 04.12 07:40: беше 2.0
# 04.12: цел и лимит на СЕСИЯ (азиатската и тази в Ню Йорк поотделно) за роботите в града. Стигне ли
# резултатът (затворени + отворени) целта, отворените сделки се затварят и нови няма до следващата сесия:
# сесията приключва на зелено. При лимита загуба нови сделки няма до следващата сесия. 0 = без.
CITY_SESSION_TARGET_USD = 3000
CITY_SESSION_MAX_LOSS_USD = 0  # 10.12 вечер: изключен по твое желание (беше 1500). Остават 0.5% на робот и 2% на ден
CITY_GOAL_PERCENT = 1.50          # дневна цел на MT5 робот: стигне ли я, приключва до утре (04.12: 1.5, сесията спира на +3000)
CITY_MAX_LOSS_PERCENT = 0.50      # дневен лимит загуба на MT5 робот
CITY_TOTAL_MAX_LOSS_PERCENT = 2.0  # лимит загуба за целия град (отделно MT5 и опции)
CITY_MAX_RESUMES_PER_DAY = 1      # 24.12: колко пъти на ден бутонът в телефона пуска наново дневния лимит (0 = без край)
CITY_MAX_TRADES = 20              # най-много сделки на робот за ден (04.12: 6 -> 20, много малки сделки)
CITY_COOLDOWN_MINUTES = 3         # пауза след сделка
CITY_MAX_HOLD_MINUTES = 45        # най-дълго в една сделка
CITY_BREAK_ATR = 0.05             # затварянето трябва да е поне толкова ATR отвъд нивото
# Изходи (като в клипа: "profit locked" / "stopped out"; една свещ обратно вече не реже сделката):
CITY_MIN_HOLD_MINUTES = 5        # "setup faded" (сетъпът изчезна) не по-рано от 5 мин след входа
CITY_FADE_BARS = 3               # ... и само ако 3 поредни свещи затворят от грешната страна на нивото
CITY_FADE_BUFFER_ATR = 0.25      # ... с поне 0.25 ATR
CITY_LOCK_ATR = 1.0              # MT5: след +1 ATR стопът минава над входа (печалбата е заключена)
CITY_LOCK_KEEP_ATR = 0.1         # ... на вход + 0.1 ATR
CITY_TRAIL_ATR = 1.0             # ... и после се влачи 1 ATR зад най-добрата цена
CITY_START_AFTER_MINUTES = 5      # VWAP / EMA: сделки от 9:35
CITY_OR_MINUTES = 15              # диапазонът 9:30-9:45 (ORB: сделки след 9:45)
CITY_STOP_ENTRIES_BEFORE_CLOSE = 30  # без нови сделки в последните 30 мин
CITY_FLAT_BEFORE_CLOSE = 5        # всичко се затваря 5 мин преди края на сесията
# Азиатската сесия (04.12): златните роботи търгуват XAUUSD и от отварянето в Токио (09:00, т.е.
# 02:00 в София) до затварянето в Хонконг (16:00, т.е. 10:00 в София), със същите стратегии и лимити.
# Денят на града тогава започва в 00:00 UTC. False = само сесията в Ню Йорк, както преди.
CITY_GOLD_ASIA = True
# 369 Time & Price (24.12): роботите "... 369" търгуват от 02:30 до 16:00 в Ню Йорк (09:30-23:00 у нас). Сигнал,
# по-стар от толкова секунди (рестарт, сън на лаптопа), се пропуска: цената вече е друга.
CITY_369_MAX_DELAY_SECONDS = 90
CITY_ASIA_HOURS_UTC = ((0, 0), (8, 0))  # (отваряне, затваряне) по UTC: Токио 09:00 - Хонконг 16:00
CITY_MAX_SPREAD_MULTIPLE = 3.0    # MT5: без сделка при спред над 3 x обичайния
CITY_MAX_COST_SHARE = 0.15        # MT5: без сделка, ако спредът е над 15% от целта
# Опции (Alpaca): ATM договор с изтичане след CITY_OPTION_DTE работни дни (0 = същия ден).
CITY_OPTION_DTE = 1
CITY_OPTION_BUDGET_PERCENT = 2.0  # за една сделка: % от капитала в сметката (~2000 USD; 04.12 07:40 отново 2.0)
CITY_OPTION_TP = 0.25             # продава при +25% от цената на опцията
CITY_OPTION_SL = 0.20             # и при -20%
CITY_OPTION_LOCK = 0.12           # след +12% печалбата се заключва (продава, ако падне до +2%)
CITY_OPTION_LOCK_KEEP = 0.02
CITY_OPTION_TRAIL = 0.10          # ... и границата се влачи 10% под най-добрия резултат
CITY_OPTION_MAX_SPREAD = 0.15     # без сделка, ако (ask - bid) е над 15% от средата
CITY_OPTION_GOAL_PERCENT = 1.0    # дневна цел на робот-опции (% от капитала; 04.12: 0.5 -> 1.0)
CITY_OPTION_MAX_LOSS_PERCENT = 0.8
CITY_OPTION_SIGMA = {"QQQ": 0.22, "SPY": 0.16, "IWM": 0.25}  # само за симулацията без ключове
CITY_SIM_EQUITY = 100000.0        # капитал за симулацията без брокер
# 03.12.2026 вечерта (по молба: "до 23:00 поне +3000 USD на демо сметките"): само на тази дата
# по-големи сделки и по-високи дневни лимити на роботите. Важи от рестарта на бота; от 04.12
# (дневният рестарт в 15:05) пак важат стойностите горе. Демо и paper сметки, не реални.
EVENING_PUSH_DAY = "2026-12-03"
if __import__("datetime").date.today().isoformat() == EVENING_PUSH_DAY:
    CITY_RISK_PERCENT = 0.75            # MT5: 3 x риск на сделка (~775 USD)
    CITY_GOAL_PERCENT = 1.5             # цел на MT5 робот (~1550 USD)
    CITY_MAX_LOSS_PERCENT = 1.5         # лимит загуба на MT5 робот
    CITY_TOTAL_MAX_LOSS_PERCENT = 2.5   # лимит за целия град, отделно MT5 и опции (~2600 USD)
    CITY_MAX_TRADES = 10
    CITY_OPTION_BUDGET_PERCENT = 5.0    # опции: ~5100 USD на сделка (2.5 x)
    CITY_OPTION_GOAL_PERCENT = 1.5
    CITY_OPTION_MAX_LOSS_PERCENT = 1.5
# ============ 08.12: 24/5, НОВИНИ, БЕЗ НАТРУПВАНЕ, АВАРИЙНА СПИРАЧКА, ОТЧЕТИ ============
# Лондонската сесия: 08:00 UTC (10:00 в София) до отварянето в Ню Йорк (16:30 в София, лятното време се смята
# само). Роботите с "london" в "sessions" търгуват и тогава. False = без Лондон.
CITY_LONDON = True
# Пауза за новини (news_guard.py): ботът сам тегли седмичния календар (ForexFactory, без ключове) на всеки
# NEWS_REFRESH_HOURS часа и не отваря нови сделки от ... минути преди до ... минути след новина с висок ефект за
# валутата на пазара (USD за злато, сребро и индексите; USD и EUR за EUR/USD). Важи за роботите и за AI бота.
# Без интернет: запазеният календар; ако е по-стар от NEWS_STALE_DAYS дни - вградените дати на Фед и NFP.
NEWS_GUARD = True
NEWS_FETCH = True
NEWS_PAUSE_BEFORE_MINUTES = 10
NEWS_PAUSE_AFTER_MINUTES = 20
NEWS_REFRESH_HOURS = 6
NEWS_STALE_DAYS = 4
NEWS_IMPACTS = ("High",)          # кои новини спират търговията ("Medium" добавя и средните)
# Без натрупване: в една група свързани пазари най-много CITY_GROUP_MAX_SAME сделки в една посока наведнъж (броят
# се и AI ботът и Telegram в MT5), и никога в обратната посока на отворена сделка (роботите не се бият помежду си).
CITY_EXPOSURE_GROUPS = {
    "gold/silver": ["XAUUSD", "GOLD", "XAGUSD", "SILVER"],
    "US indexes": ["QQQ", "SPY", "IWM", "USTEC", "US500", "NAS100", "US30", "VOO", "IVV", "SPYM"],  # QQQM влиза през "QQQ"
    "EUR/USD": ["EURUSD"],
}
CITY_GROUP_MAX_SAME = 2
CITY_GROUP_BLOCK_OPPOSITE = True
# 10.12: валутите. Всяка двойка е залог за две валути: BUY EURUSD = еврото нагоре и доларът надолу, BUY USDJPY =
# доларът нагоре. Най-много толкова сделки наведнъж може да залагат в една посока на една валута (BUY EURUSD и
# BUY GBPUSD са два залога, че доларът пада: трети такъв чака). Двойка без своя група горе е група сама за себе
# си (BUY и SELL на една двойка едновременно - никога). Металите се броят в своята група. 0 = без лимит.
CITY_CURRENCY_MAX_SAME = 2
# Аварийна спирачка: капиталът в сметката падне ли с толкова % под най-високата си стойност, всички сделки на
# ботовете се затварят и нови няма, докато не натиснеш "Продължи търговията" в телефона. 0 = без спирачка.
BRAKE_DRAWDOWN_PERCENT = 10.0
# Батерията под толкова % (без зарядно): опциите се затварят (те нямат стоп при брокера, а лаптопът скоро ще
# заспи) и нови сделки няма до включване на зарядното. 0 = без това.
CITY_BATTERY_HOLD_PERCENT = 12
# Отчетите, които ботът праща сам (bot_reports.py): в телефона ("Отчети и известия") и в Telegram, ако в .env има
# TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID (картата в телефона ги записва). Час в София; сутрин и вечер в делник,
# седмичният в петък.
REPORTS_ENABLED = True
TELEGRAM_NOTIFY = True
MORNING_REPORT_TIME = "08:00"
EVENING_REPORT_TIME = "23:10"
WEEKLY_REPORT_TIME = "23:20"
# Седмичната проверка: робот на загуба за последните CITY_BENCH_DAYS дни (поне CITY_BENCH_MIN_TRADES истински
# сделки и Sharpe под CITY_BENCH_SHARPE) отива на пауза, както от телефона, и пак тръгва от бутона там.
CITY_AUTO_BENCH = True
CITY_BENCH_DAYS = 28
CITY_BENCH_MIN_TRADES = 20
CITY_BENCH_SHARPE = -0.5

# Роботите. magic (MT5) трябва да е уникален: по него ботът разпознава сделките си.
# optional = True: ако брокерът няма този пазар, роботът просто не се показва.
CITY_WORKERS = [
    # 04.12: VWAP (връщане към средната) губи в Ню Йорк, където златото и среброто тръгват в една посока:
    # проверено върху 5 седмици история (окт.-дек.). "sessions": ["asia"] = търгува само в азиатската сесия.
    # 08.12 (24/5): всеки робот търгува само в сесиите, в които е печелил при проверката върху 1-мин история от
    # 27.10 до 03.12: Азия 02:00-10:00, Лондон 10:00-16:30, Ню Йорк 16:30-23:00 (в София).
    #   GOLD VWAP: Азия +2 090; Лондон -7 583 и Ню Йорк -2 254 -> само Азия.
    #   GOLD TREND: губи навсякъде - Азия -2 525 (287 сделки, 56% на загуба), Лондон -1 865, а с цял ден в
    #       Ню Йорк -1 521 (183 сделки, 52% на загуба) -> на пауза от 08.12 (logs/city_control.json); пуска се
    #       пак от телефона. Остава "us", ако го пуснеш.
    #   GOLD ORB: печели и в трите -> Азия, Лондон, Ню Йорк.
    #   SILVER VWAP: Азия +776; Лондон с истинските лимити -1 176 (57% на загуба) -> само Азия.
    #   EURUSD ORB: Азия -8 545; Лондон +7 346, Ню Йорк +5 756 -> Лондон и Ню Йорк.
    {"name": "GOLD VWAP", "strategy": "vwap", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260831, "sessions": ["asia"]},
    {"name": "GOLD TREND", "strategy": "ema50", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260832, "sessions": ["us"]},
    {"name": "GOLD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260833, "sessions": ["asia", "london", "us"]},
    # 04.12: USTEC и US500 са спрени за търговия в MetaQuotes-Demo (роботите само симулираха). Тези два
    # робота търгуват истински пазари в демото: сребро (и в азиатската сесия, като златото) и EUR/USD.
    {"name": "SILVER VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260834, "optional": True, "asia": True,
     "symbols": ["XAGUSD", "SILVER"], "sessions": ["asia"]},
    {"name": "EURUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260835, "optional": True,
     "symbols": ["EURUSD"], "sessions": ["london", "us"]},
    # 10.12 вечер (валутите и металите, във всички сесии): по един робот за всяка стратегия на основните
    # двойки срещу долара, среброто, платината и паладия. Всички тръгват НА ПАУЗА (logs/city_control.json,
    # "чака проверката върху историята"): пускат се само тези, които печелят върху 60 дни 1-мин история от
    # MT5 след спреда и в двете половини на периода, и то само в сесиите, в които печелят ("sessions" в
    # city_control.json, без рестарт). Липсващ символ при брокера - роботът отпада тихо ("optional").
    {"name": "EURUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260839, "optional": True,
     "asia": True, "symbols": ["EURUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "EURUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260840, "optional": True,
     "asia": True, "symbols": ["EURUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260841, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260842, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260843, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY ORB", "strategy": "orb", "broker": "mt5", "magic": 20260844, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260845, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260846, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF ORB", "strategy": "orb", "broker": "mt5", "magic": 20260847, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260848, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260849, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260850, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260851, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260852, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260853, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260854, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260855, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260856, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260857, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260858, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "SILVER ORB", "strategy": "orb", "broker": "mt5", "magic": 20260859, "optional": True,
     "asia": True, "symbols": ["XAGUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "SILVER TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260860, "optional": True,
     "asia": True, "symbols": ["XAGUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260861, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260862, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260863, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260864, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260865, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260866, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    # 08.12 вечер (искаш истински сделки в MT5, не само опции в Alpaca): QQQ, SPY и USTEC/US500 са спрени в
    # демото, но фондовете QQQM (Nasdaq-100), VOO (S&P 500) и IWM (Russell 2000) се търгуват (дялове, без
    # ливъридж: марджин = цялата стойност, затова таван 30% от баланса на сделка). Проверено върху 1-мин
    # история от MT5, Ню Йорк 27.10-07.12 (29 дни), всеки робот сам, 40%:
    #   QQQM TREND +970 (313 сделки), QQQM VWAP +551 (178), IWM ORB +790 (34)  -> тези три;
    #   QQQM ORB -325, VOO VWAP -68, VOO TREND -476, VOO ORB +131 (заедно +9), IWM VWAP -808, IWM TREND -563.
    #   Трите заедно с истинските лимити и 30%: 549 сделки, +1 793, 16 от 29 дни на плюс, най-лош ден -391.
    {"name": "QQQM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260836, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "QQQM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260837, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "IWM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260838, "optional": True,
     "symbols": ["IWM"], "sessions": ["us"], "max_margin_percent": 30},
    # 10.12 вечер (искаш всяка сделка в MT5): опциите в Alpaca са на пауза (logs/city_control.json), а техните
    # стратегии търгуват фондовете в MT5: QQQ -> QQQM (TREND и VWAP вече ги има), QQQ ORB -> QQQM ORB,
    # SPY (VWAP) -> VOO VWAP, IWM (ORB) -> IWM ORB (вече го има).
    {"name": "QQQM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260867, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "VOO VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260868, "optional": True,
     "symbols": ["VOO", "SPYM", "IVV"], "sessions": ["us"], "max_margin_percent": 30},
    # 24.12: 369 Time & Price (strategy_369_detector.py). "compare" = сравнителният пазар за разминаването (SMT);
    # без него роботът не се показва. Бектестът за 15 седмици (docs/BACKTEST_2026-12-24.md) не доказа предимство,
    # затова и тези роботи само симулират, докато не ги добавиш в CITY_LIVE_ALLOWLIST ("gold-369"...).
    {"name": "GOLD 369", "strategy": "f369", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True, "optional": True,
     "compare": ["XAGUSD", "SILVER"], "magic": 20260869, "sessions": ["f369"]},
    {"name": "EURUSD 369", "strategy": "f369", "broker": "mt5", "symbols": ["EURUSD"], "optional": True,
     "compare": ["GBPUSD"], "magic": 20260870, "sessions": ["f369"]},
    {"name": "GBPUSD 369", "strategy": "f369", "broker": "mt5", "symbols": ["GBPUSD"], "optional": True,
     "compare": ["EURUSD"], "magic": 20260871, "sessions": ["f369"]},
    {"name": "QQQ OG", "strategy": "vwap", "broker": "options", "underlying": "QQQ"},
    {"name": "QQQ TREND", "strategy": "ema50", "broker": "options", "underlying": "QQQ"},
    {"name": "QQQ ORB", "strategy": "orb", "broker": "options", "underlying": "QQQ"},
    {"name": "SPY", "strategy": "vwap", "broker": "options", "underlying": "SPY"},
    {"name": "IWM", "strategy": "orb", "broker": "options", "underlying": "IWM"},
]
CITY_MAGICS = tuple(w["magic"] for w in CITY_WORKERS if w.get("magic"))


def other_bot_magics():
    """Сделките на другите ботове в същата сметка (Telegram, градът): AI ботът не ги брои
    към своя лимит MAX_OPEN_POSITIONS."""
    return {int(m) for m in (TELEGRAM_MAGIC, *CITY_MAGICS) if m}


def risk_state_file(login, server=""):
    """Тук ботът помни баланса в началото на деня, за да не се "нулира" дневният
    лимит на загуба при рестарт. Отделен файл за всяка сметка (номер + сървър),
    за да не се смесват лимитите, когато смениш сметката или търгуваш в няколко."""
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(server or ""))
    return os.path.join(LOG_DIR, f"risk_state_{login}_{safe}.json" if safe else f"risk_state_{login}.json")


def pid_file(name):
    """logs/<бот>.pid докато ботът върви (start_ea.py чака по него ботът да спре)."""
    return os.path.join(LOG_DIR, f"{name}.pid")
