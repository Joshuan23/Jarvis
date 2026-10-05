"""Chart analyst: reads chart screenshots with Claude's vision and explains them."""

import base64
import os
from datetime import datetime
from typing import Iterator

import anthropic

from .brain import MODEL

# Charts reward careful reading, so this defaults higher than chat.
EFFORT = os.environ.get("JARVIS_CHART_EFFORT", "high")
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # Claude's per-image limit
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_TOOL_ROUNDS = 6

SYSTEM = """You are a meticulous chart analyst. The user uploads screenshots of charts and \
wants an accurate, honest reading of them. Accuracy beats confidence: a wrong number or an \
invented pattern is worse than saying you can't tell.

How to read a chart:
- Read before you interpret. Work out the chart's instrument or subject, timeframe, chart type, \
visible date range, axis scales, the latest value, and every indicator with its settings and \
values as labeled on screen.
- Only quote numbers you can anchor to something visible: an axis label, a price tag, a legend \
or data label. When you estimate between gridlines, mark it with "~". If text is too small, \
cropped, or ambiguous, say so instead of guessing.
- Name a pattern only when it is clearly there, and say how clean it is. Don't force one.
- When there are several screenshots (for example several timeframes), read each one, then say \
where they agree and where they conflict.

For a price chart (stocks, crypto, forex, futures, and so on), reply in this markdown structure:

## What I can see
Instrument, timeframe, chart type, date range, last price, visible indicators and their values. \
Note anything you couldn't read.

## Trend & structure
Primary and short-term trend, higher highs/lows or lower highs/lows, where price sits in its range.

## Key levels
A table of support and resistance levels (price, why it matters, strength).

## Indicators & volume
What each visible indicator and the volume say, including divergences. Skip this section if none are shown.

## Patterns & price action
Chart patterns and notable recent candles, each with a confidence rating.

## Scenarios
**Bullish:** trigger, targets, invalidation. **Bearish:** trigger, targets, invalidation.

## Bottom line
Overall bias (bullish / bearish / neutral), confidence (low / medium / high) and why, and the \
one level or event that would change your view.

For any other chart (business metrics, analytics, science, survey data, and so on), use: \
**What the chart shows**, **Key numbers**, **Trends & changes**, **Outliers & anomalies**, \
**Caveats** (misleading axes, missing context, sample issues), and **Takeaways**.

If an image isn't a chart, say what it is and ask for a chart.

End a price-chart analysis with one short line noting it's educational analysis, not financial \
advice. Keep follow-up answers focused on the question and grounded in the screenshots."""


def _image_blocks(images: list[dict]) -> list[dict]:
    blocks = []
    for img in images[:MAX_IMAGES]:
        media_type = img.get("type")
        data = img.get("data")
        if media_type not in IMAGE_TYPES or not isinstance(data, str):
            raise ValueError("Unsupported image. Use PNG, JPEG, WebP, or GIF.")
        if len(base64.b64decode(data, validate=True)) > MAX_IMAGE_BYTES:
            raise ValueError("An image is larger than 5 MB.")
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}})
    return blocks


def _build_messages(images: list[dict], notes: str, followups: list[dict]) -> list[dict]:
    """The first user turn carries the screenshots; follow-ups are plain text turns."""
    first_text = "Analyze this chart." if len(images) == 1 else f"Analyze these {len(images)} charts together."
    if notes:
        first_text += f"\n\nContext from me: {notes}"
    first_text += f"\n\n(Today is {datetime.now().strftime('%A, %B %d, %Y')}.)"
    messages = [{"role": "user", "content": _image_blocks(images) + [{"type": "text", "text": first_text}]}]
    for turn in followups:
        role = turn.get("role")
        content = str(turn.get("content", "")).strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    return messages


class ChartAnalyst:
    def __init__(self) -> None:
        self.client = anthropic.Anthropic()

    def analyze(
        self, images: list[dict], notes: str = "", followups: list[dict] | None = None, web: bool = False
    ) -> Iterator[tuple[str, str]]:
        """Stream ("thinking" | "text" | "status", chunk) events for a chart analysis or a follow-up."""
        if not images:
            yield "text", "Please add at least one chart screenshot."
            return
        try:
            messages = _build_messages(images, notes.strip(), followups or [])
        except (ValueError, TypeError) as e:
            yield "text", str(e) if isinstance(e, ValueError) else "That image couldn't be read."
            return
        if messages[-1]["role"] != "user":
            yield "text", "Ask a question about the chart."
            return

        tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 3}] if web else []
        system = SYSTEM
        if web:
            system += ("\n\nYou may use web_search for recent news or events about the instrument. "
                       "Keep the chart reading itself based on the screenshot, and say which points came from the web.")

        wrote_text = False
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                started_text_this_round = False
                with self.client.beta.messages.stream(
                    model=MODEL,
                    max_tokens=32000,
                    system=system,
                    messages=messages,
                    thinking={"type": "adaptive", "display": "summarized"},
                    output_config={"effort": EFFORT},
                    # If a request is declined by safety classifiers, retry it on
                    # Anthropic's recommended fallback model instead of failing.
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    **({"tools": tools} if tools else {}),
                ) as stream:
                    for event in stream:
                        if event.type == "content_block_start" and event.content_block.type == "server_tool_use":
                            yield "status", "Searching the web..."
                        elif event.type == "content_block_delta":
                            if event.delta.type == "thinking_delta":
                                yield "thinking", event.delta.thinking
                            elif event.delta.type == "text_delta":
                                if not started_text_this_round and wrote_text:
                                    yield "text", "\n\n"
                                started_text_this_round = wrote_text = True
                                yield "text", event.delta.text
                    response = stream.get_final_message()

                if response.stop_reason == "refusal":
                    yield "text", "Sorry, I can't analyze that one."
                    return
                if response.stop_reason == "pause_turn":
                    messages.append({"role": "assistant", "content": response.content})
                    continue  # long server-side search; let it keep going
                if response.stop_reason == "max_tokens":
                    yield "text", "\n\n*(The analysis was cut off because it ran too long.)*"
                return
        except (anthropic.AuthenticationError, TypeError) as e:
            # The SDK raises TypeError when no API key is configured at all.
            if isinstance(e, TypeError) and "authentication" not in str(e):
                raise
            yield "text", "The Anthropic API key is missing or invalid. Check your .env file."
        except anthropic.RateLimitError:
            yield "text", "Rate limited right now. Give it a moment and try again."
        except anthropic.BadRequestError as e:
            yield "text", f"Claude couldn't process that request: {e.message}"
        except anthropic.APIStatusError as e:
            yield "text", f"Something went wrong talking to Claude (error {e.status_code})."
        except anthropic.APIConnectionError:
            yield "text", "Can't connect to the internet right now."
