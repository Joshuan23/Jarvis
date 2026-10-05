# J.A.R.V.I.S.

Your personal AI assistant. You can talk to it out loud or type. Jarvis runs on Claude and can help with almost anything you ask: questions, planning, writing, advice, research, or just conversation.

- **Voice and chat in one app.** Tap the glowing orb and speak, or type. Jarvis reads its replies aloud.
- **Hands-free mode.** Jarvis starts listening again after it finishes talking, so you can keep a real conversation going.
- **Remembers you.** It picks up on things you tell it (your name, people in your life, goals, routines) and remembers them in future conversations. Your chat history also carries over from day to day.
- **Knows what's happening now.** It searches the web for news, weather, sports, prices, and so on.
- **Analyzes chart screenshots.** Upload a screenshot of a trading chart (or any chart) and Jarvis reads it for you. See [Chart analysis](#chart-analysis).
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
