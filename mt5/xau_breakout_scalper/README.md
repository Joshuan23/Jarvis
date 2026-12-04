# XauBreakoutScalper: gold M1 breakout scalper for MetaTrader 5

> **Performance status: UNVERIFIED.** This was written in an environment with no MetaTrader 5, no MetaEditor
> compiler and no broker tick data. **No backtest has been run, and the code has not been compiled.** The tables
> under "Results" are empty templates. Every strategy number below is a hypothesis to test, not a finding.

## Files

| Path | Purpose |
|---|---|
| `Experts/XauBreakoutScalper.mq5` | The Expert Advisor (full source) |
| `Presets/XauBreakoutScalper_demo.set` | Starter inputs: demo, 0.25% risk |
| `Scripts/MakeSpreadStressSymbol.mq5` | Builds a custom symbol from your broker's real ticks with the spread × N |
| `tools/wf.py` | Walk-forward planner, parameter picker, report summariser (Python 3 standard library only) |
| `panel/` | **Phone control panel**: log the bot in, start/stop, pause, close, watch equity and risk limits. See [panel/README.md](panel/README.md); phone-only setup in [panel/PHONE_SETUP.md](panel/PHONE_SETUP.md) |
| `linux/` | **Free, no computer**: the real EA in MT5 under Wine on Oracle Cloud's free server (or Google Cloud's), reached from your phone through Tailscale. Setup from a phone: [linux/FREE_SETUP.md](linux/FREE_SETUP.md). The installer has not yet been run with real MT5. |
| `cloud/` | **No computer at all**: the same rules in Python, run 24/7 on Render and trading through MetaApi's hosted MT5 terminal, with the same phone panel. Setup from a phone: [cloud/CLOUD_SETUP.md](cloud/CLOUD_SETUP.md). Untested against a real MetaApi account. |
| `worker/` | **Fully free: no card, no computer**: the same rules in JavaScript on Cloudflare's free plan, trading an **OANDA** demo account through OANDA's free API (not MT5, not your current broker), with a phone panel. Three strategies: the breakout scalper, an hourly trade that takes profit after a few pips, or a trend + POI (order block) scalper. Trades currency pairs (EUR/USD by default), or gold outside the US: OANDA doesn't offer gold to US residents. Setup from an iPhone: [worker/SETUP.md](worker/SETUP.md). Not yet tested against a real OANDA account. |

## What the EA does

**Direction.** The 20 and 50 EMAs on the **last completed** M5 candle. The EA works out that candle from the new
M1 bar's open time, so it never reads a forming M5 bar.

**Entry.** It buys on the **first tick** of a new M1 bar when the bar that just closed finished above the highest
high of the 10 bars before it and EMA20 > EMA50. Shorts are the mirror image. Entries only happen inside the
session window, set in **broker server time**, and only when spread ≤ `InpMaxSpreadPrice`, which is in price units:
0.35 means $0.35/oz, whatever number of digits your broker quotes gold with. With `InpSignalWindowSec=0` (the
default), a signal whose first tick has too wide a spread is dropped and not retried.

**Exits.**
- Stop-loss: 1 × ATR(14, M1) from entry, using the last closed bar.
- Take-profit: 1.5 × the stop distance.
- Time exit: after 10 minutes.

The SL and TP are sent with the order, so they sit on the broker side. After the fill they are moved so the
distances count from the **actual fill price**. That keeps risk per lot the same even after slippage.

**Sizing.**
- Risk budget = equity × `InpRiskPercent`.
- Per-lot risk = loss from entry to SL, worked out with `OrderCalcProfit`. That uses your broker's contract size,
  tick value and profit-currency conversion into your account currency. It adds estimated slippage on both sides
  and `InpCommissionPerLotRT`.
- Volume = budget ÷ per-lot risk, **rounded down** to the volume step, then capped by the max lot and free margin.
- If the broker's minimum lot would go over the budget, the trade is **skipped** and the log says why.

**Risk controls.**
- One position at a time. On a netting account, any position on the symbol blocks new entries.
- **Daily loss:** if equity falls `InpDailyLossPercent` (1%) below the equity at the start of the broker day, the
  EA closes its positions and pauses until the next server day.
- **Peak drawdown:** if equity falls `InpPeakDDPercent` (6%) below peak equity, the EA closes its positions and
  **halts**. To resume, type a **new** value into `InpResetToken` (for example `2026-12-04`). The halt is cleared
  only when the token differs from the last one used, so leaving a token in place can't keep resetting it.
- **Persistence:** the state is written to `MQL5\Files\XauBreakoutScalper_<login>_<symbol>_<magic>.state` with an
  atomic replace, and the halt flag is also kept in a terminal global variable. It survives restarts, reconnects and
  changing inputs. The state holds the day start, day-start equity, the pause flag, peak equity, the halt flag and
  the last reset token.
- No martingale, no grid, no averaging down, no adding to positions. Risk is a fixed percentage of current equity,
  so returns compound, and risk per trade stays the same whichever strategy variant you compare.

**Panel bridge (v1.10).** With `InpPanelBridge=true` (the default), the EA does three things:
- writes `MQL5\Files\XauBreakoutScalper_status.json` every 2 s
- carries out `pause` / `resume` / `close_all` / `reset_dd` commands from `MQL5\Files\XauBreakoutScalper_cmd.txt`
- unloads itself if it was started with an old `InpPanelLaunchId`, such as a chart restored from a previous session

It also refuses to run twice for the same symbol and magic number in one terminal. Both checks stop the bot trading
double size. Version 1.10 also fixes a 1.00 bug: when the EA refused to start (for example a real account without
live opt-in), it overwrote the saved risk state and could clear a drawdown halt.

**Live opt-in.** On a REAL account the EA refuses to load unless `InpAllowLive=true` **and**
`InpLiveConfirm=I ACCEPT LIVE TRADING RISK`. Demo and contest accounts need neither.

**Reporting.** When it unloads (end of a test, or removal from the chart), the EA writes three CSVs to the terminal's
**Common\Files** folder (`%APPDATA%\MetaQuotes\Terminal\Common\Files`): `<tag>_<symbol>_<from>-<to>_trades.csv`,
`_daily.csv` and `_summary.csv`. The summary covers:
- dates, trade count and net return
- max equity drawdown, measured on every tick
- worst day, close to close and intraday
- average net profit per trade, after commission, swap and fees
- **break-even extra slippage per side**: net profit ÷ Σ(2 × lots × value of a 1.00 move per lot)
- an **approximate net with spreads doubled**: each trade is charged again the half-spreads it paid at entry and
  exit

**`OnTester` score** for optimisation: return% ÷ max(equity DD%, 1). Passes with fewer than `InpMinTradesForScore`
trades are pushed to the bottom.

### Known limitations (read before trusting any number)
- **Peak and daily limits use whole-account equity.** Run the EA on a dedicated account with one instance per account.
- **Late attach:** if the EA starts after midnight server time, "day start" is the equity when it first sees a tick
  that day.
- **Deposits and withdrawals** distort peak equity. Reset with a new token after either.
- **Commission sizing:** the EA can't read commission from the symbol, so `InpCommissionPerLotRT` must match your
  broker. The **tester** applies your broker's real commission on real symbols, but **custom symbols get none**.
  That is why the spread-stress comparison uses `InpModelCommissionIfZero=true` on both runs. Modeled commission
  appears only in the CSV reports; it does not feed back into the equity path or the risk limits.
- **Break-even slippage and the 2× spread figure are linear approximations.** They ignore the effect on later
  compounding, and on which trades the spread filter would block. The custom-symbol test below is the real 2× test.
- **The tester's execution delay** models latency on market orders and the time exit. Broker-side SL/TP fills in
  the tester happen at the trigger tick price, with no extra slippage. Live SL fills on gold can be worse, especially
  around news.

## 1. Compile

1. Open MT5 and log in to your broker's **demo** account, on the same broker and account type you plan to trade.
2. Open **File → Open Data Folder** and copy:
   - `Experts/XauBreakoutScalper.mq5` → `MQL5\Experts\`
   - `Scripts/MakeSpreadStressSymbol.mq5` → `MQL5\Scripts\`
   - `Presets/XauBreakoutScalper_demo.set` → `MQL5\Presets\` **and** `MQL5\Profiles\Tester\`
3. Open MetaEditor (F4), open each `.mq5` and press **Compile** (F7). Expect `0 errors`. Warnings about implicit
   conversions are harmless. If you get any error, send me the exact message: the code has not been compiled yet.
4. Back in MT5, right-click **Navigator → Refresh**.

Command-line alternative: `metaeditor64.exe /compile:"MQL5\Experts\XauBreakoutScalper.mq5" /log`

## 2. Get the broker's real tick history

1. **View → Symbols**, find your gold symbol (`XAUUSD`, `XAUUSD.r`, `GOLD`…) and note its exact name.
2. On the **Ticks** tab, request the full range you want (for example 2024-01-01 → today). Most brokers keep 1–3
   years; take as much as is available.
3. Check the **Specification** of the symbol: contract size (often 100 oz), tick size, minimum lot and step,
   commission (shown on some brokers, or ask them). Set `InpCommissionPerLotRT` in your .set to the round-turn
   commission per 1.00 lot in your account currency (0 if spread-only).

## 3. Single backtest (sanity check)

Open the Strategy Tester (Ctrl+R) and set:
- Expert: `XauBreakoutScalper` · Symbol: your gold symbol · Period: **M1**
- Modelling: **Every tick based on real ticks**. Real bid/ask ticks give you variable spreads; don't use
  "1 minute OHLC" or generated ticks.
- Delays: **Random delay**, or a fixed delay such as 150 ms (closer to your VPS ping if you know it)
- Deposit and currency the same as your demo, and the leverage your broker gives you
- Inputs → right-click → **Load** → `XauBreakoutScalper_demo.set`; set `InpRunTag=sanity`

Press Start. Afterwards, check the **Journal** for the `Specs ...` line (contract and tick value) and the summary
lines. The CSVs land in `Common\Files`.

## 4. Walk-forward, then the hold-out test (once)

The plan cuts the first 80% of history into 7 equal blocks. Each fold **optimises on 3 consecutive blocks** and then
**tests the frozen result on the next block**. That gives 4 out-of-sample folds, run one after another in time. A
final optimisation on the last 3 blocks before the hold-out sets the parameters that get frozen for the **single
run on the last 20%**.

Only a coarse grid is optimised: breakout bars 5/10/15/20, ATR multiple 0.75–1.5, RR 1/1.5/2, time exit 5/10/15 min.
That makes 144 combinations. Risk, session, spread cap and costs stay fixed, so risk per trade is the same for every
variant. The picker uses the **neighbourhood-averaged** score, meaning each combination is scored with its grid
neighbours. That favours parameter plateaus over lucky single points.

On Windows, with Python 3 installed:

```bat
cd mt5\xau_breakout_scalper
python tools\wf.py plan --start 2024-01-01 --end 2026-12-01 --symbol XAUUSD ^
    --base-set Presets\XauBreakoutScalper_demo.set --deposit 10000 --currency USD --leverage 100 ^
    --delay-ms 150 --out wf
```

Use your real first tick-history date, your symbol name and your account currency. `--delay-ms -1` gives a random
delay. Then:

1. Copy `wf\opt_ranges.set` to `MQL5\Profiles\Tester\`.
2. Close MT5 (the tester .ini runs need the terminal closed). Run `wf\phase1_optimize.bat`. It runs the 5
   optimisations one after another, writing XML reports to `<data folder>\wf\`. Set `MT5=` in the .bat if your
   terminal isn't in `C:\Program Files\MetaTrader 5`.
3. Pick and freeze the parameters for each fold:
   ```bat
   python tools\wf.py pick --report "<data folder>\wf\fold1_opt.xml" --base Presets\XauBreakoutScalper_demo.set --out "%APPDATA%\MetaQuotes\Terminal\<id>\MQL5\Profiles\Tester\fold1_oos.set" --tag fold1_oos
   rem ...repeat for fold2..fold4, then:
   python tools\wf.py pick --report "<data folder>\wf\final_opt.xml" --base Presets\XauBreakoutScalper_demo.set --out "...\MQL5\Profiles\Tester\holdout.set" --tag holdout
   ```
4. Run `wf\phase2_walkforward_oos.bat`, then summarise the out-of-sample record:
   ```bat
   python tools\wf.py summarize --files-dir "%APPDATA%\MetaQuotes\Terminal\Common\Files" --tags fold1_oos fold2_oos fold3_oos fold4_oos
   ```
5. **Decide before you look at the hold-out.** Write down your pass/fail rule, for example: walk-forward chained
   return > 0 with doubled spread, PF > 1.1, max DD < 6%. Do **not** change the code or `holdout.set` after this.
6. Run `wf\phase3_holdout_ONCE.bat` a single time, then:
   ```bat
   python tools\wf.py summarize --files-dir "%APPDATA%\MetaQuotes\Terminal\Common\Files" --tags holdout --json holdout.json
   ```
   If you change anything after seeing the hold-out, the hold-out is spent. You then need new, later data for an
   honest test.

GUI alternative: run each window by hand in the tester (Optimization: "Slow complete algorithm", criterion
"Custom max", dates from `wf\plan.csv`), export the report as XML (right-click on results → Export to XML), then use
`pick`.

> Check the tester's handling of `ToDate` in your build. If it includes that day, adjacent windows overlap by one
> day. The first and last dates in each summary show what actually ran.

## 5. Execution-robustness tests

**Extra slippage.** The `breakeven_extra_slippage_per_side_price` line answers "how much worse per fill, per side,
before net profit hits zero" in $/oz. Compare it with the typical spread (`avg_spread_in`). A break-even below about
$0.05–0.10 means the edge is too thin to survive real execution on gold.

**Doubled spreads (real test).**
1. Run the script **MakeSpreadStressSymbol** twice on your gold symbol over the hold-out (or whole) range:
   first `InpSpreadFactor=1.0`, `InpSuffix=_SPRx1`, then `2.0` and `_SPRx2`. It copies your broker's ticks into
   custom symbols. Bid is unchanged and ask is widened, so the signals are identical and only costs change.
2. Backtest the frozen `holdout.set` on both custom symbols, same dates, with `InpModelCommissionIfZero=true` and
   `InpRunTag=hx1` / `hx2`.
   - Variant A: keep `InpMaxSpreadPrice` as is. This is the realistic case, and the filter will block more trades.
   - Variant B: double `InpMaxSpreadPrice` too, which forces the same entries at double cost.
3. Compare:
   ```bat
   python tools\wf.py compare --files-dir "%APPDATA%\MetaQuotes\Terminal\Common\Files" --a hx1 --b hx2 --label-a "spread x1" --label-b "spread x2"
   ```

## 6. Run on demo

1. Open an **XAUUSD M1** chart (the chart timeframe doesn't affect the logic, but M1 is the easiest to watch).
2. Drag `XauBreakoutScalper` onto it. On **Common**, tick *Allow Algo Trading*. On **Inputs**, **Load** the
   `.set` (the frozen `holdout.set` once you have one; otherwise the demo starter) and set `InpRunTag=demo`.
3. Make sure the toolbar **Algo Trading** button is green. The Experts tab should show the `Specs`, `Account` and
   `Risk state` lines.
4. Leave it running on a VPS close to the broker's server. After 2–4 weeks, compare demo fills, slippage and spread
   at entry with the backtest. Removing the EA writes `demo_*` CSVs, which you can summarise with
   `wf.py summarize --tags demo`.
5. To clear a drawdown halt, open the inputs and set `InpResetToken` to a value you haven't used before.

**Live trading** needs both `InpAllowLive=true` and `InpLiveConfirm=I ACCEPT LIVE TRADING RISK`. Don't do it until
the walk-forward, hold-out, slippage and 2× spread checks pass, **and** demo behaviour matches the backtest.

## Results

**Not run.** Fill these in from `wf.py summarize` / `compare` output. Do not fill them from memory or expectations.

| Test | Dates | Trades | Net return | Max equity DD | Worst day | Avg net / trade | Break-even slip / side |
|---|---|---|---|---|---|---|---|
| Walk-forward OOS (4 folds, chained) | – | – | – | – | – | – | – |
| Hold-out (final 20%, run once) | – | – | – | – | – | – | – |
| Hold-out, spread × 2 (custom symbol) | – | – | – | – | – | – | n/a |
