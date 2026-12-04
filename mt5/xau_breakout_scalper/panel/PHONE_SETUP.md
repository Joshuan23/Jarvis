# Set up XauBot with only your phone

> **Want it free?** With no card at all: **[../worker/SETUP.md](../worker/SETUP.md)** (the same rules on Cloudflare's
> free plan, trading an OANDA demo account; not MT5). Or **[../linux/FREE_SETUP.md](../linux/FREE_SETUP.md)**: the
> same EA in MT5 on Oracle Cloud's free server (needs a card for the identity check).
>
> **Don't want to manage a Windows server at all?** Use **[../cloud/CLOUD_SETUP.md](../cloud/CLOUD_SETUP.md)**
> instead. The bot runs on Render and trades through MetaApi's cloud MT5 terminal, all set up in your phone's
> browser with no remote desktop. This page is the Windows-VPS option, which runs the original EA inside MT5.

## Why you need a cloud server

The bot has to run all day, five days a week. **The MetaTrader 5 app on iPhone and Android can't run trading bots
(Expert Advisors) at all**, and a phone can't stay connected around the clock. So the bot runs on a small
**Windows computer in the cloud** (a "VPS") that you rent, and your phone controls it.

You set the server up **once, from your phone** (about 20–30 minutes). After that you only use the XauBot app on
your phone.

**You need:**
- your phone
- a broker account (start with a **demo** account)
- a Windows VPS (step 1)
- a free Tailscale account, for the private connection between your phone and the server

---

## Step 1: Get a Windows server

1. **Ask your broker first.** Many brokers give clients a free Windows VPS, often with a minimum deposit or monthly
   trading volume.
2. Otherwise, rent one from any provider that offers **Windows Server 2022 or 2025**. Forex VPS companies and general
   cloud hosts both work. On some hosts the Windows licence costs extra. Look for:
   - 2 CPUs, 4 GB memory, 60 GB disk or more
   - a location **close to your broker's trading server** (your broker can tell you which city, often London, New
     York or Amsterdam)
3. Write down the three things the provider gives you: **IP address**, **username** (often `Administrator`) and
   **password**.

Avoid **Windows Server 2019 or older**: it has no modern browser for the Tailscale sign-in. MetaQuotes' own "MQL5 VPS"
**won't work** either, because it can run the EA but not the phone panel.

## Step 2: Open the server on your phone

1. Install **Windows App** by Microsoft (formerly "Remote Desktop") from the App Store or Google Play.
2. Tap **+** → *Add PC*. Enter the IP address, and add a user account with the username and password. Then tap the
   PC to connect.
3. You now see a Windows desktop. Tips:
   - pinch to zoom
   - tap the keyboard icon to type
   - long-press acts as right-click
   - **copy on your phone and paste on the server** works

## Step 3: Run the installer (one command)

1. On the server, tap **Start**, type `powershell`, long-press **Windows PowerShell** and choose **Run as
   administrator**.
2. On your phone, copy this whole line:

   ```
   irm https://raw.githubusercontent.com/Joshuan23/Jarvis/claude/upbeat-albattani-dycyfa/mt5/xau_breakout_scalper/panel/setup/install.ps1 | iex
   ```

   Paste it into the blue PowerShell window (long-press → Paste) and press **Enter**.
3. Answer its questions:
   - **Panel password**, twice. You'll type it on your phone to open the bot. At least 12 characters, **not** your
     broker password.
   - **Broker MT5 link:** press Enter for standard MetaTrader 5, or paste the MT5 download link from your broker's
     website.
   - **Restart after reboot?** Answer `y` and enter the server's Windows password, so the bot comes back by itself
     after Windows updates.
4. Wait about 10 minutes while it installs Python, MetaTrader 5, the bot and the panel.
5. When it reaches **Tailscale**, a browser opens on the server. Sign in (Google, Apple or Microsoft account all
   work). If it asks to **enable HTTPS**, click Enable.
6. At the end a green box shows your **phone address**, like `https://win-abc123.tail1234.ts.net/`. It's also saved
   in `C:\XauBot\PHONE_ADDRESS.txt`.

If it stops with a red **SETUP STOPPED** message, fix what it says and paste the same command again; finished steps
are skipped. If it says **the EA did not compile**, copy the lines above that message and send them to me.

## Step 4: Set up your phone

1. Install the **Tailscale** app, sign in with the **same account** as in step 3.5, and switch it on.
2. Open your phone address in Safari or Chrome and log in with your panel password.
3. **Add it to your home screen:**
   - iPhone: Share → *Add to Home Screen*
   - Android: ⋮ → *Install app*
4. In the panel, enter your MT5 **account number**, **password** (the trading/master password, not the investor
   password) and **server** exactly as your broker shows it. Then:
   - tick **Remember** so the bot can reconnect by itself
   - leave the mode on **Demo**
   - tap **Start bot**

Within a minute the top of the screen should say **Running**.

## Step 5: Leave the server running

Close the Windows App on your phone. **Don't choose "Sign out" or "Shut down"** in Windows. On the server, the black
**XauBot panel** window and MetaTrader 5 must stay open. Closing the Windows App leaves them running.

From now on you only need the XauBot app on your phone. You'll need the Windows App again only to:
- log in once after a server reboot, if you answered `n` to automatic restart
- update the bot: tap **Stop bot** in the panel, then paste the step 3 command again (it keeps your settings)
- fix a problem the panel can't

---

## Problems

| What you see | What to do |
|---|---|
| Panel says **Not connected** and the Logs show "authorization failed", but your details are right | Standard MT5 may not know your broker's servers yet. Tap **Stop bot**. On the server, open PowerShell and run `& C:\MT5Bot\terminal64.exe /portable`. In MT5 choose File → *Open an Account*, type your broker's name, pick your server, then press Cancel and close MT5. Tap **Start bot** again. |
| The phone address won't open | The Tailscale app on your phone must be switched on, with the same account as the server. |
| **Not responding** | Tap **Stop bot**, then **Start bot**. If it keeps happening, connect with the Windows App and look at the XauBot panel window for an error. |
| Forgot the panel password | On the server, delete `C:\XauBot\panel\.env` and paste the step 3 command again. |

## Costs and safety

- **Costs:** the VPS (free from some brokers, otherwise usually a modest monthly fee) and your broker's normal costs.
  Tailscale is free for personal use.
- **Who can see what:** your broker password is typed only into the panel. It travels encrypted through Tailscale and
  is stored on **your** server, encrypted, only if you tick Remember. Never paste it into a chat, including with me.
- **Protect the server:**
  - use a strong Windows password
  - turn on two-step verification for the account you use with Tailscale
  - remember that whoever controls the VPS (including the provider) could trade your account, as with any trading
    VPS
