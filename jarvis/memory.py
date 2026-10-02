"""Persistent storage: conversation history and long-term facts about the user.

Everything lives in a single folder (default ~/.jarvis) as plain JSON so you
can read, back up, or wipe it yourself.
"""

import json
import os
import threading
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(os.environ.get("JARVIS_DATA_DIR", Path.home() / ".jarvis"))
# How many past messages (user + assistant) get sent back to Claude each turn.
HISTORY_LIMIT = int(os.environ.get("JARVIS_HISTORY_LIMIT", "40"))

_lock = threading.Lock()


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write(path: Path, data) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class Memory:
    def __init__(self) -> None:
        self.history_path = DATA_DIR / "history.json"
        self.facts_path = DATA_DIR / "facts.json"

    # Conversation history: text-only {"role", "content", "time"} entries.
    def history(self) -> list[dict]:
        with _lock:
            return _read(self.history_path, [])

    def recent_messages(self) -> list[dict]:
        """Last HISTORY_LIMIT messages in Messages API shape, starting on a user turn."""
        msgs = [{"role": m["role"], "content": m["content"]} for m in self.history()]
        msgs = msgs[-HISTORY_LIMIT:]
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        return msgs

    def add_exchange(self, user_text: str, assistant_text: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with _lock:
            hist = _read(self.history_path, [])
            hist.append({"role": "user", "content": user_text, "time": now})
            hist.append({"role": "assistant", "content": assistant_text or "(no reply)", "time": now})
            _write(self.history_path, hist)

    def clear_history(self) -> None:
        with _lock:
            _write(self.history_path, [])

    # Long-term facts the assistant chose to remember.
    def facts(self) -> list[str]:
        with _lock:
            return _read(self.facts_path, [])

    def remember(self, fact: str) -> None:
        fact = fact.strip()
        with _lock:
            facts = _read(self.facts_path, [])
            if fact and fact not in facts:
                facts.append(fact)
                _write(self.facts_path, facts)

    def forget(self, text: str) -> int:
        """Remove facts containing `text` (case-insensitive). Returns how many were removed."""
        needle = text.strip().lower()
        with _lock:
            facts = _read(self.facts_path, [])
            kept = [f for f in facts if needle not in f.lower()]
            _write(self.facts_path, kept)
            return len(facts) - len(kept)
