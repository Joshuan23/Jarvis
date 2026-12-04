# Run XauBot with no computer: phone only

> **Want it free?** This page's setup costs money every month (see [Costs](#costs)). Free options:
> - **[../worker/SETUP.md](../worker/SETUP.md)**: no card and no computer. The same rules on Cloudflare's free plan,
>   trading an OANDA demo account (not MT5 and not your current broker).
> - **[../linux/FREE_SETUP.md](../linux/FREE_SETUP.md)**: the real EA in MT5 on Oracle Cloud's free server (needs a
>   card for the identity check).

No Windows PC and no VPS to manage. Two online services run everything. You set them up once
in your phone's browser (about 20 minutes) and then only use the XauBot app on your phone.

```
 your phone ──https──► XauBot on Render ──API──► MetaApi cloud MT5 terminal ──► your broker
 (panel)               (the bot + panel,         (logged in to your MT5
                        runs 24/7)                account, places the orders)
```

- **[MetaApi](https://metaapi.cloud)** runs a real MetaTrader 5 terminal in its cloud and logs it into your
  broker account. The bot sends its orders there.
- **[Render](https://render.com)** runs the bot (this folder's Python code) around the clock, plus the phone
  panel at an address like `https://xaubot-ab12.onrender.com`.

<img src="screenshots/dashboard-simulated.png" width="280" alt="Dashboard, cloud version in simulation mode"> <img src="screenshots/connect.png" width="280" alt="Connect form, cloud version">

> **Read this first**
> - **Untested with a real MetaApi account.** I checked every MetaApi call against the SDK's source code and
>   tested the bot end to end against a simulated broker, but I could not connect to MetaApi from here. Start
>   on a **demo account** and watch the first trades.
> - **This is a Python copy of the EA's rules, not the EA itself.** The rules, sizing and risk limits are the
>   same, but the MT5 backtests and walk-forward tests in the main README test the EA, not this copy. Differences
>   are listed in [How it trades](#how-it-trades).
> - **MetaApi stores your MT5 password.** It needs the password to keep the terminal logged in. Anyone who
>   controls your MetaApi or Render account could trade your account. That is true of any hosted bot.

## What you need

- your phone and its web browser
- your broker's MT5 **demo** account: account number, trading (master) password and server name
- a **GitHub** account that has this repository (you already have it: `Joshuan23/Jarvis`)
- a payment card. Both services charge monthly; see [Costs](#costs).

---

## Step 1: MetaApi token (5 min)

1. Open **metaapi.cloud** and sign up.
2. In MetaApi's web app, find the **API access token** page and create a token. The menu wording may differ
   slightly; look for "API access" or "token". Copy the token.
3. Treat the token like a password: it controls every trading account on your MetaApi profile. Paste it only
   into Render in step 2, never into a chat.
4. If MetaApi asks you to add a payment method or pick a plan before you can run an account, do that now.

You don't need to add your MT5 account on MetaApi. The bot does that when you tap **Start bot**.

## Step 2: Put the bot on Render (10 min)

1. Open **render.com** and sign up **with GitHub**. Allow Render to see the `Jarvis` repository.
2. Tap **New +** → **Blueprint**.
3. Choose the **Jarvis** repository and fill in:
   - **Branch:** `claude/upbeat-albattani-dycyfa`, or the default branch (`master`) once this work is merged
   - **Blueprint path:** `mt5/xau_breakout_scalper/cloud/render.yaml`

   Don't use the repository's top-level `render.yaml`. That one is for Jarvis, not the bot.
4. Render shows one service, **xaubot**, and asks for two values:
   - **PANEL_PASSWORD**: a new password for the phone panel. Use at least 12 characters, for example four random
     words. **Not** your broker password. The panel is on the public internet, and this password is what
     protects it.
   - **METAAPI_TOKEN**: the token from step 1
5. Tap **Deploy Blueprint**, and add a card if Render asks. The service uses the paid **Starter** plan on
   purpose: the free plan goes to sleep after 15 minutes, which would stop the bot.
6. Wait until the service shows **Live** (about 3–5 minutes). Its address is at the top of the service page,
   like `https://xaubot-ab12.onrender.com`.

*Want to look around first?* Before step 1, add the environment variable `PANEL_SIMULATE` = `1` in Render
(service → **Environment**) and use any text as the token. The panel then runs against a simulated broker with
random prices. Delete `PANEL_SIMULATE` again before real use.

## Step 3: Open the panel and start the bot (5 min)

1. Open the service address on your phone and log in with your **PANEL_PASSWORD**.
2. **Add it to your home screen:**
   - iPhone: Safari → Share → *Add to Home Screen*
   - Android: Chrome → ⋮ → *Install app*
3. Fill in **Connect your MT5 account**:
   - **Account number**, and the **trading (master) password**. The investor password can't trade.
   - **Server** exactly as your broker writes it, for example `ICMarketsSC-Demo`. In the MT5 phone app you'll
     find it under your account details.
   - **Symbol:** your broker's name for gold. Many use `XAUUSD`; others use names like `XAUUSD.r`, `XAUUSDm` or
     `GOLD`. Check the MT5 app's Quotes list.
   - Leave **Mode** on **Demo**.
4. Tap **Start bot**. The first start takes **2–5 minutes**. The top of the screen shows each step: *Adding your
   account to MetaApi* → *Starting your cloud MT5 terminal* → *Logging in to your broker* → *Synchronizing*.
   Then it says **Running**.

From then on the bot runs by itself. You can close the browser.

---

## Using it

The panel works as described in [../panel/README.md](../panel/README.md#using-it): equity, today's result, the
two risk meters, the open trade, the last 10 trades, and the controls **Pause**, **Close position**, **Reset
drawdown halt** (after typing RESET) and **Stop bot**.

Differences in the cloud version:
- **Stop bot** also shuts down the MetaApi cloud terminal, so it isn't left running.
- **Change settings or account** reconnects with the new settings. Leave the password empty: MetaApi already has
  it.
- **Remove this account from MetaApi** appears once the bot is stopped. It deletes the account and its stored
  password at MetaApi.
- **Logs → MetaApi** shows the connection steps. A failed broker login appears there as "authorization failed".
- If Render restarts the service (updates, maintenance, a crash), the bot **reconnects by itself** within about
  a minute. The daily-loss pause, the drawdown halt and your manual pause are saved on Render's disk and survive
  restarts.
- **Updates:** when new code is pushed to the branch, Render redeploys automatically and the bot reconnects.

## How it trades

The same rules as the EA (see the main [README](../README.md)):
- **Direction:** the trend comes from EMA20 vs EMA50 on the last completed M5 candle.
- **Entry:** the first quote after an M1 candle closes beyond the high (long) or low (short) of the 10 candles
  before it.
- **Exits:** stop at 1× ATR(14) of M1, target at 1.5× the stop, time exit after 10 minutes. The stop and target
  sit on the broker's server.
- **Sizing:** 0.25% of equity per trade, including estimated slippage and commission. The volume is rounded
  down, the trade is skipped if the minimum lot is too big, and the volume is reduced if margin is short.
- **Limits:**
  - 1% daily loss: close the trade and pause until the next broker day
  - 6% drop from peak: close the trade and halt until you reset it
  - one position at a time, and no martingale, grids or adding to losers
- **Live trading** needs **Real money** plus the typed phrase, and is refused otherwise. Risk is capped at 2%
  per trade.

Where it can differ from the EA in MT5:
- **Entry timing:** MetaApi streams quotes about every 2.5 seconds, and the bot then fetches the just-closed
  candle from MetaApi's history API. Entries can come a few seconds after the candle closes, where the EA enters
  on the very first tick.
- **First candle after a start:** if the bot starts in the middle of a minute, it skips that minute's signal
  rather than entering late.
- **Sizing:** it uses the broker's loss tick value instead of MT5's `OrderCalcProfit`. For gold in a USD account
  the two are the same.
- **No backtest:** MetaApi has no strategy tester. To test the rules, backtest the EA in MT5 (main README) or
  let this version run on demo for a few weeks.

## Costs

Both are monthly subscriptions. Check the current prices before you sign up.
- **Render:** the Starter instance plus a 1 GB disk. See render.com/pricing.
- **MetaApi:** charges for the cloud MT5 terminal while it runs. I couldn't confirm its current rates, so read
  metaapi.cloud's pricing page. The bot creates the account with `regular` reliability, which runs one terminal.
  `high` runs two and costs more.
- **Your broker:** spreads and commissions as usual.

## Problems

| What you see | What to do |
|---|---|
| Banner **METAAPI_TOKEN is not set** | Render → xaubot → **Environment** → add `METAAPI_TOKEN`, then save. Render restarts the service. |
| **MetaApi refused the API token** | The token is wrong or expired. Create a new one on MetaApi and replace it in Render → Environment. |
| **The cloud MT5 terminal cannot log in to your broker** | Wrong account number, password or server, or the demo account has expired (many expire after 30–90 days). Use the master password, not the investor one. |
| **MetaApi rejected the account details** | Read the message. It often means MetaApi doesn't recognise the server name; copy it exactly from the MT5 app. |
| **The broker has no symbol 'XAUUSD'** | Open *Change settings*, set **Symbol** to your broker's gold symbol, and start again. |
| **Refused to start** | It's a real-money account and you chose Demo. Use a demo account, or choose Real money and type the phrase. |
| **This is the investor (read-only) password** | Enter the trading (master) password and start again. |
| **Reconnecting…** for a long time | Check MetaApi's website for problems with the account, and Render → xaubot → **Logs**. Tap **Stop bot**, then **Start bot**. |
| The page doesn't load | Render → xaubot: it must say **Live**. Check that the plan is Starter, not Free. |
| Forgot the panel password | Render → xaubot → Environment → change `PANEL_PASSWORD`. Every phone is logged out. |
| "Too many wrong passwords" | Login locks for 15 minutes after 5 wrong tries. The bot keeps trading meanwhile. |

## Security

| What | Where it lives | Protection |
|---|---|---|
| Panel password | Render environment variable | Only you set it. 5 wrong tries lock login for 15 min. Changing it logs out every phone. |
| MT5 password | **MetaApi**, encrypted on their side | Typed once into your panel and sent over HTTPS to MetaApi. **Not** stored on Render and never logged or shown again. *Remove this account from MetaApi* deletes it. |
| MetaApi token | Render environment variable | Never shown in the panel. Whoever has it controls your MetaApi accounts. |
| Phone ↔ panel | HTTPS (Render) | Session cookie is HttpOnly, Secure, SameSite=Strict, 12 h. Every action needs an anti-forgery token. Strict Content-Security-Policy and HSTS. |

Turn on two-step login for GitHub, Render and MetaApi: whoever gets into one of them can reach your trading
account. **Never paste a password or token into a chat, including with me.**

## For developers

- Code layout:
  - `strategy.py`: the EA's rules as pure functions
  - `engine.py`: the trading loop
  - `metaapi_broker.py`: the MetaApi adapter, written against `metaapi-cloud-sdk` 29.1.1
  - `sim_broker.py`: the simulated broker
  - `controller.py`: start/stop/reconnect, behind the same API as the Windows panel
- The phone UI is shared with `../panel`. `PANEL_BACKEND=cloud` selects this backend.
- Run it locally with no MetaApi:
  `PANEL_BACKEND=cloud PANEL_SIMULATE=1 PANEL_COOKIE_SECURE=0 PANEL_PASSWORD='any 12+ chars' python panel/app.py`
  from `mt5/xau_breakout_scalper`
- Tests: `pip install -r cloud/requirements.txt pytest`, then `python -m pytest cloud/tests` from
  `mt5/xau_breakout_scalper`
