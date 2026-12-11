"""Text rules: how an answer becomes Telegram bubbles, and what never leaves the process.

All pure functions, each with a test.
"""

from __future__ import annotations

import re
from typing import Callable

TELEGRAM_MAX = 4000
# A bubble longer than this is cut at sentence ends: a phone shows no wall of text.
BUBBLE_MAX = 320
MAX_PARTS = 6

REDACTED = "[redacted]"
# Things that look like secrets: a Telegram bot token, an Anthropic key, a 64-hex key.
SECRET_PATTERNS = [
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\b(?:0x)?[0-9a-fA-F]{64}\b"),
]

_extra_scrub: list[Callable[[str], str]] = []


def add_scrubber(fn: Callable[[str], str]) -> None:
    """An app's own rule for text that must never go out (its keys, its addresses)."""
    _extra_scrub.append(fn)


def scrub(text: str) -> str:
    for p in SECRET_PATTERNS:
        text = p.sub(REDACTED, text)
    for fn in _extra_scrub:
        text = fn(text)
    return text


def split_text(text: str, limit: int = TELEGRAM_MAX) -> list[str]:
    """A text as pieces that Telegram accepts: cut at a paragraph, else a line, else a
    sentence, else the limit."""
    out: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        cut = max(rest.rfind("\n\n", 0, limit), rest.rfind("\n", 0, limit),
                  rest.rfind(". ", 0, limit) + 1)
        if cut < limit // 2:
            cut = limit
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        out.append(rest)
    return out


def parts_of(*texts: str | None) -> tuple[str, ...]:
    """Telegram parts: secrets scrubbed, empty ones dropped, each within the Telegram limit."""
    out: list[str] = []
    for t in texts:
        t = "" if t is None else str(t)
        if t.strip():
            out += split_text(scrub(t))
    return tuple(out)


def split_bubble(text: str, limit: int = BUBBLE_MAX) -> list[str]:
    """One block as bubbles of at most `limit` characters, cut at sentence ends (a sentence
    longer than the limit stays whole)."""
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    for sen in re.split(r"(?<=[.!?…])\s+", text):
        if out and len(out[-1]) + 1 + len(sen) <= limit:
            out[-1] += " " + sen
        else:
            out.append(sen)
    return out


def reply_parts(text: str, bubble_max: int = BUBBLE_MAX, max_parts: int = MAX_PARTS) -> list[str]:
    """The model's answer as Telegram bubbles: one for each block between blank lines, a long
    block cut at sentence ends, at most `max_parts` (the rest joins the last one)."""
    out: list[str] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        b = "\n".join(ln.strip() for ln in block.strip().splitlines() if ln.strip())
        if b:
            for piece in split_bubble(b, bubble_max):
                out += list(parts_of(piece))
    if len(out) > max_parts:
        out = out[:max_parts - 1] + ["\n\n".join(out[max_parts - 1:])[:TELEGRAM_MAX]]
    return out


def norm(text: str) -> str:
    """A bubble's text for a repeat check: case, white space and end punctuation ignored."""
    return re.sub(r"[\s.!?…]+$", "", " ".join(text.lower().split()))


def mentions(text: str, key: str) -> bool:
    """True when the text names the key of an action: a name or a word as a whole word, a
    number also with commas or a dollar sign ("$1,400" names 1400)."""
    t = text.replace(",", "").replace("$", "")
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(key.replace(',', ''))}(?![A-Za-z0-9])", t,
                     re.I) is not None


def gap_s(text: str) -> float:
    """The pause before a bubble: a person types a longer one for longer."""
    return min(2.2, 0.5 + len(text) / 90)
