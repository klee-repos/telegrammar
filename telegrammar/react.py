"""The emoji reaction to each owner message: a sign that the bot read it and is on it.

A fast model (`claude -p --model haiku`, no tools, no MCP server, no app secret) picks one
emoji that fits the message, from the reactions that Telegram lets a bot set. The pick runs in
its own thread beside the turn and never delays it. A timeout, an error, an answer outside the
list, little free memory or a pick that is still busy: a keyword pick reacts instead, so the
reaction still follows the message. The reaction lands before the bot's first bubble: when the
model is slower than the turn, the keyword pick goes first and the late model pick is dropped
(a bot has one reaction per message, and a second one would replace it on the owner's screen).
"""

from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

from . import trace
from .runtime import child_env

# The 73 reactions of the Bot API (ReactionTypeEmoji), less the rude, the odd and the
# seasonal ones.
SAFE = ("👍 ❤ 🔥 🥰 👏 😁 🤔 🤯 😱 😢 🎉 🤩 🙏 👌 🕊 😍 ❤‍🔥 💯 🤣 ⚡ 🏆 💔 🤨 😐 😴 😭 🤓 👻 "
        "👨‍💻 👀 😇 😨 🤝 ✍ 🤗 🫡 🆒 😎 👾 🤷").split()
# Picks that a model gives often but Telegram refuses, and the nearest allowed one.
NEAR = {"😊": "😁", "🙂": "😁", "😀": "😁", "😃": "😁", "😄": "😁", "😅": "😁", "💪": "🔥",
        "🚀": "🔥", "📈": "🔥", "✅": "👌", "👋": "🤝", "🫶": "❤", "🙌": "👏", "😮": "🤯",
        "🧐": "🤔", "💰": "🔥"}
PICK_TIMEOUT_S = 8.0
# Each `claude` process takes a few hundred MB; on a small server the model pick runs only
# when this much memory is free (Linux; elsewhere it is not checked).
MIN_AVAILABLE_MB = 600


def prompt(about: str) -> str:
    return ("You react to a text message with ONE emoji, the way a friend taps a reaction to "
            "show they read it and are on it. The message is from the owner of " + about + ". "
            "Pick by what the message is about, not only by its shape: a greeting, "
            "money or profit, a status check, an order to act, good news, bad news, thanks, a "
            "joke. 🤔 is one option for a question that needs thought, not the default for every "
            "question. Vary your picks: avoid the recent ones you are shown unless one fits much "
            "better. Reply with exactly one emoji from this list and nothing else: "
            + " ".join(SAFE))


PROMPT = prompt("a personal assistant bot, to the bot")


def normalize(raw: Any) -> str | None:
    """The model's answer as one allowed emoji, or None."""
    if not isinstance(raw, str):
        return None
    t = raw.strip().replace("️", "")
    if t in SAFE:
        return t
    t = NEAR.get(t, t)
    return t if t in SAFE else None


# The keyword pick: the first intent that matches, then the first of its emoji that was not
# used for the last few messages.
INTENTS = (
    (r"\b(thanks|thank you|thx|ty|appreciate|cheers)\b", ("🙏", "❤", "🤗")),
    (r"\b(stop|pause|close|kill|flatten|hard ?stop|get me out|cancel)\b", ("🫡", "👌", "✍")),
    (r"\b(hi|hey|hello|morning|yo|gm)\b", ("🤝", "🤗", "😎")),
    (r"\b(nice|great|awesome|amazing|won|love|sweet|lfg)\b", ("🎉", "🔥", "🏆")),
    (r"\b(ugh|damn|bad|rekt|loss|lost|red)\b", ("😢", "🤯", "💔")),
    (r"\b(pnl|profit|money|booked|made|earn|up|down)\b", ("👀", "🤓", "💯")),
    (r"\b(running|status|up and|alive|working|health)\b", ("👌", "👀", "🫡")),
    (r"\b(start|go|launch|yes|yeah|yep|do it|send it|add|run)\b", ("🔥", "⚡", "👍")),
    (r"\?", ("🤔", "👀", "🤓")),
)


def keyword_pick(text: str, avoid: tuple[str, ...] = ()) -> str:
    """A pick by the words of the message, when the model cannot pick."""
    t = (text or "").lower()
    for pattern, picks in INTENTS:
        if re.search(pattern, t):
            return next((e for e in picks if e not in avoid), picks[0])
    return next((e for e in ("👀", "👍", "✍") if e not in avoid), "👀")


def mem_available_mb() -> int | None:
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class Reactor:
    def __init__(self, bot: Any, model: str, binary: str = "claude",
                 timeout_s: float = PICK_TIMEOUT_S, about: str | None = None,
                 drop_env: tuple[str, ...] = (), name: str = "bot",
                 on_react: Callable[[str, int, str], None] | None = None,
                 extra_env: dict[str, str] | None = None) -> None:
        self.bot = bot
        self.extra_env = dict(extra_env or {})
        self.on_react = on_react
        self._send = threading.Lock()         # a claim and its send are one step
        self.prompt = prompt(about) if about else PROMPT
        self.drop_env = drop_env
        self.name = name
        self.model = model
        self.binary = binary
        self.timeout_s = timeout_s
        self._picking = threading.Lock()      # one model pick at a time
        self._lock = threading.Lock()         # who reacts first: the pick or the first bubble
        self._done: set[tuple[str, int]] = set()
        self._started: set[tuple[str, int]] = set()
        self._recent: "collections.deque[str]" = collections.deque(maxlen=3)
        # The chat sets this: a turn of the chat agent runs now (its `claude` child shares the
        # CPU with the pick). The cause fields of chat.react use it.
        self.turn_running: Callable[[], bool] = lambda: False
        self._tls = threading.local()            # the cause facts of this thread's pick

    def command(self) -> list[str]:
        return [self.binary, "-p", "--model", self.model, "--system-prompt", self.prompt,
                "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--setting-sources", "", "--no-session-persistence", "--output-format", "json"]

    def start(self, chat_id: str, message_id: int | None, text: str, last: str = "") -> None:
        """React to this message, once: a second start for the same message does nothing."""
        if message_id is None:
            return
        key = (str(chat_id), int(message_id))
        with self._lock:
            if key in self._started:
                return
            self._started.add(key)
            if len(self._started) > 500:
                self._started = set(sorted(self._started, key=lambda k: k[1])[-200:])
        threading.Thread(target=self._run, args=(str(chat_id), int(message_id), text, last),
                         daemon=True).start()

    def ensure(self, chat_id: str, message_id: int | None, text: str) -> None:
        """Before the bot's first bubble: a message with no reaction yet gets the keyword pick
        now. Never raises."""
        if message_id is None:
            return
        with self._send:
            if self._claim(str(chat_id), int(message_id)):
                self._react(str(chat_id), int(message_id),
                            keyword_pick(text, tuple(self._recent)),
                            "keyword_first_bubble", 0.0, None)

    def force(self, chat_id: str, message_id: int, emoji: str, source: str = "app") -> None:
        """The app's own reaction: it always goes out, and no pick replaces it later."""
        key = (str(chat_id), int(message_id))
        with self._send:
            with self._lock:
                self._done.add(key)
                self._started.add(key)
            self._react(key[0], key[1], emoji, source, 0.0, None)

    def _claim(self, chat_id: str, message_id: int) -> bool:
        with self._lock:
            key = (chat_id, message_id)
            if key in self._done:
                return False
            self._done.add(key)
            if len(self._done) > 500:
                self._done = set(sorted(self._done, key=lambda k: k[1])[-200:])
            return True

    def pick(self, text: str, last: str = "") -> tuple[str, str, str | None]:
        """(emoji, source, error). source: model, keyword, busy, low_memory, off."""
        avoid = tuple(self._recent)
        if self.model.lower() in ("", "off", "none"):
            return keyword_pick(text, avoid), "off", None
        mem = mem_available_mb()
        if mem is not None and mem < MIN_AVAILABLE_MB:
            return keyword_pick(text, avoid), "low_memory", f"{mem} MB available"
        if not self._picking.acquire(blocking=False):
            return keyword_pick(text, avoid), "busy", None
        facts: dict[str, Any] = {"turn_running": _safe(self.turn_running),
                                 "load1": _safe(lambda: round(os.getloadavg()[0], 2))}
        self._tls.facts = facts
        try:
            stdin = f"The message:\n{text[:500]}"
            if last:
                stdin += f"\n\n({self.name}'s last message before it, for context: {last[:200]})"
            if avoid:
                stdin += f"\n\n(your recent reactions, oldest first: {' '.join(avoid)})"
            with tempfile.TemporaryDirectory(prefix=f"{self.name}-react-") as cwd:
                # Non-essential traffic off: it saves about 0.7 s of the CLI start (2.3 s ->
                # 1.6 s on a Mac), and the pick races the bot's first bubble.
                r = subprocess.run(self.command(), input=stdin, capture_output=True, text=True,
                                   timeout=self.timeout_s, cwd=cwd,
                                   env={**child_env(self.drop_env), **self.extra_env,
                                        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
            if r.returncode != 0:
                return keyword_pick(text, avoid), "keyword", f"exit {r.returncode}: " \
                    f"{(r.stderr or r.stdout).strip()[-200:]}"
            try:
                out = json.loads(r.stdout)
                raw = out.get("result")
                facts["api_ms"] = out.get("duration_api_ms")
            except (ValueError, AttributeError):
                return keyword_pick(text, avoid), "keyword", "not JSON"
            emoji = normalize(raw)
            if emoji is None:
                return keyword_pick(text, avoid), "keyword", f"not allowed: {str(raw)[:20]!r}"
            return emoji, "model", None
        except subprocess.TimeoutExpired:
            return keyword_pick(text, avoid), "keyword", f"timeout {self.timeout_s:.0f} s"
        except OSError as exc:
            return keyword_pick(text, avoid), "keyword", f"{type(exc).__name__}: {exc}"
        finally:
            facts["mem_end_mb"] = _safe(mem_available_mb)
            self._picking.release()

    def _run(self, chat_id: str, message_id: int, text: str, last: str) -> None:
        started = time.monotonic()
        self._tls.facts = {}
        try:
            emoji, source, error = self.pick(text, last)
        except Exception as exc:  # noqa: BLE001 - a reaction never costs the chat
            emoji, source, error = keyword_pick(text), "keyword", f"{type(exc).__name__}: {exc}"
        latency = (time.monotonic() - started) * 1000
        facts = dict(getattr(self._tls, "facts", {}) or {})
        with self._send:
            if not self._claim(chat_id, message_id):
                trace.emit("chat.react", message_id=message_id, pick=emoji, source=source,
                           latency_ms=round(latency), error=error,
                           dropped="the first bubble went out first", **facts)
                return
            self._react(chat_id, message_id, emoji, source, latency, error, facts)

    def _react(self, chat_id: str, message_id: int, emoji: str, source: str, latency: float,
               error: str | None, facts: dict[str, Any] | None = None) -> None:
        rec: dict[str, Any] = {"message_id": message_id, "pick": emoji, "source": source,
                               "latency_ms": round(latency), "error": error, **(facts or {})}
        try:
            self.bot.react(chat_id, message_id, emoji)
            self._recent.append(emoji)
            if self.on_react is not None:
                self.on_react(chat_id, message_id, emoji)
        except Exception as exc:  # noqa: BLE001
            rec["react_error"] = f"{type(exc).__name__}: {exc}"
        trace.emit("chat.react", severity="WARNING" if "react_error" in rec else "INFO", **rec)


def _safe(fn: Callable[[], Any]) -> Any:
    """A cause fact for the trace record; a fact that cannot be read is None."""
    try:
        return fn()
    except Exception:  # noqa: BLE001 - a trace fact never costs the reaction
        return None
