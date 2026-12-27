//+------------------------------------------------------------------+
//| AI_Forest_Core.mqh                                               |
//| Feature maths of features.py (ta 0.11 / pandas 2.3, same order   |
//| of operations) and Random Forest inference of model.pkl.         |
//| The test harness also compiles this file as C++ and checks it    |
//| against the Python bot on real data, so keep it plain MQL5:      |
//| one array declaration per line, no strings, no MQL5 API calls.   |
//+------------------------------------------------------------------+
#ifndef AF_CORE_MQH
#define AF_CORE_MQH

#define AF_W 14   // RSI / ATR / Stochastic / ADX window

//--- numpy pairwise summation (what pandas .sum()/.mean() use)
double AF_PairwiseSum(const double &a[], int start, int n)
  {
   if(n < 8)
     {
      double res = 0.0;
      for(int i = 0; i < n; i++)
         res += a[start + i];
      return res;
     }
   if(n <= 128)
     {
      double r0 = a[start], r1 = a[start + 1], r2 = a[start + 2], r3 = a[start + 3];
      double r4 = a[start + 4], r5 = a[start + 5], r6 = a[start + 6], r7 = a[start + 7];
      int lim = n - (n % 8);
      int i = 8;
      while(i < lim)
        {
         r0 += a[start + i];
         r1 += a[start + i + 1];
         r2 += a[start + i + 2];
         r3 += a[start + i + 3];
         r4 += a[start + i + 4];
         r5 += a[start + i + 5];
         r6 += a[start + i + 6];
         r7 += a[start + i + 7];
         i += 8;
        }
      double sum = ((r0 + r1) + (r2 + r3)) + ((r4 + r5) + (r6 + r7));
      while(i < n)
        {
         sum += a[start + i];
         i++;
        }
      return sum;
     }
   int n2 = n / 2;
   n2 -= n2 % 8;
   return AF_PairwiseSum(a, start, n2) + AF_PairwiseSum(a, start + n2, n - n2);
  }

//--- pandas ewm(adjust=False, ignore_na=False).mean()
void AF_EwmCom(const double &x[], const int &xv[], int n, double com, int minp, double &out[], int &ov[])
  {
   ArrayResize(out, n);
   ArrayResize(ov, n);
   double alpha = 1.0 / (1.0 + com);
   double old_wt_factor = 1.0 - alpha;
   double new_wt = alpha;
   double weighted = x[0];
   int wvalid = xv[0];
   int nobs = (xv[0] != 0) ? 1 : 0;
   out[0] = weighted;
   ov[0] = (wvalid != 0 && nobs >= minp) ? 1 : 0;
   double old_wt = 1.0;
   for(int i = 1; i < n; i++)
     {
      int is_obs = xv[i];
      double cur = x[i];
      if(is_obs != 0)
         nobs++;
      if(wvalid != 0)
        {
         old_wt *= old_wt_factor;
         if(is_obs != 0)
           {
            if(weighted != cur)
              {
               weighted = old_wt * weighted + new_wt * cur;
               weighted /= (old_wt + new_wt);
              }
            old_wt = 1.0;
           }
        }
      else
         if(is_obs != 0)
           {
            weighted = cur;
            wvalid = 1;
           }
      out[i] = weighted;
      ov[i] = (wvalid != 0 && nobs >= minp) ? 1 : 0;
     }
  }

void AF_EwmSpan(const double &x[], const int &xv[], int n, int span, int minp, double &out[], int &ov[])
  {
   AF_EwmCom(x, xv, n, (span - 1) / 2.0, minp, out, ov);
  }

void AF_EwmAlpha(const double &x[], const int &xv[], int n, double alpha, int minp, double &out[], int &ov[])
  {
   AF_EwmCom(x, xv, n, (1.0 - alpha) / alpha, minp, out, ov);
  }

//--- pandas roll_mean (fixed window, Kahan add/remove). Inputs here are never negative zero.
void AF_RollMean(const double &x[], const int &xv[], int n, int window, int minp, double &out[], int &ov[])
  {
   ArrayResize(out, n);
   ArrayResize(ov, n);
   double comp_add = 0.0, comp_rem = 0.0, sum_x = 0.0;
   int nobs = 0, neg_ct = 0, same = 0;
   int have_prev = (xv[0] != 0) ? 1 : 0;
   double prev_value = x[0];
   for(int i = 0; i < n; i++)
     {
      out[i] = 0.0;
      ov[i] = 0;
      if(i >= window)
        {
         int j = i - window;
         if(xv[j] != 0)
           {
            nobs--;
            double y = -x[j] - comp_rem;
            double t = sum_x + y;
            comp_rem = t - sum_x - y;
            sum_x = t;
            if(x[j] < 0.0)
               neg_ct--;
           }
        }
      if(xv[i] != 0)
        {
         double val = x[i];
         nobs++;
         double y = val - comp_add;
         double t = sum_x + y;
         comp_add = t - sum_x - y;
         sum_x = t;
         if(val < 0.0)
            neg_ct++;
         if(have_prev != 0 && val == prev_value)
            same++;
         else
            same = 1;
         prev_value = val;
         have_prev = 1;
        }
      if(nobs >= minp && nobs > 0)
        {
         double r = sum_x / nobs;
         if(same >= nobs)
            r = prev_value;
         else
            if(neg_ct == 0 && r < 0)
               r = 0.0;
            else
               if(neg_ct == nobs && r > 0)
                  r = 0.0;
         out[i] = r;
         ov[i] = 1;
        }
     }
  }

//--- pandas roll_var (Welford + Kahan, ddof=0), then sqrt. x has no gaps.
void AF_RollStd0(const double &x[], int n, int window, int minp, double &out[], int &ov[])
  {
   ArrayResize(out, n);
   ArrayResize(ov, n);
   double mean_x = 0.0, ssqdm_x = 0.0, nobs = 0.0, comp_add = 0.0, comp_rem = 0.0;
   double prev_value = x[0];
   int same = 0;
   for(int i = 0; i < n; i++)
     {
      out[i] = 0.0;
      ov[i] = 0;
      if(i >= window)
        {
         double rv = x[i - window];
         nobs -= 1.0;
         if(nobs != 0.0)
           {
            double prev_mean_r = mean_x - comp_rem;
            double yr = rv - comp_rem;
            double tr = yr - mean_x;
            comp_rem = tr + mean_x - yr;
            mean_x = mean_x - tr / nobs;
            ssqdm_x = ssqdm_x - (rv - prev_mean_r) * (rv - mean_x);
           }
         else
           {
            mean_x = 0.0;
            ssqdm_x = 0.0;
           }
        }
      double val = x[i];
      nobs += 1.0;
      if(val == prev_value)
         same++;
      else
         same = 1;
      prev_value = val;
      double prev_mean = mean_x - comp_add;
      double y = val - comp_add;
      double t = y - mean_x;
      comp_add = t + mean_x - y;
      mean_x = mean_x + t / nobs;
      ssqdm_x = ssqdm_x + (val - prev_mean) * (val - mean_x);
      if(nobs >= MathMax(minp, 1))
        {
         double var = 0.0;
         if(!(nobs == 1.0 || same >= nobs))
            var = ssqdm_x / (nobs - 0.0);
         out[i] = (var >= 0) ? MathSqrt(var) : 0.0;
         ov[i] = 1;
        }
     }
  }

//+------------------------------------------------------------------+
//| Features of the LAST of n closed bars (oldest first), in the     |
//| FEATURE_COLUMNS order of features.py:                            |
//|  0 rsi 1 macd 2 macd_signal 3 macd_diff 4 ema_diff               |
//|  5 price_vs_ema_trend 6 bb_pct 7 atr_pct 8 stoch_k 9 stoch_d     |
//| 10 adx 11 returns_1 12 returns_3 13 returns_5                    |
//| Returns false if a feature is not defined (too few bars, flat    |
//| prices): then there is no signal for this bar.                   |
//+------------------------------------------------------------------+
bool AF_ComputeLast(const double &h[], const double &l[], const double &c[], int n, double &feat[], double &atr_out)
  {
   ArrayResize(feat, 14);
   atr_out = 0.0;
   if(n < 2 * AF_W + 2 || n > ArraySize(c) || n > ArraySize(h) || n > ArraySize(l))
      return false;
   for(int z = 0; z < n; z++)
      if(!(c[z] > 0.0))
         return false;
   int last = n - 1;

   int allv[];
   ArrayResize(allv, n);
   for(int z = 0; z < n; z++)
      allv[z] = 1;

//--- RSI(14)
   double up[];
   double dn[];
   ArrayResize(up, n);
   ArrayResize(dn, n);
   up[0] = 0.0;
   dn[0] = -0.0;
   for(int i = 1; i < n; i++)
     {
      double d = c[i] - c[i - 1];
      up[i] = (d > 0) ? d : 0.0;
      dn[i] = (d < 0) ? -d : -0.0;
     }
   double eu[];
   int euv[];
   double ed[];
   int edv[];
   AF_EwmAlpha(up, allv, n, 1.0 / AF_W, AF_W, eu, euv);
   AF_EwmAlpha(dn, allv, n, 1.0 / AF_W, AF_W, ed, edv);
   if(euv[last] == 0 || edv[last] == 0)
      return false;
   feat[0] = (ed[last] == 0) ? 100.0 : 100.0 - (100.0 / (1.0 + eu[last] / ed[last]));

//--- EMA 12/26/50, MACD(12, 26, 9)
   double e12[];
   int e12v[];
   double e26[];
   int e26v[];
   double e50[];
   int e50v[];
   AF_EwmSpan(c, allv, n, 12, 12, e12, e12v);
   AF_EwmSpan(c, allv, n, 26, 26, e26, e26v);
   AF_EwmSpan(c, allv, n, 50, 50, e50, e50v);
   double macd[];
   int macdv[];
   ArrayResize(macd, n);
   ArrayResize(macdv, n);
   for(int i = 0; i < n; i++)
     {
      macdv[i] = (e12v[i] != 0 && e26v[i] != 0) ? 1 : 0;
      macd[i] = (macdv[i] != 0) ? e12[i] - e26[i] : 0.0;
     }
   double sig[];
   int sigv[];
   AF_EwmSpan(macd, macdv, n, 9, 9, sig, sigv);
   if(macdv[last] == 0 || sigv[last] == 0 || e50v[last] == 0)
      return false;
   feat[1] = macd[last];
   feat[2] = sig[last];
   feat[3] = macd[last] - sig[last];
   feat[4] = (e12[last] - e26[last]) / c[last];
   feat[5] = (c[last] - e50[last]) / c[last];

//--- Bollinger %b (20, 2), std with ddof = 0
   double mavg[];
   int mavgv[];
   double mstd[];
   int mstdv[];
   AF_RollMean(c, allv, n, 20, 20, mavg, mavgv);
   AF_RollStd0(c, n, 20, 20, mstd, mstdv);
   if(mavgv[last] == 0 || mstdv[last] == 0)
      return false;
   double hb = mavg[last] + 2.0 * mstd[last];
   double lb = mavg[last] - 2.0 * mstd[last];
   if(hb == lb)
      return false;
   feat[6] = (c[last] - lb) / (hb - lb);

//--- ATR(14) as in ta: mean of the first 14 true ranges, then Wilder
   double tr[];
   double atr[];
   ArrayResize(tr, n);
   ArrayResize(atr, n);
   tr[0] = h[0] - l[0];
   for(int i = 1; i < n; i++)
      tr[i] = MathMax(MathMax(h[i] - l[i], MathAbs(h[i] - c[i - 1])), MathAbs(l[i] - c[i - 1]));
   for(int i = 0; i < n; i++)
      atr[i] = 0.0;
   atr[AF_W - 1] = AF_PairwiseSum(tr, 0, AF_W) / AF_W;
   for(int i = AF_W; i < n; i++)
      atr[i] = (atr[i - 1] * (AF_W - 1) + tr[i]) / (double)AF_W;
   atr_out = atr[last];
   feat[7] = atr[last] / c[last];

//--- Stochastic (14, 3)
   double k[];
   int kv[];
   ArrayResize(k, n);
   ArrayResize(kv, n);
   for(int i = 0; i < n; i++)
     {
      k[i] = 0.0;
      kv[i] = 0;
     }
   for(int i = AF_W - 1; i < n; i++)
     {
      double smin = l[i], smax = h[i];
      for(int j = i - AF_W + 1; j <= i; j++)
        {
         smin = MathMin(smin, l[j]);
         smax = MathMax(smax, h[j]);
        }
      if(smax != smin)
        {
         k[i] = (100.0 * (c[i] - smin)) / (smax - smin);
         kv[i] = 1;
        }
     }
   double sd[];
   int sdv[];
   AF_RollMean(k, kv, n, 3, 3, sd, sdv);
   if(kv[last] == 0 || sdv[last] == 0)
      return false;
   feat[8] = k[last];
   feat[9] = sd[last];

//--- ADX(14) exactly as ta 0.11.0 (including its index offsets)
   int m = n - (AF_W - 1);
   double dm[];
   double pos[];
   double neg[];
   ArrayResize(dm, n);
   ArrayResize(pos, n);
   ArrayResize(neg, n);
   dm[0] = 0.0;
   pos[0] = 0.0;
   neg[0] = 0.0;
   for(int i = 1; i < n; i++)
     {
      dm[i] = MathMax(h[i], c[i - 1]) - MathMin(l[i], c[i - 1]);
      double du = h[i] - h[i - 1];
      double dd = l[i - 1] - l[i];
      pos[i] = (du > dd && du > 0) ? du : 0.0;
      neg[i] = (dd > du && dd > 0) ? dd : 0.0;
     }
   double trs[];
   double dip[];
   double din[];
   ArrayResize(trs, m);
   ArrayResize(dip, m);
   ArrayResize(din, m);
   for(int i = 0; i < m; i++)
     {
      trs[i] = 0.0;
      dip[i] = 0.0;
      din[i] = 0.0;
     }
   trs[0] = AF_PairwiseSum(dm, 1, AF_W);
   dip[0] = AF_PairwiseSum(pos, 1, AF_W);
   din[0] = AF_PairwiseSum(neg, 1, AF_W);
   for(int i = 1; i < m - 1; i++)
     {
      trs[i] = trs[i - 1] - (trs[i - 1] / (double)AF_W) + dm[AF_W + i];
      dip[i] = dip[i - 1] - (dip[i - 1] / (double)AF_W) + pos[AF_W + i];
      din[i] = din[i - 1] - (din[i - 1] / (double)AF_W) + neg[AF_W + i];
     }
   double di[];
   ArrayResize(di, m);
   for(int i = 0; i < m; i++)
     {
      double p = (trs[i] != 0) ? 100.0 * (dip[i] / trs[i]) : 0.0;
      double q = (trs[i] != 0) ? 100.0 * (din[i] / trs[i]) : 0.0;
      di[i] = (p + q != 0) ? 100.0 * MathAbs((p - q) / (p + q)) : 0.0;
     }
   double adx[];
   ArrayResize(adx, m);
   for(int i = 0; i < m; i++)
      adx[i] = 0.0;
   adx[AF_W] = AF_PairwiseSum(di, 0, AF_W) / AF_W;
   for(int i = AF_W + 1; i < m; i++)
      adx[i] = ((adx[i - 1] * (AF_W - 1)) + di[i - 1]) / (double)AF_W;
   feat[10] = adx[last - (AF_W - 1)];

//--- returns
   feat[11] = c[last] / c[last - 1] - 1.0;
   feat[12] = c[last] / c[last - 3] - 1.0;
   feat[13] = c[last] / c[last - 5] - 1.0;
   return true;
  }

//+------------------------------------------------------------------+
//| Random Forest: StandardScaler, then float32 inputs like sklearn, |
//| average of the leaf class fractions of all trees.                |
//| Needs AI_Forest_Model.mqh (written by export_ea.py).             |
//+------------------------------------------------------------------+
void AF_PredictProba(const double &feat[], double &proba[])
  {
   ArrayResize(proba, AF_N_CLASSES);
   double xs[AF_N_FEATURES];
   for(int j = 0; j < AF_N_FEATURES; j++)
      xs[j] = (double)(float)((feat[j] - AF_MEAN[j]) / AF_SCALE[j]);
   for(int c = 0; c < AF_N_CLASSES; c++)
      proba[c] = 0.0;
   for(int t = 0; t < AF_N_TREES; t++)
     {
      int node = AF_ROOT[t];
      while(AF_LEFT[node] >= 0)
        {
         if(xs[AF_FEAT[node]] <= AF_THR[node])
            node = AF_LEFT[node];
         else
            node = AF_RIGHT[node];
        }
      for(int c = 0; c < AF_N_CLASSES; c++)
         proba[c] += AF_VALUE[node * AF_N_CLASSES + c];
     }
   for(int c = 0; c < AF_N_CLASSES; c++)
      proba[c] /= AF_N_TREES;
  }

//--- index of the most likely class (first one on a tie, like numpy argmax)
int AF_ArgMax(const double &proba[])
  {
   int best = 0;
   for(int c = 1; c < AF_N_CLASSES; c++)
      if(proba[c] > proba[best])
         best = c;
   return best;
  }

//--- lot that loses at most risk_pct of the balance at the stop loss (risk_manager.compute_lot_size)
double AF_LotForRisk(double balance, double risk_pct, double sl_dist, double money_per_price_per_lot,
                     double vmin, double vmax, double step)
  {
   if(balance <= 0 || sl_dist <= 0 || money_per_price_per_lot <= 0)
      return 0.0;
   if(step <= 0)
      step = 0.01;
   double risk_amount = balance * risk_pct / 100;
   double risk_per_lot = sl_dist * money_per_price_per_lot;
   double lot = MathFloor(risk_amount / risk_per_lot / step + 1e-9) * step;
   lot = MathMin(lot, vmax);
   if(lot < vmin - 1e-9)
      return 0.0;
   int decimals = 0;
   while(decimals < 8 && MathAbs(step - NormalizeDouble(step, decimals)) > 1e-10)
      decimals++;
   return NormalizeDouble(lot, decimals);
  }

#endif // AF_CORE_MQH
