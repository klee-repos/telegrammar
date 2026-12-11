"""The Telegram Bot API calls telegrammar makes, over plain HTTP (httpx).

Read updates (messages and button taps), send text (optionally with buttons), show "typing",
react to a message, answer a tap, change a message's buttons. An error text never holds the
URL: the URL holds the bot token.

Each kind of call has its own HTTP client, because they run on different threads: the long
poll, the replies, the quick interim bubbles, the reaction thread and the peek thread.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from . import trace
from .text import parts_of

API = "https://api.telegram.org"
# Long poll: Telegram holds the request this long when no message waits. It is short, so an
# idle chat process stops soon after a stop signal.
POLL_S = 20
RETRY_S: tuple[float, ...] = (2.0, 6.0)
RETRY_WINDOW_S = 12.0
UPDATES = ["message", "callback_query"]


class TelegramError(RuntimeError):
    def __init__(self, text: str, kind: str = "error", retry_after: float | None = None) -> None:
        super().__init__(text)
        self.kind = kind
        self.retry_after = retry_after


def _why(r: httpx.Response) -> tuple[str, float | None]:
    try:
        data = r.json()
    except ValueError:
        return "", None
    if not isinstance(data, dict):
        return "", None
    after: float | None = None
    raw = (data.get("parameters") or {}).get("retry_after")
    try:
        after = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        pass
    return str(data.get("description", ""))[:120], after


class Telegram:
    def __init__(self, token: str, api: str = API) -> None:
        self.token = token
        self.api = api.rstrip("/")
        self._poll = httpx.Client(timeout=httpx.Timeout(POLL_S + 15.0, connect=8.0))
        self._send = httpx.Client(timeout=10.0)
        # An interim bubble ("one sec, checking") gets one short try: the turn must not wait.
        self._quick = httpx.Client(timeout=5.0)
        self._react = httpx.Client(timeout=8.0)
        self._peek = httpx.Client(timeout=5.0)

    def close(self) -> None:
        for c in (self._poll, self._send, self._quick, self._react, self._peek):
            c.close()

    def _url(self, method: str) -> str:
        return f"{self.api}/bot{self.token}/{method}"

    def call(self, method: str, body: dict[str, Any], client: httpx.Client | None = None) -> Any:
        """One Bot API call; its `result`. Raises TelegramError."""
        try:
            r = (client or self._send).post(self._url(method), json=body)
        except httpx.HTTPError as exc:
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 409:
            raise TelegramError(f"{method}: another reader holds this bot (HTTP 409)", "conflict")
        if r.status_code >= 300 or not isinstance(data, dict) or not data.get("ok"):
            why, after = _why(r)
            raise TelegramError(f"{method}: HTTP {r.status_code} {why}".rstrip(), "error", after)
        return data.get("result")

    # ------------------------------------------------------------------ reading
    def get_updates(self, offset: int | None, timeout_s: int = POLL_S) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"timeout": timeout_s, "allowed_updates": UPDATES}
        if offset is not None:
            body["offset"] = offset
        res = self.call("getUpdates", body, self._poll)
        return res if isinstance(res, list) else []

    def peek(self, offset: int | None) -> list[dict[str, Any]] | None:
        """The updates that wait now, with no wait and no new offset: the chat reads them for
        real (and confirms them) after the turn. None when the read failed. Never raises."""
        body: dict[str, Any] = {"timeout": 0, "allowed_updates": UPDATES}
        if offset is not None:
            body["offset"] = offset
        try:
            res = self.call("getUpdates", body, self._peek)
        except TelegramError:
            return None
        return res if isinstance(res, list) else []

    def get_me(self) -> dict[str, Any]:
        res = self.call("getMe", {})
        return res if isinstance(res, dict) else {}

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        """The command menu of the bot: (name, description) pairs."""
        self.call("setMyCommands", {"commands": [
            {"command": n[:32], "description": (d or n)[:256]} for n, d in commands]})

    # ------------------------------------------------------------------ sending
    def send(self, chat_id: str, text: str, silent: bool = False, kind: str = "reply",
             quick: bool = False, buttons: list[list[dict[str, str]]] | None = None
             ) -> list[int | None]:
        """One text, as one or more messages. Returns the message_id of each part. Buttons, if
        any, go on the last part. Raises RuntimeError when a part does not go out. `quick`: one
        try, a short timeout."""
        chunks = parts_of(text)
        ids: list[int | None] = []
        for n, chunk in enumerate(chunks):
            body: dict[str, Any] = {"chat_id": str(chat_id), "text": chunk,
                                    "disable_web_page_preview": True,
                                    "disable_notification": silent}
            if buttons and n == len(chunks) - 1:
                body["reply_markup"] = {"inline_keyboard": buttons}
            ids.append(self._send_one(body, retry=not quick,
                                      client=self._quick if quick else self._send))
        trace.emit("telegram.send", msg_kind=kind, parts=list(chunks), ring=not silent,
                   message_ids=ids, buttons=bool(buttons))
        return ids

    def _send_one(self, body: dict[str, Any], retry: bool, client: httpx.Client) -> int | None:
        """A send that did not reach Telegram (no connection) and an HTTP 5xx are tried again,
        unless `retry` is False. A 4xx is not, and a lost answer is not: Telegram may have
        delivered that one, and a second try would ring twice."""
        first = time.monotonic()
        waits = list(RETRY_S) if retry else []
        waited_429 = not retry
        while True:
            try:
                r = client.post(self._url("sendMessage"), json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                err = f"sendMessage: {type(exc).__name__}"
            except httpx.HTTPError as exc:
                raise RuntimeError(f"sendMessage: {type(exc).__name__}") from None
            else:
                if r.status_code == 429 and not waited_429:
                    waited_429 = True
                    _, after = _why(r)
                    time.sleep(min(after or 1.0, 10.0))
                    continue
                if r.status_code < 300:
                    try:
                        return int(r.json()["result"]["message_id"])
                    except (ValueError, KeyError, TypeError):
                        return None
                why, _ = _why(r)
                err = f"sendMessage: HTTP {r.status_code} {why}".rstrip()
                if r.status_code < 500:
                    raise RuntimeError(err)
            if waits and time.monotonic() - first < RETRY_WINDOW_S:
                time.sleep(waits.pop(0))
                continue
            raise RuntimeError(err)

    def react(self, chat_id: str, message_id: int, emoji: str) -> None:
        """Set one emoji reaction on a message. Raises TelegramError on a refusal."""
        self.call("setMessageReaction", {"chat_id": str(chat_id), "message_id": int(message_id),
                                         "reaction": [{"type": "emoji", "emoji": emoji}]},
                  self._react)

    def typing(self, chat_id: str) -> None:
        try:
            self.call("sendChatAction", {"chat_id": str(chat_id), "action": "typing"})
        except TelegramError:
            pass

    # ------------------------------------------------------------------ buttons
    def answer_tap(self, callback_id: str, text: str = "", alert: bool = False) -> None:
        """Answer a button tap (the client shows a spinner until this). Never raises."""
        body: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            body["text"] = text[:200]
            body["show_alert"] = alert
        try:
            self.call("answerCallbackQuery", body)
        except TelegramError as exc:
            trace.emit("telegram.answer_tap_failed", severity="WARNING", error=str(exc))

    def set_buttons(self, chat_id: str, message_id: int,
                    buttons: list[list[dict[str, str]]] | None) -> None:
        """Replace a message's buttons (None or [] removes them). Never raises."""
        try:
            self.call("editMessageReplyMarkup", {
                "chat_id": str(chat_id), "message_id": int(message_id),
                "reply_markup": {"inline_keyboard": buttons or []}})
        except TelegramError as exc:
            trace.emit("telegram.set_buttons_failed", severity="WARNING", error=str(exc),
                       message_id=message_id)
