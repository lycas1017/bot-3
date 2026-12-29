"""
city_page.py
------------
The 3D "city" on the phone and in the computer's browser (phone_app.py serves it at /<key>/city).
It looks and works as in the clip: a blue neon night, robot towers around the Vault, a beam above the
tower while the signal is building up (green call/buy, red put/sell) and a "shot" on entry, a shock wave
and a PROFIT LOCKED / STOPPED OUT sign on exit, a packet of money along the cable to the Vault. Around the
city there are screens with the 1-min chart of every market (VWAP, EMA50 and the trades); tap = a large chart.
Below: tiles with the result by day and a feed of the trades. Tapping a tower = you go inside: the robot
at the desk, SIGNAL SCANNER, the thoughts, the chart, EARNED, a ranking, a map of the robots, the market.
The Vault = the payroll (the day's summary) with Replay. Without WebGL the same is shown as 2D cards.
Three.js is in static/ (no internet). The texts in the city are in English, as in the clip.
"""

from menu_text import fill

CITY_CSP = ("default-src 'none'; script-src 'nonce-{nonce}' 'self'; style-src 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")

CITY_HTML = fill(r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#1b14b0">
<title>AI Forest · Scalp City</title>
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" href="icon-192.png">
<style>
:root{--bg:#1b16bd;--panel:rgba(9,7,38,.88);--line:rgba(160,172,255,.32);--text:#f1f3ff;--muted:#aab2e6;
--green:#3dff92;--red:#ff4d6d;--gold:#ffd166;--cyan:#3fe9ff;--violet:#b9a0ff;--pink:#ff5fd2;--orange:#ffad33;
--safe-t:env(safe-area-inset-top,0px);--safe-b:env(safe-area-inset-bottom,0px)}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);overflow:hidden;
font:14px/1.35 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif;-webkit-tap-highlight-color:transparent}
button{font:inherit;color:inherit;cursor:pointer}
.num{font-variant-numeric:tabular-nums}
.pos{color:var(--green)}.neg{color:var(--red)}.mut{color:var(--muted)}
#scene{position:fixed;inset:0;width:100%;height:100%;display:block;touch-action:none}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:2}
.tl{position:absolute;left:0;top:0;transform:translate(-50%,-100%);white-space:nowrap;text-align:center;
pointer-events:auto;cursor:pointer;padding:5px 11px 6px;border-radius:9px;background:rgba(8,8,36,.86);
border:1.5px solid var(--c,#3fe9ff);box-shadow:0 0 14px -4px var(--c,#3fe9ff);line-height:1.2;transition:opacity .2s}
.tl b{display:block;font-size:13px;font-weight:900;letter-spacing:.03em;color:var(--c)}
.tl .s{font-size:11px;color:#dfe3ff;font-weight:600}
.tl .e{font-size:12.5px;font-weight:900;color:var(--green)}
.tl .e.neg{color:var(--red)}.tl .e.zero{color:#dfe3ff}
.tl.leader b{color:var(--gold)}
.tl.sel{transform:translate(-50%,-100%) scale(1.08)}
.tl.vault{--c:#ffd166;padding:7px 16px 8px;min-width:150px}
.tl.vault b{font-size:11.5px;letter-spacing:.18em;color:var(--gold)}
.tl.vault .p{display:block;font-size:26px;font-weight:900;color:var(--green);text-shadow:0 0 14px rgba(61,255,146,.55)}
.tl.vault .p.neg{color:var(--red);text-shadow:0 0 14px rgba(255,77,109,.5)}
.tl.vault .s{font-size:11.5px}
.mk{position:absolute;left:0;top:0;transform:translate(-50%,-100%);white-space:nowrap;font-weight:900;font-size:15px;
pointer-events:none;text-shadow:0 0 12px rgba(10,5,60,.9)}
.mk b{color:var(--cyan);margin-right:6px;letter-spacing:.03em}.mk span{font-size:12.5px}
.pill{position:absolute;left:0;top:0;transform:translate(-50%,-100%);white-space:nowrap;pointer-events:none;padding:6px 14px;
border-radius:999px;background:rgba(5,24,28,.88);border:2px solid var(--green);color:var(--green);font-weight:900;
letter-spacing:.06em;font-size:14px;box-shadow:0 0 20px -2px var(--green)}
.pill.loss{border-color:var(--red);color:var(--red);background:rgba(34,6,16,.88);box-shadow:0 0 20px -2px var(--red)}
.hud{background:rgba(10,8,52,.66);border:1px solid var(--line);border-radius:14px;backdrop-filter:blur(8px);
-webkit-backdrop-filter:blur(8px)}
#top{position:fixed;z-index:5;left:12px;right:12px;top:calc(10px + var(--safe-t));display:flex;align-items:center;gap:12px;
padding:7px 12px;flex-wrap:wrap}
.brand{font-weight:900;letter-spacing:.14em;font-size:13px;white-space:nowrap}
.brand span{color:var(--pink)}
.chip{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;border:1px solid var(--line);
font-size:11.5px;font-weight:700;white-space:nowrap}
.chip .dot{width:7px;height:7px;border-radius:50%;background:var(--muted)}
.chip.open .dot{background:var(--green);box-shadow:0 0 8px var(--green)}
.chip.pre .dot{background:var(--gold)}
.chip.pw{border-color:rgba(255,209,102,.75);color:#ffd166;background:rgba(255,209,102,.12)}
.chip.pw.low{border-color:var(--red);color:#fff;background:rgba(255,77,109,.42);animation:pwPulse 1.3s ease-in-out infinite}
.chip.pw.chg{border-color:var(--line);color:var(--muted);background:none;animation:none}
.chip.pw[hidden]{display:none}
@keyframes pwPulse{50%{box-shadow:0 0 14px var(--red)}}
.chip.you{border:1.5px solid #facc15;color:#facc15;background:rgba(250,204,21,.13);font-size:13px;font-weight:900;cursor:pointer}
.chip.you b{font-weight:900}.chip.you[hidden]{display:none}
@media (max-width:760px){.chip.pw .long{display:none}}
.clocks{display:flex;gap:12px;font-size:12px;color:var(--muted);white-space:nowrap}
.clocks b{color:var(--text);font-size:13.5px}
.total{margin-left:auto;text-align:right;white-space:nowrap}
.total .v{font-size:20px;font-weight:900}
.total .g{font-size:11px;color:var(--muted)}
.icon-btn{border:1px solid var(--line);background:rgba(255,255,255,.05);border-radius:10px;padding:5px 10px;font-size:12px;
font-weight:700;white-space:nowrap;text-decoration:none}
.icon-btn:hover{border-color:var(--cyan)}
.short{display:none}
@media (max-width:760px){.short{display:inline}}
#offline{flex-basis:100%;display:none;background:rgba(255,77,109,.16);border:1px solid rgba(255,77,109,.5);
border-radius:10px;padding:5px 10px;font-size:12px}
#replayBadge{position:fixed;z-index:6;left:50%;top:calc(66px + var(--safe-t));transform:translateX(-50%);display:none;
background:#ffd166;color:#1b1350;font-weight:900;letter-spacing:.08em;border-radius:8px;padding:4px 12px;font-size:12px}
#board{position:fixed;z-index:6;left:12px;top:calc(var(--hud,58px) + 20px + var(--safe-t));width:270px;max-height:calc(100% - 230px);
overflow:auto;padding:10px;display:none;background:var(--panel)}
#board.open{display:block}
#board h3,.modal h3{margin:2px 4px 8px;font-size:11px;letter-spacing:.14em;color:var(--muted);text-transform:uppercase}
.row{display:grid;grid-template-columns:18px 10px 1fr auto;gap:7px;align-items:center;padding:6px;border-radius:9px;cursor:pointer}
.row:hover,.row.sel{background:rgba(140,160,255,.12)}
.row .rk{color:var(--muted);font-size:11px;text-align:right}
.row .cd{width:9px;height:9px;border-radius:3px;background:var(--c);box-shadow:0 0 8px var(--c)}
.row .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:700;font-size:12.5px}
.row .nm small{display:block;font-weight:500;color:var(--muted);font-size:10.5px}
.row .pl{font-weight:800;font-size:12.5px;text-align:right}
.brokers{display:flex;flex-direction:column;gap:6px;margin:10px 4px 2px;font-size:11.5px}
.brokers .b{display:flex;gap:6px;align-items:flex-start}
.brokers .b i{flex:0 0 7px;height:7px;margin-top:5px;border-radius:50%;background:var(--muted)}
.brokers .b.ok i{background:var(--green)}.brokers .b.warn i{background:var(--gold)}.brokers .b.bad i{background:var(--red)}
.brokers small{display:block;color:var(--muted)}
.link{color:var(--cyan);text-decoration:underline;background:none;border:0;padding:0;font-size:11.5px}
#bottom{position:fixed;z-index:5;left:0;right:0;bottom:0;padding:0 10px calc(8px + var(--safe-b));pointer-events:none}
#days{display:flex;gap:8px;overflow-x:auto;scrollbar-width:none;padding:6px 2px 8px;pointer-events:auto}
#days::-webkit-scrollbar,#ticker::-webkit-scrollbar{display:none}
.day{flex:0 0 auto;min-width:96px;background:rgba(14,12,72,.84);border:1.5px solid rgba(160,172,255,.38);border-radius:10px;
padding:4px 10px 9px;position:relative}
.day small{display:block;font-size:11px;color:#cfd4fb;font-weight:800}
.day b{font-size:17px;font-weight:900}
.day i{position:absolute;left:10px;bottom:4px;height:3px;border-radius:3px;background:var(--green);box-shadow:0 0 6px var(--green)}
.day i.neg{background:var(--red);box-shadow:0 0 6px var(--red)}
.day.today{border-color:#fff1b0;box-shadow:0 0 16px -3px #ffe27a}
.day.missed{background:rgba(40,40,70,.82);border-style:dashed;border-color:rgba(200,205,240,.4)}
.day.missed b{color:#cfd4fb;font-size:14px}
.day em{display:block;font-style:normal;font-size:10px;color:#b9bff0;font-weight:700;margin-top:1px}
#tickRow{display:flex;gap:8px;align-items:center;pointer-events:auto;padding:6px 8px}
#ticker{flex:1;display:flex;gap:24px;overflow-x:auto;white-space:nowrap;scrollbar-width:none;font-size:13px;
mask-image:linear-gradient(90deg,#000 88%,transparent)}
.tk b{color:var(--cyan);font-weight:900;margin-right:5px}.tk time{color:var(--muted);margin-right:5px}
.tk .v{font-weight:900}.tk .w{color:#cdd3ff}
#room{position:fixed;inset:0;z-index:12;display:none;pointer-events:none}
#room.open{display:block}
body.inroom #labels,body.inroom #top,body.inroom #bottom,body.inroom #board{display:none}
.rbar{position:absolute;left:12px;right:12px;top:calc(10px + var(--safe-t));display:flex;gap:8px;align-items:center;
pointer-events:auto;flex-wrap:wrap}
.pillbtn{border:1.5px solid var(--cyan);background:rgba(8,6,40,.82);border-radius:10px;padding:6px 12px;font-weight:900;
letter-spacing:.05em;font-size:12.5px;box-shadow:0 0 12px -4px var(--cyan)}
.pillbtn.on{background:rgba(63,233,255,.16)}
#roomTitle{font-weight:900;color:var(--c);letter-spacing:.04em;margin-left:6px}
#roomStatus{color:#dfe3ff;font-size:12px}
#roomBody{position:absolute;left:12px;right:12px;top:calc(54px + var(--safe-t));bottom:calc(12px + var(--safe-b));display:grid;
gap:12px;grid-template-columns:minmax(0,1fr) minmax(0,1.2fr) minmax(0,1fr);grid-template-rows:auto minmax(0,1.15fr) minmax(90px,.7fr) auto;
grid-template-areas:"mini mini mini" "scan chart earn" "scan . earn" "heat mkt lead";pointer-events:none;perspective:1500px}
.panel{pointer-events:auto;background:rgba(9,7,38,.82);border:1.5px solid rgba(160,172,255,.32);border-radius:14px;padding:11px 13px;
overflow:auto;box-shadow:0 0 24px -10px var(--c,#3fe9ff),inset 0 0 40px rgba(90,70,255,.07);min-height:0}
.panel h4{margin:0 0 7px;font-size:12px;letter-spacing:.14em;color:var(--green);font-weight:900}
.p-scan{grid-area:scan;transform:rotateY(9deg);transform-origin:left center}
.p-earn{grid-area:earn;transform:rotateY(-9deg);transform-origin:right center}
.p-chart{grid-area:chart;display:flex;flex-direction:column}
.p-heat{grid-area:heat;max-height:24vh}.p-lead{grid-area:lead;max-height:24vh}.p-mkt{grid-area:mkt;display:flex;flex-direction:column;
justify-content:center;align-items:center;text-align:center;align-self:end;padding:8px 12px}
.p-mini{grid-area:mini;display:flex;gap:10px;pointer-events:auto;overflow-x:auto;scrollbar-width:none}
.mini{flex:1 1 0;min-width:150px;background:rgba(14,10,50,.86);border:1.5px solid rgba(186,120,255,.5);border-radius:10px;padding:6px 9px}
.mini .t{display:flex;justify-content:space-between;font-weight:900;font-size:12px}
.mini svg,.mini .chart svg{display:block;width:100%;height:46px;min-height:0}
.scanline{font-weight:800;font-size:13px;margin-bottom:6px}
.charge{position:relative;height:20px;border-radius:7px;background:rgba(255,255,255,.07);overflow:hidden;margin-bottom:10px}
.charge i{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#1fc87a,#3dff92);box-shadow:0 0 12px #3dff92}
.charge.hot i{animation:pulse 1s ease-in-out infinite}
.charge span{position:relative;display:block;text-align:center;font-size:11px;font-weight:900;letter-spacing:.12em;line-height:20px}
@keyframes pulse{50%{opacity:.6}}
.thoughts{list-style:none;margin:0;padding:0;font-size:12.5px;font-family:ui-monospace,Consolas,monospace}
.thoughts li{padding:3px 0;display:grid;grid-template-columns:42px 1fr;gap:6px}
.thoughts time{color:var(--muted)}
.thoughts .fire,.thoughts .win{color:var(--green)}.thoughts .loss,.thoughts .stop{color:var(--red)}
.thoughts .fade{color:#ff8fc8}.thoughts .goal{color:var(--gold)}.thoughts .skip,.thoughts .warn{color:#c3c8ef}
.thoughts .setup{color:#fff}
.chead{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.legend{font-size:11px;font-weight:800}.legend .lv{color:var(--orange);margin-left:8px}.legend .le{color:#c9b8ff;margin-left:8px}
.chart{flex:1;min-height:0;position:relative}
.chart svg{width:100%;height:100%;min-height:170px;display:block}
.status-big{margin-top:6px;font-size:20px;font-weight:900;letter-spacing:.06em}
.big{font-size:34px;font-weight:900;line-height:1.05;text-shadow:0 0 16px currentColor}
.sub{color:#cfd4fb;font-size:12px;font-weight:700;margin:2px 0 8px}
.last{list-style:none;margin:0;padding:0;font-size:12px;font-family:ui-monospace,Consolas,monospace}
.last li{display:grid;grid-template-columns:1fr auto;gap:8px;padding:2px 0}
.last li .desc{grid-column:1/-1;font-family:system-ui,sans-serif;font-size:11px;color:var(--muted);margin-top:-1px}
.testtag{color:var(--orange);font-weight:900;letter-spacing:.06em}
.testnote{border:1px dashed rgba(255,173,51,.6);border-radius:10px;padding:6px 8px;color:#ffd9a0;font-size:12px;margin:6px 0}
.jrow{display:grid;grid-template-columns:auto 1fr auto;gap:8px;align-items:baseline;padding:5px 2px;border-bottom:1px solid rgba(255,255,255,.07)}
.jrow time{color:var(--muted);font-family:ui-monospace,Consolas,monospace;font-size:12px}
.jrow .d{font-size:12.5px}.jrow .d b{margin-right:6px}.jrow .p{font-weight:900;text-align:right}
.heatgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(84px,1fr));gap:5px}
.heatgrid div{border-radius:6px;padding:4px 3px;text-align:center;font-weight:900;font-size:11px;line-height:1.25;cursor:pointer}
.lead{list-style:none;margin:0;padding:0;font-weight:900;font-size:13px;columns:2;column-gap:10px}
.lead li{padding:2px 8px;border-radius:6px;cursor:pointer;break-inside:avoid}.lead li.me{background:rgba(120,110,255,.35)}
.mkt-state{font-size:20px;font-weight:900;letter-spacing:.04em}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.btn{border:1px solid var(--line);background:rgba(63,233,255,.1);border-radius:10px;padding:7px 12px;font-weight:800}
.btn.warn{background:rgba(255,209,102,.12);border-color:rgba(255,209,102,.5)}
.btn:disabled{opacity:.5}
.modal{position:fixed;inset:0;z-index:20;display:none;align-items:center;justify-content:center;background:rgba(6,4,40,.55);padding:14px}
.modal.open{display:flex}
.modal .box{background:rgba(12,9,48,.96);border:1.5px solid var(--line);border-radius:18px;max-width:680px;width:100%;
max-height:calc(100% - 20px);overflow:auto;padding:18px;position:relative;box-shadow:0 0 40px -10px #6a5cff}
.modal .box.wide{max-width:1100px}
.close{position:absolute;right:10px;top:6px;border:0;background:none;font-size:24px;color:var(--muted)}
.rdate{text-align:center;color:#bfe6ff;font-weight:900;letter-spacing:.2em;font-size:13px}
.rtotal{text-align:center;font-size:58px;font-weight:900;line-height:1.05;text-shadow:0 0 24px currentColor}
.rsub{text-align:center;color:#cfd4fb;font-size:13px;margin-bottom:6px}
.bars svg{width:100%;height:auto;display:block}
.topw{text-align:center;font-weight:900;letter-spacing:.08em;margin:6px 0}
.recap-top{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:10px 0}
.recap-top div{border:1px solid var(--line);border-radius:12px;padding:8px;text-align:center;font-size:11.5px;color:var(--muted)}
.recap-top b{display:block;font-size:17px;color:var(--text)}
.trades{width:100%;border-collapse:collapse;font-size:12px}
.trades td{padding:4px 2px;border-bottom:1px solid rgba(255,255,255,.06)}
.trades td:last-child{text-align:right;font-weight:800}
.days svg{width:100%;height:110px}
.ctitle{font-weight:900;font-size:16px;margin:0 30px 8px 2px}.ctitle b{color:var(--green)}
#chartBody .chart svg{min-height:320px;height:52vh}
input{width:100%;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:#07051f;color:var(--text);
font:inherit;margin:4px 0 10px}
#grid2d{position:fixed;inset:0;top:calc(var(--hud,58px) + 20px + var(--safe-t));bottom:calc(120px + var(--safe-b));overflow:auto;
padding:12px;display:none;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px;align-content:start;z-index:3}
body.flat #grid2d{display:grid}
body.flat #scene,body.flat #labels{display:none}
body.flat{background:linear-gradient(#140d86,#2a1fd0)}
.tcard{border:1.5px solid var(--c);border-radius:14px;padding:12px;background:var(--panel);cursor:pointer;box-shadow:0 0 18px -8px var(--c)}
.tcard b{color:var(--c);letter-spacing:.05em}
.meter{height:6px;border-radius:6px;background:rgba(255,255,255,.08);margin-top:6px;overflow:hidden}
.meter i{display:block;height:100%;background:var(--c)}
#toast{position:fixed;left:50%;bottom:calc(130px + var(--safe-b));transform:translateX(-50%);z-index:30;background:#120d4a;
border:1px solid var(--line);border-radius:12px;padding:9px 14px;display:none;max-width:92vw}
@media (max-width:1000px){.clocks{display:none}}
@media (max-height:720px) and (min-width:761px){.tl .s{display:none}.tl.sel .s{display:block}.tl{padding:3px 8px}.tl.vault .p{font-size:22px}}
@media (max-width:760px){
#top{gap:8px;padding:6px 10px;left:8px;right:8px}
.brand{font-size:11px}.clocks{display:none}
.total .v{font-size:17px}
#board{top:auto;bottom:calc(126px + var(--safe-b));left:8px;right:8px;width:auto;max-height:46%}
.tl{font-size:9.5px;padding:3px 7px}.tl b{font-size:10.5px}.tl .s{font-size:9.5px}.tl .e{font-size:10.5px}
.tl.vault .p{font-size:19px}.mk{font-size:12px}.pill{font-size:11.5px;padding:4px 10px}
.day{min-width:84px}.day b{font-size:15px}#ticker{font-size:12px}
#roomBody{display:flex;flex-direction:column;overflow:auto;padding-top:34vh;pointer-events:auto}
.p-scan,.p-earn{transform:none}.panel{overflow:visible;flex:0 0 auto;max-height:none}.p-chart{min-height:300px}.p-mkt{align-self:stretch}
.long{display:none}
.rtotal{font-size:42px}.recap-top{grid-template-columns:repeat(2,1fr)}
}
@media (prefers-reduced-motion:reduce){.charge.hot i{animation:none}}
</style>
</head>
<body>
<canvas id="scene" aria-label="3D city with the trading robots"></canvas>
<div id="labels"></div>
<div id="grid2d" aria-label="Robots"></div>
<header id="top" class="hud">
  <div class="brand">AI FOREST · <span>SCALP CITY</span></div>
  <span id="mkt" class="chip"><span class="dot"></span><span id="mktText">...</span></span>
  <span id="power" class="chip pw" role="status" hidden></span>
  <button id="you" class="chip you num" title="Your own trades today, opened by hand in MT5. Tap for the whole list." hidden></button>
  <div class="clocks"><div>NY <b id="etClock" class="num">--:--</b></div><div>Local <b id="lcClock" class="num">--:--</b></div></div>
  <div class="total"><div id="totalV" class="v num">$0</div><div class="g" id="totalG"></div></div>
  <div id="offline" role="alert"></div>
</header>
<div id="replayBadge"></div>
<aside id="board" class="hud" aria-label="Leaderboard"><h3>Leaderboard today</h3><div id="rows"></div><div class="brokers" id="brokers"></div></aside>
<footer id="bottom">
  <div id="days" aria-label="Results by day"></div>
  <div id="tickRow" class="hud">
    <button class="icon-btn" id="boardBtn" aria-label="Leaderboard">☰</button>
    <div id="ticker" aria-label="Trades"></div>
    <button class="icon-btn" id="recapBtn" title="Payroll: the day in one screen"><span class="long">PAYROLL</span><span class="short">$</span></button>
    <button class="icon-btn" id="tradesBtn" title="Every real trade on the demo account, described"><span class="long">TRADES</span><span class="short">≡</span></button>
    <button class="icon-btn" id="testBtn" title="Test trades: simulation only, not on the account"><span class="long">TEST</span><span class="short">T</span></button>
    <button class="icon-btn" id="flatBtn" title="2D / 3D">2D</button>
    <a class="icon-btn" href="./" title="Back to the bot">⌂</a>
  </div>
</footer>
<section id="room" aria-label="Inside the tower">
  <div class="rbar"><button class="pillbtn" id="toCity">← TO CITY</button><button class="pillbtn" id="camSide">SIDE</button>
    <button class="pillbtn on" id="camWide">WIDE</button><span id="roomTitle"></span><span id="roomStatus"></span></div>
  <div id="roomBody"></div>
</section>
<div class="modal" id="chartModal" role="dialog" aria-modal="true"><div class="box wide"><button class="close" data-close>×</button><div id="chartBody"></div></div></div>
<div class="modal" id="recap" role="dialog" aria-modal="true"><div class="box"><button class="close" data-close>×</button><div id="recapBody"></div></div></div>
<div class="modal" id="tradesWin" role="dialog" aria-modal="true"><div class="box wide"><button class="close" data-close>×</button><div id="tradesBody"></div></div></div>
<div class="modal" id="testWin" role="dialog" aria-modal="true"><div class="box wide"><button class="close" data-close>×</button><div id="testBody"></div></div></div>
<div class="modal" id="keys" role="dialog" aria-modal="true"><div class="box"><button class="close" data-close>×</button>
  <h3>@[Options in Alpaca (paper)]</h3>
  <p class="mut" style="margin-top:0">@[1. Make a free account at alpaca.markets (an email is enough). 2. In Paper Trading: API Keys,]
  @[Generate New Keys. 3. Paste them here. They are kept only on the computer (the .env file) and are only for a paper account: no real money.]</p>
  <label>API Key ID<input id="kid" autocomplete="off" spellcheck="false" placeholder="PK..."></label>
  <label>Secret Key<input id="ksec" type="password" autocomplete="off" spellcheck="false"></label>
  <div class="btns"><button class="btn" id="kSave">@[Save and check]</button></div><p id="kMsg" class="mut"></p></div></div>
<div id="toast" role="status"></div>
<script nonce="__NONCE__">
(function(){
"use strict";
var $=function(s){return document.querySelector(s)};
function el(tag,cls,text){var e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
var COLOR_RE=/^#[0-9a-fA-F]{6}$/;
function col(c){return COLOR_RE.test(c||"")?c:"#3fe9ff"}
function usd(x){if(x==null||isNaN(x))return"-";var r=Math.round(x);return(r>0?"+":r<0?"-":"")+"$"+Math.abs(r).toLocaleString("en-US")}
function kfmt(x){var a=Math.abs(x),s=x>0?"+":x<0?"-":"";return a>=1000?s+(a/1000).toFixed(1)+"k":s+Math.round(a)}
function cls(x){return x>0?"pos":x<0?"neg":""}
function px(v){return v==null?"-":(v>=10?v.toFixed(2):v.toFixed(4))}
var offsetET=-5,offsetPC=null,pageRev=null,pageDay=null,skew=0,data=null,markets=null,marketsRev=null,selected=null,view3d=null,chartId=null,replayTimer=null,roomAt=0;
function nowS(){return Date.now()/1000+skew}
function et(ts){return new Date((ts+offsetET*3600)*1000)}
function etHM(ts){if(!ts)return"--:--";var d=et(ts);return d.getUTCHours()+":"+String(d.getUTCMinutes()).padStart(2,"0")}
function hm12(ts){var d=et(ts),h=d.getUTCHours()%12||12;return h+":"+String(d.getUTCMinutes()).padStart(2,"0")}
var DOW=["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
function dayLabel(iso){if(!iso)return"";var p=iso.split("-"),d=new Date(Date.UTC(+p[0],+p[1]-1,+p[2]));return DOW[d.getUTCDay()]+" "+(+p[1])+"/"+(+p[2])}
function dayLabelTs(ts){var d=et(ts);return DOW[d.getUTCDay()]+" "+(d.getUTCMonth()+1)+"/"+d.getUTCDate()}
function dur(s){s=Math.max(0,Math.round(s));var h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+"h "+m+"m":m+"m"}
var EXIT_UI={tp:"🔒 profit locked",lock:"🔒 profit locked",sl:"stopped out",invalid:"setup faded",time:"time out",eod:"closing bell",
stop:"city stopped",user:"closed by you",server:"closed at the broker",gone:"closed outside the bot",goal:"🔒 session goal"};
var STATUS={in_trade:"IN TRADE",scanning:"WATCHING",ready:"CHARGING",clocked_out:"CLOCKED OUT ✓",stopped:"DONE",off:"PAUSED",
closed:"OFF DUTY",pre:"PRE-MARKET",warming:"WARMING UP",offline:"NO DATA",error:"ERROR",init:"...",running:"ON WATCH",
stopped_bot:"STOPPED",disabled:"OFF",missing:"NO MARKET"};
var App=window.CityApp={};

function towers(d){
  var out=[];if(!d)return out;var c=d.city;
  if(c&&c.workers)c.workers.forEach(function(w){out.push(Object.assign({kind:"robot"},w,{color:col(w.color)}))});
  if(d.ai)out.push({kind:"ai",id:"forest-ai",name:"FOREST AI",color:"#34d399",status:d.ai.status,status_text:d.ai.status_text,
    pnl:d.ai.pnl,currency:d.ai.currency,ai:d.ai,market:"XAUUSD",market_label:"GOLD",
    position:d.ai.positions&&d.ai.positions.length?d.ai.positions[0]:null});
  if(d.telegram)out.push({kind:"telegram",id:"telegram",name:"TELEGRAM",color:"#60a5fa",status:d.telegram.status,
    status_text:d.telegram.status_text,pnl:d.telegram.pnl,currency:d.telegram.currency,tg:d.telegram,market:"XAUUSD",market_label:"GOLD",
    position:d.telegram.positions&&d.telegram.positions.length?d.telegram.positions[0]:null});
  return out;
}
App.towers=function(){return towers(data)};
function word(t,side){return t.broker==="options"?(side>0?"CALL":"PUT"):(side>0?"BUY":"SELL")}
function cardLine(t){
  if(t.kind==="ai")return t.status==="running"?"on watch · H1 model":t.status==="stopped_bot"?"stopped":"starting";
  if(t.kind==="telegram")return t.status==="running"?"copying signals":t.status==="disabled"?"no channel set":"stopped";
  if(/scanning|ready|in_trade/.test(t.status||""))return t.status_text||"watching";
  return({clocked_out:"clocked out ✓",stopped:"done for today",off:"paused",closed:"off duty",pre:"opens soon",
    warming:"warming up",offline:"no data",error:"error",missing:"no market"})[t.status]||t.status_text||"";
}
App.cardLine=cardLine;
function findMarket(id){return markets&&markets.markets?markets.markets.find(function(m){return m.id===id}):null}
App.market=findMarket;

function setOffline(text){var o=$("#offline");o.textContent=text||"";o.style.display=text?"block":"none"}
function poll(){
  fetch("api/city",{cache:"no-store"}).then(function(r){
    if(r.status===404){setOffline("This link is no longer valid (new key?). Open the bot again from the QR code.");return null}
    return r.json()}).then(function(d){
    if(!d)return;
    // a new version of the page (an update) or a new exchange day: reload, no F5 needed
    if(d.page_rev){if(pageRev&&d.page_rev!==pageRev){location.reload();return}pageRev=d.page_rev}
    var day=d.city&&d.city.market&&d.city.market.date;if(day){if(pageDay&&day!==pageDay){location.reload();return}pageDay=day}
    data=d;offsetET=d.et_offset_hours||offsetET;if(d.local_offset_hours!=null)offsetPC=d.local_offset_hours;if(d.server_time)skew=d.server_time-Date.now()/1000;
    setOffline(!d.city?"The city has not run yet: start the bot (AI Forest - start).":
      (!d.alive?"The city is not running right now (bot stopped?). Showing the last state.":""));
    var rev=d.city&&d.city.markets_rev;if(rev&&rev!==marketsRev){marketsRev=rev;fetchMarkets()}
    render();
  }).catch(function(){setOffline("No connection to the PC.")}).then(function(){setTimeout(poll,document.hidden?8000:2000)});
}
function fetchMarkets(){fetch("api/city/markets",{cache:"no-store"}).then(function(r){return r.ok?r.json():null})
  .then(function(m){if(m&&m.markets){markets=m;if(data)render()}}).catch(function(){})}

function marketText(m,t){
  if(!m)return"...";
  if(m.state==="open")return"MARKET OPEN · "+etHM(t)+" ET · "+dur(m.close_ts-t)+" to close"+(m.early?" (early close)":"");
  if(m.state==="pre")return"PRE-MARKET · opens in "+dur(m.open_ts-t);
  return"MARKET CLOSED"+(m.holiday?" ("+m.holiday+")":"")+" · opens "+dayLabelTs(m.next_open_ts)+" "+etHM(m.next_open_ts)+" ET";
}
function tickClocks(){
  var now=nowS();var e=et(now);
  $("#etClock").textContent=String(e.getUTCHours()).padStart(2,"0")+":"+String(e.getUTCMinutes()).padStart(2,"0")+":"+String(e.getUTCSeconds()).padStart(2,"0");
  // local time follows the computer's clock: the browser may be in another time zone (Chrome with a VPN is on UTC)
  var lc=offsetPC==null?null:new Date((now+offsetPC*3600)*1000);
  $("#lcClock").textContent=lc?String(lc.getUTCHours()).padStart(2,"0")+":"+String(lc.getUTCMinutes()).padStart(2,"0"):new Date(now*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
  if(data&&data.city){var m=data.city.market,chip=$("#mkt");chip.className="chip "+(m.state==="open"?"open":m.state==="pre"?"pre":"");
    $("#mktText").textContent=marketText(m,now)}
}

// ---------- effects: new entries and exits ----------
var seenTrades=null,seenOpen={};
function detectFx(ts){
  var fx=[],first=seenTrades===null;if(first)seenTrades={};
  ts.forEach(function(t){if(t.kind!=="robot")return;
    (t.history||[]).forEach(function(h){var k=t.id+":"+h.opened+":"+h.t;if(!seenTrades[k]){seenTrades[k]=1;
      if(!first)fx.push({type:"close",id:t.id,pnl:h.pnl,why:h.why,side:h.side})}});
    var p=t.position,o=p&&p.state!=="pending"?p.opened:0;
    if(!first&&o&&seenOpen[t.id]!==o)fx.push({type:"fire",id:t.id,side:p.side});seenOpen[t.id]=o});
  return fx;
}

// 28 Dec: the trades opened by hand in MT5: a chip on top and rows in the ticker, never inside the robots' result
function renderYou(y){
  var t=(y&&y.today)||{trades:0,pnl:0},open=(y&&y.positions)||[],chip=$("#you");
  chip.hidden=!t.trades&&!open.length;if(chip.hidden)return;chip.textContent="";
  chip.appendChild(el("span",null,"YOU"));chip.appendChild(el("b",cls(t.pnl),usd(t.pnl)));
  chip.appendChild(el("span","long","· "+t.trades+" trade"+(t.trades===1?"":"s")+" today"));
  open.slice(0,2).forEach(function(q){chip.appendChild(el("span",null,"· "+(q.side==="BUY"?"▲ ":"▼ ")+q.volume+" "+q.symbol));
    chip.appendChild(el("b",cls(q.profit),usd(q.profit)))});
  if(open.length>2)chip.appendChild(el("span",null,"+"+(open.length-2)+" more"));
}
function youItems(y){
  var w={id:"you",name:"YOU",color:"#facc15"},out=[];
  ((y&&y.positions)||[]).forEach(function(q){out.push({t:9e9,now:1,w:w,act:"buy",side:q.side==="BUY"?1:-1,qty:q.volume,sym:q.symbol,px:q.price_open})});
  ((y&&y.rows)||[]).forEach(function(q){if(!q.today)return;var side=q.side==="BUY"?1:-1;
    out.push({t:q.opened,w:w,act:"buy",side:side,qty:q.volume,sym:q.symbol,px:q.price_open},{t:q.closed,w:w,act:"sell",side:side,sym:q.symbol,pnl:q.pnl,why:"user"})});
  return out;
}
function render(){
  var d=data;if(!d)return;var c=d.city,ts=towers(d);
  var tot=c?c.totals:{pnl:0,goal:0,trades:0};
  var v=$("#totalV");v.textContent=usd(tot.pnl)+" today";v.className="v num "+cls(tot.pnl);
  var ss=c&&c.session;
  $("#totalG").textContent=c?(tot.trades+" trades · "+(c.on_shift||0)+" on shift"+(ss&&ss.target?" · session "+usd(ss.pnl)+" of "+usd(ss.target).replace("+","")+(ss.locked==="goal"?" ✓ green locked":ss.locked==="loss"?" · stopped":""):" · goal "+usd(tot.goal).replace("+",""))):"";
  var fx=detectFx(ts);
  renderBoard(ts);renderBrokers(d);renderDays(c);renderTicker(ts,c,d.you);renderPower(c);renderYou(d.you);
  if(document.body.classList.contains("flat"))render2d(ts);
  if(selected&&Date.now()>=roomAt)renderRoom(ts.find(function(t){return t.id===selected}),ts);
  if(view3d){view3d.update(ts,d,markets);if(fx.length)view3d.fx(fx)}
  if($("#recap").classList.contains("open"))renderRecap();
  if($("#chartModal").classList.contains("open"))renderChartModal();
  if($("#tradesWin").classList.contains("open"))renderTrades();
  if($("#testWin").classList.contains("open"))renderTest();
  var tn=c&&c.test_totals?c.test_totals.trades+(c.test_totals.open||0):0;$("#testBtn").querySelector(".long").textContent=tn?"TEST "+tn:"TEST";
  maybeAutoRecap(c);
}

function renderBoard(ts){
  var rows=$("#rows");rows.textContent="";
  ts.slice().sort(function(a,b){return(b.pnl||0)-(a.pnl||0)}).forEach(function(t,i){
    var r=el("div","row"+(t.id===selected?" sel":""));r.style.setProperty("--c",t.color);
    r.appendChild(el("span","rk",String(i+1)));r.appendChild(el("span","cd"));
    var nm=el("div","nm",t.name);nm.appendChild(el("small",null,(STATUS[t.status]||"")+(t.strategy_short?" · "+t.strategy_short+" · "+(t.market_label||""):"")));
    r.appendChild(nm);r.appendChild(el("span","pl num "+cls(t.pnl),t.pnl==null?"-":usd(t.pnl)));
    r.onclick=function(){App.select(t.id)};rows.appendChild(r)});
}

function renderBrokers(d){
  var b=$("#brokers");b.textContent="";var c=d.city;if(!c)return;
  function line(state,text,detail,btn){var e=el("div","b "+state);e.appendChild(el("i"));var s=el("span",null,text);
    if(detail)s.appendChild(el("small",null,detail));
    if(btn){var a=el("button","link",btn[0]);a.onclick=btn[1];s.appendChild(a)}e.appendChild(s);b.appendChild(e)}
  var m=c.brokers.mt5;if(m)line(m.ok?(m.mode==="live"?"ok":"warn"):"bad","MT5: "+(m.ok?(m.mode==="live"?"demo, sends orders":m.mode==="disabled"?"waiting, no simulation":"simulating"):"offline"),
    m.ok&&m.mode==="live"?"":(m.ok?m.mode_reason:m.reason));
  var stopped=!!((c.totals&&c.totals.halted||{}).mt5);
  if(stopped){
    var pnl=Number(c.totals.pnl||0),limit=Number(c.city_total_loss_limit_percent||2),
      maxLoss=(c.workers||[]).filter(function(t){return t.broker==="mt5"&&t.clocked_out==="max_loss"}).length;
    var detail="City daily loss limit reached · today "+usd(pnl)+" · "+limit+"% limit"+(maxLoss?" · "+maxLoss+" worker(s) remain stopped by personal limits":"");
    line("bad","MT5 City: daily stop active",detail);
    var fresh=!!d.alive;
    if(fresh&&m&&m.ok&&m.kind==="demo"&&m.server==="MetaQuotes-Demo"){
      var rearm=function(){
        if(!window.confirm("City reached its daily loss limit. Start a new daily baseline from the demo account's current balance? This permits additional City risk up to "+limit+"% of that baseline. Workers stopped by their personal limits will remain stopped."))return;
        post("api/city/resume",{}).then(function(r){toast(r.message|| (r.ok?"City demo re-armed.":"Could not re-arm City demo."));if(r.ok)poll()})
      };
      line("warn","Daily stop requires confirmation","",["Re-arm MT5 demo",rearm]);
    }else line("warn","Re-arm unavailable","Waiting for a fresh MetaQuotes-Demo status.");
  }
  var a=c.brokers.alpaca,off=a.mode==="disabled";line(off?"warn":a.state==="ok"?"ok":a.state==="no_keys"?"warn":"bad",
    "Options: "+(off?"disabled (MT5 demo only)":a.state==="ok"?"Alpaca paper ("+a.key+")":"simulating"),
    off?a.reason:a.state==="ok"?"":a.reason,!off&&a.state!=="ok"?["Add Alpaca keys",function(){openModal("keys")}]:null);
  var dt=c.brokers.data;if(dt)line(dt.error?"bad":"ok","Stock data: "+(dt.error?"error":dt.source==="alpaca"?"Alpaca (IEX)":dt.source==="yahoo"?"Yahoo":"..."),dt.error||"");
}

function renderDays(c){
  var box=$("#days");if(!c){box.textContent="";return}
  var days=(c.days||[]).filter(function(x){return x.date!==c.market.date});
  if(c.totals.trades||c.market.state==="open"||c.asleep_min)days.push({date:c.market.date,pnl:c.totals.pnl,today:true,asleep_min:c.asleep_min||0});
  days=days.slice(-30);
  var key=days.map(function(x){return x.date+":"+Math.round(x.pnl)+":"+(x.missed?"m":"")+(x.asleep_min||0)}).join("|");if(box.dataset.k===key)return;box.dataset.k=key;box.textContent="";
  var mx=Math.max.apply(null,days.map(function(x){return Math.abs(x.pnl)}).concat([1]));
  days.forEach(function(x){
    // the computer slept through the whole session: a grey day without trades (not a loss but a missed shift)
    if(x.missed){var m=el("div","day missed");m.title="The laptop was asleep for the whole session"+(x.reason?" ("+x.reason+")":"")+": no trading this day.";
      m.appendChild(el("small",null,dayLabel(x.date)));m.appendChild(el("b",null,"💤 missed"));m.appendChild(el("em",null,"laptop asleep"));box.appendChild(m);return}
    var t=el("div","day"+(x.today?" today":""));t.appendChild(el("small",null,dayLabel(x.date)));
    t.appendChild(el("b","num "+cls(x.pnl),(x.today&&x.pnl>0?"🔥 ":"")+usd(x.pnl)));
    if(x.asleep_min>=5){t.appendChild(el("em",null,"💤 "+dur(x.asleep_min*60)+" asleep"));t.title="The laptop slept "+dur(x.asleep_min*60)+" of this session."}
    var bar=el("i",x.pnl<0?"neg":"");bar.style.width="calc((100% - 20px) * "+(Math.abs(x.pnl)/mx).toFixed(3)+")";t.appendChild(bar);box.appendChild(t)});
  box.scrollLeft=box.scrollWidth;
}
function renderPower(c){
  // laptop on battery: when it runs out, Windows puts the computer to sleep and the whole city stops
  var p=c&&c.power,chip=$("#power");
  if(!p||p.pct==null&&p.ac!==false||p.ac!==false&&!(p.pct<50)){chip.hidden=true;return}
  chip.hidden=false;chip.textContent="";
  if(p.ac===false){chip.className="chip pw"+(p.pct!=null&&p.pct<=20?" low":"");
    chip.appendChild(el("span",null,"🔋 "+(p.pct!=null?p.pct+"%":"battery")));
    chip.appendChild(el("span","long"," · ON BATTERY · plug in the charger"+(p.left>0?" · ~"+dur(p.left)+" left":"")))}
  else{chip.className="chip pw chg";chip.appendChild(el("span",null,"⚡ "+p.pct+"%"));chip.appendChild(el("span","long"," charging"))}
  chip.title=p.ac===false?"The laptop is on battery. When it runs out, Windows puts it to sleep and every robot stops.":"Charging.";
}

function tradeItems(ts,c,y){
  var items=youItems(y);ts.forEach(function(t){if(t.kind!=="robot")return;var opt=t.broker==="options";
    (t.history||[]).forEach(function(h){items.push({t:h.opened,w:t,act:"buy",side:h.side,qty:h.qty,px:h.entry,opt:opt});
      items.push({t:h.t,w:t,act:"sell",pnl:h.pnl,why:h.why,side:h.side,opt:opt})});
    var p=t.position;if(p&&p.state!=="pending"&&!p.test)items.push({t:p.opened,w:t,act:"buy",side:p.side,qty:opt?p.qty:p.lot,px:p.entry,opt:opt})});
  ((c&&c.events)||[]).forEach(function(e){if(e.act==="goal"||e.act==="stop"||e.act==="halt"||e.act==="outage"||e.act==="power"||e.act==="broker")items.push({t:e.t,act:"event",text:e.text,kind:e.kind})});
  items.sort(function(a,b){return b.t-a.t});return items;
}
function renderTicker(ts,c,y){
  var box=$("#ticker"),items=tradeItems(ts,c,y).slice(0,24);
  var key=items.map(function(x){return x.t+x.act+(x.w?x.w.id:"")+(x.now?x.px:"")}).join("|");if(box.dataset.k===key)return;box.dataset.k=key;box.textContent="";
  if(!items.length){box.appendChild(el("span","mut","No trades yet today. The robots are watching."));return}
  items.forEach(function(it){var e=el("span","tk");
    if(it.act==="event"){e.appendChild(el("time",null,etHM(it.t)));e.appendChild(el("span",it.kind==="goal"?"v":"w",it.text));box.appendChild(e);return}
    var nm=el("b",null,it.w.name);nm.style.color=it.w.color;e.appendChild(nm);e.appendChild(el("time",null,it.now?"open now":etHM(it.t)));
    if(it.act==="buy"){e.appendChild(el("span","w",(it.side>0?"▲ ":"▼ ")+(it.opt?"bought "+(it.qty!=null?it.qty+" ":"")+word(it.w,it.side):
      (it.side>0?"bought":"sold short")+(it.qty!=null?" "+it.qty+" lot":"")+(it.sym?" "+it.sym:""))+" @ "+px(it.px)))}
    else{e.appendChild(el("span","w",(it.opt||it.side>0?"sold ":"covered ")+(it.sym?it.sym+" ":"")));e.appendChild(el("span","v "+cls(it.pnl),usd(it.pnl)));
      e.appendChild(el("span","w"," · "+(it.pnl>0&&(it.why==="tp"||it.why==="lock")?"🔒 profit locked":EXIT_UI[it.why]||it.why)))}
    box.appendChild(e)});
}
function toast(text){var t=$("#toast");t.textContent=text;t.style.display="block";clearTimeout(t._h);t._h=setTimeout(function(){t.style.display="none"},4500)}

// ---------- charts (SVG) ----------
var SVGNS="http://www.w3.org/2000/svg";
function svg(tag,attrs,parent){var e=document.createElementNS(SVGNS,tag);for(var k in attrs)e.setAttribute(k,attrs[k]);if(parent)parent.appendChild(e);return e}
function colorOf(id){var t=towers(data).find(function(x){return x.id===id});return t?t.color:"#ffffff"}
var chartPx={};  // the real size of the charts (measured after showing), so that the text is not stretched
function fitCharts(){requestAnimationFrame(function(){var again=false;
  [["room","#roomBody .p-chart .chart"],["modal","#chartBody .chart"]].forEach(function(k){var e=document.querySelector(k[1]);if(!e)return;
    var w=Math.round(e.clientWidth),h=Math.round(e.clientHeight),o=chartPx[k[0]];
    if(w>100&&h>100&&(!o||Math.abs(o[0]-w)>8||Math.abs(o[1]-h)>8)){chartPx[k[0]]=[w,h];again=true}});
  if(again&&data)render()})}
function marketSvg(m,o){
  var box=el("div","chart"),n=m&&m.c?m.c.length:0;
  if(o.fit&&chartPx[o.fit]){o.w=chartPx[o.fit][0];o.h=chartPx[o.fit][1]}
  if(n<2){box.appendChild(el("p","mut","No bars yet for this session."));return box}
  var W=o.w||560,H=o.h||260,pl=6,pr=(o.axis||o.tag)?52:8,pt=10,pb=o.axis?22:8;
  var tEnd=m.t0+n*60,win=(o.window||90)*60;
  var from=o.full?m.open_ts:Math.max(m.open_ts,tEnd-win),to=o.full?m.close_ts:tEnd+Math.max(180,win*.06);
  function tAt(i){return m.t0+i*60+60}
  var idx=[];for(var i=0;i<n;i++){var tt=tAt(i);if(tt>=from-60&&tt<=to)idx.push(i)}
  var trades=(m.trades||[]).filter(function(x){return(!o.only||x.w===o.only)&&x.o>=from-120});
  var vals=[];idx.forEach(function(i){vals.push(m.c[i]);if(m.vwap[i]!=null)vals.push(m.vwap[i])});
  trades.forEach(function(x){if(x.pe)vals.push(x.pe);if(x.px&&x.t)vals.push(x.px)});
  var lo=Math.min.apply(null,vals),hi=Math.max.apply(null,vals),pad=(hi-lo)*.08||1;lo-=pad;hi+=pad;
  function X(t){return pl+(t-from)/(to-from)*(W-pl-pr)}function Y(v){return pt+(hi-v)/(hi-lo)*(H-pt-pb)}
  var s=svg("svg",{viewBox:"0 0 "+W+" "+H,preserveAspectRatio:"none"},box);
  for(var g=1;g<4;g++)svg("line",{x1:pl,x2:W-pr,y1:pt+g*(H-pt-pb)/4,y2:pt+g*(H-pt-pb)/4,stroke:"rgba(160,170,255,.14)"},s);
  if(o.axis){var h0=Math.ceil((from-offsetET*0)/3600)*3600;for(var hh=Math.ceil(from/3600)*3600;hh<=to;hh+=3600){var xx=X(hh);
    svg("line",{x1:xx,x2:xx,y1:pt,y2:H-pb,stroke:"rgba(160,170,255,.14)"},s);var tx=svg("text",{x:xx,y:H-6,fill:"#bfc6f5","font-size":11,"text-anchor":"middle","font-weight":700},s);tx.textContent=hm12(hh)}}
  function line(arr,color,width,dash){var d="";idx.forEach(function(i){var v=arr[i];if(v==null)return;v=Math.max(lo,Math.min(hi,v));d+=(d?"L":"M")+X(tAt(i)).toFixed(1)+" "+Y(v).toFixed(1)});
    if(d)svg("path",{d:d,stroke:color,"stroke-width":width,fill:"none","stroke-dasharray":dash||"","stroke-linejoin":"round"},s);return d}
  var up=m.c[n-1]>=(m.prev||m.c[0]),pc=up?"#3dff92":"#ff4d6d";
  var dp=line(m.c,pc,o.thin?1.6:2.2);
  if(dp&&!o.thin)svg("path",{d:dp+"L"+X(tAt(idx[idx.length-1])).toFixed(1)+" "+(H-pb)+"L"+X(tAt(idx[0])).toFixed(1)+" "+(H-pb)+"Z",fill:pc,opacity:.07},s);
  line(m.vwap,"#ffad33",o.thin?1.2:2);line(m.ema,"#c9b8ff",o.thin?1:1.6,"5 4");
  trades.forEach(function(x){var c=colorOf(x.w);
    if(x.pe!=null&&x.o>=from-60){var ex=X(x.o),ey=Y(x.pe),sz=o.thin?4:6;
      svg("path",{d:x.s>0?("M"+ex+" "+(ey-sz)+"L"+(ex+sz)+" "+(ey+sz*.8)+"L"+(ex-sz)+" "+(ey+sz*.8)+"Z"):("M"+ex+" "+(ey+sz)+"L"+(ex+sz)+" "+(ey-sz*.8)+"L"+(ex-sz)+" "+(ey-sz*.8)+"Z"),
        fill:c,stroke:"#0b0830","stroke-width":1.2},s)}
    if(x.t&&x.px!=null){var qx=X(x.t),qy=Y(x.px),pcol=x.pnl>=0?"#3dff92":"#ff4d6d";svg("circle",{cx:qx,cy:qy,r:o.thin?2.5:4,fill:pcol},s);
      if(o.labels){var lab=usd(x.pnl),lw=lab.length*7.4+12,ly=x.pnl>=0?qy-24:qy+8;
        svg("rect",{x:qx-lw/2,y:ly,width:lw,height:17,rx:5,fill:"rgba(6,18,20,.9)",stroke:pcol,"stroke-width":1.5},s);
        var lt=svg("text",{x:qx,y:ly+12.5,fill:pcol,"font-size":12,"font-weight":900,"text-anchor":"middle"},s);lt.textContent=lab}}});
  if(o.axis||o.tag){var lv=m.c[idx[idx.length-1]],ty=Y(lv);svg("rect",{x:W-pr+3,y:ty-9,width:pr-6,height:18,rx:3,fill:"#f1f3ff"},s);
    var tt2=svg("text",{x:W-pr+3+(pr-6)/2,y:ty+4.5,fill:"#120d4a","font-size":11,"font-weight":900,"text-anchor":"middle"},s);tt2.textContent=px(lv)}
  return box;
}
App.marketSvg=marketSvg;

// ---------- inside the tower ----------
function panel(area,title){var p=el("div","panel p-"+area);if(title)p.appendChild(el("h4",null,title));return p}
function panelMini(){
  var p=el("div","p-mini");(markets&&markets.markets||[]).forEach(function(m){var c=el("div","mini");var t=el("div","t");
    t.appendChild(el("span",null,m.label));t.appendChild(el("span",cls(m.chg),px(m.price)+" "+(m.chg>=0?"+":"")+m.chg.toFixed(2)+"%"));c.appendChild(t);
    var ch=marketSvg(m,{w:220,h:46,window:400,thin:true});c.appendChild(ch);c.onclick=function(){App.openChart(m.id)};p.appendChild(c)});
  return p;
}
function scanLine(t){
  var r=t.reading||{},side=r.signal||r.ready_side||0;
  if(r.atr==null)return"warming up indicators";
  var lvl=t.strategy==="orb"?"Range break":t.strategy==="f369"?"369 reversal":(r.level_name||"Level")+" cross";
  return lvl+" "+(side?(side>0?"▲ ":"▼ ")+word(t,side):"· no side yet")+(r.dist_atr!=null?" · "+Math.abs(r.dist_atr).toFixed(2)+" ATR away":"");
}
function thoughtsList(list){
  var ul=el("ul","thoughts");(list||[]).slice(-10).reverse().forEach(function(x){var li=el("li",x.kind||"");
    li.appendChild(el("time",null,etHM(x.t)));li.appendChild(el("span",null,x.text));ul.appendChild(li)});
  if(!ul.children.length)ul.appendChild(el("li","mut","nothing yet"));return ul;
}
function panelScan(t){
  var p=panel("scan","SIGNAL SCANNER"),r=t.reading||{};p.appendChild(el("div","scanline",scanLine(t)));
  var ch=Math.round((r.charge||0)*100),bar=el("div","charge"+(ch>=75?" hot":"")),f=el("i");f.style.width=ch+"%";
  bar.appendChild(f);bar.appendChild(el("span",null,ch+"% CHARGED"));p.appendChild(bar);
  p.appendChild(el("h4",null,"THOUGHTS"));p.appendChild(thoughtsList(t.thoughts));return p;
}
function panelChart(t){
  var p=panel("chart"),m=findMarket(t.market);var head=el("div","chead");
  head.appendChild(el("h4",null,(t.market_label||t.market||"")+" · 1-MIN · "+(m?etHM(m.t0+m.c.length*60):"--:--")));
  var lg=el("span","legend");lg.appendChild(el("span","lv","━ VWAP"));lg.appendChild(el("span","le","╌ EMA50"));head.appendChild(lg);p.appendChild(head);
  p.appendChild(m?marketSvg(m,{w:560,h:250,window:90,only:t.kind==="robot"?t.id:null,tag:true,labels:true,fit:"room"}):el("div","chart mut","Loading the chart..."));
  var pos=t.position,txt,cl="";
  if(pos&&pos.pnl!=null){txt=(pos.test?"TEST · ":"")+(pos.pnl>=0?"WINNING ":"LOSING ")+usd(pos.pnl);cl=cls(pos.pnl)}
  else if(t.status==="clocked_out"){txt="CLOCKED OUT ✓";cl="pos"}else txt=(STATUS[t.status]||"WATCHING");
  p.appendChild(el("div","status-big "+cl,txt));return p;
}
function tradeLi(t,h,test){var li=el("li"),q=h.qty!=null?h.qty+" ":"";
  li.appendChild(el("span",null,etHM(h.opened)+" "+(test?"TEST ":"")+(h.side>0?"▲ ":"▼ ")+q+(t.market_label||"")+" "+(h.pnl>0&&(h.why==="tp"||h.why==="lock")?"🔒 profit locked":EXIT_UI[h.why]||h.why)));
  li.appendChild(el("span","num "+cls(h.pnl),usd(h.pnl)));if(h.desc)li.appendChild(el("span","desc",h.desc));return li}
function panelEarn(t){
  var date=data.city?data.city.market.date:"",p=panel("earn","EARNED · "+dayLabel(date).toUpperCase());
  p.appendChild(el("div","big num "+cls(t.pnl),usd(t.pnl)));
  var n=t.trades||0;p.appendChild(el("div","sub",n+" trade"+(n===1?"":"s")+" · "+(t.wins||0)+" win"+(t.wins===1?"":"s")+" · "+(n?Math.round(t.wins/n*100):0)+"% win rate"+(t.goal?" · goal "+usd(t.goal).replace("+",""):"")));
  p.appendChild(el("h4",null,"LAST TRADES"));var ul=el("ul","last");
  (t.history||[]).slice().reverse().forEach(function(h){ul.appendChild(tradeLi(t,h))});
  if(t.position&&!t.position.test){var q=t.position,li=el("li");li.appendChild(el("span",null,etHM(q.opened)+" "+(q.side>0?"▲ ":"▼ ")+(q.qty||q.lot||"")+" "+(t.market_label||"")+" · open"+(q.lock||q.floor!=null?" 🔒":"")));
    li.appendChild(el("span","num "+cls(q.pnl),usd(q.pnl)));if(q.why_in)li.appendChild(el("span","desc","in: "+q.why_in));ul.insertBefore(li,ul.firstChild)}
  if(!ul.children.length)ul.appendChild(el("li","mut","no real trades yet today"));p.appendChild(ul);
  var tt=t.test||{},tp=t.position&&t.position.test?t.position:null;
  if(tt.trades||tp){p.appendChild(el("h4",null,"TEST TRADES · SIMULATION"));
    p.appendChild(el("div","testnote","Not sent to the broker. Not on the account. Not in EARNED. "+(tt.trades||0)+" test trade"+(tt.trades===1?"":"s")+" · "+usd(tt.pnl)));
    var ut=el("ul","last");(tt.history||[]).slice().reverse().forEach(function(h){ut.appendChild(tradeLi(t,h,true))});
    if(tp){var li=el("li");li.appendChild(el("span",null,etHM(tp.opened)+" TEST "+(tp.side>0?"▲ ":"▼ ")+(tp.qty||tp.lot||"")+" "+(t.market_label||"")+" · open"));
      li.appendChild(el("span","num "+cls(tp.pnl),usd(tp.pnl)));ut.insertBefore(li,ut.firstChild)}
    p.appendChild(ut)}
  var bt=el("div","btns"),pb=el("button","btn"+(t.paused?"":" warn"),t.paused?"Resume":"Pause (no new trades)");
  pb.onclick=function(){pb.disabled=true;post("api/city/pause",{id:t.id,paused:!t.paused}).then(function(r){toast(r.message||"OK")}).then(function(){pb.disabled=false})};
  bt.appendChild(pb);p.appendChild(bt);
  var m=t.mode==="live"?(t.broker==="options"?"ALPACA PAPER · REAL ORDERS":"MT5 DEMO · REAL ORDERS"):
    t.mode==="disabled"?"DISABLED · MT5 DEMO ONLY":"TEST MODE (SIMULATION, NO ORDERS)";
  p.appendChild(el("div","mut",m+" · "+(t.strategy_short||"")+" on "+(t.market_label||"")));
  if(t.mode_reason)p.appendChild(el("div","mut",t.mode_reason));
  return p;
}
function panelAI(t){
  var p=panel("scan",t.kind==="ai"?"AI MODEL (H1)":"TELEGRAM COPY"),a=t.ai||t.tg||{};
  p.appendChild(el("div","scanline",cardLine(t)));if(a.status_text)p.appendChild(el("div","mut",a.status_text));
  var s=a.last_signal;if(s){p.appendChild(el("h4",null,"LAST SIGNAL"));p.appendChild(el("div","scanline",(s.side==="BUY"?"▲ ":s.side==="SELL"?"▼ ":"")+(s.side||"")+" · confidence "+Math.round((s.confidence||0)*100)+"% (needs "+Math.round((s.threshold||0)*100)+"%)"));
    p.appendChild(el("div","mut","candle "+(s.bar||"")+" · "+(s.traded?"traded":"no trade")))}
  p.appendChild(el("h4",null,"THOUGHTS"));p.appendChild(thoughtsList(a.events||[]));return p;
}
function panelPositions(t){
  var a=t.ai||t.tg||{},p=panel("earn","OPEN POSITIONS");p.appendChild(el("div","big num "+cls(t.pnl),usd(t.pnl)));var ul=el("ul","last");
  (a.positions||[]).forEach(function(q){var li=el("li");li.appendChild(el("span",null,(q.side==="BUY"?"▲ ":"▼ ")+q.volume+" "+q.symbol+" @ "+q.price_open));
    li.appendChild(el("span","num "+cls(q.profit),usd(q.profit)));ul.appendChild(li)});
  if(!ul.children.length)ul.appendChild(el("li","mut","no open positions"));p.appendChild(ul);
  if(a.equity!=null)p.appendChild(el("div","mut","account "+(a.login||"")+" · equity $"+Math.round(a.equity).toLocaleString("en-US")));return p;
}
function heatColor(v,mx){if(!v)return"rgba(255,255,255,.07)";var a=Math.min(1,Math.abs(v)/(mx||1));return v>0?"rgba(40,200,90,"+(.35+.6*a)+")":"rgba(200,30,60,"+(.35+.6*a)+")"}
function panelHeat(t,ts){
  var p=panel("heat","WORKER HEATMAP"),g=el("div","heatgrid"),ws=ts.filter(function(x){return x.kind==="robot"}).sort(function(a,b){return(b.pnl||0)-(a.pnl||0)});
  var mx=Math.max.apply(null,ws.map(function(w){return Math.abs(w.pnl||0)}).concat([1]));
  ws.forEach(function(w){var d=el("div");d.style.background=heatColor(w.pnl,mx);d.appendChild(el("div",null,w.name));d.appendChild(el("div",null,usd(w.pnl)));
    d.onclick=function(){App.select(w.id)};g.appendChild(d)});p.appendChild(g);return p;
}
function panelLead(t,ts){
  var p=panel("lead","🏆 LEADERBOARD"),ul=el("ul","lead");
  ts.filter(function(x){return x.kind==="robot"}).sort(function(a,b){return(b.pnl||0)-(a.pnl||0)}).slice(0,8).forEach(function(w,i){
    var li=el("li",w.id===t.id?"me":"",(i+1)+". "+w.name);li.style.color=w.color;li.onclick=function(){App.select(w.id)};ul.appendChild(li)});
  p.appendChild(ul);return p;
}
function panelMarket(){
  var p=panel("mkt"),m=data.city&&data.city.market,now=nowS();if(!m)return p;
  var st=m.state==="open"?["● MARKET OPEN","pos"]:m.state==="pre"?["● PRE-MARKET","mut"]:["● MARKET CLOSED","neg"];
  p.appendChild(el("div","mkt-state "+st[1],st[0]));
  p.appendChild(el("div","sub",m.state==="open"?etHM(now)+" ET · "+dur(m.close_ts-now)+" to close":m.state==="pre"?"opens in "+dur(m.open_ts-now):
    "opens "+dayLabelTs(m.next_open_ts)+" "+etHM(m.next_open_ts)+" ET"));return p;
}
function renderRoom(t,ts){
  if(!t){App.select(null);return}
  var room=$("#room");room.classList.add("open");document.body.classList.add("inroom");room.style.setProperty("--c",t.color);
  $("#roomTitle").textContent=t.name;$("#roomStatus").textContent=cardLine(t);
  var b=$("#roomBody"),top=b.scrollTop;b.textContent="";
  b.appendChild(panelMini());
  if(t.kind==="robot"){b.appendChild(panelScan(t));b.appendChild(panelChart(t));b.appendChild(panelEarn(t))}
  else{b.appendChild(panelAI(t));b.appendChild(panelChart(t));b.appendChild(panelPositions(t))}
  b.appendChild(panelHeat(t,ts));b.appendChild(panelLead(t,ts));b.appendChild(panelMarket());b.scrollTop=top;
  if(view3d)view3d.room(t);fitCharts();
}

// ---------- large chart ----------
App.openChart=function(id){chartId=id;openModal("chartModal")};
function renderChartModal(){
  var b=$("#chartBody"),m=findMarket(chartId);b.textContent="";if(!m){b.appendChild(el("p","mut","Chart data is loading..."));return}
  var h=el("div","ctitle"),tl=el("b",null,m.label+" ");h.appendChild(tl);
  h.appendChild(document.createTextNode(dayLabel(markets.date)+" · "+etHM(m.t0+m.c.length*60)+" · "+px(m.price)+" "));
  h.appendChild(el("span",cls(m.chg),(m.chg>=0?"+":"")+m.chg.toFixed(2)+"%"));h.appendChild(document.createTextNode(" · "+m.trades.length+" trades"));
  b.appendChild(h);b.appendChild(marketSvg(m,{w:1040,h:420,full:true,axis:true,labels:true,fit:"modal"}));
  var lg=el("div","legend");lg.appendChild(el("span","pos","━ price"));lg.appendChild(el("span","lv","━ VWAP"));lg.appendChild(el("span","le","╌ EMA50"));
  lg.appendChild(el("span","mut","   ▲▼ entries in the robot's color · dots = exits"));b.appendChild(lg);fitCharts();
}

// ---------- 2D ----------
function render2d(ts){
  var g=$("#grid2d");g.textContent="";ts.forEach(function(t){var c=el("div","tcard");c.style.setProperty("--c",t.color);
    c.appendChild(el("b",null,t.name));c.appendChild(el("div","mut",cardLine(t)+(t.market_label?" · "+t.market_label:"")));
    c.appendChild(el("div","num "+cls(t.pnl),"earned "+(t.pnl==null?"-":usd(t.pnl))));
    if(t.reading){var m=el("div","meter"),i=el("i");i.style.width=((t.reading.charge||0)*100).toFixed(0)+"%";m.appendChild(i);c.appendChild(m)}
    c.onclick=function(){App.select(t.id)};g.appendChild(c)});
}

// ---------- the payroll (summary of the day) ----------
var recapShown=null;
function maybeAutoRecap(c){
  if(!c||!c.market)return;var key=c.market.date;
  if(c.market.state==="after"&&c.totals.trades>0&&recapShown!==key){var seen="";try{seen=localStorage.getItem("cityRecap")||""}catch(e){}
    if(seen!==key){try{localStorage.setItem("cityRecap",key)}catch(e){}openModal("recap")}recapShown=key}
}
function nameLines(s,m){  // the robot's name under the bar: on one line if it fits, otherwise on two
  if(s.length<=m)return[s];var i=s.indexOf(" "),parts=i>0?[s.slice(0,i),s.slice(i+1)]:[s];
  return parts.map(function(p){return p.length>m?p.slice(0,Math.max(1,m-1))+"…":p})}
function barsSvg(ws,px){
  // we draw in the box's real pixels (1:1), so that the text does not shrink on a phone
  var box=el("div","bars"),W=Math.max(260,Math.min(1000,Math.round(px||640))),n=Math.max(1,ws.length),bw=W/n,
    fv=Math.max(9,Math.min(13,bw/3.4)),fn=Math.max(8,Math.min(11,bw/4.2)),maxc=Math.max(3,Math.floor(bw*.92/(fn*.66))),
    lines=ws.map(function(w){return nameLines(w.name,maxc)}),rows=Math.max.apply(null,lines.map(function(l){return l.length}).concat([1])),
    nh=rows*(fn+2)+3,base=158,H=206+nh,mx=Math.max.apply(null,ws.map(function(w){return Math.abs(w.pnl)}).concat([1]));
  var s=svg("svg",{viewBox:"0 0 "+W+" "+H,role:"img","aria-label":"Earnings per robot"},box);
  svg("line",{x1:0,x2:W,y1:base,y2:base,stroke:"rgba(200,210,255,.35)"},s);
  ws.forEach(function(w,i){var h=Math.abs(w.pnl)/mx*(w.pnl>=0?base-26:H-nh-20-base),x=i*bw+bw*.14,wd=bw*.72;
    svg("rect",{x:x,y:w.pnl>=0?base-h:base,width:wd,height:Math.max(2,h),rx:3,fill:col(w.color),opacity:.9},s);
    var v=svg("text",{x:x+wd/2,y:w.pnl>=0?base-h-6:base+h+fv+1,fill:w.pnl>=0?"#3dff92":"#ff4d6d","font-size":fv,"font-weight":900,"text-anchor":"middle"},s);v.textContent=kfmt(w.pnl);
    lines[i].forEach(function(t,k){var nm=svg("text",{x:x+wd/2,y:H-nh+fn+k*(fn+2),fill:"#cfd4fb","font-size":fn,"font-weight":800,"text-anchor":"middle"},s);nm.textContent=t})});
  return box;
}
function renderRecap(){
  var c=data&&data.city,b=$("#recapBody");b.textContent="";if(!c)return;var t=c.totals,ws=(c.workers||[]).slice();
  b.appendChild(el("div","rdate",dayLabel(c.market.date).toUpperCase()));
  b.appendChild(el("div","rtotal num "+cls(t.pnl),usd(t.pnl)));
  b.appendChild(el("div","rsub",ws.length+" workers · one trading day"));
  var cs=getComputedStyle(b),px=b.clientWidth-parseFloat(cs.paddingLeft||0)-parseFloat(cs.paddingRight||0);
  b.appendChild(barsSvg(ws,px));
  var best=ws.slice().sort(function(a,x){return x.pnl-a.pnl})[0];
  if(best&&best.pnl>0){var tw=el("div","topw","TOP WORKER: ");var bn=el("span",null,best.name+" "+usd(best.pnl));bn.style.color=best.color;tw.appendChild(bn);b.appendChild(tw)}
  var top=el("div","recap-top");
  [["Trades",t.trades],["Win rate",t.trades?Math.round(t.wins/t.trades*100)+"%":"-"],["Clocked out",t.clocked_out+" robots"],["Goal",usd(t.goal).replace("+","")]].forEach(function(x){
    var d=el("div",null,x[0]);d.appendChild(el("b","num",String(x[1])));top.appendChild(d)});b.appendChild(top);
  var bt=el("div","btns");bt.style.justifyContent="center";var rp=el("button","btn","▶ Replay the day"),cl=el("button","btn","Close");
  rp.onclick=function(){App.replay()};cl.onclick=function(){$("#recap").classList.remove("open")};bt.appendChild(rp);bt.appendChild(cl);b.appendChild(bt);
  var tb=el("table","trades");ws.sort(function(a,x){return x.pnl-a.pnl}).forEach(function(w){var tr=el("tr");tr.appendChild(el("td",null,w.name));
    tr.appendChild(el("td","mut",w.trades+" trades · "+(STATUS[w.status]||"")));tr.appendChild(el("td","num "+cls(w.pnl),usd(w.pnl)));tb.appendChild(tr)});b.appendChild(tb);
  var days=(c.days||[]).slice(-20);if(days.length>1){b.appendChild(el("h3",null,"Last days"));var box=el("div","days"),W=560,H=110;
    var s=svg("svg",{viewBox:"0 0 "+W+" "+H,preserveAspectRatio:"none"},box),mx=Math.max.apply(null,days.map(function(d){return Math.abs(d.pnl)}).concat([1]));
    var bw=W/days.length;svg("line",{x1:0,x2:W,y1:H/2,y2:H/2,stroke:"rgba(255,255,255,.18)"},s);
    days.forEach(function(d,i){var h=Math.abs(d.pnl)/mx*(H/2-8);svg("rect",{x:i*bw+3,width:bw-6,y:d.pnl>=0?H/2-h:H/2,height:Math.max(1,h),rx:3,fill:d.pnl>=0?"#3dff92":"#ff4d6d",opacity:.85},s)});
    b.appendChild(box)}
}
App.openRecap=function(){openModal("recap")};
// 4 Dec: every real trade, described; the test ones (simulation) in a separate window, outside the result
function journalRow(tm,w,text,pnl,tag){var r=el("div","jrow");r.appendChild(el("time",null,tm));var d=el("div","d");
  var nm=el("b",null,(tag?tag+" ":"")+(w?w.name:""));if(w&&w.color)nm.style.color=w.color;d.appendChild(nm);d.appendChild(document.createTextNode(text));r.appendChild(d);
  r.appendChild(el("div","p num "+cls(pnl),pnl==null?"":usd(pnl)));return r}
function renderTrades(){
  var d=data,c=d&&d.city,b=$("#tradesBody");b.textContent="";if(!c)return;var ws=c.workers||[],rows=[];
  b.appendChild(el("h3",null,"REAL TRADES · "+dayLabel(c.market.date).toUpperCase()));
  var m=c.brokers&&c.brokers.mt5;b.appendChild(el("div","rsub","Real orders: MT5 demo"+(m&&m.login?" "+m.login:"")+" only. Alpaca paper is disabled."));
  b.appendChild(el("div","rtotal num "+cls(c.totals.pnl),usd(c.totals.pnl)));
  b.appendChild(el("div","rsub",c.totals.trades+" robot trade"+(c.totals.trades===1?"":"s")+" · "+c.totals.wins+" win"+(c.totals.wins===1?"":"s")));
  ws.forEach(function(w){(w.history||[]).forEach(function(h){rows.push({t:h.t,w:w,text:h.desc||((h.side>0?"BUY ":"SELL ")+(h.qty||"")+" "+(w.market_label||"")),pnl:h.pnl})});
    var p=w.position;if(p&&!p.test&&p.state!=="pending")rows.push({t:p.opened,w:w,text:"OPEN "+(p.side>0?"BUY ":"SELL ")+(p.qty||p.lot||"")+" "+(w.market_label||"")+" @ "+px(p.entry)+(p.why_in?" · in: "+p.why_in:""),pnl:p.pnl})});
  var y=d.you||{},yt=y.today;if(yt&&yt.trades)b.appendChild(el("div","rsub","Your own trades: "+usd(yt.pnl)+" · "+yt.trades+" trade"+(yt.trades===1?"":"s")+" by hand, not in the result above"));
  (y.rows||[]).forEach(function(q){if(q.today)rows.push({t:q.closed,w:{name:"YOU",color:"#facc15"},text:q.side+" "+q.volume+" "+q.symbol+" @ "+px(q.price_open)+" → "+px(q.price_close)+" · by hand",pnl:q.pnl})});
  [["AI GOLD BOT",d.ai],["TELEGRAM COPY",d.telegram],["YOU",d.you]].forEach(function(x){((x[1]&&x[1].positions)||[]).forEach(function(q){
    rows.push({t:0,w:{name:x[0]},text:"OPEN "+q.side+" "+q.volume+" "+q.symbol+" @ "+q.price_open+" · MT5 demo",pnl:q.profit})})});
  rows.sort(function(a,x){return x.t-a.t});
  if(!rows.length)b.appendChild(el("div","mut","No real trades yet today."));
  rows.forEach(function(r){b.appendChild(journalRow(r.t?etHM(r.t)+" ET":"now",r.w,r.text,r.pnl))});
}
function renderTest(){
  var c=data&&data.city,b=$("#testBody");b.textContent="";if(!c)return;var ws=c.workers||[],tt=c.test_totals||{pnl:0,trades:0,wins:0},rows=[];
  b.appendChild(el("h3",null,"TEST TRADES · SIMULATION"));
  b.appendChild(el("div","testnote","Historical simulations were never sent to a broker. Active mode uses the MT5 demo account; it waits when live demo orders are unavailable."));
  b.appendChild(el("div","rtotal num "+cls(tt.pnl),usd(tt.pnl)));
  b.appendChild(el("div","rsub",tt.trades+" test trade"+(tt.trades===1?"":"s")+" · "+(tt.wins||0)+" win"+(tt.wins===1?"":"s")+(tt.open?" · "+tt.open+" open":"")));
  ws.filter(function(w){return w.mode!=="live"}).forEach(function(w){b.appendChild(el("div","mut",w.name+": "+(w.mode==="disabled"?"disabled":"test mode")+(w.mode_reason?" · "+w.mode_reason:"")))});
  ws.forEach(function(w){((w.test&&w.test.history)||[]).forEach(function(h){rows.push({t:h.t,w:w,text:h.desc||"",pnl:h.pnl})});
    var p=w.position;if(p&&p.test)rows.push({t:p.opened,w:w,text:"OPEN "+(p.side>0?"BUY ":"SELL ")+(p.qty||p.lot||"")+" "+(w.market_label||"")+" @ "+px(p.entry),pnl:p.pnl})});
  rows.sort(function(a,x){return x.t-a.t});
  if(!rows.length)b.appendChild(el("div","mut","No test trades today. The bot waits for the MT5 demo connection and does not simulate."));
  rows.forEach(function(r){b.appendChild(journalRow(etHM(r.t)+" ET",r.w,r.text,r.pnl,"TEST"))});
}
App.replay=function(){
  var ts=towers(data).filter(function(t){return t.kind==="robot"}),seq=[];
  ts.forEach(function(t){(t.history||[]).forEach(function(h){seq.push({t:h.opened,fx:{type:"fire",id:t.id,side:h.side}});
    seq.push({t:h.t,fx:{type:"close",id:t.id,pnl:h.pnl,why:h.why,side:h.side}})});
    if(t.position&&t.position.opened)seq.push({t:t.position.opened,fx:{type:"fire",id:t.id,side:t.position.side}})});
  seq.sort(function(a,b){return a.t-b.t});$("#recap").classList.remove("open");
  if(!seq.length){toast("No trades to replay yet.");return}
  App.select(null);var i=0,badge=$("#replayBadge");badge.style.display="block";clearInterval(replayTimer);
  replayTimer=setInterval(function(){if(i>=seq.length){clearInterval(replayTimer);badge.style.display="none";return}
    var s=seq[i++];badge.textContent="REPLAY · "+dayLabel(data.city.market.date).toUpperCase()+" "+etHM(s.t)+" ET";if(view3d)view3d.fx([s.fx])},900);
};

function openModal(id){$("#"+id).classList.add("open");if(id==="recap")renderRecap();if(id==="chartModal")renderChartModal();
  if(id==="tradesWin")renderTrades();if(id==="testWin")renderTest()}
document.querySelectorAll(".modal").forEach(function(m){m.addEventListener("click",function(e){if(e.target===m||e.target.hasAttribute("data-close"))m.classList.remove("open")})});
$("#recapBtn").onclick=function(){openModal("recap")};
$("#tradesBtn").onclick=$("#you").onclick=function(){openModal("tradesWin")};
$("#testBtn").onclick=function(){openModal("testWin")};
$("#boardBtn").onclick=function(){$("#board").classList.toggle("open")};
$("#toCity").onclick=function(){App.select(null)};
$("#camSide").onclick=function(){setCam("side")};$("#camWide").onclick=function(){setCam("wide")};
function setCam(c){$("#camSide").classList.toggle("on",c==="side");$("#camWide").classList.toggle("on",c==="wide");if(view3d)view3d.roomCam(c)}
$("#flatBtn").onclick=function(){var f=document.body.classList.toggle("flat");$("#flatBtn").textContent=f?"3D":"2D";try{localStorage.setItem("cityFlat",f?"1":"")}catch(e){}if(data)render();if(view3d)view3d.resize()};
document.addEventListener("keydown",function(e){if(e.key==="Escape"){var open=document.querySelectorAll(".modal.open");if(open.length)open.forEach(function(m){m.classList.remove("open")});else App.select(null)}});
function post(url,body){return fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}).then(function(r){return r.json()}).catch(function(){return{ok:false,message:"No connection to the PC."}})}
$("#kSave").onclick=function(){var b=$("#kSave"),m=$("#kMsg");b.disabled=true;m.textContent="@[Checking the keys with Alpaca...]";
  post("api/alpaca-keys",{key_id:$("#kid").value.trim(),secret:$("#ksec").value.trim()}).then(function(r){m.textContent=r.message||"";b.disabled=false;
    if(r.ok){$("#ksec").value="";setTimeout(function(){$("#keys").classList.remove("open")},1800)}})};

App.usd=usd;App.etHM=etHM;App.hm12=hm12;App.dayLabel=dayLabel;App.px=px;App.colorOf=colorOf;
new ResizeObserver(function(){document.documentElement.style.setProperty("--hud",$("#top").offsetHeight+"px")}).observe($("#top"));
App.select=function(id){
  var wasIn=$("#room").classList.contains("open");selected=id;
  if(!id){$("#room").classList.remove("open");document.body.classList.remove("inroom");if(view3d)view3d.room(null)}
  else if(window.matchMedia("(max-width:760px)").matches)$("#board").classList.remove("open");
  if(view3d)view3d.select(id);
  // the camera flies to the tower and only then we go inside (in 2D and from room to room: right away)
  roomAt=id&&view3d&&!wasIn&&!document.body.classList.contains("flat")?Date.now()+750:0;
  if(roomAt)setTimeout(function(){if(data)render()},780);if(data)render();
};
App.attach3D=function(v){view3d=v;if(data)v.update(towers(data),data,markets)};
App.noWebGL=function(){document.body.classList.add("flat");$("#flatBtn").style.display="none";if(data)render2d(towers(data));
  toast("3D is not supported here: showing the robots as cards.")};
try{if(localStorage.getItem("cityFlat"))document.body.classList.add("flat"),$("#flatBtn").textContent="3D"}catch(e){}
setInterval(tickClocks,1000);tickClocks();poll();
})();
</script>
<script type="module" nonce="__NONCE__">
import * as THREE from "./three.module.min.js";
const app = window.CityApp;
const canvas = document.getElementById("scene");
let renderer;
try {
  renderer = new THREE.WebGLRenderer({canvas, antialias: true, powerPreference: "high-performance"});
} catch (e) { app.noWebGL(String(e)); throw e; }
// Lost WebGL (the video card restarts, a driver, a window hidden for long): the city was left with only a
// blue background. The page reloads by itself after 3 s and shows everything again.
canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); setTimeout(() => location.reload(), 3000); });
const mobile = matchMedia("(max-width: 760px)").matches;
renderer.setPixelRatio(Math.min(devicePixelRatio || 1, mobile ? 1.5 : 2));
const labelsBox = document.getElementById("labels");

// ---------- helpers ----------
function canvasTex(w, h, draw) {
  const c = document.createElement("canvas"); c.width = w; c.height = h; draw(c.getContext("2d"), w, h, c);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t;
}
const HALO = canvasTex(128, 128, (g) => { const r = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  r.addColorStop(0, "rgba(255,255,255,1)"); r.addColorStop(.25, "rgba(255,255,255,.55)"); r.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = r; g.fillRect(0, 0, 128, 128); });
function halo(color, size, opacity = .8) {
  const s = new THREE.Sprite(new THREE.SpriteMaterial({map: HALO, color, transparent: true, opacity, blending: THREE.AdditiveBlending,
    depthWrite: false})); s.scale.set(size, size, 1); return s;
}
const solid = (color, opacity = 1) => new THREE.MeshBasicMaterial({color, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide});
const add = (color, opacity = 1) => new THREE.MeshBasicMaterial({color, transparent: true, opacity, blending: THREE.AdditiveBlending,
  depthWrite: false, side: THREE.DoubleSide});
function windowsTexture(seed, cols = 6, rows = 12) {
  let s = seed || 1; const rnd = () => (s = (s * 16807) % 2147483647) / 2147483647;
  const t = canvasTex(64, 128, (g) => { g.fillStyle = "#000"; g.fillRect(0, 0, 64, 128);
    const cw = 64 / cols, rh = 128 / rows;
    for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++) { const on = rnd();
      g.fillStyle = on > .32 ? `rgba(255,255,255,${(.55 + on * .45).toFixed(2)})` : "rgba(170,180,255,.10)";
      g.fillRect(x * cw + cw * .22, y * rh + rh * .25, cw * .5, rh * .5); } });
  t.wrapS = t.wrapT = THREE.RepeatWrapping; return t;
}

// ---------- the scene: the blue night from the clip ----------
const scene = new THREE.Scene();
scene.background = canvasTex(4, 512, (g, w, h) => { const r = g.createLinearGradient(0, 0, 0, h);
  r.addColorStop(0, "#0f0866"); r.addColorStop(.45, "#2219c4"); r.addColorStop(.7, "#3a30ee"); r.addColorStop(1, "#2a22d8");
  g.fillStyle = r; g.fillRect(0, 0, w, h); });
scene.fog = new THREE.Fog(0x2d25de, 80, 300);
const camera = new THREE.PerspectiveCamera(46, 1, .1, 900);
scene.add(new THREE.HemisphereLight(0xc0c8ff, 0x2a1c96, 1.7));
const sun = new THREE.DirectionalLight(0xffffff, .55); sun.position.set(30, 60, 25); scene.add(sun);
const ground = new THREE.Mesh(new THREE.PlaneGeometry(1000, 1000), new THREE.MeshStandardMaterial({color: 0x1f19c9, emissive: 0x120d86, roughness: 1}));
ground.rotation.x = -Math.PI / 2; scene.add(ground);
const grid = new THREE.GridHelper(700, 230, 0x9aa5ff, 0x6570ff); grid.material.transparent = true; grid.material.opacity = .26;
grid.position.y = .03; scene.add(grid);

// skyline: boxes with white windows (4 heights, so that the windows are not stretched)
{ let s = 11; const rnd = () => (s = (s * 48271) % 2147483647) / 2147483647;
  const geo = new THREE.BoxGeometry(1, 1, 1).translate(0, .5, 0);
  const N = mobile ? 34 : 70, m = new THREE.Matrix4(), q = new THREE.Quaternion(), p = new THREE.Vector3(), sc = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
  [10, 16, 25, 38].forEach((h, k) => {
    const tex = windowsTexture(5 + k * 7); tex.repeat.set(1, h / 5);
    const mat = new THREE.MeshStandardMaterial({color: 0x0d0a48, emissive: 0xffffff, emissiveMap: tex, emissiveIntensity: .8, roughness: .8});
    const mesh = new THREE.InstancedMesh(geo, mat, N);
    for (let i = 0; i < N; i++) { const a = rnd() * Math.PI * 2, r = 50 + rnd() * 120 + k * 8;
      p.set(Math.cos(a) * r, 0, Math.sin(a) * r); q.setFromAxisAngle(up, rnd() * Math.PI);
      sc.set(3.5 + rnd() * 4, h * (.85 + rnd() * .3), 3.5 + rnd() * 4); m.compose(p, q, sc); mesh.setMatrixAt(i, m); }
    scene.add(mesh); }); }

// the square, the ring road and the elevated track
const PLAT_R = 26;
const plat = new THREE.Mesh(new THREE.CylinderGeometry(PLAT_R, PLAT_R + .6, .6, 96), new THREE.MeshStandardMaterial({color: 0x17128a, emissive: 0x0c0866, roughness: .9}));
plat.position.y = .3; scene.add(plat);
const pg = new THREE.PolarGridHelper(PLAT_R, 16, 7, 96, 0x8f99ff, 0x6a74ff); pg.position.y = .62; pg.material.transparent = true; pg.material.opacity = .22; scene.add(pg);
function flatRing(r, w, color, op, y = .64) { const m = new THREE.Mesh(new THREE.RingGeometry(r - w, r + w, 160), add(color, op));
  m.rotation.x = -Math.PI / 2; m.position.y = y; scene.add(m); return m; }
flatRing(PLAT_R, .14, 0xffffff, .9);
const road = flatRing(21.5, .55, 0x8e98ff, .22); flatRing(21.5, .05, 0xffffff, .75, .65);
const RAIL_R = 30.5;
const rail = new THREE.Mesh(new THREE.TorusGeometry(RAIL_R, .32, 10, 220), new THREE.MeshBasicMaterial({color: 0xf4f6ff}));
rail.rotation.x = Math.PI / 2; rail.position.y = 3.6; scene.add(rail);
const rail2 = new THREE.Mesh(new THREE.TorusGeometry(RAIL_R, .1, 6, 220), add(0xbfc7ff, .7)); rail2.rotation.x = Math.PI / 2; rail2.position.y = 2.3; scene.add(rail2);
{ const posts = new THREE.InstancedMesh(new THREE.CylinderGeometry(.13, .13, 3.6, 6).translate(0, 1.8, 0),
    new THREE.MeshStandardMaterial({color: 0x0d0a40, emissive: 0x1a1580}), 72); const m = new THREE.Matrix4();
  for (let i = 0; i < 72; i++) { const a = i / 72 * Math.PI * 2; m.makeTranslation(Math.cos(a) * RAIL_R, 0, Math.sin(a) * RAIL_R); posts.setMatrixAt(i, m); }
  scene.add(posts); }
const CARS = 16, cars = new THREE.InstancedMesh(new THREE.BoxGeometry(.5, .3, 1.0), new THREE.MeshBasicMaterial({color: 0xffffff}), CARS);
const carState = []; { const cc = new THREE.Color();
  for (let i = 0; i < CARS; i++) { carState.push({a: Math.random() * Math.PI * 2, sp: (i % 2 ? 1 : -1) * (.05 + Math.random() * .05), r: i % 2 ? 21.1 : 21.9});
    cars.setColorAt(i, cc.set(i % 3 ? 0xffffff : 0xff6ad5)); } scene.add(cars); }
const IM = new THREE.Matrix4(), IQ = new THREE.Quaternion(), IP = new THREE.Vector3(), IS = new THREE.Vector3(1, 1, 1), UP = new THREE.Vector3(0, 1, 0);

// particles
const PN = mobile ? 140 : 320, pPos = new Float32Array(PN * 3);
for (let i = 0; i < PN; i++) { const a = Math.random() * 6.283, r = 6 + Math.random() * 60;
  pPos[i * 3] = Math.cos(a) * r; pPos[i * 3 + 1] = Math.random() * 40; pPos[i * 3 + 2] = Math.sin(a) * r; }
const pGeo = new THREE.BufferGeometry(); pGeo.setAttribute("position", new THREE.BufferAttribute(pPos, 3));
scene.add(new THREE.Points(pGeo, new THREE.PointsMaterial({color: 0xdfe6ff, size: .2, transparent: true, opacity: .8,
  blending: THREE.AdditiveBlending, depthWrite: false})));

// ---------- the Vault: a white dome over red and white columns ----------
const vault = new THREE.Group(); vault.scale.setScalar(1.35); scene.add(vault);
const vBase = new THREE.Mesh(new THREE.CylinderGeometry(6.4, 6.8, .5, 64), new THREE.MeshStandardMaterial({color: 0x0b0934, emissive: 0x08062a}));
vBase.position.y = .85; vault.add(vBase);
{ const r = new THREE.Mesh(new THREE.TorusGeometry(6.5, .1, 6, 90), new THREE.MeshBasicMaterial({color: 0xeef1ff})); r.rotation.x = Math.PI / 2; r.position.y = 1.1; vault.add(r);
  const cones = new THREE.InstancedMesh(new THREE.ConeGeometry(.38, 1.0, 8), new THREE.MeshStandardMaterial({color: 0x0a4f73, emissive: 0x23d4ff, emissiveIntensity: .9}), 12);
  const m = new THREE.Matrix4();
  for (let i = 0; i < 12; i++) { const a = i / 12 * Math.PI * 2 + .2; cones.setMatrixAt(i, m.makeTranslation(Math.cos(a) * 5.3, 1.6, Math.sin(a) * 5.3)); }
  vault.add(cones);
  const posts = new THREE.InstancedMesh(new THREE.CylinderGeometry(.06, .06, 1.6, 6), new THREE.MeshBasicMaterial({color: 0x9aa3d8}), 8);
  const bulbs = new THREE.InstancedMesh(new THREE.SphereGeometry(.15, 10, 8), new THREE.MeshBasicMaterial({color: 0xffffff}), 8), lp = [];
  for (let i = 0; i < 8; i++) { const a = i / 8 * Math.PI * 2, x = Math.cos(a) * 4.3, z = Math.sin(a) * 4.3;
    posts.setMatrixAt(i, m.makeTranslation(x, 1.9, z)); bulbs.setMatrixAt(i, m.makeTranslation(x, 2.75, z)); lp.push(x, 2.75, z); }
  vault.add(posts, bulbs);
  const lg = new THREE.BufferGeometry(); lg.setAttribute("position", new THREE.Float32BufferAttribute(lp, 3));
  vault.add(new THREE.Points(lg, new THREE.PointsMaterial({map: HALO, size: 1.6, transparent: true, opacity: .75, blending: THREE.AdditiveBlending, depthWrite: false}))); }
const stripes = canvasTex(256, 64, (g) => { for (let i = 0; i < 16; i++) { g.fillStyle = i % 2 ? "#f6f2ff" : "#c4222f"; g.fillRect(i * 16, 0, 16, 64); } });
const drum = new THREE.Mesh(new THREE.CylinderGeometry(2.8, 2.8, 2.6, 48, 1, true), new THREE.MeshStandardMaterial({color: 0x222222, emissive: 0xffffff,
  emissiveMap: stripes, emissiveIntensity: .85, side: THREE.DoubleSide})); drum.position.y = 2.4; vault.add(drum);
[1.15, 3.7].forEach((y) => { const r = new THREE.Mesh(new THREE.TorusGeometry(2.85, .13, 8, 64), new THREE.MeshBasicMaterial({color: 0xffffff}));
  r.rotation.x = Math.PI / 2; r.position.y = y; vault.add(r); });
const dome = new THREE.Mesh(new THREE.SphereGeometry(2.85, 40, 20, 0, Math.PI * 2, 0, Math.PI / 2), new THREE.MeshBasicMaterial({color: 0xffffff}));
dome.position.y = 3.7; vault.add(dome);
const vHalo = halo(0xffffff, 18, .55); vHalo.position.y = 5; vault.add(vHalo);
const vHalo2 = halo(0xfff6dd, 8, .95); vHalo2.position.y = 5.2; vault.add(vHalo2);
const vLight = new THREE.PointLight(0xffffff, 60, 46, 1.4); vLight.position.y = 7; vault.add(vLight);
const rayTex = canvasTex(32, 256, (g) => { const r = g.createLinearGradient(0, 0, 0, 256); r.addColorStop(0, "rgba(255,255,255,.95)");
  r.addColorStop(1, "rgba(255,255,255,0)"); g.fillStyle = r; g.fillRect(0, 0, 32, 256); });
for (let i = 0; i < 7; i++) { const a = i / 7 * Math.PI * 2 + .3;
  const ray = new THREE.Mesh(new THREE.PlaneGeometry(3.2, 20), new THREE.MeshBasicMaterial({map: rayTex, transparent: true, opacity: .2,
    blending: THREE.AdditiveBlending, depthWrite: false}));
  ray.rotation.x = -Math.PI / 2; ray.rotation.z = -a + Math.PI / 2; ray.position.set(Math.cos(a) * 16, .67, Math.sin(a) * 16); scene.add(ray); }
const VAULT_TOP = new THREE.Vector3(0, 8.6, 0);

// ---------- signs (like "0DTE" in the clip) ----------
function signTex(text, color, border) {
  return canvasTex(512, 200, (g) => { g.fillStyle = "rgba(14,10,40,.92)"; g.fillRect(8, 8, 496, 184);
    g.strokeStyle = border; g.lineWidth = 10; g.strokeRect(10, 10, 492, 180);
    g.font = "900 " + (text.length > 8 ? 70 : 104) + "px 'Segoe UI',system-ui,sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    g.shadowColor = color; g.shadowBlur = 24; g.fillStyle = color; g.fillText(text, 256, 106); g.shadowBlur = 0; g.fillStyle = "#ffffff";
    g.globalAlpha = .55; g.fillText(text, 256, 106); });
}
const billboards = [];
function sign(text, color, border, angle, r, y, w) {
  const grp = new THREE.Group(); grp.position.set(Math.cos(angle) * r, 0, Math.sin(angle) * r); scene.add(grp);
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, w * .39), new THREE.MeshBasicMaterial({map: signTex(text, color, border), transparent: true}));
  mesh.position.y = y; grp.add(mesh);
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(.14, .14, y - w * .19, 6).translate(0, (y - w * .19) / 2, 0), new THREE.MeshStandardMaterial({color: 0x0d0a40}));
  grp.add(pole); billboards.push(grp); return grp;
}
sign("SCALP CITY", "#ff5fd2", "#ff5fd2", -2.2, 58, 19, 22);
sign("0DTE", "#ffffff", "#ff3b4f", 2.55, 34, 12, 7.5);
sign("BUY THE DIP", "#3dff92", "#3dff92", .62, 37, 10, 9);
sign("VWAP", "#ffad33", "#ffad33", -.55, 35, 13, 7);
sign("THETA GANG", "#b9a0ff", "#b9a0ff", 1.75, 38, 11, 9);

// ---------- the screens with the market charts ----------
const screens = new Map(), pickScreens = [];
class Screen {
  constructor(m) {
    this.id = m.id; this.c = document.createElement("canvas"); this.c.width = 768; this.c.height = 432;
    this.tex = new THREE.CanvasTexture(this.c); this.tex.colorSpace = THREE.SRGBColorSpace; this.tex.anisotropy = 4;
    this.g = new THREE.Group(); scene.add(this.g);
    this.mesh = new THREE.Mesh(new THREE.PlaneGeometry(15, 8.44), new THREE.MeshBasicMaterial({map: this.tex, transparent: true, opacity: .96}));
    this.mesh.position.y = 10.5; this.mesh.userData.screen = this.id; this.g.add(this.mesh); pickScreens.push(this.mesh);
    const pm = new THREE.MeshStandardMaterial({color: 0x0d0a40, emissive: 0x15107a});
    [-5.5, 5.5].forEach((x) => { const p = new THREE.Mesh(new THREE.CylinderGeometry(.16, .16, 6.3, 6).translate(0, 3.15, 0), pm); p.position.x = x; this.g.add(p); });
    const fr = new THREE.Mesh(new THREE.PlaneGeometry(15.5, 8.9), add(0x6f7cff, .35)); fr.position.set(0, 10.5, -.05); this.g.add(fr);
    this.tag = document.createElement("div"); this.tag.className = "mk"; this.tag.innerHTML = "<b></b><span></span>"; labelsBox.appendChild(this.tag);
    billboards.push(this.g); this.key = "";
  }
  draw(m) {
    const key = m.c.length + ":" + m.price + ":" + (m.trades || []).length + ":" + (m.trades || []).map((x) => x.pnl).join(",");
    this.tag.querySelector("b").textContent = m.label; const sp = this.tag.querySelector("span");
    sp.textContent = app.px(m.price) + " " + (m.chg >= 0 ? "+" : "") + m.chg.toFixed(2) + "%"; sp.style.color = m.chg >= 0 ? "#3dff92" : "#ff4d6d";
    if (key === this.key) return; this.key = key;
    const g = this.c.getContext("2d"), W = 768, H = 432; g.clearRect(0, 0, W, H);
    g.fillStyle = "rgba(10,8,38,.88)"; g.beginPath(); g.roundRect(4, 4, W - 8, H - 8, 18); g.fill();
    g.strokeStyle = "rgba(140,150,255,.75)"; g.lineWidth = 4; g.stroke();
    g.font = "900 30px 'Segoe UI',system-ui,sans-serif"; g.fillStyle = "#3dff92"; g.textBaseline = "alphabetic"; g.fillText(m.label, 24, 46);
    const head = " " + app.px(m.price) + "  " + (m.chg >= 0 ? "+" : "") + m.chg.toFixed(2) + "%  · " + (m.trades || []).filter((x) => x.t).length + " trades";
    const lw = g.measureText(m.label).width; g.fillStyle = "#e9ecff"; g.font = "800 24px 'Segoe UI',system-ui,sans-serif"; g.fillText(head, 24 + lw, 46);
    const n = m.c.length; if (n < 2) return;
    const pl = 20, pr = 24, pt = 70, pb = 40, from = m.open_ts, to = m.close_ts;
    const X = (t) => pl + (t - from) / (to - from) * (W - pl - pr);
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < n; i++) for (const v of [m.c[i], m.vwap[i]]) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
    (m.trades || []).forEach((x) => { if (x.pe) { lo = Math.min(lo, x.pe); hi = Math.max(hi, x.pe); } });
    const pad = (hi - lo) * .08 || 1; lo -= pad; hi += pad; const Y = (v) => pt + (hi - v) / (hi - lo) * (H - pt - pb);
    g.strokeStyle = "rgba(150,160,255,.16)"; g.lineWidth = 1.5;
    for (let k = 1; k < 4; k++) { const y = pt + k * (H - pt - pb) / 4; g.beginPath(); g.moveTo(pl, y); g.lineTo(W - pr, y); g.stroke(); }
    g.fillStyle = "#c6ccf7"; g.font = "700 18px 'Segoe UI',system-ui,sans-serif"; g.textAlign = "center";
    for (let h = Math.ceil(from / 3600) * 3600; h <= to; h += 3600) { const x = X(h); g.beginPath(); g.moveTo(x, pt); g.lineTo(x, H - pb); g.stroke(); g.fillText(app.hm12(h), x, H - 12); }
    g.textAlign = "left";
    const tAt = (i) => m.t0 + i * 60 + 60;
    const path = (arr, color, w, dash) => { g.strokeStyle = color; g.lineWidth = w; g.setLineDash(dash || []); g.beginPath(); let on = false;
      for (let i = 0; i < n; i++) { const v = arr[i]; if (v == null) continue; const x = X(tAt(i)), y = Y(Math.max(lo, Math.min(hi, v))); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; }
      g.stroke(); g.setLineDash([]); };
    const upc = m.c[n - 1] >= (m.prev || m.c[0]) ? "#3dff92" : "#ff4d6d";
    g.shadowColor = upc; g.shadowBlur = 10; path(m.c, upc, 3.5); g.shadowBlur = 0;
    path(m.vwap, "#ffad33", 3); path(m.ema, "rgba(230,225,255,.85)", 2.2, [8, 7]);
    (m.trades || []).forEach((x) => { const c = app.colorOf(x.w);
      if (x.pe != null) { const ex = X(x.o), ey = Y(x.pe), s = 11; g.fillStyle = c; g.strokeStyle = "#0b0830"; g.lineWidth = 2; g.beginPath();
        if (x.s > 0) { g.moveTo(ex, ey - s); g.lineTo(ex + s, ey + s * .8); g.lineTo(ex - s, ey + s * .8); }
        else { g.moveTo(ex, ey + s); g.lineTo(ex + s, ey - s * .8); g.lineTo(ex - s, ey - s * .8); }
        g.closePath(); g.fill(); g.stroke(); }
      if (x.t && x.px != null) { const qx = X(x.t), qy = Y(x.px), pc = x.pnl >= 0 ? "#3dff92" : "#ff4d6d";
        g.fillStyle = pc; g.beginPath(); g.arc(qx, qy, 6, 0, Math.PI * 2); g.fill();
        const lab = app.usd(x.pnl); g.font = "900 17px 'Segoe UI',system-ui,sans-serif"; const tw = g.measureText(lab).width + 14, ly = x.pnl >= 0 ? qy - 34 : qy + 12;
        g.fillStyle = "rgba(6,18,20,.92)"; g.strokeStyle = pc; g.lineWidth = 2; g.beginPath(); g.roundRect(qx - tw / 2, ly, tw, 24, 7); g.fill(); g.stroke();
        g.fillStyle = pc; g.fillText(lab, qx - tw / 2 + 7, ly + 18); } });
    this.tex.needsUpdate = true;
  }
  remove() { scene.remove(this.g); this.tag.remove(); pickScreens.splice(pickScreens.indexOf(this.mesh), 1); billboards.splice(billboards.indexOf(this.g), 1); }
}
function layoutScreens() {
  const list = [...screens.values()], n = list.length;
  list.forEach((s, i) => { const a = -Math.PI / 2 + .45 + (i + .5) / n * Math.PI * 2; s.g.position.set(Math.cos(a) * 40, 0, Math.sin(a) * 40); });
}

// ---------- the towers ----------
const PLAZA = new THREE.BoxGeometry(5.4, .4, 5.4), PLAZA_E = new THREE.EdgesGeometry(PLAZA);
const PLAZA_M = new THREE.MeshStandardMaterial({color: 0x0c0a3c, emissive: 0x0a0830});
const TREE = new THREE.ConeGeometry(.36, .95, 8), TREE_M = new THREE.MeshStandardMaterial({color: 0x08506f, emissive: 0x2ad8ff, emissiveIntensity: .95});
const BOX = new THREE.BoxGeometry(1, 1, 1).translate(0, .5, 0), BOX_E = new THREE.EdgesGeometry(BOX);
const DIAMOND = new THREE.OctahedronGeometry(.24), DIAMOND_M = new THREE.MeshBasicMaterial({color: 0xffffff});
const RING = new THREE.RingGeometry(.86, 1, 64);
const STATUS_GLOW = {in_trade: 1.15, ready: 1.1, scanning: .95, warming: .75, pre: .6, closed: .45, off: .4, clocked_out: .55,
  stopped: .45, offline: .5, error: .7, running: 1, stopped_bot: .4, disabled: .3, init: .6, missing: .3};
const towers = new Map(), pickables = [];
class Tower {
  constructor(t) {
    this.id = t.id; this.kind = t.kind; this.color = new THREE.Color(t.color);
    this.g = new THREE.Group(); scene.add(this.g); this.h = 6; this.target = 8; this.charge = 0; this.side = 1; this.flash = 0;
    const plaza = new THREE.Mesh(PLAZA, PLAZA_M); plaza.position.y = .8; plaza.userData.id = this.id; this.g.add(plaza); pickables.push(plaza);
    const pe = new THREE.LineSegments(PLAZA_E, new THREE.LineBasicMaterial({color: 0xc8ceff, transparent: true, opacity: .6})); pe.position.y = .8; this.g.add(pe);
    this.tiers = []; this.texs = [];
    if (t.kind === "ai") {
      [[2.6, 4, 3.0], [2.0, 3.4, 5.6], [1.3, 2.8, 8.0]].forEach(([r, h, y]) => {
        const m = new THREE.Mesh(new THREE.ConeGeometry(r, h, 7), new THREE.MeshStandardMaterial({color: 0x07241a, emissive: this.color, emissiveIntensity: .55, flatShading: true}));
        m.position.y = y; m.userData.id = this.id; this.g.add(m); pickables.push(m);
        const e = new THREE.LineSegments(new THREE.EdgesGeometry(m.geometry), new THREE.LineBasicMaterial({color: this.color})); e.position.y = y; this.g.add(e); });
      this.fixed = 10;
    } else {
      const shapes = t.kind === "telegram" ? [[2.6, 1]] : [[3.1, .52], [2.45, .3], [1.75, .18]];
      shapes.forEach(([w, f], k) => {
        const tex = windowsTexture(t.id.length * 131 + t.id.charCodeAt(0) * 7 + k * 17); this.texs.push(tex);
        const geo = t.kind === "telegram" ? new THREE.CylinderGeometry(1.25, 1.55, 1, 12).translate(0, .5, 0) : BOX;
        const mat = new THREE.MeshStandardMaterial({color: 0x0a0838, emissive: 0xffffff, emissiveMap: tex, emissiveIntensity: .95, roughness: .5, metalness: .3});
        const body = new THREE.Mesh(geo, mat); body.userData.id = this.id; pickables.push(body);
        const edges = new THREE.LineSegments(t.kind === "telegram" ? new THREE.EdgesGeometry(geo) : BOX_E,
          new THREE.LineBasicMaterial({color: new THREE.Color(0xffffff).lerp(this.color, .35), transparent: true, opacity: .75}));
        this.g.add(body, edges); this.tiers.push({body, edges, w, f, mat, tex}); });
      if (t.kind === "telegram") this.fixed = 8;
    }
    this.spire = new THREE.Mesh(new THREE.CylinderGeometry(.05, .13, 3.2, 8).translate(0, 1.6, 0), new THREE.MeshBasicMaterial({color: 0xe9edff})); this.g.add(this.spire);
    this.tip = new THREE.Mesh(new THREE.SphereGeometry(.16, 10, 8), new THREE.MeshBasicMaterial({color: 0xffffff})); this.g.add(this.tip);
    this.crown = new THREE.Mesh(new THREE.TorusGeometry(1.7, .08, 8, 72), add(0xffffff, .95)); this.crown.rotation.x = Math.PI / 2; this.g.add(this.crown);
    this.crownHalo = halo(0xffffff, 6, .35); this.g.add(this.crownHalo);
    this.beam = new THREE.Mesh(new THREE.CylinderGeometry(.24, .75, 1, 20, 1, true).translate(0, .5, 0), solid(0x3dff92, 0)); this.g.add(this.beam);
    this.burst = new THREE.Mesh(new THREE.SphereGeometry(1, 20, 14), solid(0x3dff92, 0)); this.g.add(this.burst);
    this.cable = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), VAULT_TOP.clone()]),
      new THREE.LineBasicMaterial({color: 0xffffff, transparent: true, opacity: .38})); scene.add(this.cable);
    this.label = document.createElement("div"); this.label.className = "tl"; this.label.style.setProperty("--c", t.color);
    this.label.innerHTML = "<b></b><div class='s'></div><div class='e'></div>";
    this.label.onclick = () => app.select(this.id); labelsBox.appendChild(this.label);
  }
  get top() { return this.fixed || this.h; }
  update(t, lead) {
    this.data = t; const goal = t.goal || 0, pnl = t.pnl || 0;
    if (this.fixed) this.target = this.fixed;
    else if (pnl >= 0) this.target = 6.5 + 10 * Math.min(1.4, goal ? pnl / goal : 0);
    else this.target = Math.max(4.6, 7 + 2.4 * (t.max_loss ? pnl / t.max_loss : 0));
    this.glow = STATUS_GLOW[t.status] ?? .7; this.charge = (t.reading && t.reading.charge) || 0;
    this.inTrade = t.status === "in_trade" || (this.kind !== "robot" && !!t.position);
    const p = t.position; const sideTxt = p && typeof p.side === "string" ? p.side : null;
    this.side = p ? (sideTxt ? (sideTxt === "SELL" ? -1 : 1) : (p.side || 1)) : ((t.reading && (t.reading.signal || t.reading.ready_side)) || 1);
    this.beam.material.color.set(this.side < 0 ? 0xff3355 : 0x3dff92);
    this.label.classList.toggle("leader", !!lead);
    this.label.querySelector("b").textContent = (lead ? "★ " : "") + t.name;
    this.label.querySelector(".s").textContent = app.cardLine(t);
    const e = this.label.querySelector(".e"); e.textContent = "earned " + app.usd(pnl); e.className = "e num " + (pnl > .5 ? "" : pnl < -.5 ? "neg" : "zero");
  }
  fire(side) { this.side = side || this.side; this.beam.material.color.set(this.side < 0 ? 0xff3355 : 0x3dff92); this.burst.material.color.set(this.side < 0 ? 0xff3355 : 0x3dff92); this.flash = 1; }
  tick(dt, time) {
    this.h += (this.target - this.h) * Math.min(1, dt * 2.2);
    const top = this.top;
    if (!this.fixed) { let y = .99; this.tiers.forEach((tr, k) => { const hh = Math.max(.5, top * tr.f); tr.body.scale.set(tr.w, hh, tr.w);
      tr.edges.scale.copy(tr.body.scale); tr.body.position.y = y; tr.edges.position.y = y; tr.tex.repeat.set(Math.max(1, Math.round(tr.w / 1.1)), Math.max(1, hh / 2.2)); y += hh; }); }
    else if (this.tiers.length) { const tr = this.tiers[0]; tr.body.scale.set(1, top, 1); tr.edges.scale.set(1, top, 1); tr.body.position.y = tr.edges.position.y = .99;
      tr.tex.repeat.set(3, top / 2.2); }
    const g = this.glow + (this.charge >= .75 ? (Math.sin(time * 7) * .5 + .5) * .25 : 0);
    this.tiers.forEach((tr) => { tr.mat.emissiveIntensity = g; });
    const crownY = top + 1.0 + (this.fixed && this.kind === "ai" ? 0 : 0);
    this.spire.position.y = top + .99; this.tip.position.y = top + 4.25;
    this.crown.position.y = crownY + 1.2; this.crownHalo.position.y = crownY + 1.2;
    this.crown.rotation.z += dt * (this.inTrade ? 2.2 : .4 + this.charge * 2.2);
    this.crown.scale.setScalar(1 + this.charge * .3 + this.flash * .8);
    const dim = this.data && /clocked_out|stopped|off|disabled|closed/.test(this.data.status);
    this.crown.material.opacity = dim ? .35 : .95; this.crownHalo.material.opacity = (dim ? .15 : .35) + this.charge * .3 + this.flash * .5;
    for (let i = 0; i < 3 && this.slot != null; i++) { const a = time * .9 + i * 2.094 + this.g.position.x;
      IP.set(this.g.position.x + Math.cos(a) * 2.5, crownY + 1.2 + Math.sin(time * 2 + i) * .25, this.g.position.z + Math.sin(a) * 2.5);
      IQ.setFromAxisAngle(UP, time * 2 + i); diamonds.setMatrixAt(this.slot * 3 + i, IM.compose(IP, IQ, IS)); }
    // the beam: builds up with the signal, stays during a trade, flashes on a shot
    let op = 0, len = 0;
    if (this.inTrade) { op = .3 + Math.sin(time * 4) * .06; len = 70; }
    else if (this.charge >= .45 && !dim) { const k = (this.charge - .45) / .55; op = .08 + .42 * k * (.75 + .25 * Math.sin(time * 9)); len = 5 + this.charge * 45; }
    op += this.flash * .7; len = Math.max(len, this.flash * 90);
    this.beam.material.opacity += (op - this.beam.material.opacity) * Math.min(1, dt * 6);
    this.beam.scale.set(1 + this.flash, Math.max(.01, len), 1 + this.flash); this.beam.position.y = crownY + 1.2;
    this.beam.visible = this.beam.material.opacity > .01;
    this.burst.position.y = crownY + 1.2; this.burst.scale.setScalar(.5 + (1 - this.flash) * 6); this.burst.material.opacity = this.flash > 0 ? this.flash * .45 : 0;
    this.burst.visible = this.flash > 0; this.flash = Math.max(0, this.flash - dt * .8);
    const a = this.cable.geometry.attributes.position; a.setXYZ(0, this.g.position.x, crownY + 1.2, this.g.position.z); a.needsUpdate = true;
  }
  remove() { scene.remove(this.g); scene.remove(this.cable); this.label.remove(); }
}
const MAXT = 16;
const trees = new THREE.InstancedMesh(TREE, TREE_M, MAXT * 5); trees.count = 0; scene.add(trees);
const diamonds = new THREE.InstancedMesh(DIAMOND, DIAMOND_M, MAXT * 3); diamonds.count = 0; scene.add(diamonds);
function layout() {
  const list = [...towers.values()], robots = list.filter((t) => t.kind === "robot"), others = list.filter((t) => t.kind !== "robot");
  const all = robots.concat(others).slice(0, MAXT), n = all.length, R = Math.max(12.5, n * 1.6);
  all.forEach((t, i) => { const a = (i / n) * Math.PI * 2 - Math.PI / 2; t.g.position.set(Math.cos(a) * R, 0, Math.sin(a) * R); t.slot = i;
    [[-2.1, -2.1], [2.1, -2.1], [-2.1, 2.1], [2.1, 2.1], [0, -2.25]].forEach(([x, z], k) =>
      trees.setMatrixAt(i * 5 + k, IM.makeTranslation(t.g.position.x + x, 1.48, t.g.position.z + z))); });
  trees.count = n * 5; diamonds.count = n * 3; trees.instanceMatrix.needsUpdate = true;
}

// ---------- effects: wave, sign, money packet ----------
const waves = [], packets = [], pills = [];
function wave(x, z, color) { const m = new THREE.Mesh(RING, solid(color, .9)); m.rotation.x = -Math.PI / 2; m.position.set(x, 1.06, z); scene.add(m); waves.push({m, t: 0}); }
function pill(tw, pnl) {
  const d = document.createElement("div"); d.className = "pill" + (pnl < 0 ? " loss" : "");
  d.textContent = pnl >= 0 ? "🔒 PROFIT LOCKED " + app.usd(pnl) : "STOPPED OUT " + app.usd(pnl); labelsBox.appendChild(d); pills.push({d, tw, t: 0});
}
const PACKET = new THREE.SphereGeometry(.42, 14, 10);
function packet(tw, pnl) { const m = new THREE.Mesh(PACKET, add(pnl >= 0 ? 0x3dff92 : 0xff4d6d, 1)); const h = halo(pnl >= 0 ? 0x3dff92 : 0xff4d6d, 3, .8); m.add(h);
  scene.add(m); packets.push({m, tw, t: 0, toVault: pnl >= 0}); }
let vaultPulse = 0;
function fx(list) {
  list.forEach((e) => { const tw = towers.get(e.id); if (!tw) return;
    if (e.type === "fire") tw.fire(e.side);
    else { wave(tw.g.position.x, tw.g.position.z, e.pnl >= 0 ? 0x3dff92 : 0xff4d6d); pill(tw, e.pnl); packet(tw, e.pnl); } });
}

// ---------- the camera ----------
const HOME_Y = mobile ? 12 : 5;
const target = new THREE.Vector3(0, HOME_Y, 0), want = new THREE.Vector3(0, HOME_Y, 0);
// a smaller window has less room for the signs, so the camera steps back a little
const homeR = () => mobile ? 96 : 76 * Math.min(1.3, Math.max(1, 820 / Math.max(300, innerHeight)));
let HOME_R = homeR();
let az = .95, pol = 1.08, rad = HOME_R, wantRad = rad, idle = 0, sel = null;
const ptrs = new Map(); let moved = 0;
canvas.addEventListener("pointerdown", (e) => { canvas.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, {x: e.clientX, y: e.clientY}); moved = 0; idle = 0; });
canvas.addEventListener("pointermove", (e) => {
  const p = ptrs.get(e.pointerId); if (!p) return;
  if (roomT) { if (ptrs.size === 1) roomYaw = Math.max(-.6, Math.min(.6, roomYaw - (e.clientX - p.x) * .003)); p.x = e.clientX; p.y = e.clientY; return; }
  if (ptrs.size === 1) { az -= (e.clientX - p.x) * .006; pol = Math.min(1.45, Math.max(.4, pol - (e.clientY - p.y) * .004)); }
  else if (ptrs.size === 2) { const [a, b] = [...ptrs.values()]; const d0 = Math.hypot(a.x - b.x, a.y - b.y);
    p.x = e.clientX; p.y = e.clientY; const [c, d] = [...ptrs.values()]; const d1 = Math.hypot(c.x - d.x, c.y - d.y);
    if (d0 > 0) wantRad = Math.min(170, Math.max(20, wantRad * d0 / d1)); }
  moved += Math.abs(e.clientX - p.x) + Math.abs(e.clientY - p.y); p.x = e.clientX; p.y = e.clientY; idle = 0;
});
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
canvas.addEventListener("pointerup", (e) => {
  ptrs.delete(e.pointerId);
  if (roomT || moved >= 8 || ptrs.size) return;
  ndc.set(e.clientX / innerWidth * 2 - 1, -(e.clientY / innerHeight) * 2 + 1); ray.setFromCamera(ndc, camera);
  const hit = ray.intersectObjects(pickables.concat(pickScreens, [dome, drum, vBase]), false)[0];
  if (!hit) return;
  if (hit.object.userData.id) app.select(hit.object.userData.id);
  else if (hit.object.userData.screen) app.openChart(hit.object.userData.screen);
  else app.openRecap();
});
canvas.addEventListener("pointercancel", (e) => ptrs.delete(e.pointerId));
canvas.addEventListener("wheel", (e) => { e.preventDefault(); wantRad = Math.min(170, Math.max(20, wantRad * (1 + e.deltaY * .001))); idle = 0; }, {passive: false});

// ---------- labels ----------
const vLabel = document.createElement("div"); vLabel.className = "tl vault";
vLabel.innerHTML = "<b></b><span class='p num'></span><div class='s'></div>"; labelsBox.appendChild(vLabel);
vLabel.onclick = () => app.openRecap();
const tmp = new THREE.Vector3();
function place(div, x, y, z) {
  tmp.set(x, y, z).project(camera);
  if (tmp.z > 1 || Math.abs(tmp.x) > 1.15 || Math.abs(tmp.y) > 1.15) { div.style.opacity = 0; return false; }
  div.style.opacity = 1; div.style.left = ((tmp.x + 1) / 2 * innerWidth).toFixed(1) + "px"; div.style.top = ((1 - tmp.y) / 2 * innerHeight).toFixed(1) + "px";
  return true;
}

let lb = {top: 0, bot: 1e9};  // the free strip between the top bar and the bottom ticker
function labelBounds() { const t = document.getElementById("top"), u = document.getElementById("bottom");
  lb = {top: t ? t.getBoundingClientRect().bottom + 4 : 0, bot: u ? u.getBoundingClientRect().top - 4 : innerHeight}; }
function placeLabels(items) {
  // the signs do not overlap: each one looks for the nearest free place above or below the taken ones,
  // remembering where it was in the last frame, so that it does not jump while the city turns
  const W = innerWidth, H = innerHeight, done = [];
  const hits = (x, y, w, h) => done.some((r) => x - w / 2 < r.x2 && x + w / 2 > r.x1 && y - h < r.y2 && y > r.y1);
  items.forEach((it) => { tmp.set(it.x, it.y, it.z).project(camera); it.z2 = tmp.z;
    it.vis = tmp.z < 1 && Math.abs(tmp.x) < 1.15 && Math.abs(tmp.y) < 1.15; it.sx = (tmp.x + 1) / 2 * W; it.sy = (1 - tmp.y) / 2 * H; });
  items.filter((it) => it.vis).sort((a, b) => (a.late ? 1 : 0) - (b.late ? 1 : 0) || a.z2 - b.z2).forEach((it) => {
    const w = it.d._w || 120, h = it.d._h || 50, pref = it.sy + (it.d._dy || 0), cands = [pref, it.sy];
    done.forEach((r) => { if (it.sx - w / 2 < r.x2 && it.sx + w / 2 > r.x1) cands.push(r.y1 - 3, r.y2 + h + 3); });
    cands.sort((p, q) => Math.abs(p - pref) - Math.abs(q - pref));
    let y = cands.find((c) => c - h >= lb.top && c <= lb.bot && !hits(it.sx, c, w, h));
    if (y === undefined) y = cands.find((c) => !hits(it.sx, c, w, h));
    if (y === undefined) { y = it.sy; for (let k = 0; k < 8; k++) { const r = done.find((r) => it.sx - w / 2 < r.x2 && it.sx + w / 2 > r.x1 && y - h < r.y2 && y > r.y1);
      if (!r) break; y = r.y1 - 3; } }
    const dy = y - it.sy, sh = it.d._dyShow == null ? dy : it.d._dyShow; it.d._dy = dy;
    it.d._dyShow = Math.abs(dy - sh) < .5 ? dy : sh + (dy - sh) * .3;  // the movement is smooth, not a jump
    done.push({x1: it.sx - w / 2, x2: it.sx + w / 2, y1: y - h, y2: y}); it.sy += it.d._dyShow; });
  items.forEach((it) => { if (!it.vis) { it.d.style.opacity = 0; return; } it.d.style.opacity = 1;
    it.d.style.left = it.sx.toFixed(1) + "px"; it.d.style.top = it.sy.toFixed(1) + "px"; });
}
let total = 0;
function update(list, d, mk) {
  const seen = new Set();
  const lead = list.filter((t) => t.kind === "robot" && (t.pnl || 0) > 0).sort((a, b) => b.pnl - a.pnl)[0];
  list.forEach((t) => { seen.add(t.id); let tw = towers.get(t.id); if (!tw) { tw = new Tower(t); towers.set(t.id, tw); layout(); }
    tw.update(t, lead && lead.id === t.id); tw.label.classList.toggle("sel", t.id === sel); });
  [...towers.keys()].forEach((id) => { if (!seen.has(id)) { towers.get(id).remove(); towers.delete(id); layout(); } });
  requestAnimationFrame(() => { towers.forEach((t) => { t.label._w = t.label.offsetWidth; t.label._h = t.label.offsetHeight; });
    vLabel._w = vLabel.offsetWidth; vLabel._h = vLabel.offsetHeight;
    screens.forEach((s) => { s.tag._w = s.tag.offsetWidth; s.tag._h = s.tag.offsetHeight; }); labelBounds(); });
  const c = d.city; total = c ? c.totals.pnl : 0;
  vLabel.querySelector("b").textContent = "THE VAULT · " + (c ? app.dayLabel(c.market.date).toUpperCase() : "");
  const vp = vLabel.querySelector(".p"); vp.textContent = app.usd(total); vp.className = "p num " + (total < -.5 ? "neg" : "");
  vLabel.querySelector(".s").textContent = c ? (c.market.state === "open" ? (c.on_shift || 0) + " workers on shift" : "market closed") + " · tap for payroll" : "";
  if (mk && mk.markets) {
    const ids = new Set(mk.markets.map((m) => m.id));
    mk.markets.forEach((m) => { let s = screens.get(m.id); if (!s) { s = new Screen(m); screens.set(m.id, s); layoutScreens(); } s.draw(m); });
    [...screens.keys()].forEach((id) => { if (!ids.has(id)) { screens.get(id).remove(); screens.delete(id); layoutScreens(); } });
  }
}
function select(id) {
  sel = id; const tw = id && towers.get(id);
  if (tw) { want.set(tw.g.position.x, tw.top * .6, tw.g.position.z); wantRad = 24; }
  else { want.set(0, HOME_Y, 0); wantRad = HOME_R; }
  towers.forEach((t) => t.label.classList.toggle("sel", t.id === id));
}

// ---------- inside the tower: the room with the robot ----------
let room = null, roomT = null, roomCamMode = "wide", roomYaw = 0;
function buildRoom() {
  const s = new THREE.Scene(); s.background = new THREE.Color(0x1a0f5c); s.fog = new THREE.Fog(0x1a0f5c, 26, 60);
  s.add(new THREE.HemisphereLight(0xb9b2ff, 0x2a1060, 1.3));
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), new THREE.MeshStandardMaterial({color: 0x23146e, roughness: .85}));
  floor.rotation.x = -Math.PI / 2; s.add(floor);
  const wallM = new THREE.MeshStandardMaterial({color: 0x2c1a86, roughness: .9});
  const back = new THREE.Mesh(new THREE.PlaneGeometry(44, 20), wallM); back.position.set(0, 10, -10); s.add(back);
  const view = canvasTex(1024, 420, (g, w, h) => { const r = g.createLinearGradient(0, 0, 0, h); r.addColorStop(0, "#3a1fd0"); r.addColorStop(1, "#6a3cf0");
    g.fillStyle = r; g.fillRect(0, 0, w, h); let s2 = 7; const rnd = () => (s2 = (s2 * 16807) % 2147483647) / 2147483647;
    for (let i = 0; i < 26; i++) { const bw = 40 + rnd() * 70, bh = 120 + rnd() * 260, x = rnd() * w; g.fillStyle = "#170c5e"; g.fillRect(x, h - bh, bw, bh);
      for (let y = h - bh + 10; y < h - 8; y += 18) for (let xx = x + 6; xx < x + bw - 8; xx += 14) if (rnd() > .45) { g.fillStyle = rnd() > .5 ? "#ffd98a" : "#7fe6ff"; g.fillRect(xx, y, 6, 8); } } });
  const win = new THREE.Mesh(new THREE.PlaneGeometry(26, 10.7), new THREE.MeshBasicMaterial({map: view})); win.position.set(0, 9.5, -9.95); s.add(win);
  const barM = new THREE.MeshBasicMaterial({color: 0x120a44});
  [-6.5, 0, 6.5].forEach((x) => { const b = new THREE.Mesh(new THREE.BoxGeometry(.35, 10.8, .2), barM); b.position.set(x, 9.5, -9.8); s.add(b); });
  const left = new THREE.Mesh(new THREE.PlaneGeometry(40, 20), wallM); left.rotation.y = Math.PI / 2; left.position.set(-13, 10, 6); s.add(left);
  const right = left.clone(); right.rotation.y = -Math.PI / 2; right.position.x = 13; s.add(right);
  const hexGeo = new THREE.CylinderGeometry(1.05, 1.05, .25, 6); hexGeo.rotateZ(Math.PI / 2);
  const hexM = new THREE.MeshStandardMaterial({color: 0xffffff, emissive: 0x000000, roughness: .6});
  const hex = new THREE.InstancedMesh(hexGeo, hexM, 60); const m = new THREE.Matrix4(), cc = new THREE.Color(); let k = 0;
  for (let r = 0; r < 6; r++) for (let q = 0; q < 10; q++) { m.makeTranslation(-12.85, 1.4 + r * 1.85, -7 + q * 2.15 + (r % 2) * 1.07); hex.setMatrixAt(k, m);
    const v = (r * 7 + q * 3) % 9; hex.setColorAt(k, cc.set(v === 0 ? 0xff3fb4 : v < 4 ? 0x2b39ff : 0x1c25c8)); k++; }
  s.add(hex);
  const desk = new THREE.Mesh(new THREE.BoxGeometry(9, .35, 3.6), new THREE.MeshStandardMaterial({color: 0x120c3e, emissive: 0x0c0830})); desk.position.set(0, 3.2, 1.2); s.add(desk);
  const edge = new THREE.Mesh(new THREE.BoxGeometry(9.05, .08, .08), new THREE.MeshBasicMaterial({color: 0x7f8cff})); edge.position.set(0, 3.38, 3.0); s.add(edge);
  [-4, 4].forEach((x) => { const l = new THREE.Mesh(new THREE.BoxGeometry(.3, 3.1, 3), desk.material); l.position.set(x, 1.55, 1.2); s.add(l); });
  const scr = canvasTex(256, 128, (g) => { g.fillStyle = "#06051c"; g.fillRect(0, 0, 256, 128); g.strokeStyle = "#3dff92"; g.lineWidth = 4; g.beginPath();
    for (let x = 0; x <= 256; x += 16) g.lineTo(x, 70 + Math.sin(x / 23) * 26 - x / 10); g.stroke(); });
  [-2.6, 2.6].forEach((x, i) => { const mon = new THREE.Mesh(new THREE.BoxGeometry(2.4, 1.4, .12), new THREE.MeshBasicMaterial({color: 0x0c0a30}));
    mon.position.set(x, 4.25, 1.9); mon.rotation.y = i ? -.35 : .35; s.add(mon);
    const face = new THREE.Mesh(new THREE.PlaneGeometry(2.2, 1.2), new THREE.MeshBasicMaterial({map: scr})); face.position.set(0, 0, .07); mon.add(face); });
  const mug = new THREE.Mesh(new THREE.CylinderGeometry(.28, .24, .55, 16), new THREE.MeshStandardMaterial({color: 0xfff2c9, emissive: 0x5a4a20}));
  mug.position.set(1.0, 3.65, 2.3); s.add(mug);
  const robot = new THREE.Group(); robot.position.set(0, 0, -1.4); s.add(robot);
  const white = new THREE.MeshStandardMaterial({color: 0xe9f2ff, emissive: 0x3a4a80, roughness: .35, metalness: .2});
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(1.15, 1.6, 8, 20), white); body.position.y = 3.6; robot.add(body);
  const head = new THREE.Group(); head.position.y = 6.3; robot.add(head);
  head.add(new THREE.Mesh(new THREE.SphereGeometry(1.25, 28, 20), white));
  const visor = new THREE.Mesh(new THREE.SphereGeometry(1.0, 24, 14, Math.PI * .05, Math.PI * .9, Math.PI * .3, Math.PI * .4), new THREE.MeshBasicMaterial({color: 0x07061e}));
  visor.scale.set(1.3, 1.18, 1.3); visor.rotation.y = 0; head.add(visor);
  const eyeM = new THREE.MeshBasicMaterial({color: 0x3fe9ff}); const eyes = [-.38, .38].map((x) => { const e = new THREE.Mesh(new THREE.SphereGeometry(.17, 12, 10), eyeM);
    e.position.set(x, .05, 1.36); head.add(e); return e; });
  const ant = new THREE.Mesh(new THREE.CylinderGeometry(.05, .05, .9), white); ant.position.y = 1.55; head.add(ant);
  const ballM = new THREE.MeshBasicMaterial({color: 0x3fe9ff}); const ball = new THREE.Mesh(new THREE.SphereGeometry(.24, 14, 10), ballM); ball.position.y = 2.05; head.add(ball);
  const bh = halo(0x3fe9ff, 2.2, .8); ball.add(bh);
  [-1, 1].forEach((sd) => { const arm = new THREE.Mesh(new THREE.CapsuleGeometry(.32, 1.5, 6, 12), white); arm.position.set(sd * 1.55, 3.7, .7); arm.rotation.x = -1.1; arm.rotation.z = sd * .25; robot.add(arm); });
  const glow = new THREE.PointLight(0x3fe9ff, 30, 22, 1.6); glow.position.set(0, 8, 4); s.add(glow);
  const fill = new THREE.PointLight(0xff5fd2, 14, 30, 1.6); fill.position.set(-9, 6, 2); s.add(fill);
  const cam = new THREE.PerspectiveCamera(44, 1, .1, 200);
  return {scene: s, robot, head, eyes, eyeM, ballM, bh, glow, cam};
}
function roomCam(c) { roomCamMode = c; roomYaw = 0; }
function roomShow(t) {
  roomT = t || null; if (!roomT) { roomYaw = 0; return; }
  if (!room) room = buildRoom();
  const c = new THREE.Color(t.color); room.ballM.color.copy(c); room.bh.material.color.copy(c); room.glow.color.copy(c);
  const p = t.position, side = p ? (typeof p.side === "string" ? (p.side === "SELL" ? -1 : 1) : p.side) : 0;
  room.eyeM.color.set(p ? (side < 0 ? 0xff4d6d : 0x3dff92) : (t.reading && t.reading.charge >= .75 ? 0xffd166 : (t.status === "clocked_out" ? 0x9aa3d8 : 0x3fe9ff)));
  resize();
}
function tickRoom(dt, time) {
  const r = room, w = mobile;
  const base = roomCamMode === "side" ? new THREE.Vector3(w ? 9 : 10.5, w ? 9 : 7.5, w ? 13 : 11) : new THREE.Vector3(0, w ? 9 : 8.8, w ? 17 : 19);
  const look = roomCamMode === "side" ? new THREE.Vector3(-.5, w ? -3 : 7.2, -1) : new THREE.Vector3(0, w ? -4 : 8.5, -2);
  const yaw = roomYaw + Math.sin(time * .15) * .05; const ca = Math.cos(yaw), sa = Math.sin(yaw);
  const dx = base.x - look.x, dz = base.z - look.z;
  r.cam.position.set(look.x + dx * ca - dz * sa, base.y, look.z + dx * sa + dz * ca); r.cam.lookAt(look);
  r.robot.position.y = Math.sin(time * 1.6) * .08; r.head.rotation.y = Math.sin(time * .5) * .25; r.head.rotation.z = Math.sin(time * .7) * .04;
  const blink = (time % 4) < .12 ? .15 : 1; r.eyes.forEach((e) => e.scale.y = blink);
  r.bh.material.opacity = .6 + Math.sin(time * 3) * .25;
}

function resize() {
  const w = innerWidth, h = innerHeight; renderer.setSize(w, h, false); camera.aspect = w / h;
  camera.fov = w < h ? 60 : 46; camera.updateProjectionMatrix();
  const r0 = HOME_R; HOME_R = homeR(); if (!sel && Math.abs(wantRad - r0) < .01) wantRad = HOME_R;
  labelBounds();
  if (room) { room.cam.aspect = w / h; room.cam.fov = w < h ? 70 : 44; room.cam.updateProjectionMatrix(); }
}
addEventListener("resize", resize); resize();

const clock = new THREE.Clock();
function frame() {
  requestAnimationFrame(frame);
  if (document.hidden || document.body.classList.contains("flat")) return;
  const dt = Math.min(.05, clock.getDelta()), time = clock.elapsedTime;
  if (roomT && room) { tickRoom(dt, time); renderer.render(room.scene, room.cam); return; }
  idle += dt; if (idle > 6 && !sel) az += dt * .04;
  rad += (wantRad - rad) * Math.min(1, dt * 2.6); target.lerp(want, Math.min(1, dt * 2.6));
  camera.position.set(target.x + rad * Math.sin(pol) * Math.cos(az), target.y + rad * Math.cos(pol), target.z + rad * Math.sin(pol) * Math.sin(az));
  camera.lookAt(target);
  billboards.forEach((b) => { b.rotation.y = Math.atan2(camera.position.x - b.position.x, camera.position.z - b.position.z); });
  vaultPulse = Math.max(0, vaultPulse - dt * 1.5);
  vHalo.scale.setScalar(18 + Math.sin(time * 1.4) * 1.2 + vaultPulse * 10); vLight.intensity = 55 + Math.sin(time * 2) * 8 + vaultPulse * 60;
  const pa = pGeo.attributes.position.array; for (let i = 1; i < pa.length; i += 3) { pa[i] += dt * 1.1; if (pa[i] > 40) pa[i] = 0; }
  pGeo.attributes.position.needsUpdate = true;
  carState.forEach((c, i) => { c.a += c.sp * dt * 6; IP.set(Math.cos(c.a) * c.r, .82, Math.sin(c.a) * c.r); IQ.setFromAxisAngle(UP, -c.a);
    cars.setMatrixAt(i, IM.compose(IP, IQ, IS)); }); cars.instanceMatrix.needsUpdate = true;
  road.material.opacity = .18 + Math.sin(time * 1.3) * .05;
  towers.forEach((t) => t.tick(dt, time)); diamonds.instanceMatrix.needsUpdate = true;
  const tags = [...screens.values()].filter((s) => s.g.userData.op > .5).map((s) => ({d: s.tag, x: s.g.position.x, y: 15.4, z: s.g.position.z, late: true}));
  screens.forEach((s) => { if (!(s.g.userData.op > .5)) s.tag.style.opacity = 0; });
  placeLabels([...[...towers.values()].map((t) => ({d: t.label, x: t.g.position.x, y: t.top + 4.6, z: t.g.position.z})), {d: vLabel, x: 0, y: 14.5, z: 0}, ...tags]);
  // the signs and screens in front of the camera fade, so that they do not hide the city
  const cx = camera.position.x, cz = camera.position.z, cl = Math.hypot(cx, cz) || 1;
  billboards.forEach((b) => { const bl = Math.hypot(b.position.x, b.position.z) || 1, k = (b.position.x * cx + b.position.z * cz) / (bl * cl);
    const op = k > .35 ? Math.max(.08, 1 - (k - .35) * 2.6) : 1; b.userData.op = op;
    b.traverse((o) => { if (o.material) { if (o.userData.op0 == null) { o.userData.op0 = o.material.opacity; o.material.transparent = true; }
      o.material.opacity = o.userData.op0 * op; } }); });

  for (let i = waves.length - 1; i >= 0; i--) { const w = waves[i]; w.t += dt / 1.8; w.m.scale.setScalar(1 + w.t * 15); w.m.material.opacity = .9 * (1 - w.t);
    if (w.t >= 1) { scene.remove(w.m); waves.splice(i, 1); } }
  for (let i = packets.length - 1; i >= 0; i--) { const p = packets[i]; p.t += dt / 1.3; const a = new THREE.Vector3(p.tw.g.position.x, p.tw.top + 2.2, p.tw.g.position.z);
    const k = p.toVault ? p.t : 1 - p.t; p.m.position.lerpVectors(a, VAULT_TOP, k); p.m.position.y += Math.sin(k * Math.PI) * 3;
    if (p.t >= 1) { scene.remove(p.m); packets.splice(i, 1); if (p.toVault) vaultPulse = 1; } }
  for (let i = pills.length - 1; i >= 0; i--) { const p = pills[i]; p.t += dt / 6;
    if (!place(p.d, p.tw.g.position.x, p.tw.top + 8 + p.t * 6, p.tw.g.position.z)) p.d.style.opacity = 0;
    else p.d.style.opacity = String(Math.min(1, (1 - p.t) * 3));
    if (p.t >= 1) { p.d.remove(); pills.splice(i, 1); } }
  renderer.render(scene, camera);
}
frame();
window.City3D = {update, select, resize, fx, room: roomShow, roomCam, info: () => ({...renderer.info.render, geometries: renderer.info.memory.geometries})};
app.attach3D(window.City3D);
</script>
</body>
</html>
""")


def city_html(nonce: str) -> str:
    return CITY_HTML.replace("__NONCE__", nonce)
