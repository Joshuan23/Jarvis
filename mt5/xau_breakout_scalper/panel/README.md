# XauBot panel: run the gold bot from your phone

A small website you open on your phone to log the bot into your MT5 account, start and stop it, pause trading,
close its trade and watch equity, risk limits and recent trades.

<img src="screenshots/dashboard-simulated.png" width="280" alt="Dashboard (simulation mode)"> <img src="screenshots/connect.png" width="280" alt="Connect form">

*Screenshots are from simulation mode: random prices, no broker.*

> **No Windows computer? Only a phone?** Four options:
> - **Fully free, no card:** **[../worker/SETUP.md](../worker/SETUP.md)**. The same rules on Cloudflare's free plan,
>   trading an OANDA demo account through OANDA's free API, set up from an iPhone. Not MT5 and not your current broker.
> - **Free:** **[../linux/FREE_SETUP.md](../linux/FREE_SETUP.md)**. The real EA runs in MT5 on Oracle Cloud's free
>   server (or Google Cloud's), set up from your phone's browser and reached through Tailscale. $0 a month on Oracle;
>   needs a card for the cloud's identity check.
> - **No computer at all, paid monthly** (Render + MetaApi): **[../cloud/CLOUD_SETUP.md](../cloud/CLOUD_SETUP.md)**. The
>   bot runs on Render and trades through MetaApi's cloud MT5 terminal. It runs a Python copy of the EA's rules.
> - **Windows cloud server:** **[PHONE_SETUP.md](PHONE_SETUP.md)**. You rent a Windows VPS, paste one install
>   command into it from your phone, and the real EA runs in MT5.

> **Status.** I tested the panel on Linux in **simulation mode**, using a fake MT5 that reads and writes the same
> files as the EA. That covers login, sessions, form checks, start/stop, commands, restart-after-crash and the phone
> layout. **I have not run it against a real MetaTrader 5 terminal, compiled the EA's new panel bridge, or tested
> the Windows-only parts:** password encryption, starting/stopping `terminal64.exe` and the MT5 startup config. Try it
> on a **demo account** first.

## How it works

```
 phone ──https──► Tailscale ──► panel (Python, 127.0.0.1:8710) ──► MT5 terminal + EA
                                       on your Windows VPS/PC        (same machine)
```

MetaTrader 5 only runs on Windows, so this setup runs the panel **on the same Windows machine as MT5**: a Windows
VPS (recommended, always on) or a PC that stays on. For Render or another Linux host, use the cloud backend in
[../cloud/CLOUD_SETUP.md](../cloud/CLOUD_SETUP.md) (`PANEL_BACKEND=cloud`). It uses MetaApi instead of a local MT5.

1. You enter the account number, password and server on your phone. They travel over HTTPS, inside your private
   Tailscale network.
2. The panel writes the EA settings and a one-time MT5 startup file that contains the login, then starts a
   **dedicated portable MT5 copy**. MT5 logs in and attaches the EA to an XAUUSD M1 chart.
3. The startup file is **deleted** as soon as the EA reports in, or after 90 seconds at most.
4. The EA writes a status file every 2 seconds and carries out the panel's commands: pause, resume, close position,
   reset the drawdown halt.
5. If you tick **Remember**, the password is saved on the VPS encrypted with Windows DPAPI, which ties it to that
   Windows user. That lets the panel restart MT5 by itself after a crash or reboot (at most 3 times per 30 minutes).
   Without it, the panel asks you to reconnect.

All the EA's own safety limits still apply. Live trading needs the real-money option plus the typed phrase
`I ACCEPT LIVE TRADING RISK`, and the EA checks this again itself. Risk per trade is capped at 2%.

## Setup (about 30 minutes, once)

*Phone only?* Use [PHONE_SETUP.md](PHONE_SETUP.md): `setup/install.ps1` does all of the steps below
automatically on a fresh Windows VPS. The manual steps are here for reference.

### 1. A Windows machine that stays on
A Windows VPS from your broker (many include a free one) or any Windows VPS provider, ideally in the same city as
your broker's server, so execution is fast. Log in with Remote Desktop for the steps below.

### 2. A dedicated MT5 copy for the bot
1. Run your broker's MT5 installer and install it into its **own folder**, for example `C:\MT5Bot`. You can also
   copy an existing MT5 install folder there. Keep your normal MT5 for manual use separate.
2. Start it once in portable mode: open a Command Prompt and run
   `"C:\MT5Bot\terminal64.exe" /portable`. Close it again.
3. Copy `Experts\XauBreakoutScalper.mq5` (version 1.10, which includes the panel bridge) to
   `C:\MT5Bot\MQL5\Experts\`.
4. Open `C:\MT5Bot\metaeditor64.exe /portable`, open the file and press **Compile** (F7). Expect `0 errors`. If not,
   send me the error text.

### 3. The panel
1. Install **Python 3.10+** from python.org and tick "Add Python to PATH".
2. Download this repo (Code → Download ZIP) and unzip it, for example to `C:\XauBot`.
3. Double-click `mt5\xau_breakout_scalper\panel\start_panel.bat`. The first run creates `.env` and opens it in
   Notepad. Set:
   - `PANEL_PASSWORD=`: a long password, at least 12 characters, that is **not** your broker password. It's what
     you type on your phone.
   - `MT5_TERMINAL_DIR=C:\MT5Bot`
4. Double-click `start_panel.bat` again. It should print `XauBot panel on http://127.0.0.1:8710`. Leave the window
   open.

### 4. Reach it from your phone (Tailscale, free)
1. Install Tailscale on the VPS (tailscale.com/download) and on your phone, signed in to the **same** account.
2. On the VPS, in a Command Prompt: `tailscale serve --bg 8710`. It prints an address like
   `https://your-vps.tailXXXX.ts.net`.
3. Open that address on your phone and log in with `PANEL_PASSWORD`.
4. **Add it to your home screen:**
   - iPhone: Safari → Share → *Add to Home Screen*
   - Android: Chrome → ⋮ → *Install app*

Only devices signed in to your Tailscale account can reach the panel. **Don't** open port 8710 in the VPS firewall
or on your router, and don't use `--host 0.0.0.0`.

### 5. Survive VPS reboots (recommended)
1. Turn on automatic Windows logon for the VPS user. Use Microsoft's *Autologon* tool from Sysinternals: MT5 is a
   desktop app and needs a logged-in session.
2. Open Task Scheduler → *Create Task*:
   - trigger **At log on** of that user
   - action: start `C:\XauBot\mt5\xau_breakout_scalper\panel\start_panel.bat`, with *Start in* set to that folder
3. With **Remember** ticked, the panel restarts the bot by itself after a reboot.

## Using it

1. **Connect:** enter the account number, the **master/trading password** (the investor password is read-only and
   can't trade) and the server name exactly as MT5 shows it, for example `ICMarketsSC-Demo`. Leave the mode on
   **Demo** and tap **Start bot**. Within about a minute the chip at the top should say **Running**.
2. **Dashboard:**
   - equity, with today's change
   - balance, money closed today, free margin
   - the two **risk meters**, which turn amber at half of a limit and red near it:
     - daily loss used against your 1% limit
     - drawdown from peak against your 6% limit
   - the open trade, with its stop, target and countdown to the time exit
   - the last 10 trades, and market spread and trading hours
3. **Controls:**
   - **Pause new trades:** an open trade still runs to its stop, target or timer.
   - **Close position now.**
   - **Reset drawdown halt:** only shown when halted. You must type RESET.
   - **Stop bot:** closes MT5, and optionally closes the open trade first.
4. **Change settings:** open *Change settings or account*, edit, and tap **Apply and restart bot**. MT5 restarts with
   the new settings. Leave the password blank if it's remembered.
5. **Logs:** the bot's messages, the panel's actions, and today's MT5 journal. A failed login shows up here as
   "authorization failed".

## Security

| What | Where | Protection |
|---|---|---|
| Panel password | `panel\.env` on the VPS | Never sent to Claude or any third party. 5 wrong tries lock login for 15 min. Changing it logs out every phone. |
| Broker password, while starting | MT5 startup file in `%LOCALAPPDATA%\XauBotPanel\launch` | Deleted when the EA reports in (90 s at most), and on every panel start. Never written to logs or returned to the browser. |
| Broker password, if "Remember" is ticked | `%LOCALAPPDATA%\XauBotPanel\credentials.bin` | Encrypted with Windows DPAPI for that Windows user. **Delete saved password** removes it. |
| Phone ↔ VPS traffic | Tailscale | HTTPS, private to your devices. The panel itself listens only on 127.0.0.1. |
| Browser session | Cookie | HttpOnly, Secure, SameSite=Strict, 12 h. Every action needs a per-session anti-forgery token. A strict Content-Security-Policy blocks injected scripts. |

Anyone who controls the VPS (its Windows login, or your VPS provider) can trade your account. That's true of any VPS
bot, so use a strong Windows password and keep the VPS updated. **Never paste your broker password into a chat,
including this one.** Type it only into the panel.

## Try it without MetaTrader

On any computer with Python:

```bash
cd mt5/xau_breakout_scalper/panel
pip install -r requirements.txt
PANEL_SIMULATE=1 PANEL_PASSWORD='any 12+ char password' python app.py
```

On Windows:

```bat
set PANEL_SIMULATE=1
set PANEL_PASSWORD=any 12+ char password
python app.py
```

Then open http://localhost:8710 in Chrome or Edge. If login doesn't stick in Safari over plain http, add
`PANEL_COOKIE_SECURE=0`, for local testing only. Prices and trades are random. In simulation:
- the password `wrong` fakes a failed login
- a server name containing `Real` or `Live` fakes a real-money account

## Troubleshooting

| Panel says | Check |
|---|---|
| `XauBreakoutScalper.ex5 not found` | Compile the EA inside `C:\MT5Bot` (step 2.4). |
| **Not connected** + "authorization failed" in Logs | Account number, password or server is wrong, or the account has expired (demo accounts often expire after 30–90 days). |
| **Refused to start** | It's a real-money account but you chose Demo. Choose *Real money* and type the phrase, or use a demo account. |
| **Algo trading off** | In MT5: Tools → Options → Expert Advisors → *Allow algorithmic trading*. Some brokers also disable EAs per account. |
| **Not responding** while MT5 is running | The EA was removed from the chart, or MT5 is stuck. Tap **Stop bot**, then start again. |
| Phone can't open the address | Tailscale must be connected on the phone; `tailscale serve status` on the VPS should list port 8710. |
