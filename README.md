# J.A.R.V.I.S.

Your personal AI assistant. You can talk to it out loud or type. Jarvis runs on Claude and can help with almost anything you ask: questions, planning, writing, advice, research, or just conversation.

- **Voice and chat in one app.** Tap the glowing orb and speak, or type. Jarvis reads its replies aloud.
- **Hands-free mode.** Jarvis starts listening again after it finishes talking, so you can keep a real conversation going.
- **Remembers you.** It picks up on things you tell it (your name, people in your life, goals, routines) and remembers them in future conversations. Your chat history also carries over from day to day.
- **Knows what's happening now.** It searches the web for news, weather, sports, prices, and so on.
- **Works on your phone.** Open it from your phone's browser while you're on the same Wi-Fi.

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
| `./start.sh web --host 0.0.0.0` | Same, but reachable from your phone at `http://<your-computer's-IP>:8000`. **Set `JARVIS_PASSWORD` in `.env` first.** |
| `./start.sh chat` | Text chat in the terminal |
| `./start.sh voice` | Voice chat with your computer's mic, no browser needed (extra install below) |
| `./start.sh voice --wake` | Same, but Jarvis only responds when you say "Jarvis ..." |

### Voice in the terminal (optional)

The browser app already does voice. Terminal voice mode needs a few extra packages:

```bash
.venv/bin/pip install -r requirements-voice.txt        # Windows: .venv\Scripts\pip install -r requirements-voice.txt
```

On macOS you may need `brew install portaudio` first, and on Debian/Ubuntu `sudo apt install portaudio19-dev espeak`.

### Phone voice note

Browsers only allow the microphone on `localhost` or `https://` pages. On your phone over plain Wi-Fi (`http://192.168...`), typing and spoken replies work, but the mic may be blocked. For full phone voice, put Jarvis behind HTTPS, for example with a free [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) or [Tailscale Serve](https://tailscale.com/kb/1312/serve). Always set `JARVIS_PASSWORD` when you do this.

## Settings

Change these in `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (required) | Your Claude API key |
| `JARVIS_USER_NAME` | empty | What Jarvis calls you |
| `JARVIS_PASSWORD` | empty | Password required by the web app (needed when it's reachable from other devices) |
| `JARVIS_MODEL` | `claude-opus-5-5` | Which Claude model to use |
| `JARVIS_EFFORT` | `low` | `low` is fastest; `medium` or `high` gives deeper answers but is slower |
| `JARVIS_HISTORY_LIMIT` | `40` | How many past messages Jarvis re-reads each turn |
| `JARVIS_DATA_DIR` | `~/.jarvis` | Where history (`history.json`) and memories (`facts.json`) are stored |

## Privacy and cost

- Your conversations and memories are stored only on your computer, in `~/.jarvis`. Each message you send goes to Anthropic's API so Claude can answer.
- The API is pay-as-you-go. Casual daily chatting usually costs a few cents a day. Web searches and `high` effort cost more. You can set a spending limit in the Anthropic Console.
- The **Clear** button wipes chat history. To forget a memory, ask Jarvis ("forget my old address"), or edit `facts.json`.

## Limitations

Jarvis can talk, think, search, and remember. It can't send messages, set alarms, or control devices yet. If you'd like those, add new tools in `jarvis/brain.py`.
