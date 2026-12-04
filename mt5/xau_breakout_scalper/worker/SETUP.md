# XauBot for free: Cloudflare + OANDA, set up from your iPhone

This version costs nothing: no card, no card hold, no computer, no server to manage. You set it up
once in Safari on your iPhone (about 25 minutes). After that the bot runs on Cloudflare around the clock,
even when your phone is off.

```
 your iPhone ──https──► XauBot on Cloudflare (free) ──API──► your OANDA demo account
 (panel)                checks for a signal every          (places the orders; the stop
                        minute, 24/7                        and target sit at OANDA)
```

<img src="screenshots/dashboard-test.png" width="280" alt="Dashboard during a test run with simulated prices"> <img src="screenshots/connect.png" width="280" alt="Connect form">

*Screenshots from a test run against a simulated OANDA (hence the "Test mode" banner).*

> **Read this first**
> - **Not MT5 and not your current broker.** It trades an **OANDA** demo account through OANDA's free API.
>   The rules are a copy of the EA's rules, written in JavaScript. The MT5 backtests in the main README test
>   the EA, not this copy. Its performance is **unverified**: run it on demo for a few weeks first.
> - **Only partly tested with a real OANDA account.** On Cloudflare with a real OANDA demo, the token check and
>   account lookup worked. Placing and closing orders has only been tested against a stand-in OANDA built from
>   OANDA's published API spec, inside Cloudflare's own runtime (details in [For developers](#for-developers)).
>   Watch the first trades.
> - **Currency pairs in the US, gold elsewhere.** OANDA doesn't offer gold to US residents, so the bot trades
>   **EUR/USD** by default (any OANDA currency pair works). Outside the US you can set it to gold (`XAU_USD`).
>   The rules were designed for gold; on currency pairs they are **completely untested**. Read
>   [Currency pairs](#currency-pairs) before you rely on it.
> - **Never paste your OANDA token or any password into a chat, including with me.**

## What you need

- your iPhone and Safari
- an email address
- your **GitHub** account with this repository (`Joshuan23/Jarvis`)
- **not needed:** a card, a computer, MT5

---

## Step 1: OANDA demo account and API token (10 min)

1. In Safari open **oanda.com** and pick your country's site. Choose **Open a demo account** (sometimes
   "Try a free demo"). Fill in the form and confirm the link OANDA emails you. The demo comes with virtual
   money; you don't deposit anything.
2. Log in to your **demo** account on OANDA's website (the "Hub").
3. Find the API page. In most regions it's **Tools → API**; in others **My Account → Manage API Access**.
   Tap **Generate** (agree to the API terms if asked).
4. Copy the token: a long string of letters and numbers. You'll paste it into your bot in step 4. OANDA
   shows it only once. If you lose it, come back here, revoke it and generate a new one.
5. In the US you'll trade a currency pair; EUR/USD is the default. Outside the US, if you want gold, check that
   **XAU/USD** is in OANDA's instrument list.

## Step 2: Put the bot on Cloudflare (10 min)

1. In Safari open **dash.cloudflare.com/sign-up**, sign up with your email and confirm it. The Workers
   free plan is the default; Cloudflare doesn't ask for a card for it.
2. Open **Workers & Pages** (on the phone it's in the ☰ menu) → **Create application**.
3. Choose **GitHub** (the import-a-repository option). Sign in to GitHub when asked and allow Cloudflare
   access. "Only select repositories" → **Jarvis** is enough.
4. Select the **Jarvis** repository and fill in:
   - **Project name:** `xaubot` (exactly this: the build checks it)
   - **Build command:** leave empty. **Deploy command:** leave `npx wrangler deploy`. **Preview command:** leave it.
   - **Enable Preview builds:** turn **off**. **Protect with Cloudflare Access:** leave off.
   - **Advanced settings → Path:** change `/` to `/mt5/xau_breakout_scalper/worker`
   - **API token:** leave *Create new token*. If it asks for a name, type `xaubot-build`.
   - **Variable name / value:** leave empty. These are only for the build; the password goes in step 3.
5. Tap **Deploy**.
6. **The branch.** Cloudflare builds your repository's main branch (`master`), which doesn't have the bot
   until this work is merged, so that first build fails with "root directory not found". That's expected. Fix it
   once: **xaubot → Settings → Build → Branch control** (on the phone, swipe the tab row left to find
   **Settings**), set the production branch to
   `claude/upbeat-albattani-dycyfa` and save. The next push to that branch starts a build that works. (Retrying
   the failed build would build `master` again.) Once the bot is on `master`, skip this step.
7. When a build has worked (the log ends with "Deployed xaubot" and the schedule `* * * * *`), note the
   address on the Worker's page, like `https://xaubot.yourname.workers.dev`. If Cloudflare asks you to pick a
   **workers.dev subdomain**, choose any name.

The screens and button names on Cloudflare change from time to time. If something is named differently,
look for the same idea: create a Worker from a GitHub repository, with a root directory.

## Step 3: Choose the panel password (2 min)

1. **Workers & Pages → xaubot → Settings → Variables and Secrets → Add**.
2. **Type:** Secret. **Variable name:** `PANEL_PASSWORD`. **Value:** a new password of at least 12
   characters, for example four random words. **Not** your OANDA password. Anyone with the bot's address sees
   its login page, and this password is what protects it.
3. Tap **Deploy** (or **Save**).

## Step 4: Open the panel and start the bot (3 min)

1. Open your Worker's address in Safari and log in with the `PANEL_PASSWORD`.
2. **Add it to your home screen:** Share → *Add to Home Screen*. It then opens like an app.
3. Under **Connect your OANDA account**:
   - **API token:** paste the token from step 1.
   - **Account ID:** leave it empty. If your token has several accounts, the panel lists them and asks you to
     copy one in.
   - **Mode:** Demo. **Instrument:** `EUR_USD` (the default) with **Max spread** 2 pips. For gold (not in the
     US): `XAU_USD` with **Max spread** 35 pips ($0.35).
4. Tap **Start bot**. It checks the token with OANDA (a few seconds) and then shows **Running**.

That's it. The bot checks for a signal at the start of every minute. You can close Safari.

Just after the first deploy, Cloudflare can take **up to 15 minutes** to start the minute timer. Until then
the panel may say **Not responding**.

---

## Using it

- **Dashboard:** equity, today's result, the daily-loss and drawdown meters, the open trade with its stop,
  target and time-exit countdown, the last 10 trades, and the market (price, spread, bot clock). While the
  panel is open the numbers refresh every 5 seconds; the bot itself acts once a minute.
- **Controls:** **Pause new trades** / **Resume**, **Close position now**, **Reset drawdown halt** (type
  RESET), **Stop bot** (optionally closing the open trade).
- **Change settings or account:** edit and tap **Apply settings**. Leave the token empty to keep the saved
  one.
- **Logs:** *Bot messages* (signals, orders, skips and why), *Panel* (starts, stops, commands) and *OANDA*
  (connection errors).
- **Updates:** when new code lands on the branch, Cloudflare rebuilds and the bot carries on with its saved
  state.

## Three strategies

Pick one under **Strategy → How it trades** in the panel. One runs at a time.

- **Breakout scalper** (the default): the EA's rules on 1-minute candles, described in
  [How it trades](#how-it-trades).
- **Hourly take-profit:** see [below](#hourly-take-profit).
- **Trend + POI scalper:** trades pullbacks to order blocks in the trend direction; see
  [below](#trend--poi-scalper).

## How it trades

The breakout scalper uses the same rules as the EA (main [README](../README.md)):
- **Direction:** EMA20 vs EMA50 on the last completed M5 candle.
- **Entry:** when the M1 candle that just closed closed above the high (buy) or below the low (sell) of the
  10 candles before it.
- **Exits:** stop at 1× ATR(14) of M1, target at 1.5× the stop, time exit after 10 minutes. The stop and
  target are sent with the order and sit at OANDA, so they work even if Cloudflare has a problem.
- **Sizing:** 0.25% of equity per trade, counting the stop, estimated slippage (0.2 pip per side on currency
  pairs, $0.05 on gold) and the commission setting. Units are rounded down; the trade is skipped if the minimum
  size is too risky; the size is cut to fit 90% of the free margin. If the price moves more than 2 pips
  (currency pairs) or $0.30 (gold) before the fill, OANDA cancels the order.
- **Spread filter:** a signal is skipped when the spread is above **Max spread** (in pips), or when the stop
  would be inside the spread.
- **Limits:**
  - 1% daily loss: close the trade and pause until the next trading day (17:00 New York)
  - 6% drop from peak: close the trade and halt until you reset it
  - one position on the instrument at a time; no martingale, grids or adding to losers
- **Live trading** needs **Real money**, the typed phrase, and a token made for a live account. Risk is
  capped at 2% per trade.

Where it differs from the EA in MT5:
- **Entry timing:** the EA enters on the first tick after a candle closes. Here, Cloudflare's minute timer
  runs at the start of each minute, normally within a few seconds. If it runs more than 20 seconds late, that
  minute's signal is skipped (the log says so).
- **Time exit:** a one-off timer fires at exactly 10 minutes; the minute timer is the backup.
- **Units, not lots:** OANDA trades in units: 1 unit of EUR/USD is 1 euro, 1 unit of gold is 1 ounce. One
  lot is 100,000 units of a currency pair, or 100 oz of gold. The **Commission per lot** setting uses those lots.
- **Costs:** OANDA's standard pricing has no commission (the setting defaults to 0); the cost is in the
  spread. If the spread is wider than your maximum, the bot skips the signal (the log shows
  "spread … pips > max"). Raising the maximum gives more trades but each costs more, and a scalper is very
  sensitive to that.
- **Bot clock:** the trading hours use New York time + 7 hours, the server clock most MT5 brokers use.
  The default 09:00–21:00 is 02:00–14:00 in New York.
- **Candles:** OANDA's bid candles, like MT5's charts.
- **No backtest** here. To test the rules, backtest the EA in MT5 or run this on demo for a few weeks.

## Hourly take-profit

- **When:** at the start of every hour inside the trading hours (09:00–21:00 on the bot clock by default), if
  no trade is open. If the minute timer runs more than 5 minutes into the hour, that hour is skipped.
- **Direction:** buy if the 1-hour trend is up, sell if it is down (EMA20 vs EMA50 on the last completed
  1-hour candle). The **Allow buys / Allow sells** boxes still apply.
- **Take profit:** OANDA closes the trade as soon as it is **Take profit (pips)** in profit (default 5 pips).
  This is an order at OANDA, so it fills the moment the price gets there, not at the next minute check.
- **Stop:** **Stop (× hourly ATR)** times the average 1-hour range (default 2×, often 15–30 pips on
  EUR/USD). Every trade has a stop; the size is set so that hitting it loses 0.25% of equity.
- **Close after (hours):** optional time limit; 0 (the default) keeps the trade until it hits the take profit
  or the stop.
- **One trade at a time:** while a trade is open, no new one opens (the log says "still in trade"). That
  keeps the risk at 0.25%: no stacking, no averaging down.
- The daily loss limit, the drawdown halt, the spread limit and Pause work as for the scalper.

**What to expect.** A small take profit with a wider stop wins often but loses big:
- With a 5-pip target, a 20-pip stop and a 1.2-pip spread, a trade whose direction were a coin flip would win
  about 3 times in 4. Each loss, though, costs as much as 4 wins.
- On average such a trade loses about the spread, 1.2 pips. It only makes money if the trend rule really
  predicts the next move, and that is unverified.
- A long run of wins says little: one stop can take back a week of them. Judge it by the total after a few
  weeks on demo, not the win rate.
- Trades kept past 17:00 New York pay (or earn) OANDA's overnight financing. A trade left open over the
  weekend can jump past its stop when the market reopens. **Close after** limits both.

## Trend + POI scalper

Follows the trend and enters where price is likely to turn back with it, at a point of interest (POI). In
this bot a POI is an **order block**.
- **Trend:** EMA20 vs EMA50 on the last completed **15-minute** candle. Up: only buys. Down: only sells.
- **POI (order block):** on **5-minute** candles, the last down candle before a strong move up (a demand zone),
  or the last up candle before a strong move down (a supply zone). "Strong" means that within 3 candles the
  price closes at least **Strong move (× ATR)** times the average 5-minute range beyond that candle (default
  1×). The zone is that candle's low to high. Zones from the last **4 hours** count; a zone is dropped once a
  5-minute candle closes through its far side.
- **Entry (the predicted reversal):** every minute, if the 1-minute candle that just closed dipped into a zone
  of the trend's direction and closed back in the trend direction (for buys: low inside the zone, close above
  the open), the bot enters at once.
- **Stop:** just beyond the zone (a quarter of the average 5-minute range past it). **Target:** 2× the stop
  distance (**Target (× stop)**). **Close after:** 60 minutes (0 = never). Stop and target sit at OANDA.
- Each zone is traded once. One trade at a time; risk 0.25% per trade; the daily loss limit, drawdown halt,
  spread limit, trading hours and Pause all apply.

**What to expect.** Expect a few trades a day on a major pair, more when the market is moving, none when it's
flat or the spread is wide. Order blocks and POIs are popular ideas, but there's no solid evidence that they
predict reversals better than chance, and this exact version has never been tested on real prices.
- The stop depends on the zone's size, often several pips up to a couple of dozen on EUR/USD, so the spread is
  a smaller share of it than for the breakout scalper.
- With a 2× target, the bot breaks even if about 1 trade in 3 wins (a little more after costs).
- Run it on demo for a few weeks before trusting it.

## Currency pairs

What changes when the bot trades EUR/USD instead of gold:
- **Small stops.** The stop is 1× the average 1-minute range. On EUR/USD that is often only 1–3 pips, so the
  spread is a big share of it. In quiet hours many signals are skipped ("stop distance … is inside the spread"),
  and every trade starts further behind than on gold. That makes this scalper harder to make work on currency
  pairs. Watch the results on demo before trusting it.
- **Big positions.** The bot risks 0.25% of equity whatever the stop, so a 2-pip stop on a $100,000 demo means
  about 1,000,000 units (10 lots). That's still a 0.25% loss at the stop, but leverage is high, and a sudden jump
  (news, the weekend gap) can go past the stop. The size is also capped by the free margin; US rules allow up to
  50:1 leverage on major pairs.
- **Hours.** Currency pairs trade from Sunday 17:00 to Friday 17:00 New York time. They move most from the
  London open to the New York midday (about 03:00–12:00 New York, 10:00–19:00 on the bot clock); the default
  09:00–21:00 covers that.
- **Which pair.** EUR/USD usually has the tightest spread. Others work too (`GBP_USD`, `USD_JPY`, …): type the
  name as OANDA writes it, and check the spread on the panel's **Market** box to set **Max spread**.

## Why it stays free

Cloudflare's free plan limits, from Cloudflare's docs, and what this bot uses:

| Free plan limit | This bot |
|---|---|
| 100,000 requests a day | 1,440 for the minute timer, plus about 720 an hour while the panel is open on screen |
| Durable Objects: 100,000 requests and 13,000 GB-s a day | the same requests; each minute check takes a few seconds (about 200–600 GB-s a day) |
| Durable Objects SQLite: 100,000 rows written a day | about one per minute check |
| 10 ms CPU per request | about 0.1–2.5 ms per minute check (measured) |
| 5 cron triggers per account | 1 |
| Workers Builds: 3,000 build minutes a month | about 1 minute per update |

On the free plan Cloudflare doesn't charge you. If a daily limit were ever hit, that kind of operation stops
until 00:00 UTC. An open trade is still protected by its stop and target at OANDA, but the time exit would be
late. OANDA's demo and API are free.

## Problems

| What you see | What to do |
|---|---|
| Login page says **Setup isn't finished** | Add the `PANEL_PASSWORD` secret (step 3), at least 12 characters. |
| Build failed: Worker name doesn't match | The project name must be `xaubot`. |
| Build failed: no wrangler configuration found | Check the root directory: `mt5/xau_breakout_scalper/worker`. |
| Build failed: root directory not found | Cloudflare built the `master` branch, which doesn't have the bot yet. Go to xaubot → **Settings → Build → Branch control**, change the production branch to `claude/upbeat-albattani-dycyfa` and save. A new push to that branch then builds it (retrying the failed build would build `master` again). |
| **OANDA refused the token** | Make the token while logged in to the **demo** account, copy all of it, and paste it again. A token from the live area only works with Real money, and the other way round. |
| **Account … can't trade XAU_USD** (or "The Instrument ID(s) specified are not tradeable") | OANDA doesn't offer gold to everyone; US residents can't trade it there. Set **Instrument** to `EUR_USD` and **Max spread** to 2. |
| **Account … can't trade …** another name | Type the instrument as OANDA writes it, with an underscore: `EUR_USD`, `GBP_USD`, `USD_JPY`. |
| **Your token has 2 accounts** | Copy one of the listed IDs into Account ID. |
| **Not responding** | Right after setup, wait 15 minutes. Otherwise check Cloudflare → xaubot → Settings → **Triggers**: it should list the cron `* * * * *`. Logs are under **Observability**. |
| Many "Skip … spread … > max" | OANDA's spread is wider than your maximum. See *Costs* above before raising it. |
| Many "stop distance … is inside the spread" | The market is quiet: the 1-minute range is smaller than the spread. Normal for currency pairs outside the busy hours; see [Currency pairs](#currency-pairs). |
| **Order failed: …** | The reason comes from OANDA (for example INSUFFICIENT_MARGIN, MARKET_HALTED or BOUNDS_VIOLATION). |
| Forgot the panel password | Change `PANEL_PASSWORD` in Cloudflare. Every phone is logged out, and the saved OANDA token can no longer be decrypted, so the bot stops. Log in, paste a token (make a new one at OANDA if needed) and start again. |
| "Too many wrong passwords" | Login locks for 15 minutes after 5 wrong tries. The bot keeps trading meanwhile. |

## Security

| What | Where it lives | Protection |
|---|---|---|
| Panel password | Cloudflare secret `PANEL_PASSWORD` | Only you set it. 5 wrong tries lock login for 15 min. Changing it logs out every phone. |
| OANDA token | Your bot's storage at Cloudflare | Pasted once into your panel over HTTPS. Stored encrypted (AES-256-GCM) with a key derived from `PANEL_PASSWORD`, which Cloudflare keeps separately as a secret. Never shown again or logged. *Delete saved token* removes it; you can also revoke it at OANDA at any time. |
| Phone ↔ panel | HTTPS (workers.dev) | Session cookie is HttpOnly, Secure, SameSite=Strict, 12 h. Every action needs an anti-forgery token. Strict Content-Security-Policy and HSTS. |

Whoever controls your Cloudflare or GitHub account can change the bot's code and so use your token. Turn on
two-step login for Cloudflare, GitHub and OANDA. **Never paste a password or token into a chat, including
with me.**

## Going live (later, optional)

Only after a few weeks on demo look good. Open and fund an OANDA live account, generate a token in the
**live** area, then in *Change settings or account* choose **Real money**, paste the live token and type the
phrase. The panel then shows a red **REAL MONEY** banner.

## For developers

- Code: `src/strategy.js` (the EA's rules, pure functions), `src/engine.js` (one minute tick),
  `src/oanda.js` (OANDA v20 REST client), `src/core.js` (login, connect, commands, timers),
  `src/auth.js` (sessions, token encryption), `src/bot.js` (the Durable Object), `src/index.js` (the Worker:
  panel files, API, cron). The panel is in `public/`.
- Tests (from this folder, Node 20+): `npm install`, then
  - `npm test`: 42 unit and integration tests against a fake OANDA (`test/fake_oanda.js`) with a controlled
    clock, for gold, EUR/USD and USD/JPY and all three strategies
  - `npm run e2e`: starts the fake OANDA and `wrangler dev` (Cloudflare's runtime) and drives the panel API and
    the minute timer; checks an entry, the panel close and the alarm-based time exit. Takes about 3 minutes.
- `OANDA_TEST_URL` points the bot at a test server. Never set it on Cloudflare: the token would be sent there.
  The panel shows a banner whenever it is set.
