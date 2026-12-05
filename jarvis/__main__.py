"""Usage:
    python -m jarvis                 # web app (voice + chat) at http://localhost:8000
    python -m jarvis web --host 0.0.0.0 --port 8000
    python -m jarvis chat            # text chat in the terminal
    python -m jarvis voice [--wake]  # voice chat with your computer's mic
    python -m jarvis crypto run      # crypto paper-trading bot in the terminal
    python -m jarvis crypto status   # paper account summary
    python -m jarvis crypto research # re-run the strategy research on fresh data
    python -m jarvis crypto scan     # deeper scan: 5 years, 7 coins, 15m to 4h candles
    python -m jarvis crypto reset    # start the paper account over
    python -m jarvis crypto run --bot gold   # the gold paper bot (status / reset work the same)
    python -m jarvis crypto gold-research    # rebuild the gold backtest report
"""

import argparse
import os

from dotenv import load_dotenv


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="jarvis", description="Jarvis personal assistant")
    sub = parser.add_subparsers(dest="mode")
    web = sub.add_parser("web", help="Browser app with voice and chat (default)")
    web.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                     help="Use 0.0.0.0 to open it from your phone on the same Wi-Fi")
    web.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    sub.add_parser("chat", help="Text chat in the terminal")
    v = sub.add_parser("voice", help="Voice chat in the terminal")
    v.add_argument("--wake", action="store_true", help="Only respond when you say 'Jarvis'")
    c = sub.add_parser("crypto", help="Crypto paper-trading bot")
    c.add_argument("action", choices=["run", "status", "research", "scan", "gold-research", "reset"],
                   nargs="?", default="status")
    c.add_argument("--bot", choices=["crypto", "gold"], default="crypto", help="run / status / reset: which bot")
    c.add_argument("--months", type=int, default=12, help="research: months of history to test on")
    args = parser.parse_args()

    # Imported after load_dotenv() so settings from .env are picked up.
    if args.mode == "crypto":
        from .crypto.cli import main as crypto_main
        crypto_main(args.action, months=args.months, which=args.bot)
    elif args.mode == "chat":
        from .cli import chat
        chat()
    elif args.mode == "voice":
        from .cli import voice
        voice(wake_word=args.wake)
    else:
        from .web import run
        run(host=getattr(args, "host", os.environ.get("HOST", "127.0.0.1")),
            port=getattr(args, "port", int(os.environ.get("PORT", "8000"))))


if __name__ == "__main__":
    main()
