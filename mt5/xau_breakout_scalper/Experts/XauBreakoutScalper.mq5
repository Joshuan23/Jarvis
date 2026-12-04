//+------------------------------------------------------------------+
//| XauBreakoutScalper.mq5                                           |
//|                                                                  |
//| Gold (XAU/USD) two-way scalper.                                  |
//|  * Direction : EMA(fast) vs EMA(slow) on the last COMPLETED       |
//|                trend-timeframe candle (default M5, 20/50).        |
//|  * Entry     : first tick after a signal-timeframe candle         |
//|                (default M1) closes above the highest high (long)  |
//|                or below the lowest low (short) of the preceding   |
//|                N candles (default 10).                            |
//|  * Exits     : broker-side SL = k * ATR(14, M1) from entry,       |
//|                broker-side TP = R * initial stop distance,        |
//|                time exit after T minutes (default 10).            |
//|  * Risk      : fixed % of equity per trade, volume rounded DOWN,  |
//|                skip if min lot exceeds the budget, one position,  |
//|                daily-loss pause, peak-drawdown halt (manual       |
//|                reset), state persisted across restarts.           |
//|  * No martingale, no grids, no averaging into losers.             |
//|                                                                  |
//| Every strategy setting is a HYPOTHESIS to be tested, not a        |
//| recommendation. Performance is unverified until you backtest it   |
//| on your broker's real tick data.                                  |
//+------------------------------------------------------------------+
#property copyright   "XauBreakoutScalper"
#property version     "1.10"
#property description "Gold M1 breakout scalper with M5 EMA trend filter."
#property description "Fixed-fractional risk, daily-loss pause, peak-drawdown halt."
#property description "Demo by default: live trading requires explicit opt-in."

#include <Trade/Trade.mqh>

#define LIVE_CONFIRM_PHRASE "I ACCEPT LIVE TRADING RISK"
#define MAX_RISK_PERCENT    2.0     // hard cap against typos
#define STATE_VERSION       2
#define EA_VERSION          "1.10"
#define STATUS_FILE         "XauBreakoutScalper_status.json"
#define CMD_FILE            "XauBreakoutScalper_cmd.txt"
#define LAUNCH_FILE         "XauBreakoutScalper_launch.txt"

//====================================================================
// Inputs
//====================================================================
input group "=== Live trading safety ==="
input bool   InpAllowLive             = false;   // Allow orders on a REAL account
input string InpLiveConfirm           = "";      // Must equal: I ACCEPT LIVE TRADING RISK

input group "=== Strategy (hypotheses to test) ==="
input ENUM_TIMEFRAMES InpTrendTF      = PERIOD_M5; // Trend timeframe
input int    InpFastEMA               = 20;      // Fast EMA period
input int    InpSlowEMA               = 50;      // Slow EMA period
input ENUM_TIMEFRAMES InpSignalTF     = PERIOD_M1; // Signal / ATR timeframe
input int    InpBreakoutBars          = 10;      // Breakout lookback (candles before the signal candle)
input int    InpAtrPeriod             = 14;      // ATR period
input double InpAtrStopMult           = 1.0;     // Stop distance = mult * ATR
input double InpRewardRisk            = 1.5;     // Target = RR * initial stop distance
input int    InpTimeExitMinutes       = 10;      // Time exit (0 = off)
input bool   InpAllowLongs            = true;    // Allow longs
input bool   InpAllowShorts           = true;    // Allow shorts
input int    InpSignalWindowSec       = 0;       // 0 = only the first tick after close; >0 = retry for N s if spread too wide

input group "=== Session (broker SERVER time) ==="
input int    InpSessionStartHour      = 9;       // Entries allowed from (hour)
input int    InpSessionStartMinute    = 0;       // Entries allowed from (minute)
input int    InpSessionEndHour        = 21;      // Entries allowed until (hour, exclusive)
input int    InpSessionEndMinute      = 0;       // Entries allowed until (minute)

input group "=== Execution filters ==="
input double InpMaxSpreadPrice        = 0.35;    // Max spread at entry, in PRICE units (USD/oz)
input double InpMaxDeviationPrice     = 0.30;    // Max accepted slippage on market orders, PRICE units
input bool   InpReanchorToFill        = true;    // After fill, move SL/TP so distances are from the actual fill

input group "=== Risk ==="
input double InpRiskPercent           = 0.25;    // Risk per trade, % of equity (hard cap 2%)
input double InpCommissionPerLotRT    = 7.0;     // Estimated commission per 1.0 lot round turn, ACCOUNT currency
input double InpEstSlippagePerSide    = 0.05;    // Estimated slippage per side, PRICE units (sizing only)
input double InpMaxLots               = 0.0;     // Optional volume cap (0 = broker max)
input double InpDailyLossPercent      = 1.0;     // Pause until next broker day at this % loss from day-start equity
input double InpPeakDDPercent         = 6.0;     // Halt (manual reset) at this % decline from peak equity
input string InpResetToken            = "";      // Manual reset: enter a NEW value (e.g. today's date) to clear the drawdown halt
input ulong  InpMagic                 = 26120401;// Magic number

input group "=== Research / reporting ==="
input string InpRunTag                = "run";   // Prefix for CSV report files (Common\Files)
input bool   InpWriteCsv              = true;    // Write trades/daily/summary CSVs on deinit
input int    InpMinTradesForScore     = 100;     // OnTester: passes with fewer trades score -1e6
input bool   InpModelCommissionIfZero = false;   // Reports only: charge InpCommissionPerLotRT when the tester charged none (custom symbols)

input group "=== Remote control panel ==="
input bool   InpPanelBridge           = true;    // Write status JSON + accept panel commands (MQL5\Files)
input string InpPanelLaunchId         = "";      // Set by the panel; stale instances with an old id unload themselves

//====================================================================
// Types
//====================================================================
struct RiskState
  {
   datetime          dayStart;
   double            dayStartEquity;
   bool              dailyPaused;
   double            peakEquity;
   bool              haltedDD;
   string            lastResetToken;
   bool              remotePaused;   // new entries paused from the panel
  };

struct DayStat
  {
   datetime          day;
   double            startEq;
   double            minEq;
   double            endEq;
  };

struct DealInfo
  {
   ulong             deal;
   double            spread;
   double            vpu;      // account-currency value of a 1.0 price move for 1.0 lot
   double            equity;   // equity at the moment of the deal
  };

struct TradeRec
  {
   long              posId;
   int               dir;
   datetime          tOpen;
   datetime          tClose;
   double            vol;
   double            pOpen;
   double            outVol;
   double            outVolPrice;
   double            gross;
   double            comm;
   double            swap;
   double            fee;
   double            modeledComm;
   double            spreadIn;
   double            spreadOut;
   double            vpu;
   double            eqOpen;
   long              reason;
  };

//====================================================================
// Globals
//====================================================================
CTrade    g_trade;
RiskState g_state;
bool      g_stateDirty   = false;
datetime  g_lastSave     = 0;

int       g_hFast = INVALID_HANDLE;
int       g_hSlow = INVALID_HANDLE;
int       g_hAtr  = INVALID_HANDLE;

bool      g_tester = false;
bool      g_optim  = false;
bool      g_hedging = true;

double    g_point    = 0.0;
double    g_tickSize = 0.0;
int       g_digits   = 0;

datetime  g_lastSignalBar = 0;
int       g_pendingDir    = 0;
datetime  g_pendingSince  = 0;
bool      g_warnedNoTrade = false;

// statistics
DayStat   g_days[];
DealInfo  g_dealInfo[];
double    g_initEquity   = 0.0;
double    g_statPeak     = 0.0;
double    g_statMaxDDPct = 0.0;
double    g_statMaxDDMoney = 0.0;
datetime  g_firstTick    = 0;
datetime  g_lastTick     = 0;

int g_cSignals = 0, g_cEntries = 0, g_cSkipSpread = 0, g_cSkipMinLot = 0,
    g_cSkipStops = 0, g_cSkipMargin = 0, g_cOrderFail = 0, g_cTimeExits = 0,
    g_cDailyStops = 0, g_cDDHalts = 0;

// lifecycle / panel bridge
bool      g_initOk        = false;   // OnDeinit must not save state of an instance that never initialised
string    g_lockName      = "";
double    g_lockVal       = 0.0;
string    g_msgs[];                  // last messages, shown in the panel
string    g_doneCmdIds[];            // recently processed panel command ids (dedupe)
string    g_lastCmdId     = "";
string    g_lastCmdResult = "";
datetime  g_lastStatus    = 0;
bool      g_tradesDirty   = true;
datetime  g_lastTradesCalc = 0;
string    g_tradesJson    = "[]";
double    g_todayNet      = 0.0;
int       g_todayTrades   = 0;

//====================================================================
// Small helpers
//====================================================================
datetime DayOf(const datetime t) { return (datetime)((long)t - ((long)t % 86400)); }

double RoundToTick(const double p) { return NormalizeDouble(MathRound(p / g_tickSize) * g_tickSize, g_digits); }
double RoundDownTick(const double p) { return NormalizeDouble(MathFloor(p / g_tickSize + 1e-9) * g_tickSize, g_digits); }
double RoundUpTick(const double p) { return NormalizeDouble(MathCeil(p / g_tickSize - 1e-9) * g_tickSize, g_digits); }

int VolumeDigits(const double step)
  {
   int d = 0;
   double s = step;
   while(d < 8 && MathAbs(s - MathRound(s)) > 1e-8)
     { s *= 10.0; d++; }
   return d;
  }

string YMD(const datetime t)
  {
   MqlDateTime dt;
   TimeToStruct(t, dt);
   return StringFormat("%04d%02d%02d", dt.year, dt.mon, dt.day);
  }

// Print + keep for the panel
void Note(const string s)
  {
   Print(s);
   string line = TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS) + "  " + s;
   int n = ArraySize(g_msgs);
   if(n >= 20)
     {
      for(int i = 1; i < n; i++) g_msgs[i - 1] = g_msgs[i];
      g_msgs[n - 1] = line;
     }
   else
     {
      ArrayResize(g_msgs, n + 1);
      g_msgs[n] = line;
     }
  }

double ValuePerPriceUnit(const double price)
  {
   double p = 0.0;
   if(price > 0.0 && OrderCalcProfit(ORDER_TYPE_BUY, _Symbol, 1.0, price, price + 1.0, p) && p > 0.0)
      return p;
   double tv = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   return (g_tickSize > 0.0 ? tv / g_tickSize : 0.0);
  }

bool IsMineSelected()
  {
   return PositionGetString(POSITION_SYMBOL) == _Symbol &&
          (ulong)PositionGetInteger(POSITION_MAGIC) == InpMagic;
  }

int CountMyPositions()
  {
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == 0) continue;
      if(IsMineSelected()) n++;
     }
   return n;
  }

bool HasExposure()
  {
   if(CountMyPositions() > 0) return true;
   // netting account: any position on the symbol blocks us
   if(!g_hedging && PositionSelect(_Symbol)) return true;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      ulong tk = OrderGetTicket(i);
      if(tk == 0) continue;
      if(OrderGetString(ORDER_SYMBOL) == _Symbol && (ulong)OrderGetInteger(ORDER_MAGIC) == InpMagic)
         return true;
     }
   return false;
  }

bool InSession(const datetime t)
  {
   MqlDateTime dt;
   TimeToStruct(t, dt);
   int m = dt.hour * 60 + dt.min;
   int s = InpSessionStartHour * 60 + InpSessionStartMinute;
   int e = InpSessionEndHour * 60 + InpSessionEndMinute;
   if(s == e) return true;
   if(s < e)  return (m >= s && m < e);
   return (m >= s || m < e);           // window wraps midnight
  }

//====================================================================
// Persistent state (file + global variable mirror for the halt flag)
//====================================================================
string StateFileName()
  {
   return StringFormat("XauBreakoutScalper_%I64d_%s_%I64u.state",
                       AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagic);
  }

string HaltGVName()
  {
   return StringFormat("XBS_HALT_%I64d_%s_%I64u", AccountInfoInteger(ACCOUNT_LOGIN), _Symbol, InpMagic);
  }

bool SaveState()
  {
   g_stateDirty = false;
   if(g_tester) return true;
   g_lastSave = TimeLocal();

   GlobalVariableSet(HaltGVName(), g_state.haltedDD ? 1.0 : 0.0);
   GlobalVariablesFlush();

   string fn  = StateFileName();
   string tmp = fn + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE)
     { PrintFormat("SaveState: cannot open %s, err %d", tmp, GetLastError()); return false; }
   FileWriteString(h, StringFormat("version=%d\r\n", STATE_VERSION));
   FileWriteString(h, StringFormat("dayStart=%I64d\r\n", (long)g_state.dayStart));
   FileWriteString(h, StringFormat("dayStartEquity=%.8f\r\n", g_state.dayStartEquity));
   FileWriteString(h, StringFormat("dailyPaused=%d\r\n", g_state.dailyPaused ? 1 : 0));
   FileWriteString(h, StringFormat("peakEquity=%.8f\r\n", g_state.peakEquity));
   FileWriteString(h, StringFormat("haltedDD=%d\r\n", g_state.haltedDD ? 1 : 0));
   FileWriteString(h, "lastResetToken=" + g_state.lastResetToken + "\r\n");
   FileWriteString(h, StringFormat("remotePaused=%d\r\n", g_state.remotePaused ? 1 : 0));
   FileClose(h);
   if(!FileMove(tmp, 0, fn, FILE_REWRITE))
     { PrintFormat("SaveState: cannot move %s -> %s, err %d", tmp, fn, GetLastError()); return false; }
   return true;
  }

bool LoadState()
  {
   string fn = StateFileName();
   if(!FileIsExist(fn)) return false;
   int h = FileOpen(fn, FILE_READ | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE) return false;
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      int eq = StringFind(line, "=");
      if(eq <= 0) continue;
      string k = StringSubstr(line, 0, eq);
      string v = StringSubstr(line, eq + 1);
      StringTrimLeft(v); StringTrimRight(v);
      if(k == "dayStart")            g_state.dayStart       = (datetime)StringToInteger(v);
      else if(k == "dayStartEquity") g_state.dayStartEquity = StringToDouble(v);
      else if(k == "dailyPaused")    g_state.dailyPaused    = (StringToInteger(v) != 0);
      else if(k == "peakEquity")     g_state.peakEquity     = StringToDouble(v);
      else if(k == "haltedDD")       g_state.haltedDD       = (StringToInteger(v) != 0);
      else if(k == "lastResetToken") g_state.lastResetToken = v;
      else if(k == "remotePaused")   g_state.remotePaused   = (StringToInteger(v) != 0);
     }
   FileClose(h);
   return true;
  }

//====================================================================
// Closing
//====================================================================
void CloseAllMine(const string why)
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !IsMineSelected()) continue;
      if(!g_trade.PositionClose(tk))
         PrintFormat("Close #%I64u (%s) failed: %u %s", tk, why, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      else
         PrintFormat("Closed #%I64u: %s", tk, why);
     }
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      ulong tk = OrderGetTicket(i);
      if(tk == 0) continue;
      if(OrderGetString(ORDER_SYMBOL) == _Symbol && (ulong)OrderGetInteger(ORDER_MAGIC) == InpMagic)
         g_trade.OrderDelete(tk);
     }
  }

//====================================================================
// Risk state machine (daily-loss pause, peak-drawdown halt)
//====================================================================
void UpdateRiskState()
  {
   datetime now = TimeCurrent();
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   if(eq <= 0.0) return;

   datetime day = DayOf(now);
   if(day != g_state.dayStart)
     {
      g_state.dayStart       = day;
      g_state.dayStartEquity = eq;
      if(g_state.dailyPaused)
         PrintFormat("New broker day %s: daily-loss pause cleared.", TimeToString(day, TIME_DATE));
      g_state.dailyPaused = false;
      g_stateDirty = true;
     }

   if(eq > g_state.peakEquity)
     {
      // persist meaningful new peaks; tiny increments are saved by the periodic flush
      if(g_state.peakEquity <= 0.0 || eq >= g_state.peakEquity * 1.0005) g_stateDirty = true;
      g_state.peakEquity = eq;
     }

   if(!g_state.haltedDD && g_state.peakEquity > 0.0 &&
      eq <= g_state.peakEquity * (1.0 - InpPeakDDPercent / 100.0))
     {
      g_state.haltedDD = true;
      g_cDDHalts++;
      g_stateDirty = true;
      string msg = StringFormat("PEAK DRAWDOWN HALT: equity %.2f <= %.2f%% below peak %.2f. Manual reset required (InpResetToken).",
                                eq, InpPeakDDPercent, g_state.peakEquity);
      Note(msg);
      if(!g_tester) Alert(msg);
     }

   if(!g_state.dailyPaused && g_state.dayStartEquity > 0.0 &&
      eq <= g_state.dayStartEquity * (1.0 - InpDailyLossPercent / 100.0))
     {
      g_state.dailyPaused = true;
      g_cDailyStops++;
      g_stateDirty = true;
      string msg = StringFormat("DAILY LOSS PAUSE: equity %.2f is %.2f%% below day start %.2f. Paused until next broker day.",
                                eq, InpDailyLossPercent, g_state.dayStartEquity);
      Note(msg);
      if(!g_tester) Alert(msg);
     }

   if(g_state.haltedDD || g_state.dailyPaused)
      if(CountMyPositions() > 0)
         CloseAllMine(g_state.haltedDD ? "peak drawdown halt" : "daily loss pause");

   if(g_stateDirty) SaveState();
  }

//====================================================================
// Position management: time exit
//====================================================================
void ManagePositions()
  {
   if(InpTimeExitMinutes <= 0) return;
   datetime now = TimeCurrent();
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !IsMineSelected()) continue;
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      if((long)now - (long)opened >= (long)InpTimeExitMinutes * 60)
        {
         if(g_trade.PositionClose(tk)) g_cTimeExits++;
         else PrintFormat("Time exit close #%I64u failed: %u %s", tk, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
        }
     }
  }

//====================================================================
// Signal
//====================================================================
int EvaluateSignal(const datetime newBarTime)
  {
   // Last COMPLETED trend candle: the one containing (newBarTime - trendPeriod)
   int    tfSec  = PeriodSeconds(InpTrendTF);
   int    shiftT = iBarShift(_Symbol, InpTrendTF, newBarTime - tfSec, false);
   if(shiftT < 0) return 0;
   datetime tOpen = iTime(_Symbol, InpTrendTF, shiftT);
   if(tOpen == 0 || (long)tOpen + tfSec > (long)newBarTime) return 0;   // not closed yet / no data
   if(BarsCalculated(g_hFast) <= shiftT || BarsCalculated(g_hSlow) <= shiftT) return 0;

   double f[1], s[1];
   if(CopyBuffer(g_hFast, 0, shiftT, 1, f) != 1) return 0;
   if(CopyBuffer(g_hSlow, 0, shiftT, 1, s) != 1) return 0;
   int trend = (f[0] > s[0]) ? 1 : ((f[0] < s[0]) ? -1 : 0);
   if(trend == 0) return 0;

   int n = InpBreakoutBars;
   double hi[], lo[], cl[];
   if(CopyHigh(_Symbol, InpSignalTF, 2, n, hi) != n) return 0;
   if(CopyLow(_Symbol, InpSignalTF, 2, n, lo) != n)  return 0;
   if(CopyClose(_Symbol, InpSignalTF, 1, 1, cl) != 1) return 0;

   if(trend > 0 && InpAllowLongs  && cl[0] > hi[ArrayMaximum(hi)]) return 1;
   if(trend < 0 && InpAllowShorts && cl[0] < lo[ArrayMinimum(lo)]) return -1;
   return 0;
  }

//====================================================================
// Position sizing
//====================================================================
bool CalcLots(const ENUM_ORDER_TYPE type, const double entry, const double sl, double &lots, string &why)
  {
   lots = 0.0;
   double eq     = AccountInfoDouble(ACCOUNT_EQUITY);
   double budget = eq * InpRiskPercent / 100.0;
   string ccy    = AccountInfoString(ACCOUNT_CURRENCY);

   double pl = 0.0;
   if(!OrderCalcProfit(type, _Symbol, 1.0, entry, sl, pl))
     { why = StringFormat("OrderCalcProfit failed (%d)", GetLastError()); return false; }
   double lossPerLot = MathAbs(pl);

   double slipPerLot = 0.0;
   if(InpEstSlippagePerSide > 0.0)
     {
      double exitPx = (type == ORDER_TYPE_BUY) ? entry - 2.0 * InpEstSlippagePerSide
                                               : entry + 2.0 * InpEstSlippagePerSide;
      double sp = 0.0;
      if(!OrderCalcProfit(type, _Symbol, 1.0, entry, exitPx, sp))
        { why = StringFormat("OrderCalcProfit(slippage) failed (%d)", GetLastError()); return false; }
      slipPerLot = MathAbs(sp);
     }
   double perLot = lossPerLot + slipPerLot + MathMax(0.0, InpCommissionPerLotRT);
   if(perLot <= 0.0) { why = "non-positive per-lot risk"; return false; }

   double vmin  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double vstep = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(vstep <= 0.0) vstep = vmin;

   double raw = budget / perLot;
   double v   = MathFloor(raw / vstep + 1e-9) * vstep;          // round DOWN (epsilon only absorbs float error)
   if(InpMaxLots > 0.0) v = MathMin(v, MathFloor(InpMaxLots / vstep + 1e-9) * vstep);
   v = MathMin(v, vmax);
   if(v < vmin - 1e-12)
     {
      g_cSkipMinLot++;
      why = StringFormat("min lot %.2f would risk %.2f %s > budget %.2f %s (per-lot risk %.2f incl. costs)",
                         vmin, vmin * perLot, ccy, budget, ccy, perLot);
      return false;
     }

   double m = 0.0;
   if(OrderCalcMargin(type, _Symbol, v, entry, m) && m > 0.0)
     {
      double freeM = AccountInfoDouble(ACCOUNT_MARGIN_FREE) * 0.90;
      if(m > freeM)
        {
         double perLotM = m / v;
         v = MathFloor(freeM / perLotM / vstep + 1e-9) * vstep;
         if(v < vmin - 1e-12)
           {
            g_cSkipMargin++;
            why = StringFormat("insufficient free margin for min lot (need %.2f/lot, free %.2f)", perLotM, freeM);
            return false;
           }
        }
     }
   lots = NormalizeDouble(v, VolumeDigits(vstep));
   return (lots > 0.0);
  }

//====================================================================
// Entry
//====================================================================
void ReanchorToFill(const int dir, const double dist)
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || !IsMineSelected()) continue;
      double fill  = PositionGetDouble(POSITION_PRICE_OPEN);
      double curSL = PositionGetDouble(POSITION_SL);
      double wantSL = (dir > 0) ? RoundDownTick(fill - dist) : RoundUpTick(fill + dist);
      double wantTP = (dir > 0) ? RoundToTick(fill + InpRewardRisk * dist) : RoundToTick(fill - InpRewardRisk * dist);
      if(MathAbs(wantSL - curSL) < g_tickSize * 0.5) return;
      MqlTick tick;
      if(!SymbolInfoTick(_Symbol, tick)) return;
      double minGap = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * g_point;
      bool ok = (dir > 0) ? (wantSL < tick.bid - minGap && wantTP > tick.bid + minGap)
                          : (wantSL > tick.ask + minGap && wantTP < tick.ask - minGap);
      if(!ok) return;   // keep the original broker-side stops
      if(!g_trade.PositionModify(tk, wantSL, wantTP))
         PrintFormat("Re-anchor #%I64u failed: %u %s", tk, g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      return;
     }
  }

// returns 1 entered, 0 retryable rejection (spread), -1 final rejection
int ExecuteEntry(const int dir)
  {
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick) || tick.bid <= 0.0 || tick.ask <= 0.0) return 0;

   double spread = tick.ask - tick.bid;
   if(spread > InpMaxSpreadPrice + 1e-9) { g_cSkipSpread++; return 0; }

   double atr[1];
   if(CopyBuffer(g_hAtr, 0, 1, 1, atr) != 1 || atr[0] <= 0.0) return -1;
   double dist = InpAtrStopMult * atr[0];

   double stopsLvl = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * g_point;
   if(dist < spread + stopsLvl + g_tickSize) { g_cSkipStops++; return -1; }

   ENUM_ORDER_TYPE type = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   double entry = (dir > 0) ? tick.ask : tick.bid;
   double sl = (dir > 0) ? RoundDownTick(entry - dist) : RoundUpTick(entry + dist);
   double tp = (dir > 0) ? RoundToTick(entry + InpRewardRisk * dist) : RoundToTick(entry - InpRewardRisk * dist);

   double lots = 0.0;
   string why  = "";
   if(!CalcLots(type, entry, sl, lots, why))
     { Note(StringFormat("Skip %s signal: %s", dir > 0 ? "BUY" : "SELL", why)); return -1; }

   string cmt = StringFormat("XBS %s atr=%.2f", dir > 0 ? "L" : "S", atr[0]);
   bool sent = (dir > 0) ? g_trade.Buy(lots, _Symbol, entry, sl, tp, cmt)
                         : g_trade.Sell(lots, _Symbol, entry, sl, tp, cmt);
   uint rc = g_trade.ResultRetcode();
   if(!sent || (rc != TRADE_RETCODE_DONE && rc != TRADE_RETCODE_DONE_PARTIAL && rc != TRADE_RETCODE_PLACED))
     {
      g_cOrderFail++;
      Note(StringFormat("Order failed: %u %s (lots %.2f sl %.2f tp %.2f spread %.2f)",
                        rc, g_trade.ResultRetcodeDescription(), lots, sl, tp, spread));
      return -1;
     }
   g_cEntries++;
   Note(StringFormat("Opened %s %.2f lots @ %s, SL %s, TP %s", dir > 0 ? "BUY" : "SELL", lots,
                     DoubleToString(g_trade.ResultPrice() > 0 ? g_trade.ResultPrice() : entry, g_digits),
                     DoubleToString(sl, g_digits), DoubleToString(tp, g_digits)));
   if(InpReanchorToFill) ReanchorToFill(dir, dist);
   return 1;
  }

bool TradingPermitted()
  {
   if(g_tester) return true;
   bool ok = TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) && MQLInfoInteger(MQL_TRADE_ALLOWED) &&
             AccountInfoInteger(ACCOUNT_TRADE_EXPERT) && AccountInfoInteger(ACCOUNT_TRADE_ALLOWED);
   if(!ok && !g_warnedNoTrade)
     {
      Print("Algo trading is not permitted (terminal button, EA properties, or account). No orders will be sent.");
      g_warnedNoTrade = true;
     }
   if(ok) g_warnedNoTrade = false;
   return ok;
  }

void CheckEntry()
  {
   datetime barT = iTime(_Symbol, InpSignalTF, 0);
   if(barT == 0) return;
   datetime now = TimeCurrent();

   if(barT != g_lastSignalBar)
     {
      g_lastSignalBar = barT;
      g_pendingDir    = 0;
      if(!g_state.haltedDD && !g_state.dailyPaused && !g_state.remotePaused && InSession(now) && !HasExposure())
        {
         int sig = EvaluateSignal(barT);
         if(sig != 0) { g_pendingDir = sig; g_pendingSince = now; g_cSignals++; }
        }
     }

   if(g_pendingDir == 0) return;
   if(g_state.haltedDD || g_state.dailyPaused || g_state.remotePaused || HasExposure() || !InSession(now) || !TradingPermitted())
     { g_pendingDir = 0; return; }
   if(SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE) != SYMBOL_TRADE_MODE_FULL)
     {
      ENUM_SYMBOL_TRADE_MODE m = (ENUM_SYMBOL_TRADE_MODE)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE);
      if(!((m == SYMBOL_TRADE_MODE_LONGONLY && g_pendingDir > 0) || (m == SYMBOL_TRADE_MODE_SHORTONLY && g_pendingDir < 0)))
        { g_pendingDir = 0; return; }
     }

   int r = ExecuteEntry(g_pendingDir);
   if(r != 0) { g_pendingDir = 0; return; }
   // retryable (spread): keep only while inside the optional window
   if(InpSignalWindowSec <= 0 || (long)now - (long)g_pendingSince > InpSignalWindowSec)
      g_pendingDir = 0;
  }

//====================================================================
// Statistics
//====================================================================
void StatsOnTick()
  {
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   datetime now = TimeCurrent();
   if(g_firstTick == 0) { g_firstTick = now; g_initEquity = eq; g_statPeak = eq; }
   g_lastTick = now;

   datetime d = DayOf(now);
   int n = ArraySize(g_days);
   if(n == 0 || g_days[n - 1].day != d)
     {
      ArrayResize(g_days, n + 1, 512);
      g_days[n].day = d; g_days[n].startEq = eq; g_days[n].minEq = eq; g_days[n].endEq = eq;
     }
   else
     {
      if(eq < g_days[n - 1].minEq) g_days[n - 1].minEq = eq;
      g_days[n - 1].endEq = eq;
     }

   if(eq > g_statPeak) g_statPeak = eq;
   double dd = g_statPeak - eq;
   if(dd > g_statMaxDDMoney) g_statMaxDDMoney = dd;
   if(g_statPeak > 0.0 && dd / g_statPeak * 100.0 > g_statMaxDDPct) g_statMaxDDPct = dd / g_statPeak * 100.0;
  }

int FindDealInfo(const ulong deal)
  {
   for(int i = ArraySize(g_dealInfo) - 1; i >= 0; i--)
      if(g_dealInfo[i].deal == deal) return i;
   return -1;
  }

void WriteReports()
  {
   if(!InpWriteCsv || g_optim || g_firstTick == 0) return;
   if(!HistorySelect(0, TimeCurrent() + 86400)) { Print("HistorySelect failed"); return; }

   TradeRec recs[];
   int nr = 0;
   int total = HistoryDealsTotal();
   for(int i = 0; i < total; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0) continue;
      if(HistoryDealGetString(d, DEAL_SYMBOL) != _Symbol) continue;
      long type = HistoryDealGetInteger(d, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL) continue;
      long entry = HistoryDealGetInteger(d, DEAL_ENTRY);
      long pos   = HistoryDealGetInteger(d, DEAL_POSITION_ID);
      int  di    = FindDealInfo(d);

      if(entry == DEAL_ENTRY_IN)
        {
         if((ulong)HistoryDealGetInteger(d, DEAL_MAGIC) != InpMagic) continue;
         ArrayResize(recs, nr + 1, 512);
         recs[nr].posId  = pos;
         recs[nr].dir    = (type == DEAL_TYPE_BUY) ? 1 : -1;
         recs[nr].tOpen  = (datetime)HistoryDealGetInteger(d, DEAL_TIME);
         recs[nr].tClose = 0;
         recs[nr].vol    = HistoryDealGetDouble(d, DEAL_VOLUME);
         recs[nr].pOpen  = HistoryDealGetDouble(d, DEAL_PRICE);
         recs[nr].outVol = 0.0;
         recs[nr].outVolPrice = 0.0;
         recs[nr].gross  = HistoryDealGetDouble(d, DEAL_PROFIT);
         recs[nr].comm   = HistoryDealGetDouble(d, DEAL_COMMISSION);
         recs[nr].swap   = HistoryDealGetDouble(d, DEAL_SWAP);
         recs[nr].fee    = HistoryDealGetDouble(d, DEAL_FEE);
         recs[nr].modeledComm = 0.0;
         recs[nr].spreadIn  = (di >= 0) ? g_dealInfo[di].spread : 0.0;
         recs[nr].spreadOut = 0.0;
         recs[nr].vpu    = (di >= 0) ? g_dealInfo[di].vpu : ValuePerPriceUnit(recs[nr].pOpen);
         recs[nr].eqOpen = (di >= 0) ? g_dealInfo[di].equity : 0.0;
         recs[nr].reason = -1;
         nr++;
        }
      else
        {
         int idx = -1;
         for(int k = nr - 1; k >= 0; k--) if(recs[k].posId == pos) { idx = k; break; }
         if(idx < 0) continue;
         double v = HistoryDealGetDouble(d, DEAL_VOLUME);
         recs[idx].outVol      += v;
         recs[idx].outVolPrice += v * HistoryDealGetDouble(d, DEAL_PRICE);
         recs[idx].tClose = (datetime)HistoryDealGetInteger(d, DEAL_TIME);
         recs[idx].gross += HistoryDealGetDouble(d, DEAL_PROFIT);
         recs[idx].comm  += HistoryDealGetDouble(d, DEAL_COMMISSION);
         recs[idx].swap  += HistoryDealGetDouble(d, DEAL_SWAP);
         recs[idx].fee   += HistoryDealGetDouble(d, DEAL_FEE);
         recs[idx].reason = HistoryDealGetInteger(d, DEAL_REASON);
         if(di >= 0) recs[idx].spreadOut = g_dealInfo[di].spread;
        }
     }

   // aggregate
   int    nClosed = 0, nWin = 0;
   double sumNet = 0.0, sumWin = 0.0, sumLoss = 0.0, slipDenom = 0.0, spreadCost = 0.0, sumModeled = 0.0;
   for(int i = 0; i < nr; i++)
     {
      if(recs[i].tClose == 0) continue;   // still open
      if(InpModelCommissionIfZero && recs[i].comm == 0.0)
         recs[i].modeledComm = -InpCommissionPerLotRT * recs[i].vol;
      double net = recs[i].gross + recs[i].comm + recs[i].swap + recs[i].fee + recs[i].modeledComm;
      nClosed++;
      sumNet += net;
      sumModeled += recs[i].modeledComm;
      if(net > 0) { nWin++; sumWin += net; } else sumLoss += -net;
      slipDenom  += 2.0 * recs[i].vol * recs[i].vpu;
      spreadCost += recs[i].vol * recs[i].vpu * (recs[i].spreadIn + recs[i].spreadOut) / 2.0;
     }

   double finalEq   = AccountInfoDouble(ACCOUNT_EQUITY) + sumModeled;
   double netRetPct = (g_initEquity > 0.0) ? (finalEq - g_initEquity) / g_initEquity * 100.0 : 0.0;
   double avgNet    = (nClosed > 0) ? sumNet / nClosed : 0.0;
   double beSlip    = (sumNet > 0.0 && slipDenom > 0.0) ? sumNet / slipDenom : 0.0;
   double net2x     = sumNet - spreadCost;

   double worstDayPct = 0.0, worstIntraPct = 0.0;
   datetime worstDay = 0;
   for(int i = 0; i < ArraySize(g_days); i++)
     {
      if(g_days[i].startEq <= 0.0) continue;
      double p  = (g_days[i].endEq - g_days[i].startEq) / g_days[i].startEq * 100.0;
      double pi = (g_days[i].minEq - g_days[i].startEq) / g_days[i].startEq * 100.0;
      if(p < worstDayPct) { worstDayPct = p; worstDay = g_days[i].day; }
      if(pi < worstIntraPct) worstIntraPct = pi;
     }

   string ccy  = AccountInfoString(ACCOUNT_CURRENCY);
   string base = StringFormat("%s_%s_%s-%s", InpRunTag, _Symbol, YMD(g_firstTick), YMD(g_lastTick));

   int h = FileOpen(base + "_trades.csv", FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(h != INVALID_HANDLE)
     {
      FileWrite(h, "position_id", "dir", "open_time", "close_time", "volume", "open_price", "close_price",
                "gross", "commission", "swap", "fee", "modeled_commission", "net",
                "spread_in", "spread_out", "value_per_price_unit_per_lot", "equity_at_open", "exit_reason");
      for(int i = 0; i < nr; i++)
        {
         if(recs[i].tClose == 0) continue;
         double net = recs[i].gross + recs[i].comm + recs[i].swap + recs[i].fee + recs[i].modeledComm;
         string rsn = (recs[i].reason == DEAL_REASON_SL) ? "SL" : (recs[i].reason == DEAL_REASON_TP) ? "TP" :
                      (recs[i].reason == DEAL_REASON_EXPERT) ? "EA" : IntegerToString(recs[i].reason);
         FileWrite(h, recs[i].posId, recs[i].dir,
                   TimeToString(recs[i].tOpen, TIME_DATE | TIME_SECONDS), TimeToString(recs[i].tClose, TIME_DATE | TIME_SECONDS),
                   DoubleToString(recs[i].vol, 2), DoubleToString(recs[i].pOpen, g_digits),
                   DoubleToString(recs[i].outVol > 0 ? recs[i].outVolPrice / recs[i].outVol : 0.0, g_digits),
                   DoubleToString(recs[i].gross, 2), DoubleToString(recs[i].comm, 2), DoubleToString(recs[i].swap, 2),
                   DoubleToString(recs[i].fee, 2), DoubleToString(recs[i].modeledComm, 2), DoubleToString(net, 2),
                   DoubleToString(recs[i].spreadIn, g_digits), DoubleToString(recs[i].spreadOut, g_digits),
                   DoubleToString(recs[i].vpu, 4), DoubleToString(recs[i].eqOpen, 2), rsn);
        }
      FileClose(h);
     }
   else PrintFormat("Cannot write trades CSV, err %d", GetLastError());

   h = FileOpen(base + "_daily.csv", FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(h != INVALID_HANDLE)
     {
      FileWrite(h, "date", "start_equity", "min_equity", "end_equity", "day_pnl_pct", "intraday_worst_pct");
      for(int i = 0; i < ArraySize(g_days); i++)
        {
         double s = g_days[i].startEq;
         FileWrite(h, TimeToString(g_days[i].day, TIME_DATE), DoubleToString(s, 2), DoubleToString(g_days[i].minEq, 2),
                   DoubleToString(g_days[i].endEq, 2),
                   DoubleToString(s > 0 ? (g_days[i].endEq - s) / s * 100.0 : 0.0, 4),
                   DoubleToString(s > 0 ? (g_days[i].minEq - s) / s * 100.0 : 0.0, 4));
        }
      FileClose(h);
     }

   h = FileOpen(base + "_summary.csv", FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(h != INVALID_HANDLE)
     {
      FileWrite(h, "key", "value");
      FileWrite(h, "symbol", _Symbol);
      FileWrite(h, "account_currency", ccy);
      FileWrite(h, "first_tick", TimeToString(g_firstTick, TIME_DATE | TIME_SECONDS));
      FileWrite(h, "last_tick", TimeToString(g_lastTick, TIME_DATE | TIME_SECONDS));
      FileWrite(h, "initial_equity", DoubleToString(g_initEquity, 2));
      FileWrite(h, "final_equity_incl_modeled_comm", DoubleToString(finalEq, 2));
      FileWrite(h, "net_return_pct", DoubleToString(netRetPct, 4));
      FileWrite(h, "max_equity_dd_pct", DoubleToString(g_statMaxDDPct, 4));
      FileWrite(h, "max_equity_dd_money", DoubleToString(g_statMaxDDMoney, 2));
      FileWrite(h, "worst_day_close_to_close_pct", DoubleToString(worstDayPct, 4));
      FileWrite(h, "worst_day_date", worstDay > 0 ? TimeToString(worstDay, TIME_DATE) : "");
      FileWrite(h, "worst_intraday_pct", DoubleToString(worstIntraPct, 4));
      FileWrite(h, "trades", IntegerToString(nClosed));
      FileWrite(h, "win_rate_pct", DoubleToString(nClosed > 0 ? 100.0 * nWin / nClosed : 0.0, 2));
      FileWrite(h, "profit_factor", DoubleToString(sumLoss > 0 ? sumWin / sumLoss : 0.0, 3));
      FileWrite(h, "net_profit", DoubleToString(sumNet, 2));
      FileWrite(h, "avg_net_per_trade", DoubleToString(avgNet, 4));
      FileWrite(h, "breakeven_extra_slippage_per_side_price", DoubleToString(beSlip, 4));
      FileWrite(h, "approx_net_profit_if_spread_doubled", DoubleToString(net2x, 2));
      FileWrite(h, "modeled_commission_total", DoubleToString(sumModeled, 2));
      FileWrite(h, "signals", IntegerToString(g_cSignals));
      FileWrite(h, "entries", IntegerToString(g_cEntries));
      FileWrite(h, "skip_spread", IntegerToString(g_cSkipSpread));
      FileWrite(h, "skip_min_lot", IntegerToString(g_cSkipMinLot));
      FileWrite(h, "skip_stops_level", IntegerToString(g_cSkipStops));
      FileWrite(h, "skip_margin", IntegerToString(g_cSkipMargin));
      FileWrite(h, "order_failures", IntegerToString(g_cOrderFail));
      FileWrite(h, "time_exits", IntegerToString(g_cTimeExits));
      FileWrite(h, "daily_loss_pauses", IntegerToString(g_cDailyStops));
      FileWrite(h, "peak_dd_halts", IntegerToString(g_cDDHalts));
      FileClose(h);
     }

   PrintFormat("=== %s | %s .. %s ===", base, TimeToString(g_firstTick), TimeToString(g_lastTick));
   PrintFormat("Trades %d | Net return %.2f%% | Max equity DD %.2f%% | Worst day %.2f%% | Avg net/trade %.2f %s",
               nClosed, netRetPct, g_statMaxDDPct, worstDayPct, avgNet, ccy);
   PrintFormat("Break-even extra slippage per side: %.3f price units | Approx net if spread doubled: %.2f %s (net now %.2f)",
               beSlip, net2x, ccy, sumNet);
   PrintFormat("Signals %d, entries %d, skipped: spread %d, min-lot %d, stops %d, margin %d, failures %d; daily pauses %d, DD halts %d",
               g_cSignals, g_cEntries, g_cSkipSpread, g_cSkipMinLot, g_cSkipStops, g_cSkipMargin, g_cOrderFail, g_cDailyStops, g_cDDHalts);
   PrintFormat("CSV files written to the terminal Common\\Files folder with prefix %s", base);
  }

//====================================================================
// Remote control panel bridge (live/demo only, never in the tester)
//  * status : MQL5\Files\XauBreakoutScalper_status.json, rewritten every 2 s
//  * command: MQL5\Files\XauBreakoutScalper_cmd.txt, lines "<id> <command>"
//             commands: pause | resume | close_all | reset_dd
//  * launch : MQL5\Files\XauBreakoutScalper_launch.txt holds the panel's
//             current launch id; an instance started with another id (e.g.
//             restored from an old chart profile) unloads itself.
//====================================================================
string JStr(const string s)
  {
   string o = "\"";
   int n = StringLen(s);
   for(int i = 0; i < n; i++)
     {
      ushort c = StringGetCharacter(s, i);
      if(c == '"')       o += "\\\"";
      else if(c == '\\') o += "\\\\";
      else if(c < 32)    o += " ";
      else               o += ShortToString(c);
     }
   return o + "\"";
  }

string JNum(const double v, const int digits = 2)
  {
   if(!MathIsValidNumber(v)) return "null";
   return DoubleToString(v, digits);
  }

string JBool(const bool b) { return b ? "true" : "false"; }

bool WriteTextAtomic(const string name, const string text)
  {
   string tmp = name + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE) return false;
   FileWriteString(h, text);
   FileClose(h);
   return FileMove(tmp, 0, name, FILE_REWRITE);   // may fail while the panel is reading; retried next cycle
  }

string ReadFirstLine(const string name)
  {
   if(!FileIsExist(name)) return "";
   int h = FileOpen(name, FILE_READ | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
   if(h == INVALID_HANDLE) return "";
   string line = FileIsEnding(h) ? "" : FileReadString(h);
   FileClose(h);
   StringTrimLeft(line); StringTrimRight(line);
   return line;
  }

bool AcquireInstanceLock()
  {
   g_lockName = StringFormat("XBS_LOCK_%s_%I64u", _Symbol, InpMagic);
   g_lockVal  = (double)(ChartID() % 1000000007) + 1.0;
   if(!GlobalVariableCheck(g_lockName)) GlobalVariableTemp(g_lockName);   // temp: vanishes when the terminal closes
   if(GlobalVariableSetOnCondition(g_lockName, g_lockVal, 0.0)) return true;
   return (GlobalVariableGet(g_lockName) == g_lockVal);
  }

void ReleaseInstanceLock()
  {
   if(g_lockName != "" && GlobalVariableCheck(g_lockName) && GlobalVariableGet(g_lockName) == g_lockVal)
      GlobalVariableSet(g_lockName, 0.0);
  }

bool AlgoAllowedNow()
  {
   return TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) != 0 && MQLInfoInteger(MQL_TRADE_ALLOWED) != 0 &&
          AccountInfoInteger(ACCOUNT_TRADE_EXPERT) != 0 && AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) != 0;
  }

void RefreshRecentTrades()
  {
   datetime now = TimeCurrent();
   if(!HistorySelect(now - 7 * 86400, now + 3600)) return;
   int total = HistoryDealsTotal();

   long ids[];
   int  nIds = 0;
   for(int i = 0; i < total; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0 || HistoryDealGetString(d, DEAL_SYMBOL) != _Symbol) continue;
      if(HistoryDealGetInteger(d, DEAL_ENTRY) != DEAL_ENTRY_IN) continue;
      if((ulong)HistoryDealGetInteger(d, DEAL_MAGIC) != InpMagic) continue;
      ArrayResize(ids, nIds + 1, 64);
      ids[nIds++] = HistoryDealGetInteger(d, DEAL_POSITION_ID);
     }

   double net[], vol[];
   int    dir[];
   long   reason[];
   datetime tClose[];
   ArrayResize(net, nIds); ArrayResize(vol, nIds); ArrayResize(dir, nIds);
   ArrayResize(reason, nIds); ArrayResize(tClose, nIds);
   for(int k = 0; k < nIds; k++) { net[k] = 0.0; vol[k] = 0.0; dir[k] = 0; reason[k] = -1; tClose[k] = 0; }

   for(int i = 0; i < total; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0 || HistoryDealGetString(d, DEAL_SYMBOL) != _Symbol) continue;
      long type = HistoryDealGetInteger(d, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL) continue;
      long pos = HistoryDealGetInteger(d, DEAL_POSITION_ID);
      int idx = -1;
      for(int k = nIds - 1; k >= 0; k--) if(ids[k] == pos) { idx = k; break; }
      if(idx < 0) continue;
      net[idx] += HistoryDealGetDouble(d, DEAL_PROFIT) + HistoryDealGetDouble(d, DEAL_COMMISSION) +
                  HistoryDealGetDouble(d, DEAL_SWAP) + HistoryDealGetDouble(d, DEAL_FEE);
      if(HistoryDealGetInteger(d, DEAL_ENTRY) == DEAL_ENTRY_IN)
        {
         dir[idx] = (type == DEAL_TYPE_BUY) ? 1 : -1;
         vol[idx] = HistoryDealGetDouble(d, DEAL_VOLUME);
        }
      else
        {
         tClose[idx] = (datetime)HistoryDealGetInteger(d, DEAL_TIME);
         reason[idx] = HistoryDealGetInteger(d, DEAL_REASON);
        }
     }

   datetime day = DayOf(now);
   g_todayNet = 0.0;
   g_todayTrades = 0;
   string js = "[";
   int added = 0;
   for(int k = nIds - 1; k >= 0; k--)
     {
      if(tClose[k] == 0) continue;
      if(tClose[k] >= day) { g_todayNet += net[k]; g_todayTrades++; }
      if(added >= 10) continue;
      string rsn = (reason[k] == DEAL_REASON_SL) ? "SL" : (reason[k] == DEAL_REASON_TP) ? "TP" :
                   (reason[k] == DEAL_REASON_EXPERT) ? "EA" : "other";
      if(added > 0) js += ",";
      js += "{\"close_time\":" + JStr(TimeToString(tClose[k], TIME_DATE | TIME_SECONDS)) +
            ",\"dir\":" + IntegerToString(dir[k]) + ",\"volume\":" + JNum(vol[k], 2) +
            ",\"net\":" + JNum(net[k], 2) + ",\"exit\":" + JStr(rsn) + "}";
      added++;
     }
   g_tradesJson = js + "]";
  }

void WriteStatus(const string state, const string message)
  {
   if(!InpPanelBridge || g_tester) return;
   if(state == "running" && (g_tradesDirty || TimeLocal() - g_lastTradesCalc >= 30))
     {
      RefreshRecentTrades();
      g_tradesDirty = false;
      g_lastTradesCalc = TimeLocal();
     }

   MqlTick tk;
   bool hasTick = SymbolInfoTick(_Symbol, tk);
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   ENUM_ACCOUNT_TRADE_MODE tm = (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE);
   string tms = (tm == ACCOUNT_TRADE_MODE_REAL) ? "real" : (tm == ACCOUNT_TRADE_MODE_CONTEST) ? "contest" : "demo";
   int dg = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);

   string pos = "null";
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong t = PositionGetTicket(i);
      if(t == 0 || !IsMineSelected()) continue;
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      long left = (InpTimeExitMinutes > 0) ? (long)InpTimeExitMinutes * 60 - ((long)TimeCurrent() - (long)opened) : -1;
      pos = "{\"ticket\":" + IntegerToString((long)t) +
            ",\"dir\":" + IntegerToString(PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1) +
            ",\"volume\":" + JNum(PositionGetDouble(POSITION_VOLUME), 2) +
            ",\"price_open\":" + JNum(PositionGetDouble(POSITION_PRICE_OPEN), dg) +
            ",\"sl\":" + JNum(PositionGetDouble(POSITION_SL), dg) +
            ",\"tp\":" + JNum(PositionGetDouble(POSITION_TP), dg) +
            ",\"profit\":" + JNum(PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP), 2) +
            ",\"open_time\":" + JStr(TimeToString(opened, TIME_DATE | TIME_SECONDS)) +
            ",\"seconds_to_time_exit\":" + IntegerToString(left) + "}";
      break;
     }

   string msgs = "[";
   for(int i = 0; i < ArraySize(g_msgs); i++) msgs += (i > 0 ? "," : "") + JStr(g_msgs[i]);
   msgs += "]";

   string j = "{";
   j += "\"v\":1,\"ea_version\":" + JStr(EA_VERSION) + ",\"state\":" + JStr(state) + ",\"message\":" + JStr(message);
   j += ",\"launch_id\":" + JStr(InpPanelLaunchId) + ",\"updated_unix\":" + IntegerToString((long)TimeGMT());
   j += ",\"server_time\":" + JStr(TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS));
   j += ",\"connected\":" + JBool(TerminalInfoInteger(TERMINAL_CONNECTED) != 0) + ",\"algo_allowed\":" + JBool(AlgoAllowedNow());
   j += ",\"login\":" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) + ",\"server\":" + JStr(AccountInfoString(ACCOUNT_SERVER));
   j += ",\"company\":" + JStr(AccountInfoString(ACCOUNT_COMPANY)) + ",\"trade_mode\":" + JStr(tms);
   j += ",\"currency\":" + JStr(AccountInfoString(ACCOUNT_CURRENCY));
   j += ",\"balance\":" + JNum(AccountInfoDouble(ACCOUNT_BALANCE)) + ",\"equity\":" + JNum(eq);
   j += ",\"margin\":" + JNum(AccountInfoDouble(ACCOUNT_MARGIN)) + ",\"free_margin\":" + JNum(AccountInfoDouble(ACCOUNT_MARGIN_FREE));
   j += ",\"symbol\":" + JStr(_Symbol) + ",\"bid\":" + (hasTick ? JNum(tk.bid, dg) : "null") + ",\"ask\":" + (hasTick ? JNum(tk.ask, dg) : "null");
   j += ",\"spread\":" + (hasTick ? JNum(tk.ask - tk.bid, dg) : "null") + ",\"max_spread\":" + JNum(InpMaxSpreadPrice, dg);
   j += ",\"in_session\":" + JBool(InSession(TimeCurrent()));
   j += ",\"halted_dd\":" + JBool(g_state.haltedDD) + ",\"daily_paused\":" + JBool(g_state.dailyPaused) + ",\"remote_paused\":" + JBool(g_state.remotePaused);
   j += ",\"day_start_equity\":" + JNum(g_state.dayStartEquity) + ",\"peak_equity\":" + JNum(g_state.peakEquity);
   j += ",\"daily_limit_pct\":" + JNum(InpDailyLossPercent) + ",\"peak_dd_limit_pct\":" + JNum(InpPeakDDPercent) + ",\"risk_pct\":" + JNum(InpRiskPercent);
   j += ",\"live_enabled\":" + JBool(InpAllowLive && InpLiveConfirm == LIVE_CONFIRM_PHRASE);
   j += ",\"position\":" + pos;
   j += ",\"today\":{\"trades\":" + IntegerToString(g_todayTrades) + ",\"net\":" + JNum(g_todayNet) + "}";
   j += ",\"recent_trades\":" + g_tradesJson;
   j += ",\"counters\":{\"signals\":" + IntegerToString(g_cSignals) + ",\"entries\":" + IntegerToString(g_cEntries) +
        ",\"skip_spread\":" + IntegerToString(g_cSkipSpread) + ",\"skip_min_lot\":" + IntegerToString(g_cSkipMinLot) +
        ",\"skip_margin\":" + IntegerToString(g_cSkipMargin) + ",\"order_failures\":" + IntegerToString(g_cOrderFail) +
        ",\"time_exits\":" + IntegerToString(g_cTimeExits) + "}";
   j += ",\"last_cmd_id\":" + JStr(g_lastCmdId) + ",\"last_cmd_result\":" + JStr(g_lastCmdResult);
   j += ",\"messages\":" + msgs + "}";
   WriteTextAtomic(STATUS_FILE, j);
  }

bool CmdAlreadyDone(const string id)
  {
   for(int i = 0; i < ArraySize(g_doneCmdIds); i++) if(g_doneCmdIds[i] == id) return true;
   return false;
  }

void RememberCmd(const string id)
  {
   int n = ArraySize(g_doneCmdIds);
   if(n >= 50)
     {
      for(int i = 1; i < n; i++) g_doneCmdIds[i - 1] = g_doneCmdIds[i];
      g_doneCmdIds[n - 1] = id;
     }
   else
     {
      ArrayResize(g_doneCmdIds, n + 1);
      g_doneCmdIds[n] = id;
     }
  }

void ProcessPanelCommands()
  {
   if(!InpPanelBridge || g_tester || !FileIsExist(CMD_FILE)) return;
   string work = CMD_FILE + ".work";
   if(!FileMove(CMD_FILE, 0, work, FILE_REWRITE)) return;     // the panel may be writing; retry next second
   int h = FileOpen(work, FILE_READ | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE) return;
   string lines[];
   int n = 0;
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      StringTrimLeft(line); StringTrimRight(line);
      if(line == "") continue;
      ArrayResize(lines, n + 1);
      lines[n++] = line;
     }
   FileClose(h);
   FileDelete(work);

   for(int i = 0; i < n; i++)
     {
      int sp = StringFind(lines[i], " ");
      if(sp <= 0) continue;
      string id  = StringSubstr(lines[i], 0, sp);
      string cmd = StringSubstr(lines[i], sp + 1);
      StringTrimLeft(cmd); StringTrimRight(cmd);
      if(CmdAlreadyDone(id)) continue;
      RememberCmd(id);
      string result;
      if(cmd == "pause")
        {
         g_state.remotePaused = true;
         g_pendingDir = 0;
         result = "New entries paused";
        }
      else if(cmd == "resume")
        {
         g_state.remotePaused = false;
         result = "New entries resumed";
        }
      else if(cmd == "close_all")
        {
         CloseAllMine("panel request");
         result = (CountMyPositions() == 0) ? "Positions closed" : "Close requested; position still open (see messages)";
        }
      else if(cmd == "reset_dd")
        {
         double eq = AccountInfoDouble(ACCOUNT_EQUITY);
         g_state.haltedDD = false;
         g_state.peakEquity = eq;
         g_state.lastResetToken = "panel-" + id;
         result = StringFormat("Drawdown halt cleared; peak reset to %.2f", eq);
        }
      else result = "Unknown command: " + cmd;
      g_lastCmdId = id;
      g_lastCmdResult = result;
      Note("Panel: " + result);
     }
   SaveState();
   WriteStatus("running", "");
   g_lastStatus = TimeLocal();
  }

string DeinitReasonText(const int reason)
  {
   switch(reason)
     {
      case REASON_REMOVE:      return "EA removed from chart";
      case REASON_RECOMPILE:   return "EA recompiled";
      case REASON_CHARTCHANGE: return "chart symbol/period changed";
      case REASON_CHARTCLOSE:  return "chart closed";
      case REASON_PARAMETERS:  return "inputs changed";
      case REASON_ACCOUNT:     return "account changed";
      case REASON_TEMPLATE:    return "template applied";
      case REASON_INITFAILED:  return "initialisation failed";
      case REASON_CLOSE:       return "terminal closed";
     }
   return "stopped";
  }

//====================================================================
// Event handlers
//====================================================================
int OnInit()
  {
   g_tester = (MQLInfoInteger(MQL_TESTER) != 0);
   g_optim  = (MQLInfoInteger(MQL_OPTIMIZATION) != 0);
   g_initOk = false;

   //--- a chart restored from an old profile must not run next to the panel's current instance
   if(!g_tester && InpPanelLaunchId != "")
     {
      string expected = ReadFirstLine(LAUNCH_FILE);
      if(expected != InpPanelLaunchId)
        {
         PrintFormat("Stale instance (launch id %s, current %s): unloading.", InpPanelLaunchId, expected);
         return INIT_FAILED;
        }
     }

   //--- input validation
   if(InpRiskPercent <= 0.0 || InpRiskPercent > MAX_RISK_PERCENT)
     { PrintFormat("InpRiskPercent must be in (0, %.1f]", MAX_RISK_PERCENT); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpFastEMA < 1 || InpSlowEMA <= InpFastEMA)  { Print("Need 1 <= FastEMA < SlowEMA"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpBreakoutBars < 1 || InpAtrPeriod < 1)     { Print("BreakoutBars and AtrPeriod must be >= 1"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpAtrStopMult <= 0.0 || InpRewardRisk <= 0.0) { Print("AtrStopMult and RewardRisk must be > 0"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpTimeExitMinutes < 0)                      { Print("TimeExitMinutes must be >= 0"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpDailyLossPercent <= 0.0 || InpPeakDDPercent <= 0.0) { Print("Loss limits must be > 0"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpMaxSpreadPrice <= 0.0 || InpMaxDeviationPrice < 0.0) { Print("Spread/deviation limits invalid"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(InpSessionStartHour < 0 || InpSessionStartHour > 23 || InpSessionEndHour < 0 || InpSessionEndHour > 23 ||
      InpSessionStartMinute < 0 || InpSessionStartMinute > 59 || InpSessionEndMinute < 0 || InpSessionEndMinute > 59)
     { Print("Session hours/minutes out of range"); WriteStatus("bad_parameters", "Invalid inputs, see Experts log"); return INIT_PARAMETERS_INCORRECT; }
   if(PeriodSeconds(InpTrendTF) <= PeriodSeconds(InpSignalTF))
      Print("Warning: trend timeframe is not higher than signal timeframe.");

   //--- live-trading opt-in
   if(!g_tester)
     {
      ENUM_ACCOUNT_TRADE_MODE tm = (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE);
      if(tm == ACCOUNT_TRADE_MODE_REAL)
        {
         if(!InpAllowLive || InpLiveConfirm != LIVE_CONFIRM_PHRASE)
           {
            Alert("XauBreakoutScalper: REAL account detected. Live orders are disabled. Set InpAllowLive=true and InpLiveConfirm=\"",
                  LIVE_CONFIRM_PHRASE, "\" to opt in. EA will now unload.");
            WriteStatus("refused_live", "Real account detected but live trading was not enabled. Choose Live mode and type the confirmation phrase.");
            return INIT_FAILED;
           }
         Alert("XauBreakoutScalper: LIVE trading ENABLED on real account ", AccountInfoInteger(ACCOUNT_LOGIN),
               " at ", DoubleToString(InpRiskPercent, 2), "% risk per trade.");
        }
     }

   //--- only one instance per symbol + magic in this terminal
   if(!g_tester && !AcquireInstanceLock())
     {
      Print("Another XauBreakoutScalper instance with the same symbol and magic is already running in this terminal: unloading.");
      return INIT_FAILED;
     }

   //--- symbol specs
   if(!SymbolSelect(_Symbol, true)) { Print("Cannot select symbol"); WriteStatus("init_failed", "Symbol not available: " + _Symbol); return INIT_FAILED; }
   g_point    = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   g_tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   g_digits   = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   if(g_tickSize <= 0.0) g_tickSize = g_point;
   g_hedging  = (AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING);

   string up = _Symbol; StringToUpper(up);
   if(StringFind(up, "XAU") < 0 && StringFind(up, "GOLD") < 0)
      PrintFormat("Warning: %s does not look like a gold symbol. This EA was designed for XAU/USD.", _Symbol);

   MqlTick tk;
   double px = SymbolInfoTick(_Symbol, tk) ? tk.bid : SymbolInfoDouble(_Symbol, SYMBOL_BID);
   PrintFormat("Specs %s: digits=%d point=%g tick_size=%g tick_value=%g contract=%g vol[min=%g step=%g max=%g] stops_level=%d freeze=%d",
               _Symbol, g_digits, g_point, g_tickSize, SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE),
               SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE), SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN),
               SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP), SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX),
               (int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL), (int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL));
   PrintFormat("Account %I64d ccy=%s profit_ccy=%s margin_ccy=%s mode=%s | 1.00 price move on 1.00 lot = %.2f %s",
               AccountInfoInteger(ACCOUNT_LOGIN), AccountInfoString(ACCOUNT_CURRENCY),
               SymbolInfoString(_Symbol, SYMBOL_CURRENCY_PROFIT), SymbolInfoString(_Symbol, SYMBOL_CURRENCY_MARGIN),
               g_hedging ? "hedging" : "netting", ValuePerPriceUnit(px), AccountInfoString(ACCOUNT_CURRENCY));

   //--- indicators
   g_hFast = iMA(_Symbol, InpTrendTF, InpFastEMA, 0, MODE_EMA, PRICE_CLOSE);
   g_hSlow = iMA(_Symbol, InpTrendTF, InpSlowEMA, 0, MODE_EMA, PRICE_CLOSE);
   g_hAtr  = iATR(_Symbol, InpSignalTF, InpAtrPeriod);
   if(g_hFast == INVALID_HANDLE || g_hSlow == INVALID_HANDLE || g_hAtr == INVALID_HANDLE)
     { Print("Indicator creation failed"); return INIT_FAILED; }

   //--- trade object
   g_trade.SetExpertMagicNumber(InpMagic);
   g_trade.SetDeviationInPoints((ulong)MathMax(0.0, MathRound(InpMaxDeviationPrice / g_point)));
   g_trade.SetTypeFillingBySymbol(_Symbol);
   g_trade.SetAsyncMode(false);
   g_trade.LogLevel(LOG_LEVEL_ERRORS);

   //--- risk state
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   g_state.dayStart = 0; g_state.dayStartEquity = 0.0; g_state.dailyPaused = false;
   g_state.peakEquity = 0.0; g_state.haltedDD = false; g_state.lastResetToken = ""; g_state.remotePaused = false;
   if(!g_tester)
     {
      bool loaded = LoadState();
      if(GlobalVariableCheck(HaltGVName()) && GlobalVariableGet(HaltGVName()) > 0.5)
         g_state.haltedDD = true;   // halt survives even if the state file is deleted
      PrintFormat("Risk state %s: day=%s dayStartEq=%.2f dailyPaused=%s peak=%.2f haltedDD=%s",
                  loaded ? "restored" : "new", TimeToString(g_state.dayStart, TIME_DATE), g_state.dayStartEquity,
                  g_state.dailyPaused ? "yes" : "no", g_state.peakEquity, g_state.haltedDD ? "YES" : "no");
     }
   if(InpResetToken != "" && InpResetToken != g_state.lastResetToken)
     {
      if(g_state.haltedDD) PrintFormat("Manual reset token '%s' accepted: drawdown halt cleared, peak reset to %.2f", InpResetToken, eq);
      else                 PrintFormat("Manual reset token '%s' accepted: peak reset to %.2f", InpResetToken, eq);
      g_state.haltedDD = false;
      g_state.peakEquity = eq;
      g_state.lastResetToken = InpResetToken;
     }
   if(g_state.peakEquity <= 0.0) g_state.peakEquity = eq;
   SaveState();
   if(g_state.haltedDD)
     {
      string msg = "XauBreakoutScalper is HALTED by the peak-drawdown limit. Enter a new InpResetToken to resume.";
      Note(msg);
      if(!g_tester) Alert(msg);
     }

   // do not act on a candle that closed before we were attached
   g_lastSignalBar = iTime(_Symbol, InpSignalTF, 0);

   g_initOk = true;
   if(!g_tester)
     {
      EventSetTimer(1);
      Note(StringFormat("Started v%s on %s, risk %.2f%%/trade, %s account", EA_VERSION, _Symbol, InpRiskPercent,
                        AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL ? "REAL" : "demo"));
      WriteStatus("running", "");
      g_lastStatus = TimeLocal();
     }
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(g_initOk)
     {
      if(!g_tester) SaveState();
      WriteReports();
      WriteStatus("stopped", DeinitReasonText(reason));
     }
   ReleaseInstanceLock();
   g_initOk = false;
   if(g_hFast != INVALID_HANDLE) IndicatorRelease(g_hFast);
   if(g_hSlow != INVALID_HANDLE) IndicatorRelease(g_hSlow);
   if(g_hAtr  != INVALID_HANDLE) IndicatorRelease(g_hAtr);
  }

void OnTick()
  {
   UpdateRiskState();
   ManagePositions();
   CheckEntry();
   StatsOnTick();
  }

void OnTimer()
  {
   UpdateRiskState();
   ManagePositions();
   if(TimeLocal() - g_lastSave >= 30) SaveState();   // periodic flush of peak equity
   if(InpPanelBridge)
     {
      ProcessPanelCommands();
      if(TimeLocal() - g_lastStatus >= 2) { WriteStatus("running", ""); g_lastStatus = TimeLocal(); }
     }
  }

void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &request, const MqlTradeResult &result)
  {
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD || trans.symbol != _Symbol) return;
   g_tradesDirty = true;
   MqlTick tk;
   if(!SymbolInfoTick(_Symbol, tk)) return;
   int n = ArraySize(g_dealInfo);
   ArrayResize(g_dealInfo, n + 1, 1024);
   g_dealInfo[n].deal   = trans.deal;
   g_dealInfo[n].spread = tk.ask - tk.bid;
   g_dealInfo[n].vpu    = ValuePerPriceUnit(tk.bid);
   g_dealInfo[n].equity = AccountInfoDouble(ACCOUNT_EQUITY);
  }

// Custom optimisation criterion: return-to-drawdown, with a minimum trade count
double OnTester()
  {
   double trades = TesterStatistics(STAT_TRADES);
   if(trades < InpMinTradesForScore) return -1000000.0 + trades;
   double dep    = TesterStatistics(STAT_INITIAL_DEPOSIT);
   double profit = TesterStatistics(STAT_PROFIT);
   double ddPct  = TesterStatistics(STAT_EQUITY_DDREL_PERCENT);
   if(dep <= 0.0) return 0.0;
   double retPct = profit / dep * 100.0;
   return retPct / MathMax(ddPct, 1.0);
  }
//+------------------------------------------------------------------+
