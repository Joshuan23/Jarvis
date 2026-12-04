# Run XauBot for free, from your phone

> **No card at all?** Both clouds on this page ask for a card at signup (a temporary hold). The option with no card
> and no hold is **[../worker/SETUP.md](../worker/SETUP.md)**: the same rules on Cloudflare's free plan, trading an
> OANDA demo account (not MT5 and not your current broker).

This setup needs no computer. The real EA runs in MetaTrader 5 on a free cloud server, and you control it with
the XauBot panel on your phone. Pick one server:

| Server | Cost | Notes |
|---|---|---|
| **[Oracle Cloud "Always Free"](https://www.oracle.com/cloud/free/)** (step 2) | **$0**, for as long as you use it | Signup can be picky about cards; free servers are sometimes "out of capacity". |
| **[Google Cloud](https://cloud.google.com/free)** (step 2G, if Oracle doesn't work) | **$0 for 90 days** (the $300 trial credit), then probably **about $3.65 a month** | The server and its disk stay free; the public IP address is billed. |

```
 your phone ──Tailscale (private, encrypted)──► free cloud server ──► your broker
 (XauBot panel)                                 (Linux + Wine + MT5 + the EA,
                                                 runs 24/7)
```

- MetaQuotes supports running MT5 on Linux through Wine, which is what this setup does.
- **[Tailscale](https://tailscale.com)** (free Personal plan) links your phone to that server privately. The panel is
  not on the public internet.

> **Read this first**
> - **The first real install is the test.** I tested the panel's Linux code against a simulated MT5, and I dry-ran
>   the installer with stand-ins for Wine, MT5 and Tailscale. I could **not** install or run the real MT5 here,
>   because this session wasn't allowed to run the MetaQuotes installer. If a step fails, the install page shows
>   which one (see [Problems](#problems)). Start with a **demo account**.
> - **Both clouds need a card** at signup, for an identity check (a temporary hold). Oracle doesn't charge you as long
>   as you stay on Always Free. It accepts credit cards and debit cards that work like credit cards, but not prepaid or
>   virtual cards.
> - **The free server is small:** a fraction of one CPU core and 1 GB of memory. The installer adds 4 GB of swap.
>   MT5 with one chart should fit, but it starts slowly (a few minutes).

## What you need

- your phone with its web browser
- the free **Tailscale** app (App Store / Google Play)
- a card for the cloud's identity check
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

## Step 2G (instead of steps 2 and 3): Google Cloud

Use this if Oracle doesn't work for you. **Cost:** the first 90 days are covered by Google's $300 trial credit.
After that, the server (one e2-micro) and a 30 GB *standard* disk stay in Google's free tier. Its public IPv4 address,
though, is billed at about **$0.005 an hour (about $3.65 a month)**, according to guides that cite Google's network
pricing; Google's own older free-tier page says it's free. Check **Billing** in the console after the first month.

1. Open **cloud.google.com/free**, tap **Get started for free** and sign in with a Google account. Add your card;
   Google doesn't charge it during the trial.
2. Menu **☰ → Compute Engine → VM instances**. Tap **Enable** if Google asks to turn on the Compute Engine API,
   then **Create instance**.
3. Fill in:
   - **Name:** `xaubot`
   - **Region:** **us-east1**, **us-central1** or **us-west1**. Only these are free; us-east1 is closest to most brokers'
     servers in New York and London.
   - **Machine type:** **E2 → e2-micro**
   - **OS and storage → Change:** Operating system **Ubuntu**, version **Ubuntu 24.04 LTS (x86/64, amd64)**. Boot disk
     type **Standard persistent disk**, size **30 GB**. The default *Balanced* disk is **not** free.
   - **Networking:** keep the defaults, including an *Ephemeral* external IPv4 address. The server needs it to
     reach your broker.
   - **Advanced → Automation → Startup script:** paste the same 5 lines as in [step 3](#step-3-create-the-free-server-5-min),
     with your two values. Google runs them at every boot; after the first install they do nothing.
4. Tap **Create**, then continue with [step 4](#step-4-wait-for-the-install-2040-min).
5. **Before the 90 days end,** Google asks you to **activate a full account** (upgrade to paid billing). Do it, or Google
   deletes the server after a grace period. After upgrading, only use above the free limits is billed, plus the
   IP address.
6. The free tier includes **1 GB of outgoing data a month**. The bot's own traffic is small, but the panel refreshes every
   few seconds while it's open, so close it when you're not looking at it.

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
- **Google Cloud:** $0 for 90 days, then probably about $3.65 a month for the IP address (see [step 2G](#step-2g-instead-of-steps-2-and-3-google-cloud)).
- **Tailscale Personal:** $0.
- **Your broker:** spreads and commissions as usual.

## Things to know

- **Oracle may stop "idle" free servers** (Google doesn't do this). Oracle's documentation says it can reclaim Always Free servers that look
  idle for 7 days (CPU use below 20% most of the time). The bot uses some CPU, but this isn't guaranteed. Oracle
  emails you before stopping a server. If it happens, go to the Oracle console → **Instances → xaubot → Start**.
  The bot starts again by itself if you ticked *Remember*. While the server is stopped, an open trade keeps its
  stop and target at the broker, but the 10-minute exit doesn't run.
- **Server restarts:** after maintenance or a reboot, the panel starts by itself and restarts MT5. It
  restarts MT5 up to 3 times in 30 minutes.
- **Updates aren't automatic.** To move to a newer version of the bot, delete the server and create it again
  with the same snippet and a new Tailscale key. Then enter your MT5 login again.

## Problems

| What you see | What to do |
|---|---|
| **xaubot** never appears in Tailscale (after 15 min) | The key was wrong, already used or expired, or the server didn't start. In Oracle, **Terminate** the instance and create it again with a new key. |
| xaubot is in Tailscale, but its https address doesn't load | HTTPS isn't enabled: Tailscale admin → **DNS → Enable HTTPS**. The installer keeps retrying and continues within a minute. Also check that Tailscale is on in your phone. |
| The install page shows **"The install stopped: …"** | It retries by itself every 2 minutes. If the same step keeps failing, copy the last lines of the install log on that page and send them to me. The log contains no passwords. |
| "Step 8 … MT5 did not install" or "Step 9 … the EA did not compile" | These parts couldn't be tested before your first install. Send me the log lines and I'll fix the installer. |
| **Out of capacity** when creating the server (Oracle) | Try again later, or pick another availability domain. Or use [Google Cloud](#step-2g-instead-of-steps-2-and-3-google-cloud). |
| Oracle won't accept your card or your signup | Try a credit card instead of a debit card, check that your bank allows online/international charges, or use [Google Cloud](#step-2g-instead-of-steps-2-and-3-google-cloud). |
| Google: e2-micro isn't offered | Pick region us-east1, us-central1 or us-west1. |
| VM.Standard.E2.1.Micro isn't offered | Make sure you're in your **home region** (top bar), and look under **Specialty and previous generation**. |
| **Not connected** after starting | Wrong account number, password or server, or the demo account has expired. **Logs → MT5 journal** shows "authorization failed". |
| **Refused to start** | It's a real-money account and you chose Demo. |
| "Too many wrong passwords" | Login locks for 15 minutes after 5 wrong tries. The bot keeps trading meanwhile. |

## Security

| What | Where it lives | Protection |
|---|---|---|
| The panel | Only on your Tailscale network | Not reachable from the internet. Panel password; login locks for 15 minutes after 5 wrong tries; HTTPS. |
| MT5 password | On the server, only if you tick *Remember* | Encrypted (AES) with a key file that only the bot's Linux user can read. Never logged or shown again. **Delete saved password** deletes it. |
| Panel password and Tailscale key | In the server's setup script (the cloud keeps it with the server) | Only you can see it in your cloud console. The key works once. The installer blocks the bot's user from reading the cloud's instance data. |

Turn on two-step login for Oracle (or Google) and Tailscale: whoever gets into them can reach your server. **Never paste a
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
