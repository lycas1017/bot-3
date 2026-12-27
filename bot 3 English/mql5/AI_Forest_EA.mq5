//+------------------------------------------------------------------+
//| AI_Forest_EA.mq5                                                 |
//| The same Random Forest signal as the Python bot (live_bot.py),   |
//| but inside MetaTrader 5: works in any account, without Python,   |
//| and can be uploaded to an MQL5 VPS (24/7).                       |
//| Model: AI_Forest_Model.mqh (export_ea.py from model.pkl).        |
//+------------------------------------------------------------------+
#property copyright   "AI Forest bot"
#property version     "1.00"
#property description "Random Forest signal for gold H1 - the same model as the Python bot."
#property description "Sends orders only in a demo account; real accounts are protected by default."

#include "AI_Forest_Model.mqh"
#include "AI_Forest_Core.mqh"

#define AF_WINDOW 300          // the Python bot uses the same number of closed bars
#define AF_DIR    "AI_Forest"  // folder in MQL5\Files for the logs

input group "Safety"
input bool   InpDryRun           = false;     // Sends orders on demo; real accounts stay protected
input bool   InpAllowRealAccount = false;     // Allow trading in a REAL account
input long   InpRealAccountLogin = 0;         // Number of the allowed real account
input group "Signal and risk"
input double InpProbThreshold    = 0.55;      // Min. confidence of the model (up to 1)
input double InpRiskPercent      = 1.0;       // Risk per trade, % of the balance (up to 5)
input double InpMaxDailyLossPct  = 3.0;       // Stop for the day at a loss of, % (up to 20)
input int    InpMaxOpenPositions = 1;         // Max. open positions in the symbol (1-5)
input double InpSlAtrMult        = 1.5;       // Stop Loss = ATR x
input double InpTpAtrMult        = 3.0;       // Take Profit = ATR x
input group "Execution"
input long   InpMagic            = 20260825;  // Magic number
input int    InpDeviationPoints  = 20;        // Allowed deviation, points
input int    InpMaxSignalAgeBars = 2;         // No trade after a break of more than this many bars
input int    InpMaxSignalDelaySec = 300;      // No trade if the bar closed more than this many seconds ago
input bool   InpAllowAnySymbol   = false;     // Allow a symbol other than gold (the model is for gold)
input group "Logs"
input bool   InpLogSignals       = true;      // Write the signals to MQL5\Files\AI_Forest
input int    InpSelfTestBars     = 100;       // At start: the signal for this many past bars (0 = none)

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
      Alert("AI Forest: the model is trained on H1. Put the EA on an H1 chart (now: ", EnumToString(_Period), ").");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(InpRiskPercent <= 0 || InpRiskPercent > 5 || InpMaxDailyLossPct <= 0 || InpMaxDailyLossPct > 20 ||
      InpMaxOpenPositions < 1 || InpMaxOpenPositions > 5 || InpSlAtrMult <= 0 || InpTpAtrMult <= 0 ||
      InpProbThreshold <= 0 || InpProbThreshold > 1 || InpMaxSignalAgeBars < 1 || InpMaxSignalDelaySec < 10)
     {
      Alert("AI Forest: invalid settings (risk up to 5%, daily limit up to 20%, positions 1-5, threshold up to 1).");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(StringFind(_Symbol, "XAU") < 0 && StringFind(_Symbol, "GOLD") < 0)
     {
      if(!InpAllowAnySymbol)
        {
         Alert("AI Forest: the model is trained on gold (XAUUSD), but the chart is ", _Symbol,
               ". Put the EA on a gold chart.");
         return INIT_PARAMETERS_INCORRECT;
        }
      Print("AI Forest: WARNING - the model is trained on gold (XAUUSD), but the chart is ", _Symbol, ".");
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
   Print("AI Forest: the account in MT5 changed (", g_login, " ", g_server, " -> ", login, " ", server, ").");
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
      Print("AI Forest: MT5 is not logged into an account yet - waiting.");
      return;
     }
   ENUM_ACCOUNT_TRADE_MODE mode = (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE);
   bool isDemo = (mode == ACCOUNT_TRADE_MODE_DEMO);
   bool isReal = (mode == ACCOUNT_TRADE_MODE_REAL);
   g_live = !InpDryRun;
   string modeText = InpDryRun ? "DRY RUN (only records)" : "LIVE (sends orders)";
   if(g_live && !isDemo && !(isReal && InpAllowRealAccount && InpRealAccountLogin == g_login))
     {
      g_live = false;
      modeText = isReal ? "WATCHING: a real account that is not allowed"
                        : "WATCHING: a contest account; orders are sent only on demo";
      Print("AI Forest: trading is allowed only in a demo account. The current type is ",
            isReal ? "real." : "contest.");
     }
   if(g_live && (!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED)))
      Print("AI Forest: trading is forbidden - turn on the Algo Trading button in MT5 and ",
            "'Allow Algo Trading' in the settings of the EA.");
   Print("AI Forest: account ", g_login, isReal ? " (real)" : (isDemo ? " (demo)" : " (contest)"),
         ", ", _Symbol, " H1, mode: ",
         modeText, ". Model: ", AF_MODEL_ID);

  }

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(reason == REASON_ACCOUNT)
      Print("AI Forest: the account changed - going on with the new one, the first trade is after the close of the current bar.");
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
      Print("AI Forest: not enough history yet (", got, " of ", AF_WINDOW, " bars) - skipping the bar.");
      return;
     }
   datetime closed = r[AF_WINDOW - 1].time;
   double feat[];
   double proba[];
   double atr = 0.0;
   if(!SignalAt(r, 0, feat, proba, atr))
     {
      Print("AI Forest: the indicators are not defined for bar ", TimeToString(closed), " - skipping.");
      return;
     }
   int best = AF_ArgMax(proba);
   int side = AF_CLASS[best];
   string action;
   long late = (long)(TimeCurrent() - bar); // seconds after the bar's close (by the server's clock)
   if(bar - closed > InpMaxSignalAgeBars * PeriodSeconds(PERIOD_H1))
      action = "the market has just opened after a break - the signal is old, waiting for the next bar";
   else if(late > InpMaxSignalDelaySec)
      action = "the bar closed " + IntegerToString(late / 60) +
               " min ago (was the connection lost?) - the signal is late, waiting for the next bar";
   else
      action = Decide(side, proba[best], atr);
   Print("AI Forest: Bar ", TimeToString(closed), " | Signal=", SideName(side),
         " | confidence=(SELL: ", DoubleToString(proba[0], 2), ", HOLD: ", DoubleToString(proba[1], 2),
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
      return "no signal that is confident enough (threshold " + DoubleToString(InpProbThreshold, 2) + ") - no trade";
   if(DailyLossHit())
      return "the daily loss limit is reached (" + DoubleToString(InpMaxDailyLossPct, 1) + "%) - no new trades today";
   if(CountPositions() >= InpMaxOpenPositions)
      return "there is already an open position - waiting";
   double slDist = atr * InpSlAtrMult;
   double tpDist = atr * InpTpAtrMult;
   double lot = LotForRisk(slDist);
   if(lot <= 0)
      return "the lot is 0 - skipping (the reason is in the message above)";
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
      Print("AI Forest: even the minimum lot ", DoubleToString(vmin, 2), " would risk ", DoubleToString(minRisk, 2), " ",
            AccountInfoString(ACCOUNT_CURRENCY), " (", DoubleToString(minRisk / balance * 100.0, 1),
            "% of the balance), and the limit is ", DoubleToString(InpRiskPercent, 1), "%. Skipping the trade.");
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
      return "no current price - skipping";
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
   string what = (buy ? "BUY " : "SELL ") + DoubleToString(lot, 2) + " lots " + _Symbol + " @ " +
                 DoubleToString(price, _Digits) + " | SL=" + DoubleToString(req.sl, _Digits) +
                 " TP=" + DoubleToString(req.tp, _Digits);
   if(!g_live)
     {
      MqlTradeCheckResult chk;
      ZeroMemory(chk);
      bool ok = OrderCheck(req, chk) && chk.retcode == 0;
      string verdict = ok ? "the broker would accept it (OrderCheck OK)"
                       : "the broker would REFUSE it (" + IntegerToString(chk.retcode) + ": " + chk.comment + ")";
      return "[DRY RUN] I would send " + what + " | " + verdict;
     }
   MqlTradeResult res;
   ZeroMemory(res);
   bool sent = OrderSend(req, res);
   if(!sent || (res.retcode != TRADE_RETCODE_DONE && res.retcode != TRADE_RETCODE_DONE_PARTIAL))
      return "the order failed (" + IntegerToString(res.retcode) + ": " + res.comment + ") - " + what;
   return "order filled: " + what + " | ticket " + IntegerToString((long)res.order);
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
      Print("AI Forest: cannot write to MQL5\\Files\\", name, " (error ", GetLastError(), ").");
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
         Print("AI Forest: the self-test is waiting for the history to load (", got, " bars) - I will try again in a moment.");
      g_waitLogged = true;
      return false;
     }
   int n = got - AF_WINDOW + 1;
   string name = AF_DIR + "\\selftest_" + IntegerToString(g_login) + "_" + _Symbol + ".csv";
   int h = FileOpen(name, FILE_WRITE | FILE_TXT | FILE_ANSI, ';', CP_UTF8);
   if(h == INVALID_HANDLE)
     {
      Print("AI Forest: cannot write to MQL5\\Files\\", name, " (error ", GetLastError(), ").");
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
   Print("AI Forest: self-test - the signal for the last ", n, " bars (", valid, " valid) is in MQL5\\Files\\",
         name, ". Comparison with Python: python check_ea.py");
   return true;
  }
//+------------------------------------------------------------------+
