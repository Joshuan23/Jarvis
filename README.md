# J.A.R.V.I.S.

Your personal AI assistant. You can talk to it out loud or type. Jarvis runs on Claude and can help with almost anything you ask: questions, planning, writing, advice, research, or just conversation.

- **Voice and chat in one app.** Tap the glowing orb and speak, or type. Jarvis reads its replies aloud.
- **Hands-free mode.** Jarvis starts listening again after it finishes talking, so you can keep a real conversation going.
- **Remembers you.** It picks up on things you tell it (your name, people in your life, goals, routines) and remembers them in future conversations. Your chat history also carries over from day to day.
- **Knows what's happening now.** It searches the web for news, weather, sports, prices, and so on.
- **Analyzes chart screenshots.** Upload a screenshot of a trading chart (or any chart) and Jarvis reads it for you. See [Chart analysis](#chart-analysis).
- **Runs a crypto paper-trading bot.** Your FlowEdge XAUUSD strategy, adapted for crypto and picked by testing 2,920 strategy variants, trades pretend money on live Coinbase prices. See [Crypto bot](#crypto-paper-trading-bot).
- **Runs a gold paper-trading bot next to it.** A 4-hour Supertrend trend follower that won 81% of its trades on gold from 2022 to 2026, trading only while the gold market is open. See [Gold bot](#gold-paper-trading-bot).
- **Works as a phone app.** Install it on your home screen (see [Make it a phone app](#make-it-a-phone-app)).

## Setup (about 5 minutes)

1. **Install Python 3.10 or newer** from [python.org](https://www.python.org/downloads/). On Windows, tick "Add Python to PATH" during install.
2. **Get an Anthropic API key** at [console.anthropic.com](https://console.anthropic.com/settings/keys).
3. **Download this repo.** Use the green **Code → Download ZIP** button and unzip it, or run `git clone https://github.com/Joshuan23/Jarvis`.
4. **Start Jarvis:**
   - **Windows:** double-click `start.bat`
   - **Mac / Linux:** open a terminal in the folder and run `./start.sh`

   The first run creates a `.env` file. Open it, paste your API key after `ANTHROPIC_API_KEY=`, save it, and start Jarvis again.
5. Open **http://localhost:8000** in **Chrome, Edge, or Safari**. When the browser asks for microphone access, allow it.

## Ways to use it

| Command | What it does |
|---|---|
| `./start.sh` (or `start.bat`) | Web app with voice and chat at http://localhost:8000 |
| `./start.sh web --host 0.0.0.0` | Same, but reachable from other devices on your Wi-Fi at `http://<your-computer's-IP>:8000` (typing only on phones; the mic needs https). **Set `JARVIS_PASSWORD` in `.env` first.** |
| `./start.sh chat` | Text chat in the terminal |
| `./start.sh voice` | Voice chat with your computer's mic, no browser needed (extra install below) |
| `./start.sh voice --wake` | Same, but Jarvis only responds when you say "Jarvis ..." |
| `./start.sh crypto run` | Crypto paper-trading bot in the terminal (it also runs inside the web app) |
| `./start.sh crypto status` | Paper account summary |
| `./start.sh crypto research` | Re-run the strategy research on the latest 12 months of data (~10 minutes) |
| `./start.sh crypto scan` | Deeper scan: 5 years, 7 coins, 15-minute to 4-hour candles (~10 minutes, saves `~/.jarvis/crypto/scan.json`) |
| `./start.sh crypto run --bot gold` | Gold paper-trading bot in the terminal (`status --bot gold` and `reset --bot gold` work too) |
| `./start.sh crypto gold-research` | Rebuild the gold backtest from fresh data (a few minutes) |

### Voice in the terminal (optional)

The browser app already does voice. Terminal voice mode needs a few extra packages:

```bash
.venv/bin/pip install -r requirements-voice.txt        # Windows: .venv\Scripts\pip install -r requirements-voice.txt
```

On macOS you may need `brew install portaudio` first, and on Debian/Ubuntu `sudo apt install portaudio19-dev espeak`.

## Chart analysis

Open **http://localhost:8000/charts**, or tap **Charts** at the top of the app.

1. Add up to 4 screenshots: tap to choose files, drag them in, or paste with Ctrl/⌘ + V. You can add several timeframes of the same chart.
2. Optionally add context, such as the ticker, your timeframe, or a position you hold.
3. Tap **Analyze**. Jarvis first writes down what it can actually read on the chart (instrument, timeframe, prices, indicator values), then covers trend, key support and resistance levels, indicators, patterns, bullish and bearish scenarios, and a bottom line with a confidence rating.
4. Ask follow-up questions about the same chart underneath.

To keep the analysis accurate, Jarvis only quotes numbers it can see on the chart, marks estimates with `~`, and tells you when something is too small or cut off to read. For the best results, use full-resolution screenshots with the price axis and indicator labels visible. Tick **Check recent news** to also have Jarvis search the web for news about the instrument.

Chart analysis uses deeper thinking than chat by default (`JARVIS_CHART_EFFORT=high`), so each analysis takes a little longer and costs a few cents. AI can still misread a chart, so double-check key levels on the live chart. It's educational analysis, not financial advice.

## Crypto paper-trading bot

Open **http://localhost:8000/crypto**, or tap **Crypto** at the top of the app. You can also ask Jarvis "how's my crypto bot doing?"

The bot starts automatically with the web app and trades **pretend money** ($10,000 to start) on live Coinbase prices for BTC, ETH, SOL and XRP. It needs no exchange account or API key, and nothing real is ever bought or sold.

### Which strategy, and why

The goal was the best scalping strategy for crypto, so Jarvis tested nine strategy families (EMA pullbacks, VWAP and Bollinger reversion, RSI(2), breakouts, volatility squeezes, the New York open range, Supertrend, and your FlowEdge ICT logic from the XAUUSD bot) on 1-, 5- and 15-minute candles, with market or limit entries: **2,920 backtests** on 13 months of 1-minute data (Nov 2025 to Nov 2026).

To avoid fooling itself, settings were tuned on the first 8 months, strategies were ranked only on the next 4 months they had never seen, and the last month was kept as a final holdout. Every number includes fees and slippage.

**Winner: the FlowEdge ICT logic** (liquidity sweep, then market-structure shift, with at least 4 of 5 confluences) on **15-minute candles with limit-order entries**. Over the 13 months it made **+47.7%** risking 0.5% per trade, with a **9.5% worst drawdown**. That came from 770 trades, a 46% win rate and +0.10R per trade on average. It was up in 10 of 13 months, profitable on all four coins, and profitable in the training, test and holdout periods. The live bot was replayed over 4 months of history and made the same trades as the backtest.

What the research also found, so you know the limits:

- **True 1-minute scalping didn't work.** Fees and slippage cost about 0.4 to 1.7 times the amount risked per trade on 1-minute charts, more than any edge. No 1-minute strategy passed.
- **Fees decide everything.** The winner needs low, futures-style fees (about 0.03% taker / 0% maker). At typical mid-tier spot fees (0.20% taker) it lost 18%, and at entry-level spot fees (0.60% taker) it lost 83%.
- **It needs to short.** The test year was a bear market (BTC −46%) and most of the profit came from shorts. Long-only (spot) was roughly break-even (+3%).
- **Your 747 BOT grid** (martingale, the `XAUUSDH1BOT747.set` preset) was rebuilt for crypto too. It won 94 to 99% of its baskets and still lost 75 to 98% of the account, because one 4% equity stop wipes out hundreds of tiny wins.

### Deeper scan: 5 years, 7 coins, bigger candles

The first study covered only one year, and that year was one long fall. `./start.sh crypto scan` repeats the test on 5-minute data from January 2022 to November 2026 (crash, recovery, bull run and the 2026 fall) on BTC, ETH, SOL, XRP, DOGE, AVAX and LINK. It adds 30-minute, 1-hour and 4-hour versions of every strategy, a classic trend follower, and new FlowEdge settings (closer targets, a breakeven stop): **about 12,000 backtests**. Settings were picked on 2022 to 2024, ranked on 2025 to June 2026, and confirmed on July to November 2026.

- **The FlowEdge ICT logic on 4-hour candles was the most reliable setup found.** With a 1.5R target it won 48% of trades and made +20% from January 2025 to November 2026 risking 0.5% per trade, with a 9% worst drop. It was up in 4 of 5 years, up on all 7 coins, and still profitable at mid-tier spot fees (+15%). 84 of its 96 settings made money in 2022 to 2024, and all 96 did in 2025 to 2026, so it isn't one lucky setting. It trades rarely (about one trade every 2 to 3 days across all coins), and it still relies on shorts.
- **The current 15-minute setup is weaker over the long run.** From 2022 to 2024, which it was never tuned on, it made only +19% with a 35% drop, lost 13% in 2023, and loses money at anything above futures-style fees.
- **Trend followers made the most money** (+88% in 2025 to 2026) but won only 23% of trades and had a 51% drop.

The **Crypto** page shows all of this: the leaderboard, the backtest curve, month-by-month results, and the grid study. Run it on paper for a few weeks before thinking about real money. A backtest is not a promise.

### Settings

Add these to `.env` if you want to change them:

| Setting | Default | Meaning |
|---|---|---|
| `JARVIS_CRYPTO_BOT` | `on` | `off` stops the bot from running inside the web app |
| `JARVIS_CRYPTO_COINS` | `BTC,ETH,SOL,XRP` | Coins to trade (also available: DOGE, AVAX, LINK) |
| `JARVIS_CRYPTO_BALANCE` | `10000` | Starting paper balance in dollars |
| `JARVIS_CRYPTO_RISK_PCT` | `0.5` | % of the balance lost if a trade hits its stop |
| `JARVIS_CRYPTO_MAX_LEVERAGE` | `3` | Largest position allowed, as a multiple of the balance |
| `JARVIS_CRYPTO_FEES` | `perps` | Fee level to simulate: `perps` (0.03% taker), `active` (0.20%), `retail` (0.60%) |
| `JARVIS_CRYPTO_LONG_ONLY` | `false` | `true` if you'd trade spot, where you can't short |
| `JARVIS_CRYPTO_DAILY_LOSS_LIMIT_PCT` | `2` | No new trades for the rest of the UTC day after losing this much |

The paper account is saved in `~/.jarvis/crypto/paper_state.json`, so restarts pick up where they left off. **Reset account** on the Crypto page (or `./start.sh crypto reset`) starts it over. `./start.sh crypto research` downloads fresh data and repeats the whole study. If a different strategy wins, the bot switches to it the next time Jarvis starts.

## Gold paper-trading bot

Open the **Gold** tab on the Crypto page (or **http://localhost:8000/gold**). It runs alongside the crypto bot with its own $10,000 of pretend money, and Jarvis can tell you how both are doing.

**The setup:** a Supertrend trend follower on 4-hour gold candles. It buys when the Supertrend indicator turns up while price is above its 200-candle average, and sells short in the mirror case. The stop sits twice as far as the usual Supertrend stop and the profit target is closer, so it wins most trades but each win is small.

**Backtest, January 2022 to November 2026**, risking 0.5% per trade, with costs like a low-spread gold CFD:

- **97 trades, 81% won, +10.9%, worst drawdown 1.3%.** Up in every year, including 2022 and 2026 when gold fell. Since January 2025: +6.2% with 84% won.
- **The catch: wins are small and losses are big.** The average win was +0.49R and the average loss −1.01R, so it must win at least 67% of trades just to break even.
- **A high win rate is a choice, not an edge.** The same entries with the normal stop and a target twice as far won only 52% of trades but made +32.7%. The Gold tab shows the whole trade-off.
- **Costs matter.** Buying PAXG on Coinbase at mid-tier fees it made +5.7%; at entry-level fees it lost 5.5%.
- **About 20 trades a year**, each held about a week, so give it a few months.

How it works: gold prices come from **PAXG**, a token backed by gold that tracks XAUUSD, because it has free history and live prices (Binance history for the backtest, Coinbase for live). Candles are built only from the hours gold really trades (Sunday 6pm to Friday 5pm New York time, with a 5 to 6pm break each day). A signal on Friday's last candle is filled at Sunday's open, exactly as in the backtest. The live bot was replayed over two years of simulated prices and made the same trades as the backtest.

| Setting | Default | Meaning |
|---|---|---|
| `JARVIS_GOLD_BOT` | `on` | `off` stops the gold bot from running inside the web app |
| `JARVIS_GOLD_BALANCE` | `10000` | Starting paper balance in dollars |
| `JARVIS_GOLD_RISK_PCT` | `0.5` | % of the balance lost if a trade hits its stop (1% doubled both the return and the drawdown in the backtest) |
| `JARVIS_GOLD_FEES` | `cfd` | Costs to simulate: `cfd` (0.01% a side), or `active` / `retail` for PAXG spot fees |
| `JARVIS_GOLD_DAILY_LOSS_LIMIT_PCT` | `2` | No new trades for the rest of the UTC day after losing this much |

The gold paper account is saved in `~/.jarvis/crypto/gold_state.json`.

## Make it a phone app

Jarvis installs on your phone like a regular app, with its own icon, full screen, and no browser bar. You don't need an app store. Your phone has to reach Jarvis over **https://** (browsers only allow the microphone on secure pages), so choose one of these two setups:

### Option A: run it on your computer, use it anywhere (free)

Your computer runs Jarvis, and [Tailscale](https://tailscale.com) connects your phone to it privately from anywhere. Jarvis works whenever your computer is on.

1. Install Tailscale on your computer and on your phone, and sign in to both with the same account.
2. In `.env`, set a `JARVIS_PASSWORD`.
3. Start Jarvis normally (`start.bat` or `./start.sh`).
4. In a second terminal on the computer, run: `tailscale serve --bg 8000`
   It prints an address like `https://your-computer.tailXXXX.ts.net`.
5. Open that address on your phone and install it (see **Add it to your home screen** below).

### Option B: host it online, always on (about $7/month plus API usage)

Jarvis runs on a cloud server, so it works even when your computer is off.

1. Open **https://render.com/deploy?repo=https://github.com/Joshuan23/Jarvis** and sign in. (If your repo is private, connect your GitHub account when asked.)
2. Fill in `ANTHROPIC_API_KEY`, a strong `JARVIS_PASSWORD`, and optionally `JARVIS_USER_NAME`, then click **Apply**.
3. When it finishes, Render gives you an address like `https://jarvis-xxxx.onrender.com`. Open it on your phone.

The included `Dockerfile` works on any other host too (Railway, Fly.io, a home server). Mount a volume at `/data` so your history and memories survive restarts.

### Add it to your home screen

- **iPhone (Safari):** tap **Share** → **Add to Home Screen** → **Add**.
- **Android (Chrome):** tap **⋮** → **Install app** (or **Add to Home screen**).

Open Jarvis from the new icon. The first time, it asks for your password and for microphone access. After that, tap the orb and talk.

> **iPhone tip:** voice input in an installed web app depends on your iOS version. If the mic doesn't respond, use the keyboard's built-in dictation 🎙️ key in the text box, which always works.

## Settings

Change these in `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (required) | Your Claude API key |
| `JARVIS_USER_NAME` | empty | What Jarvis calls you |
| `JARVIS_PASSWORD` | empty | Password required by the web app (needed when it's reachable from other devices) |
| `JARVIS_MODEL` | `claude-opus-5-5` | Which Claude model to use |
| `JARVIS_EFFORT` | `low` | `low` is fastest; `medium` or `high` gives deeper answers but is slower |
| `JARVIS_CHART_EFFORT` | `high` | Thinking depth for chart analysis: `medium` is faster and cheaper, `xhigh` or `max` is the most careful |
| `JARVIS_HISTORY_LIMIT` | `40` | How many past messages Jarvis re-reads each turn |
| `JARVIS_DATA_DIR` | `~/.jarvis` | Where history (`history.json`) and memories (`facts.json`) are stored |

## Privacy and cost

- Your conversations and memories are stored only where Jarvis runs: your computer (`~/.jarvis`) or, with Option B, your own Render disk. Each message you send goes to Anthropic's API so Claude can answer.
- The API is pay-as-you-go. Casual daily chatting usually costs a few cents a day. Web searches and `high` effort cost more. You can set a spending limit in the Anthropic Console.
- The **Clear** button wipes chat history. To forget a memory, ask Jarvis ("forget my old address"), or edit `facts.json`.

## Limitations

Jarvis can talk, think, search, and remember. It can't send messages, set alarms, or control devices yet. If you'd like those, add new tools in `jarvis/brain.py`.
