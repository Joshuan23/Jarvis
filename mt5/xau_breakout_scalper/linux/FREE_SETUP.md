# Run XauBot for free, from your phone

This setup costs **$0 a month**. It needs no computer and no paid service. The real EA runs in MetaTrader 5
on a free cloud server, and you control it with the XauBot panel on your phone.

```
 your phone ──Tailscale (private, encrypted)──► free Oracle Cloud server ──► your broker
 (XauBot panel)                                 (Linux + Wine + MT5 + the EA,
                                                 runs 24/7)
```

- **[Oracle Cloud "Always Free"](https://www.oracle.com/cloud/free/)** gives you a small server that stays free for as long
  as you use it. MetaQuotes supports running MT5 on Linux through Wine, which is what this setup does.
- **[Tailscale](https://tailscale.com)** (free Personal plan) links your phone to that server privately. The panel is
  not on the public internet.

> **Read this first**
> - **The first real install is the test.** I tested the panel's Linux code against a simulated MT5, and I dry-ran
>   the installer with stand-ins for Wine, MT5 and Tailscale. I could **not** install or run the real MT5 here,
>   because this session wasn't allowed to run the MetaQuotes installer. If a step fails, the install page shows
>   which one (see [Problems](#problems)). Start with a **demo account**.
> - **Oracle needs a card** at signup. It checks the card with a temporary hold and doesn't charge you as long as you stay
>   on Always Free. It accepts credit cards and debit cards that work like credit cards, but not prepaid or virtual cards.
> - **The free server is small:** a fraction of one CPU core and 1 GB of memory. The installer adds 4 GB of swap.
>   MT5 with one chart should fit, but it starts slowly (a few minutes).

## What you need

- your phone with its web browser
- the free **Tailscale** app (App Store / Google Play)
- a card for Oracle's identity check
- your broker's MT5 **demo** account: account number, trading (master) password and server name

---

## Step 1: Tailscale (5 min)

1. Install the **Tailscale** app on your phone. Sign up (with Google, Apple, Microsoft or GitHub) and switch it **on**.
2. In your phone's browser, open **login.tailscale.com/admin** and sign in with the same account.
3. Open **DNS**. Make sure **MagicDNS** is on, then under **HTTPS Certificates** tap **Enable HTTPS**.
   The panel needs this for its secure address.
4. Open **Settings → Keys** and tap **Generate auth key**. Keep the defaults (not reusable), then tap **Generate key**.
   Copy the key; it starts with `tskey-auth-`. It works only once, and only for adding a device to your Tailscale.

## Step 2: Oracle Cloud account (10–15 min)

1. Open **oracle.com/cloud/free** and tap **Start for free**.
2. Fill in the form and verify your email and card.
   - **Home region:** pick one near your broker's servers, or near you. You can't change it later, and the
     free server must be created in that region.
3. Wait until the account is ready (Oracle emails you), then sign in to the **Oracle Cloud console**.

## Step 3: Create the free server (5 min)

Oracle's screens change from time to time. Look for these names.

1. Menu **☰ → Compute → Instances → Create instance**.
2. **Name:** `xaubot`
3. **Image and shape → Edit:**
   - **Image → Change image → Ubuntu →** "Canonical Ubuntu **24.04**". Pick the normal one, not "aarch64".
   - **Shape → Change shape →** **Virtual machine → Specialty and previous generation →** **VM.Standard.E2.1.Micro**.
     It is marked *Always Free-eligible*. Don't pick **Ampere**: those servers are ARM, and MT5 needs an
     AMD/Intel server.
4. **Networking:** keep the defaults (a new virtual cloud network, public subnet, public IPv4 address). The server
   needs these to reach the internet.
5. **Add SSH keys:** tap **Generate a key pair for me**, then **Save private key** and keep the file. You only
   need it for repairs.
6. **Show advanced options → Management → Initialization script → Paste cloud-init script.** Copy the 5 lines
   below into your phone's notes app first. Replace the two values, keeping the quotes, then copy all 5 lines into
   the Oracle box:

   ```bash
   #!/bin/bash
   export TS_AUTHKEY='tskey-auth-PASTE-YOUR-KEY'
   export PANEL_PASSWORD='choose four random words'
   curl -fsSL -o /root/xaubot-install.sh https://raw.githubusercontent.com/Joshuan23/Jarvis/claude/upbeat-albattani-dycyfa/mt5/xau_breakout_scalper/linux/install.sh
   bash /root/xaubot-install.sh
   ```

   - **TS_AUTHKEY:** the key from step 1
   - **PANEL_PASSWORD:** a new password for the phone panel. Use at least 12 characters, made of **letters, digits
     and spaces only**. It is **not** your broker password.
7. Tap **Create**. If Oracle says **"Out of capacity"**, try again later, or choose another *availability domain*
   in the placement section.

## Step 4: Wait for the install (20–40 min)

1. After about 5 minutes, a device named **xaubot** appears in the Tailscale app. Tap it to see its full name,
   like `xaubot.tail1234.ts.net`.
2. With Tailscale **on**, open **https://xaubot.tail1234.ts.net** in your phone's browser, using your own name.
   An install page shows the current step and refreshes by itself.
3. When it finishes, the same address shows the **XauBot login**. Add it to your home screen:
   - iPhone: Safari → Share → *Add to Home Screen*
   - Android: Chrome → ⋮ → *Install app*

## Step 5: Start the bot

1. Log in with your **PANEL_PASSWORD**.
2. Fill in **Connect your MT5 account**:
   - **Account number**, and the **trading (master) password**. The investor password can't trade.
   - **Server** exactly as your broker writes it (in the MT5 phone app: account details), for example `ICMarketsSC-Demo`.
   - **Symbol:** your broker's name for gold, for example `XAUUSD`, `XAUUSD.r` or `GOLD`.
   - Leave **Mode** on **Demo**.
3. Tick **Remember the password**. The bot needs it to start MT5 again by itself after a server restart.
4. Tap **Start bot**. The first start can take **a few minutes** on the free server. The top of the screen
   then says **Running**.

From then on it runs by itself, and you can close the browser. Tailscale must be **on** when you want to open the panel.

---

## Using it

It works like the Windows version: see [../panel/README.md](../panel/README.md#using-it). You get equity,
today's result, the two risk meters, the open trade and the last 10 trades, and the controls **Pause**,
**Close position**, **Reset drawdown halt** and **Stop bot**. This is the original EA in MT5, so its rules,
backtests and walk-forward tests in the main [README](../README.md) apply as they are.

## Costs

- **Oracle Always Free:** $0. One VM.Standard.E2.1.Micro server and its default boot disk are within the Always Free
  limits. Don't upgrade the account or add other paid resources.
- **Tailscale Personal:** $0.
- **Your broker:** spreads and commissions as usual.

## Things to know

- **Oracle may stop "idle" free servers.** Oracle's documentation says it can reclaim Always Free servers that look
  idle for 7 days (CPU use below 20% most of the time). The bot uses some CPU, but this isn't guaranteed. Oracle
  emails you before stopping a server. If it happens, go to the Oracle console → **Instances → xaubot → Start**.
  The bot starts again by itself if you ticked *Remember*. While the server is stopped, an open trade keeps its
  stop and target at the broker, but the 10-minute exit doesn't run.
- **Server restarts:** after Oracle maintenance or a reboot, the panel starts by itself and restarts MT5. It
  restarts MT5 up to 3 times in 30 minutes.
- **Updates aren't automatic.** To move to a newer version of the bot, terminate the instance and create it again
  with the same snippet and a new Tailscale key. Then enter your MT5 login again.

## Problems

| What you see | What to do |
|---|---|
| **xaubot** never appears in Tailscale (after 15 min) | The key was wrong, already used or expired, or the server didn't start. In Oracle, **Terminate** the instance and create it again with a new key. |
| xaubot is in Tailscale, but its https address doesn't load | HTTPS isn't enabled: Tailscale admin → **DNS → Enable HTTPS**. The installer keeps retrying and continues within a minute. Also check that Tailscale is on in your phone. |
| The install page shows **"The install stopped: …"** | It retries by itself every 2 minutes. If the same step keeps failing, copy the last lines of the install log on that page and send them to me. The log contains no passwords. |
| "Step 8 … MT5 did not install" or "Step 9 … the EA did not compile" | These parts couldn't be tested before your first install. Send me the log lines and I'll fix the installer. |
| **Out of capacity** when creating the server | Try again later, or pick another availability domain. |
| VM.Standard.E2.1.Micro isn't offered | Make sure you're in your **home region** (top bar), and look under **Specialty and previous generation**. |
| **Not connected** after starting | Wrong account number, password or server, or the demo account has expired. **Logs → MT5 journal** shows "authorization failed". |
| **Refused to start** | It's a real-money account and you chose Demo. |
| "Too many wrong passwords" | Login locks for 15 minutes after 5 wrong tries. The bot keeps trading meanwhile. |

## Security

| What | Where it lives | Protection |
|---|---|---|
| The panel | Only on your Tailscale network | Not reachable from the internet. Panel password; login locks for 15 minutes after 5 wrong tries; HTTPS. |
| MT5 password | On the server, only if you tick *Remember* | Encrypted (AES) with a key file that only the bot's Linux user can read. Never logged or shown again. **Delete saved password** deletes it. |
| Panel password and Tailscale key | In the server's setup script (Oracle keeps it with the instance) | Only you can see it in your Oracle console. The key works once. The installer blocks the bot's user from reading Oracle's instance data. |

Turn on two-step login for Oracle and Tailscale: whoever gets into them can reach your server. **Never paste a
password or key into a chat, including with me.**

## For developers

- `install.sh` (in this folder) does everything as root. It saves the settings, then continues as the systemd
  service `xaubot-install`, which skips finished steps when it runs again.
  - Log: `/var/log/xaubot-install.log`
  - Services: `xaubot-xvfb` (virtual screen `:99`) and `xaubot-panel` (the panel, user `xaubot`)
  - MT5: `/home/xaubot/.mt5/drive_c/MT5Bot`, run portable, like `C:\MT5Bot` on Windows
  - Wine: WineHQ packages, as in MetaQuotes' official `mt5linux.sh`, with Ubuntu's Wine as a fallback
- The panel picks the Wine platform (`../panel/wineplatform.py`) automatically on Linux.
- Tests: `python -m pytest linux/tests` from `mt5/xau_breakout_scalper`. A stand-in `wine` command runs the panel's
  simulated MT5, so the tests don't need Wine.
