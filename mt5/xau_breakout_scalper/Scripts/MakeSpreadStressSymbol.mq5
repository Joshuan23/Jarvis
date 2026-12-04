//+------------------------------------------------------------------+
//| MakeSpreadStressSymbol.mq5                                       |
//|                                                                  |
//| Copies your broker's REAL tick history of a symbol into a custom |
//| symbol, multiplying every bid/ask spread by InpSpreadFactor.     |
//| The BID is left untouched and only the ASK is widened, so bid-   |
//| based candles, EMAs, ATR and therefore the signals are identical |
//| to the original; only execution costs (and the spread filter)    |
//| change. That isolates the effect of wider spreads.               |
//|                                                                  |
//| Run it twice: factor 1.0 (baseline copy) and factor 2.0. Compare |
//| the EA on the two custom symbols: custom symbols carry no broker |
//| commission, so set InpModelCommissionIfZero=true on BOTH runs.   |
//+------------------------------------------------------------------+
#property copyright "XauBreakoutScalper"
#property version   "1.00"
#property script_show_inputs

input string   InpSource       = "XAUUSD";            // Source symbol (your broker's gold)
input double   InpSpreadFactor = 2.0;                 // Spread multiplier (1.0 = plain copy)
input datetime InpFrom         = D'2024.01.01 00:00'; // First day to copy
input datetime InpTo           = D'2026.12.01 00:00'; // Copy until (exclusive)
input string   InpSuffix       = "_SPRx2";            // Custom symbol = source + suffix

void OnStart()
  {
   if(InpSpreadFactor < 1.0) { Print("Spread factor must be >= 1.0"); return; }
   if(!SymbolSelect(InpSource, true)) { PrintFormat("Source %s not found", InpSource); return; }

   string name = InpSource + InpSuffix;
   bool isCustom = false;
   if(SymbolExist(name, isCustom))
     {
      if(!isCustom) { PrintFormat("%s exists and is not a custom symbol", name); return; }
     }
   else if(!CustomSymbolCreate(name, "Stress\\" + InpSource, InpSource))   // copies all properties of the source
     {
      PrintFormat("CustomSymbolCreate(%s) failed: %d", name, GetLastError());
      return;
     }
   SymbolSelect(name, true);

   int    digits = (int)SymbolInfoInteger(InpSource, SYMBOL_DIGITS);
   long   total  = 0;
   int    days   = 0;
   double sumSpreadIn = 0.0, sumSpreadOut = 0.0;

   for(datetime d = InpFrom; d < InpTo; d += 86400)
     {
      ulong fromMsc = (ulong)d * 1000;
      ulong toMsc   = (ulong)(d + 86400) * 1000 - 1;
      MqlTick ticks[];
      int n = -1;
      for(int attempt = 0; attempt < 5 && n < 0; attempt++)
        {
         n = CopyTicksRange(InpSource, ticks, COPY_TICKS_ALL, fromMsc, toMsc);
         if(n < 0) Sleep(1000);      // history still synchronising
        }
      if(n <= 0) continue;

      double prevAsk = 0.0;
      for(int i = 0; i < n; i++)
        {
         if(ticks[i].bid <= 0.0 || ticks[i].ask <= 0.0) continue;
         double sp = ticks[i].ask - ticks[i].bid;
         sumSpreadIn += sp;
         ticks[i].ask = NormalizeDouble(ticks[i].bid + sp * InpSpreadFactor, digits);
         sumSpreadOut += ticks[i].ask - ticks[i].bid;
         if(ticks[i].ask != prevAsk) ticks[i].flags |= TICK_FLAG_ASK;
         prevAsk = ticks[i].ask;
        }
      int r = CustomTicksReplace(name, (long)fromMsc, (long)toMsc, ticks);
      if(r < 0) { PrintFormat("CustomTicksReplace failed for %s: %d", TimeToString(d, TIME_DATE), GetLastError()); continue; }
      total += n;
      days++;
      if(days % 20 == 0) PrintFormat("%s: %I64d ticks copied so far", TimeToString(d, TIME_DATE), total);
     }

   PrintFormat("Done: %s <- %s x%.2f spread | %d days, %I64d ticks | avg spread %.4f -> %.4f",
               name, InpSource, InpSpreadFactor, days, total,
               total > 0 ? sumSpreadIn / total : 0.0, total > 0 ? sumSpreadOut / total : 0.0);
   Print("Test the EA on this symbol with 'Every tick based on real ticks'.");
  }
//+------------------------------------------------------------------+
