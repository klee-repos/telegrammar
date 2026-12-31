"""An app's tools, and the rules in code around them.

An app writes one `Toolbox` subclass. Each method marked with `@tool` becomes a tool the model
can call; its JSON schema comes from the signature (or `schema=`). The model picks a tool;
code decides whether it may run:

- `action=True` marks a tool that changes something. An action's handler calls
  `self.acted(key, fact)` with one casual sentence built from the real result. The model tells
  the owner that fact in its own words; if its reply leaves the action out (`key` not named
  after the result came back), the chat sends the fact itself.
- An action that needs the owner's explicit yes raises `Unnamed` (or is marked
  `confirm="always"`). Code then asks "Just to be sure: ...?" as the last bubble, with Yes/No
  buttons. The action runs only on a tap of Yes on that question, or when the owner's next
  message says yes to it (the very next Telegram message after the question, or a reply to
  it) and the model calls the same tool with the same arguments. The model can never confirm
  on its own.
- Code never matches the owner's words. Whether they ask for an action, or say yes or no to a
  question, is read by a second model with no tools (`read_owner`, reading.py).
- Every tool handler runs in the main thread of the chat process (see rpc.py). A handler
  that raises `Refuse` sends its text to the model as the tool error; any other exception is
  an error answer too, never a crash.

Hooks an app may override, and where they run (README, "Hooks"): `context()`,
`after_reply()`, `will_speak()`, `on_poll()`, `on_tap()`, `on_message()`, `next_turn()`,
`on_sent()`, `on_reaction()`, `on_error()`, `key()`, `close()`, and `@command` methods.
`on_tap`, `on_message` and commands run on the main thread between turns. With
`Config.taps_during_turn` or `Config.messages_during_turn`, they also run during a turn, on
the chat's side worker thread (one item at a time; no turn starts while it works).

The order for each owner text: auth, stale, dedup (at-least-once), stop words, @command,
on_message, the reading of an answer to an open question, the turn.
"""

from __future__ import annotations

import inspect
import json
import secrets
import time
import types
import typing
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Union

from . import trace
from .reading import NEITHER, NO, UNREAD, YES, Question
from .rpc import Call, ToolSpec

# A question of code ("Just to be sure: pause ZEC?") waits this long for the owner's yes.
CONFIRM_S = 10 * 60
class Refuse(Exception):
    """The tool does not run. The text goes to the model as the tool error."""


class Unnamed(Refuse):
    """The owner did not say clearly enough what to do. Code then asks the owner to confirm
    the exact action, in its own words, as the last bubble of the turn."""


# ---------------------------------------------------------------------- declaring tools
JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean",
              Decimal: "string", dict: "object", list: "array"}


def _json_type(hint: Any) -> tuple[str, bool]:
    """(JSON type, optional) for a type hint."""
    origin = typing.get_origin(hint)
    if origin in (Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        t, _ = _json_type(args[0]) if len(args) == 1 else ("string", False)
        return t, True
    if origin in (list, tuple):
        return "array", False
    if origin is dict:
        return "object", False
    return JSON_TYPES.get(hint, "string"), False


def schema_of(fn: Callable[..., Any]) -> dict[str, Any]:
    """A JSON schema from a handler's signature: each parameter without a default is
    required. `Annotated[str, "what it is"]` adds a description."""
    hints = typing.get_type_hints(fn, include_extras=True)
    props: dict[str, Any] = {}
    required: list[str] = []
    for name, p in inspect.signature(fn).parameters.items():
        if name == "self" or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        hint = hints.get(name, str)
        desc = None
        if typing.get_origin(hint) is typing.Annotated:
            hint, *meta = typing.get_args(hint)
            desc = next((m for m in meta if isinstance(m, str)), None)
        jt, optional = _json_type(hint)
        prop: dict[str, Any] = {"type": jt}
        if desc:
            prop["description"] = desc
        props[name] = prop
        if p.default is inspect.Parameter.empty and not optional:
            required.append(name)
    out: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        out["required"] = required
    return out


@dataclass
class ToolDef:
    name: str
    method: str
    description: str
    schema: dict[str, Any] | None
    action: bool
    confirm: str | None                      # None or "always"
    ask: str | Callable[[dict[str, Any]], str] | None


def tool(description: str, *, name: str | None = None, schema: dict[str, Any] | None = None,
         action: bool = False, confirm: str | None = None,
         ask: str | Callable[[dict[str, Any]], str] | None = None) -> Callable:
    """Mark a Toolbox method as a tool.

    description: what the model reads.  action: it changes something.  confirm="always": code
    asks the owner before every run.  ask: the action in words for the question, a format
    string over the arguments ("pause {coin}") or a function of them.
    """
    if confirm not in (None, "always"):
        raise ValueError("confirm must be None or 'always'")

    def wrap(fn: Callable) -> Callable:
        setattr(fn, "__telegrammar_tool__",
                ToolDef(name or fn.__name__, fn.__name__, description, schema,
                        action or confirm is not None, confirm, ask))
        return fn
    return wrap


@dataclass
class CommandDef:
    name: str
    method: str
    help: str


def command(name: str, help: str = "") -> Callable:  # noqa: A002 - the Telegram word
    """Mark a Toolbox method as a slash command: `/name args` runs `method(args)` with no
    model turn. It returns the text to send, or None."""
    clean = name.lstrip("/").lower()

    def wrap(fn: Callable) -> Callable:
        setattr(fn, "__telegrammar_command__", CommandDef(clean, fn.__name__, help))
        return fn
    return wrap


@dataclass
class NextTurn:
    """A turn that the app starts with no owner text (`Toolbox.next_turn`). `token` comes back
    as `Toolbox.turn.token`, so `context()` knows the item."""
    text: str
    token: Any = None


@dataclass
class Message:
    """An owner text, for `on_message` and commands. `reply` sends a bubble; `react` sets the
    emoji reaction on this message (no model pick replaces it)."""
    chat_id: str
    message_id: int | None
    text: str
    reply_to_id: int | None = None
    date: float | None = None
    during_turn: bool = False
    _reply: Callable[[str], Any] | None = None
    _react: Callable[[str], Any] | None = None

    def reply(self, text: str) -> None:
        if self._reply is not None:
            self._reply(text)

    def react(self, emoji: str) -> None:
        if self._react is not None:
            self._react(emoji)


# ---------------------------------------------------------------------- one turn
@dataclass
class Turn:
    owner_texts: list[str] = field(default_factory=list)
    msg_ids: list[int | None] = field(default_factory=list)
    replied_to: str | None = None
    reply_to_id: int | None = None
    replies: list[str] = field(default_factory=list)        # every bot message replied to
    reply_ids: list[int | None] = field(default_factory=list)
    owner_rid: int | None = None     # the chat.db row of this turn's first owner text
    tapped: bool = False             # a tap on a button, not a text, started this turn
    actions: int = 0                 # actions that ran in this turn (code counts, not the model)
    # (key, fact, bubbles sent when the result returned): the safety net of chat.py
    done: list[tuple[str | None, str, int]] = field(default_factory=list)
    after: list[str] = field(default_factory=list)          # code bubbles after the reply
    confirm: dict[str, Any] | None = None    # an action to confirm, as the last bubble
    calls: list[dict[str, Any]] = field(default_factory=list)
    proactive: bool = False          # next_turn started it: no owner text
    token: Any = None                # NextTurn.token
    stopped_by_owner: bool = False   # the owner's stop word ended it
    crashed: bool = False            # turn() raised an unexpected exception
    model_bubbles: int = 0           # model and interim bubbles sent in this turn
    readings: dict[Question, str] = field(default_factory=dict)   # what read_owner answered


@dataclass
class PendingAction:
    """An action that code asked the owner to confirm, waiting for a yes."""
    tool: str
    args: dict[str, Any]
    key: tuple
    question: str
    chat_id: str
    anchor: int                       # the Telegram message_id of the question
    ids: list[int]
    shown_s: float
    nonce: str = field(default_factory=lambda: secrets.token_hex(4))
    buttons: bool = False
    open: bool = True


class Toolbox:
    """Subclass it, add `@tool` methods. The chat sets `memory`, `bubbles`, `wall` and
    `stopping` before the first turn."""

    # remember / forget: the owner's lasting notes, shown at the top of each turn.
    memory_tools = True
    confirm_s = CONFIRM_S
    # What reads the owner's words: (Question) -> "yes" | "no" | "neither" | "unread". The chat
    # sets it (reading.Reader); a test may set its own (testing.FakeReader).
    reader: Callable[[Question], str] | None = None

    def __init__(self) -> None:
        self.memory: Any = None           # telegrammar.memory.Memory, or None (terminal turn)
        self.bubbles: Callable[[], int] = lambda: 0   # bubbles sent in this turn so far
        self.wall: Callable[[], float] = time.time
        self.stopping: Callable[[], bool] = lambda: False
        self.turn = Turn()
        self.pending_action: PendingAction | None = None
        self.question_ids: set[int] = set()   # code's own questions: a reply to one names nothing
        self.restart_requested = False        # the chat exits after this turn (a supervisor restarts it)
        self.confirmed = False                # the call that runs now was confirmed by the owner
        # The chat sets these: a bubble to the owner from any hook and any thread; the side
        # worker is busy; wall time of the last tap and of the end of the last owner turn.
        self.send: Callable[[str], Any] = lambda text: None
        self.taps_busy: Callable[[], bool] = lambda: False
        self.last_tap_at: float | None = None
        self.last_owner_turn_end: float | None = None
        self._defs: dict[str, ToolDef] = {}
        self.commands: dict[str, CommandDef] = {}
        for klass in reversed(type(self).__mro__):
            for val in vars(klass).values():
                c = getattr(val, "__telegrammar_command__", None)
                if c is not None:
                    self.commands[c.name] = c
                d = getattr(val, "__telegrammar_tool__", None)
                if d is not None:
                    if d.name in ("remember", "forget") and not self.memory_tools:
                        continue
                    self._defs[d.name] = d

    # ------------------------------------------------------------------ the tool list
    def specs(self) -> list[ToolSpec]:
        return [ToolSpec(d.name, d.description,
                         d.schema or schema_of(getattr(self, d.method)))
                for d in self._defs.values()]

    def actions(self) -> set[str]:
        return {d.name for d in self._defs.values() if d.action}

    # ------------------------------------------------------------------ hooks for an app
    def context(self) -> list[str]:
        """Lines for the top of each turn's prompt: what the model should know right now."""
        return []

    def after_reply(self, send: Callable[..., list[int | None]], failed: bool) -> bool:
        """Bubbles code sends after the model's reply: `send(text, kind="fact", buttons=None)`
        returns the message ids. Return True when it asked the owner a question, so code asks
        no confirmation question in this turn."""
        return False

    def will_speak(self) -> bool:
        """True when after_reply will send something: an empty model answer is then fine."""
        return False

    def on_poll(self) -> list[str]:
        """Called between polls: texts to send the owner now, unasked (results of slow work)."""
        return []

    def on_tap(self, data: str, tap: Any) -> bool:
        """A tap on one of the app's own buttons (callback data not starting with "tg:").
        `tap` has chat_id, message_id, data, answer(text, alert) and set_buttons(buttons).
        Return True when handled."""
        return False

    def on_message(self, msg: Message) -> bool:
        """An owner text, before any turn. Return True to consume it: no turn runs for it, and
        the library's own confirmation does not read it. `msg.during_turn` is True when it
        runs on the side worker while a turn runs."""
        return False

    def next_turn(self) -> NextTurn | None:
        """Called when no owner text waits: a NextTurn starts a model turn with no owner text
        (the app brings something up)."""
        return None

    def on_sent(self, chat_id: str, text: str, kind: str, message_ids: list[int | None]) -> None:
        """After each bubble that Telegram took."""

    def on_reaction(self, chat_id: str, message_id: int, emoji: str) -> None:
        """After each reaction that Telegram took."""

    def on_error(self, exc: Exception) -> str | None:
        """A failed turn (an AgentError). A text replaces the fixed line; None keeps it."""
        return None

    def close(self) -> list[str] | None:
        """The chat stops. Texts returned here go to the owner before Telegram closes."""
        return None

    def run_command(self, name: str, args: str, msg: Message) -> str | None:
        c = self.commands[name]
        return getattr(self, c.method)(args, msg)

    # ------------------------------------------------------------------ the turn
    def begin_turn(self, owner_texts: list[str], msg_ids: list[int | None] | None = None,
                   replied_to: str | None = None, reply_to_id: int | None = None,
                   owner_rid: int | None = None, replies: list[str] | None = None,
                   reply_ids: list[int | None] | None = None, tapped: bool = False) -> None:
        self.turn = Turn(owner_texts=list(owner_texts),
                         msg_ids=list(msg_ids or [None] * len(owner_texts)),
                         replied_to=replied_to, reply_to_id=reply_to_id, owner_rid=owner_rid,
                         replies=list(replies) if replies else
                         ([replied_to] if replied_to else []),
                         reply_ids=list(reply_ids) if reply_ids else
                         ([reply_to_id] if replied_to else []), tapped=tapped)
        pa = self.pending_action
        if pa is not None and pa.open and owner_texts and self.read_answer(pa) == NO:
            pa.open = False

    # ------------------------------------------------------------------ the owner's words
    def read_owner(self, action: str, *, asked: str = "", facts: tuple[str, ...] | list[str] = (),
                   replied_to: list[str] | None = None) -> str:
        """What the owner's message of this turn says about one action: "yes" (do it), "no"
        (don't, or not yet), "neither", or "unread" (it could not be read, so nothing counts as
        said). `action`, `asked` and `facts` are words that code wrote. `replied_to`: the bot
        messages the message may point at (default: `replied_texts`)."""
        t = self.turn
        if not t.owner_texts:
            return NEITHER
        q = Question(action, tuple(t.owner_texts), asked,
                     tuple(self.replied_texts() if replied_to is None else replied_to),
                     tuple(facts))
        if q not in t.readings:
            if self.reader is None:
                trace.emit("chat.read", severity="ERROR", action=action, verdict=UNREAD,
                           error="no reader is set")
                return UNREAD
            t.readings[q] = self.reader(q)
        return t.readings[q]

    def read_answer(self, pa: PendingAction) -> str:
        """What the owner's message says to code's own question."""
        return self.read_owner(self.question_for(pa.tool, pa.args), asked=pa.question)

    def replied_texts(self) -> list[str]:
        """The bot messages the owner replied to, without code's own questions: only a yes to
        that exact question uses one."""
        t = self.turn
        ids = list(t.reply_ids) + [None] * (len(t.replies) - len(t.reply_ids))
        return [r for r, i in zip(t.replies, ids) if i is None or i not in self.question_ids]

    def acted(self, key: str | None, fact: str) -> None:
        """An action ran. `fact`: one casual sentence about the real result. `key`: a word the
        model's reply must name after the result, else code sends the fact (None: always
        trust the reply)."""
        self.turn.actions += 1
        self.turn.done.append((key, fact, self.bubbles()))

    def say_after(self, text: str) -> None:
        """A bubble code sends after the model's reply, in this turn."""
        self.turn.after.append(text)

    # ------------------------------------------------------------------ confirmations
    def key(self, name: str, args: dict[str, Any]) -> tuple:
        """An action's identity: the tool and its arguments, strings without case or edge
        spaces, numbers as numbers ("$1,400" is 1400). A yes runs exactly the action that code
        asked about. Override to normalise the app's own names."""
        norm = []
        for k, v in sorted(args.items()):
            if v is None:
                continue
            if isinstance(v, str):
                try:
                    v = format(Decimal(v.replace(",", "").replace("$", "")).normalize(), "f")
                except InvalidOperation:
                    v = v.strip().casefold()
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                v = format(Decimal(str(v)).normalize(), "f")
            norm.append((k, json.dumps(v, sort_keys=True, default=str)))
        return (name, tuple(norm))

    def question_for(self, name: str, args: dict[str, Any]) -> str:
        """The action in words, for "Just to be sure: ...?"."""
        d = self._defs.get(name)
        ask = d.ask if d is not None else None
        if callable(ask):
            return ask(args)
        if isinstance(ask, str):
            try:
                return ask.format(**{k: ("" if v is None else v) for k, v in args.items()})
            except (KeyError, IndexError, ValueError):
                pass
        return name.replace("_", " ")

    def confirm_rule(self, name: str, args: dict[str, Any]) -> bool:
        """True when this call is the action that code asked the owner to confirm, and the
        owner's text of this turn says yes to it and is the very next message after the
        question (or a Telegram reply to it)."""
        pa, t = self.pending_action, self.turn
        if pa is None or not pa.open or self.wall() - pa.shown_s > self.confirm_s:
            return False
        if pa.key != self.key(name, args) or len(t.owner_texts) != 1:
            return False
        mid = t.msg_ids[0] if t.msg_ids else None
        next_one = mid is not None and mid == pa.anchor + 1 and t.reply_to_id is None
        reply = t.reply_to_id is not None and t.reply_to_id in pa.ids
        return (next_one or reply) and self.read_answer(pa) == YES

    def confirm_delivered(self, chat_id: str, mid: int, nonce: str | None = None,
                          buttons: bool = False) -> None:
        """The question of this turn reached the owner as message `mid`."""
        self.question_ids.add(mid)
        c = self.turn.confirm
        if c is not None:
            self.pending_action = PendingAction(
                c["tool"], dict(c["args"]), c["key"], c["question"], str(chat_id), mid, [mid],
                self.wall(), nonce=nonce or secrets.token_hex(4), buttons=buttons)

    # ------------------------------------------------------------------ running a call
    def run(self, call: Call, confirmed: bool = False) -> None:
        """Run one tool call and answer it. It never raises: an error is the tool's answer.
        `confirmed`: the owner tapped Yes on this exact action."""
        started = time.monotonic()
        rec: dict[str, Any] = {"tool": call.name, "args": call.args}
        d = self._defs.get(call.name)
        try:
            if d is None:
                raise Refuse(f"no tool {call.name}")
            if d.action and self.stopping():
                raise Refuse("not run: the chat stops now")
            self.confirmed = confirmed or self.confirm_rule(call.name, call.args)
            rec["confirmed"] = self.confirmed
            if self.confirmed and self.pending_action is not None:
                self.pending_action.open = False
            if d.confirm == "always" and not self.confirmed:
                raise Unnamed("This action needs the owner's yes first.")
            out = getattr(self, d.method)(**call.args)
            rec["result"] = out
            call.answer(json.dumps(out, default=str))
        except Unnamed as exc:
            what = self.question_for(call.name, call.args)
            self.turn.confirm = {"tool": call.name, "key": self.key(call.name, call.args),
                                 "what": what, "args": dict(call.args), "question": what}
            rec["refused"] = str(exc)
            rec["confirm"] = what
            call.answer(f"{exc} Not done yet: code asks the owner right after your reply to "
                        f"confirm ({what}). Say nothing about it in your reply; if the owner "
                        f"says yes, call {call.name} again with the same arguments.",
                        is_error=True)
        except Refuse as exc:
            rec["refused"] = str(exc)
            call.answer(str(exc), is_error=True)
        except TypeError as exc:
            rec["error"] = f"bad arguments: {exc}"
            call.answer(f"bad arguments: {exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001 - a tool error is an answer, never a crash
            import traceback
            rec["error"] = f"{type(exc).__name__}: {exc}"
            rec["traceback"] = traceback.format_exc()[-4000:]
            call.answer(f"{type(exc).__name__}: {exc}", is_error=True)
        finally:
            self.confirmed = False
            rec["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            self.turn.calls.append({k: rec.get(k) for k in ("tool", "args", "refused", "error")})
            trace.emit("chat.tool", severity="WARNING" if "error" in rec else
                       ("NOTICE" if d is not None and d.action else "INFO"), **rec)

    # ------------------------------------------------------------------ built-in tools
    @tool("Remember a lasting preference of the owner, in the owner's own words (code checks "
          "that they are). It shows at the top of every turn.", action=True)
    def remember(self, text: str) -> dict[str, Any]:
        t = " ".join(str(text or "").split())
        if self.memory is None:
            raise Refuse("this chat does not keep memories")
        if len(t) < 8 or not any(t.lower() in " ".join(o.split()).lower()
                                 for o in self.turn.owner_texts):
            raise Refuse("not remembered: pass the owner's own words from this message, at "
                         "least 8 characters")
        mid = self.memory.remember(t)
        trace.emit("chat.memory", severity="NOTICE", change="remember", id=mid, text=t)
        self.acted(None, "Got it, I'll remember that.")
        return {"done": True, "id": mid, "fact": "Got it, I'll remember that."}

    @tool("Forget one memory by its id.", action=True)
    def forget(self, id: int) -> dict[str, Any]:  # noqa: A002 - the tool's own name
        if self.memory is None:
            raise Refuse("this chat does not keep memories")
        if not self.memory.forget(int(id)):
            raise Refuse(f"no memory {id}")
        trace.emit("chat.memory", severity="NOTICE", change="forget", id=int(id))
        self.acted(None, "Done, I've forgotten that.")
        return {"done": True, "fact": "Done, I've forgotten that."}
