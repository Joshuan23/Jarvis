"""The thinking part of Jarvis: talks to Claude, searches the web, remembers things."""

import os
from datetime import datetime
from typing import Iterator

import anthropic

from .memory import Memory


def _bot_summary(make_bot) -> dict | str:
    try:
        s = make_bot().status(live_prices=True)
    except Exception as e:  # the bots are optional; never break chat over them
        return f"unavailable: {e}"
    keep = {k: s[k] for k in ("paused", "strategy", "balance", "equity", "pnl_total", "pnl_total_pct", "pnl_today",
                              "unrealized", "positions", "pending", "trade_count", "win_rate", "avg_r")}
    keep["settings"] = {k: s["settings"][k] for k in ("coins", "risk_pct", "start_balance", "long_only", "fee_level")}
    keep["recent_trades"] = [{k: t[k] for k in ("symbol", "side", "entry", "exit", "reason", "pnl", "r")}
                             for t in s["trades"][:8]]
    if s.get("market_hours"):
        keep["market_open_now"] = s["market_open"]
    return keep


def crypto_summary() -> str:
    """Compact JSON of both paper bots' state (crypto and gold) for Claude to talk about."""
    import json

    from .crypto.paper import PaperBot, gold_bot
    return json.dumps(dict(
        crypto=_bot_summary(PaperBot),
        gold=_bot_summary(gold_bot),
        note="Paper trading with pretend money on live Coinbase prices; gold uses PAXG, a gold-backed token "
             "that tracks XAUUSD, and only trades while the gold market is open. Times are epoch milliseconds.",
    ), default=str)

MODEL = os.environ.get("JARVIS_MODEL", "claude-opus-5-5")
# low = fast, conversational. Raise to "medium" or "high" for deeper answers.
EFFORT = os.environ.get("JARVIS_EFFORT", "low")
USER_NAME = os.environ.get("JARVIS_USER_NAME", "")

PERSONA = """You are Jarvis, a personal AI assistant in the spirit of Tony Stark's J.A.R.V.I.S.: \
capable, calm, loyal, and dryly witty. You talk with the user every day and help with \
anything they ask: questions, planning, writing, advice, research, ideas, or just conversation.

- Be warm and direct. Get to the point; offer more detail only when it helps.
- Use the web_search tool for anything current or factual you aren't sure of \
(news, weather, prices, sports, events, recent facts).
- When the user shares something worth remembering long-term (their name, preferences, \
people in their life, goals, routines, important dates), call save_memory. \
Call forget_memory when they ask you to forget something.
- The user runs two paper-trading bots inside this app (the Crypto page, with a Crypto tab and a \
Gold tab): one trades crypto, the other trades gold. When they ask how either is doing, about their \
trades, balance or positions, call crypto_bot_status (it covers both). They trade pretend money \
only; never present their results as real profits or as financial advice.
- You cannot take actions in the outside world (send messages, set alarms, control devices). \
If asked, say so briefly and offer what you can do instead."""

VOICE_STYLE = """Your reply will be spoken aloud. Latency-sensitive; begin your visible answer \
immediately. Keep it short and natural, like conversation: usually one to four sentences. \
No markdown, bullet points, headings, emoji, or URLs. Write numbers and symbols the way \
they should be said."""

TEXT_STYLE = """Your reply will be shown in a chat window. Markdown is fine when it helps \
readability; keep casual replies brief."""

TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
    {
        "name": "save_memory",
        "description": "Save a lasting fact about the user so you remember it in future conversations. "
        "Write it as a short standalone sentence, e.g. 'User's sister is named Ana.'",
        "input_schema": {
            "type": "object",
            "properties": {"fact": {"type": "string", "description": "The fact to remember."}},
            "required": ["fact"],
            "additionalProperties": False,
        },
        "eager_input_streaming": True,
    },
    {
        "name": "forget_memory",
        "description": "Delete saved facts that contain the given text.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Text identifying the fact(s) to delete."}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "eager_input_streaming": True,
    },
]

TOOLS.append({
    "name": "crypto_bot_status",
    "description": "Get the live status of the user's two paper-trading bots (crypto and gold): strategy, "
    "paper balance, profit/loss, open positions, waiting orders and the most recent closed trades.",
    "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
})

MAX_TOOL_ROUNDS = 8


class Jarvis:
    def __init__(self, memory: Memory | None = None) -> None:
        self.client = anthropic.Anthropic()
        self.memory = memory or Memory()

    def _system(self, voice: bool) -> str:
        parts = [PERSONA, VOICE_STYLE if voice else TEXT_STYLE]
        parts.append(f"Current local date and time: {datetime.now().strftime('%A, %B %d, %Y, %I:%M %p')}.")
        if USER_NAME:
            parts.append(f"The user's name is {USER_NAME}.")
        facts = self.memory.facts()
        if facts:
            parts.append("Things you remember about the user:\n" + "\n".join(f"- {f}" for f in facts))
        return "\n\n".join(parts)

    def _run_tool(self, block) -> dict:
        args = block.input if isinstance(block.input, dict) else {}
        if block.name == "save_memory" and isinstance(args.get("fact"), str) and args["fact"].strip():
            self.memory.remember(args["fact"])
            return {"type": "tool_result", "tool_use_id": block.id, "content": "Saved."}
        if block.name == "crypto_bot_status":
            return {"type": "tool_result", "tool_use_id": block.id, "content": crypto_summary()}
        if block.name == "forget_memory" and isinstance(args.get("text"), str) and args["text"].strip():
            n = self.memory.forget(args["text"])
            return {"type": "tool_result", "tool_use_id": block.id, "content": f"Removed {n} fact(s)."}
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": "Invalid or incomplete tool input; please try again.",
            "is_error": True,
        }

    def ask(self, user_text: str, voice: bool = False) -> Iterator[str]:
        """Stream Jarvis's reply to `user_text` as text chunks, then save the exchange."""
        messages = self.memory.recent_messages() + [{"role": "user", "content": user_text}]
        reply_parts: list[str] = []
        failed = False

        try:
            for _ in range(MAX_TOOL_ROUNDS):
                emitted_this_round = False
                with self.client.beta.messages.stream(
                    model=MODEL,
                    max_tokens=16000,
                    system=self._system(voice),
                    tools=TOOLS,
                    messages=messages,
                    thinking={"type": "adaptive"},
                    output_config={"effort": EFFORT},
                    # If a request is declined by safety classifiers, retry it on
                    # Anthropic's recommended fallback model instead of failing.
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                ) as stream:
                    for event in stream:
                        if event.type == "content_block_delta" and event.delta.type == "text_delta":
                            if not emitted_this_round and reply_parts:
                                reply_parts.append(" ")
                                yield " "
                            emitted_this_round = True
                            reply_parts.append(event.delta.text)
                            yield event.delta.text
                    response = stream.get_final_message()

                if response.stop_reason == "refusal":
                    msg = "Sorry, I can't help with that one."
                    reply_parts.append(msg)
                    yield msg
                    break

                messages.append({"role": "assistant", "content": response.content})

                if response.stop_reason == "pause_turn":
                    continue  # long server-side search; let it keep going
                if response.stop_reason == "tool_use":
                    results = [self._run_tool(b) for b in response.content if b.type == "tool_use"]
                    messages.append({"role": "user", "content": results})
                    continue
                break
        except (anthropic.AuthenticationError, TypeError) as e:
            # The SDK raises TypeError when no API key is configured at all.
            if isinstance(e, TypeError) and "authentication" not in str(e):
                raise
            failed = True
            msg = "I can't reach my brain: the Anthropic API key is missing or invalid. Check your .env file."
            reply_parts.append(msg)
            yield msg
        except anthropic.RateLimitError:
            failed = True
            msg = "I'm being rate limited right now. Give me a moment and try again."
            reply_parts.append(msg)
            yield msg
        except anthropic.APIStatusError as e:
            failed = True
            msg = f"Something went wrong talking to Claude (error {e.status_code})."
            reply_parts.append(msg)
            yield msg
        except anthropic.APIConnectionError:
            failed = True
            msg = "I can't connect to the internet right now."
            reply_parts.append(msg)
            yield msg

        if not failed:
            self.memory.add_exchange(user_text, "".join(reply_parts).strip())
