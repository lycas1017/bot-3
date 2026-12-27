//+------------------------------------------------------------------+
//| AI_Forest_EA.mq5                                                 |
//| The same Random Forest signal as the Python bot (live_bot.py),   |
//| but inside MetaTrader 5: works in any account, without Python,   |
//| and can be uploaded to an MQL5 VPS (24/7).                       |
//| Model: AI_Forest_Model.mqh (export_ea.py from model.pkl).        |
//+------------------------------------------------------------------+
#property copyright   "AI Forest bot"
#property version     "1.00"
#property description "Random Forest сигнал за злато H1 - същият модел като Python бота."
#property description "Изпраща заявки само на демо сметка; реалните сметки са защитени по подразбиране."

#include "AI_Forest_Model.mqh"
#include "AI_Forest_Core.mqh"

#define AF_WINDOW 300          // the Python bot uses the same number of closed bars
#define AF_DIR    "AI_Forest"  // folder in MQL5\Files for the logs

input group "Безопасност"
input bool   InpDryRun           = false;     // Праща заявки на демо; реалните сметки остават защитени
input bool   InpAllowRealAccount = false;     // Разреши търговия в РЕАЛНА сметка
input long   InpRealAccountLogin = 0;         // Номер на разрешената реална сметка
input group "Сигнал и риск"
input double InpProbThreshold    = 0.55;      // Мин. увереност на модела (до 1)
input double InpRiskPercent      = 1.0;       // Риск на сделка, % от баланса (до 5)
input double InpMaxDailyLossPct  = 3.0;       // Спри за деня при загуба, % (до 20)
input int    InpMaxOpenPositions = 1;         // Макс. отворени позиции по символа (1-5)
input double InpSlAtrMult        = 1.5;       // Stop Loss = ATR x
input double InpTpAtrMult        = 3.0;       // Take Profit = ATR x
input group "Изпълнение"
input long   InpMagic            = 20260825;  // Magic номер
input int    InpDeviationPoints  = 20;        // Допустимо отклонение, пунктове
input int    InpMaxSignalAgeBars = 2;         // Без сделка след пауза над толкова свещи
input int    InpMaxSignalDelaySec = 300;      // Без сделка, ако свещта е затворена преди повече секунди
input bool   InpAllowAnySymbol   = false;     // Разреши символ, различен от злато (моделът е за злато)
input group "Логове"
input bool   InpLogSignals       = true;      // Записвай сигналите в MQL5\Files\AI_Forest
input int    InpSelfTestBars     = 100;       // При старт: сигнал за толкова минали свещи (0 = без)

datetime g_lastBar      = 0;     // the current (not yet closed) bar
bool     g_live         = false; // true = sends real orders
long     g_login        = 0;
string   g_server       = "";
bool     g_selfTestDone = true;  // false = the self-test waits for the history or the account
bool     g_waitLogged   = false;

//+------------------------------------------------------------------+
int OnInit()
  {
   if(_Period != PERIOD_H1)
     {
      Alert("AI Forest: моделът е обучен на H1. Сложи EA-то на H1 графика (сега: ", EnumToString(_Period), ").");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(InpRiskPercent <= 0 || InpRiskPercent > 5 || InpMaxDailyLossPct <= 0 || InpMaxDailyLossPct > 20 ||
      InpMaxOpenPositions < 1 || InpMaxOpenPositions > 5 || InpSlAtrMult <= 0 || InpTpAtrMult <= 0 ||
      InpProbThreshold <= 0 || InpProbThreshold > 1 || InpMaxSignalAgeBars < 1 || InpMaxSignalDelaySec < 10)
     {
      Alert("AI Forest: невалидни настройки (риск до 5%, дневен лимит до 20%, позиции 1-5, праг до 1).");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(StringFind(_Symbol, "XAU") < 0 && StringFind(_Symbol, "GOLD") < 0)
     {
      if(!InpAllowAnySymbol)
        {
         Alert("AI Forest: моделът е обучен на злато (XAUUSD), а графиката е ", _Symbol,
               ". Сложи EA-то на графика на златото.");
         return INIT_PARAMETERS_INCORRECT;
        }
      Print("AI Forest: ВНИМАНИЕ - моделът е обучен на злато (XAUUSD), а графиката е ", _Symbol, ".");
     }

   SetupAccount();
   g_selfTestDone = (InpSelfTestBars <= 0);
   RetrySelfTest();
   EventSetTimer(10); // the account and the postponed self-test are checked with the market closed too (no ticks)
   return INIT_SUCCEEDED;
  }

//+------------------------------------------------------------------+
void OnTimer()
  {
   CheckAccount();
   RetrySelfTest();
   if(g_login != 0)
      DailyLossHit(); // the daily limit counts from the start of the day, not from the first signal
  }

//--- true if the account in MT5 has changed (then everything starts over)
bool CheckAccount()
  {
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   if(login == 0 || (login == g_login && server == g_server)) // number AND server: one number can exist at two brokers
      return false;
   // Usually MT5 restarts the EA by itself when the account changes, but we do not rely on it.
   Print("AI Forest: сметката в MT5 се смени (", g_login, " ", g_server, " -> ", login, " ", server, ").");
   SetupAccount();
   g_selfTestDone = (InpSelfTestBars <= 0);
   return true;
  }

void RetrySelfTest()
  {
   if(!g_selfTestDone && g_login != 0)
      g_selfTestDone = SelfTest(InpSelfTestBars > 2000 ? 2000 : InpSelfTestBars);
  }

//+------------------------------------------------------------------+
//| Which account is in the terminal: demo or real, is it allowed.   |
//| Called at start and every time the account changes.              |
//+------------------------------------------------------------------+
void SetupAccount()
  {
   g_login = AccountInfoInteger(ACCOUNT_LOGIN);
   g_server = AccountInfoString(ACCOUNT_SERVER);
   g_waitLogged = false;
   g_lastBar = iTime(_Symbol, PERIOD_H1, 0); // we do not trade right away: we wait for this bar to close
   if(g_login == 0)
     {
      g_live = false;
      Print("AI Forest: MT5 още не е влязъл в сметка - чакам.");
      return;
     }
   ENUM_ACCOUNT_TRADE_MODE mode = (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE);
   bool isDemo = (mode == ACCOUNT_TRADE_MODE_DEMO);
   bool isReal = (mode == ACCOUNT_TRADE_MODE_REAL);
   g_live = !InpDryRun;
   string modeText = InpDryRun ? "DRY RUN (само записва)" : "НА ЖИВО (праща поръчки)";
   if(g_live && !isDemo && !(isReal && InpAllowRealAccount && InpRealAccountLogin == g_login))
     {
      g_live = false;
      modeText = isReal ? "НАБЛЮДЕНИЕ: реална сметка, която не е разрешена"
                        : "НАБЛЮДЕНИЕ: състезателна сметка; поръчки се изпращат само на демо";
      Print("AI Forest: търговията е разрешена само на демо сметка. Текущият тип е ",
            isReal ? "реален." : "състезателен.");
     }
   if(g_live && (!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED)))
      Print("AI Forest: търговията е забранена - включи бутона Algo Trading в MT5 и ",
            "'Allow Algo Trading' в настройките на EA-то.");
   Print("AI Forest: сметка ", g_login, isReal ? " (реална)" : (isDemo ? " (демо)" : " (състезателна)"),
         ", ", _Symbol, " H1, режим: ",
         modeText, ". Модел: ", AF_MODEL_ID);

  }

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(reason == REASON_ACCOUNT)
      Print("AI Forest: смяна на сметката - продължавам с новата, първата сделка е след затварянето на текущата свещ.");
  }

//+------------------------------------------------------------------+
void OnTick()
  {
   if(CheckAccount() || g_login == 0)
      return;
   datetime bar = iTime(_Symbol, PERIOD_H1, 0);
   if(bar == 0)
      return;
   if(g_lastBar == 0)
     {
      g_lastBar = bar;
      return;
     }
   if(bar == g_lastBar)
      return;
   g_lastBar = bar;
   OnNewBar(bar);
  }

//+------------------------------------------------------------------+
//| Signal on the last of the AF_WINDOW bars r[from .. from+299]     |
//+------------------------------------------------------------------+
bool SignalAt(const MqlRates &r[], int from, double &feat[], double &proba[], double &atr)
  {
   double h[];
   double l[];
   double c[];
   ArrayResize(h, AF_WINDOW);
   ArrayResize(l, AF_WINDOW);
   ArrayResize(c, AF_WINDOW);
   for(int i = 0; i < AF_WINDOW; i++)
     {
      h[i] = r[from + i].high;
      l[i] = r[from + i].low;
      c[i] = r[from + i].close;
     }
   if(!AF_ComputeLast(h, l, c, AF_WINDOW, feat, atr))
      return false;
   AF_PredictProba(feat, proba);
   return true;
  }

//+------------------------------------------------------------------+
void OnNewBar(datetime bar)
  {
   MqlRates r[];
   int got = CopyRates(_Symbol, PERIOD_H1, 1, AF_WINDOW, r); // only CLOSED bars, the oldest first
   if(got < AF_WINDOW)
     {
      Print("AI Forest: още няма достатъчно история (", got, " от ", AF_WINDOW, " свещи) - пропускам свещта.");
      return;
     }
   datetime closed = r[AF_WINDOW - 1].time;
   double feat[];
   double proba[];
   double atr = 0.0;
   if(!SignalAt(r, 0, feat, proba, atr))
     {
      Print("AI Forest: индикаторите не са дефинирани за свещ ", TimeToString(closed), " - пропускам.");
      return;
     }
   int best = AF_ArgMax(proba);
   int side = AF_CLASS[best];
   string action;
   long late = (long)(TimeCurrent() - bar); // seconds after the bar's close (by the server's clock)
   if(bar - closed > InpMaxSignalAgeBars * PeriodSeconds(PERIOD_H1))
      action = "пазарът току-що отвори след пауза - сигналът е стар, изчаквам следващата свещ";
   else if(late > InpMaxSignalDelaySec)
      action = "свещта е затворена преди " + IntegerToString(late / 60) +
               " мин (връзката е прекъсвала?) - сигналът е закъснял, изчаквам следващата свещ";
   else
      action = Decide(side, proba[best], atr);
   Print("AI Forest: Свещ ", TimeToString(closed), " | Сигнал=", SideName(side),
         " | увереност=(SELL: ", DoubleToString(proba[0], 2), ", HOLD: ", DoubleToString(proba[1], 2),
         ", BUY: ", DoubleToString(proba[2], 2), ") | ATR=", DoubleToString(atr, 5), " | ", action);
   if(InpLogSignals)
      LogSignal(closed, side, proba, atr, action);
  }

//+------------------------------------------------------------------+
//| The same checks in the same order as in the Python bot           |
//+------------------------------------------------------------------+
string Decide(int side, double conf, double atr)
  {
   if(side == 0 || conf < InpProbThreshold)
      return "няма достатъчно уверен сигнал (праг " + DoubleToString(InpProbThreshold, 2) + ") - без сделка";
   if(DailyLossHit())
      return "достигнат дневен лимит на загуба (" + DoubleToString(InpMaxDailyLossPct, 1) + "%) - без нови сделки днес";
   if(CountPositions() >= InpMaxOpenPositions)
      return "вече има отворена позиция - изчаквам";
   double slDist = atr * InpSlAtrMult;
   double tpDist = atr * InpTpAtrMult;
   double lot = LotForRisk(slDist);
   if(lot <= 0)
      return "лотът е 0 - пропускам (причината е в съобщението по-горе)";
   return SendOrder(side, lot, slDist, tpDist);
  }

//--- daily limit: the equity at the start of the day (UTC) is kept in the terminal's global variables
bool DailyLossHit()
  {
   string serverKey = "";
   for(int i = 0; i < StringLen(g_server); i++)
     {
      ushort c = StringGetCharacter(g_server, i);
      if((c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122))
         serverKey += StringSubstr(g_server, i, 1);
      else if(StringLen(serverKey) == 0 || StringGetCharacter(serverKey, StringLen(serverKey) - 1) != 95)
         serverKey += "_";
     }
   if(serverKey == "")
      serverKey = "unknown";
   if(StringLen(serverKey) > 32)
      serverKey = StringSubstr(serverKey, 0, 32);
   string loginKey = IntegerToString(g_login);
   string keyDay = "AIF_DAY_" + loginKey + "_" + serverKey;
   string keyEq  = "AIF_EQ_" + loginKey + "_" + serverKey;
   // On the first start with the new key it carries over the old limit for the same UTC day.
   string legacyDay = "AIF_DAY_" + loginKey;
   string legacyEq  = "AIF_EQ_" + loginKey;
   MqlDateTime t;
   TimeToStruct(TimeGMT(), t);
   double today  = t.year * 10000.0 + t.mon * 100.0 + t.day;
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   if(!GlobalVariableCheck(keyDay) || !GlobalVariableCheck(keyEq) || GlobalVariableGet(keyDay) != today)
     {
      GlobalVariableSet(keyDay, today);
      if(GlobalVariableCheck(legacyDay) && GlobalVariableGet(legacyDay) == today && GlobalVariableCheck(legacyEq))
         GlobalVariableSet(keyEq, GlobalVariableGet(legacyEq));
      else
         GlobalVariableSet(keyEq, equity);
      return false;
     }
   double start = GlobalVariableGet(keyEq);
   if(start <= 0)
      return false;
   return (start - equity) / start * 100.0 >= InpMaxDailyLossPct;
  }

int CountPositions()
  {
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(PositionGetSymbol(i) == _Symbol)
         n++;
   return n;
  }

double LotForRisk(double slDist)
  {
   double balance   = AccountInfoDouble(ACCOUNT_BALANCE);
   double tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE_LOSS);
   if(tickValue <= 0)
      tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double moneyPerPrice = (tickSize > 0) ? tickValue / tickSize : 0.0;
   double lot = AF_LotForRisk(balance, InpRiskPercent, slDist, moneyPerPrice, vmin, vmax, step);
   if(lot <= 0 && moneyPerPrice > 0 && balance > 0)
     {
      double minRisk = vmin * slDist * moneyPerPrice;
      Print("AI Forest: дори минималният лот ", DoubleToString(vmin, 2), " би рискувал ", DoubleToString(minRisk, 2), " ",
            AccountInfoString(ACCOUNT_CURRENCY), " (", DoubleToString(minRisk / balance * 100.0, 1),
            "% от баланса), а лимитът е ", DoubleToString(InpRiskPercent, 1), "%. Пропускам сделката.");
     }
   return lot;
  }

ENUM_ORDER_TYPE_FILLING Filling()
  {
   long flags = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if((flags & SYMBOL_FILLING_IOC) != 0)
      return ORDER_FILLING_IOC;
   if((flags & SYMBOL_FILLING_FOK) != 0)
      return ORDER_FILLING_FOK;
   return ORDER_FILLING_RETURN;
  }

double NormPrice(double price)
  {
   double ts = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(ts <= 0)
      ts = _Point;
   return NormalizeDouble(MathRound(price / ts) * ts, _Digits);
  }

string SendOrder(int side, double lot, double slDist, double tpDist)
  {
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return "няма текуща цена - пропускам";
   bool buy = (side == 1);
   double price = buy ? tick.ask : tick.bid;
   MqlTradeRequest req;
   ZeroMemory(req);
   req.action       = TRADE_ACTION_DEAL;
   req.symbol       = _Symbol;
   req.volume       = lot;
   req.type         = buy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.price        = price;
   req.sl           = NormPrice(buy ? price - slDist : price + slDist);
   req.tp           = NormPrice(buy ? price + tpDist : price - tpDist);
   req.deviation    = (ulong)InpDeviationPoints;
   req.magic        = (ulong)InpMagic;
   req.comment      = "ai-forest";
   req.type_time    = ORDER_TIME_GTC;
   req.type_filling = Filling();
   string what = (buy ? "BUY " : "SELL ") + DoubleToString(lot, 2) + " лота " + _Symbol + " @ " +
                 DoubleToString(price, _Digits) + " | SL=" + DoubleToString(req.sl, _Digits) +
                 " TP=" + DoubleToString(req.tp, _Digits);
   if(!g_live)
     {
      MqlTradeCheckResult chk;
      ZeroMemory(chk);
      bool ok = OrderCheck(req, chk) && chk.retcode == 0;
      string verdict = ok ? "брокерът би я приел (OrderCheck OK)"
                       : "брокерът би я ОТКАЗАЛ (" + IntegerToString(chk.retcode) + ": " + chk.comment + ")";
      return "[DRY RUN] щях да пратя " + what + " | " + verdict;
     }
   MqlTradeResult res;
   ZeroMemory(res);
   bool sent = OrderSend(req, res);
   if(!sent || (res.retcode != TRADE_RETCODE_DONE && res.retcode != TRADE_RETCODE_DONE_PARTIAL))
      return "поръчката се провали (" + IntegerToString(res.retcode) + ": " + res.comment + ") - " + what;
   return "поръчка изпълнена: " + what + " | тикет " + IntegerToString((long)res.order);
  }

string SideName(int side)
  {
   if(side == 1)
      return "BUY";
   if(side == -1)
      return "SELL";
   return "HOLD";
  }

//--- MQL5\Files\AI_Forest\signals_<account>_<symbol>.csv (UTF-8)
void LogSignal(datetime closed, int side, const double &proba[], double atr, string action)
  {
   string name = AF_DIR + "\\signals_" + IntegerToString(g_login) + "_" + _Symbol + ".csv";
   int h = FileOpen(name, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ, ';', CP_UTF8);
   if(h == INVALID_HANDLE)
     {
      Print("AI Forest: не мога да пиша в MQL5\\Files\\", name, " (грешка ", GetLastError(), ").");
      return;
     }
   if(FileSize(h) == 0)
      FileWriteString(h, "bar_time;side;p_sell;p_hold;p_buy;atr;action\r\n");
   FileSeek(h, 0, SEEK_END);
   StringReplace(action, ";", ",");
   FileWriteString(h, TimeToString(closed) + ";" + SideName(side) + ";" + DoubleToString(proba[0], 6) + ";" +
                   DoubleToString(proba[1], 6) + ";" + DoubleToString(proba[2], 6) + ";" +
                   DoubleToString(atr, 5) + ";" + action + "\r\n");
   FileClose(h);
  }

//+------------------------------------------------------------------+
//| Self-test at start: the signal for the last N bars, in full      |
//| precision: MQL5\Files\AI_Forest\selftest_<account>_<symbol>.csv  |
//| check_ea.py compares it with the Python bot on the same bars.    |
//+------------------------------------------------------------------+
bool SelfTest(int bars)
  {
   MqlRates r[];
   int got = CopyRates(_Symbol, PERIOD_H1, 1, AF_WINDOW + bars - 1, r);
   if(got < AF_WINDOW)
     {
      if(!g_waitLogged)
         Print("AI Forest: самопроверката чака историята да се зареди (", got, " свещи) - ще опитам пак след малко.");
      g_waitLogged = true;
      return false;
     }
   int n = got - AF_WINDOW + 1;
   string name = AF_DIR + "\\selftest_" + IntegerToString(g_login) + "_" + _Symbol + ".csv";
   int h = FileOpen(name, FILE_WRITE | FILE_TXT | FILE_ANSI, ';', CP_UTF8);
   if(h == INVALID_HANDLE)
     {
      Print("AI Forest: не мога да пиша в MQL5\\Files\\", name, " (грешка ", GetLastError(), ").");
      return true; // so that it does not retry forever
     }
   FileWriteString(h, "time,ok,rsi,macd,macd_signal,macd_diff,ema_diff,price_vs_ema_trend,bb_pct,atr_pct," +
                   "stoch_k,stoch_d,adx,returns_1,returns_3,returns_5,atr,p_sell,p_hold,p_buy\r\n");
   double feat[];
   double proba[];
   int valid = 0;
   for(int s = 0; s < n; s++)
     {
      double atr = 0.0;
      bool ok = SignalAt(r, s, feat, proba, atr);
      string line = IntegerToString((long)r[s + AF_WINDOW - 1].time) + (ok ? ",1" : ",0");
      for(int j = 0; j < AF_N_FEATURES; j++)
         line += "," + (ok ? StringFormat("%.17g", feat[j]) : "");
      line += "," + StringFormat("%.17g", atr);
      for(int k = 0; k < AF_N_CLASSES; k++)
         line += "," + (ok ? StringFormat("%.17g", proba[k]) : "");
      FileWriteString(h, line + "\r\n");
      if(ok)
         valid++;
     }
   FileClose(h);
   Print("AI Forest: самопроверка - сигналът за последните ", n, " свещи (", valid, " валидни) е в MQL5\\Files\\",
         name, ". Сравнение с Python: python check_ea.py");
   return true;
  }
//+------------------------------------------------------------------+
