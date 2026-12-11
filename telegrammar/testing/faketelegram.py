"""A fake Telegram Bot API on loopback, for tests.

Point a Config at it with `api=fake.url`. A test reads back what arrived: every sendMessage body
in order (`sent`, each with its `_id`), every chat action, every reaction, every tap answer,
every button change, every getUpdates request. `push` queues an update; like Telegram,
the fake gives an update again until a getUpdates request carries a larger offset. Like
Telegram, the owner's messages and the bot's messages share one rising message_id sequence.
`fail` answers the next sendMessage requests with the given HTTP status codes. `tap` queues a
button tap (a callback_query) on a sent message.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOKEN = "424242:TEST-telegrammar-token"
CHAT = "7001"


class FakeTelegram:
    def __init__(self, token: str = TOKEN, chat_id: str = CHAT, hold_s: float = 0.2) -> None:
        self.token = token
        self.chat_id = str(chat_id)
        self.hold_s = hold_s                     # how long an empty getUpdates is held
        self.lock = threading.Lock()
        self.sent: list[dict] = []               # sendMessage bodies, in order
        self.actions: list[dict] = []            # sendChatAction bodies
        self.reactions: list[dict] = []          # setMessageReaction bodies
        self.react_fail: list[int] = []
        self.polls: list[dict] = []              # getUpdates bodies
        self.tap_answers: list[dict] = []        # answerCallbackQuery bodies
        self.markups: list[dict] = []            # editMessageReplyMarkup bodies
        self.calls: list[tuple[str, dict]] = []  # getMe and setMyCommands requests
        self.tokens: set[str] = set()            # every token seen in a path
        self.updates: list[dict] = []
        self.fail: list[int] = []
        self._next = 1000                        # update ids
        self._mid = 5000                         # message ids: the owner's and the bot's
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _answer(self, code: int, obj: dict) -> None:
                out = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                parts = self.path.split("?", 1)[0].strip("/").split("/")
                if len(parts) != 2 or not parts[0].startswith("bot"):
                    return self._answer(404, {"ok": False, "description": "not found"})
                token, method = parts[0][3:], parts[1]
                with fake.lock:
                    fake.tokens.add(token)
                if token != fake.token:
                    return self._answer(401, {"ok": False, "description": "Unauthorized"})
                if method == "getUpdates":
                    return self._answer(200, {"ok": True, "result": fake._poll(body)})
                if method == "sendMessage":
                    with fake.lock:
                        code = fake.fail.pop(0) if fake.fail else 200
                        if code == 200:
                            fake._mid += 1
                            mid = fake._mid
                            fake.sent.append({**body, "_t": time.time(), "_id": mid})
                    if code != 200:
                        return self._answer(code, {"ok": False, "description": "fake failure"})
                    return self._answer(200, {"ok": True, "result": {"message_id": mid}})
                if method == "setMessageReaction":
                    with fake.lock:
                        code = fake.react_fail.pop(0) if fake.react_fail else 200
                        if code == 200:
                            fake.reactions.append({**body, "_t": time.time()})
                    if code != 200:
                        return self._answer(code, {"ok": False, "description": "fake failure"})
                    return self._answer(200, {"ok": True, "result": True})
                if method == "answerCallbackQuery":
                    with fake.lock:
                        fake.tap_answers.append(body)
                    return self._answer(200, {"ok": True, "result": True})
                if method == "editMessageReplyMarkup":
                    with fake.lock:
                        fake.markups.append(body)
                    return self._answer(200, {"ok": True, "result": {}})
                if method == "getMe":
                    with fake.lock:
                        fake.calls.append(("getMe", body))
                    return self._answer(200, {"ok": True, "result": {
                        "id": 4242, "is_bot": True, "username": "fake_bot"}})
                if method == "setMyCommands":
                    with fake.lock:
                        fake.calls.append(("setMyCommands", body))
                    return self._answer(200, {"ok": True, "result": True})
                if method == "sendChatAction":
                    with fake.lock:
                        fake.actions.append(body)
                    return self._answer(200, {"ok": True, "result": True})
                return self._answer(404, {"ok": False, "description": f"no method {method}"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> "FakeTelegram":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ------------------------------------------------------------------ the server side
    def _poll(self, body: dict) -> list[dict]:
        offset = body.get("offset")
        end = time.monotonic() + min(float(body.get("timeout") or 0), self.hold_s)
        while True:
            with self.lock:
                if offset is not None:
                    # An offset confirms every update below it.
                    self.updates = [u for u in self.updates if u["update_id"] >= int(offset)]
                if self.updates or time.monotonic() >= end:
                    self.polls.append(dict(body))
                    return [dict(u) for u in self.updates]
            time.sleep(0.02)

    # ------------------------------------------------------------------ the test side
    def push(self, text: str | None, chat_id: str | None = None, chat_type: str = "private",
             date: float | None = None, **extra: Any) -> int:
        """Queue one `message` update, as the owner's chat sends it. Returns its update id."""
        cid = int(chat_id or self.chat_id)
        with self.lock:
            self._mid += 1
            mid = self._mid
        msg: dict[str, Any] = {"message_id": mid, "date": int(date or time.time()),
                               "chat": {"id": cid, "type": chat_type},
                               "from": {"id": cid, "is_bot": False}}
        if text is not None:
            msg["text"] = text
        msg.update(extra)
        return self.push_raw({"message": msg})

    def push_many(self, messages: list[dict]) -> list[int]:
        """Queue several `message` updates at once, so one getUpdates answer holds them all.
        Each dict holds the keyword arguments of `push`."""
        ids = []
        with self.lock:
            for kw in messages:
                kw = dict(kw)
                cid = int(kw.pop("chat_id", None) or self.chat_id)
                self._next += 1
                self._mid += 1
                msg = {"message_id": self._mid, "date": int(kw.pop("date", None) or time.time()),
                       "chat": {"id": cid, "type": kw.pop("chat_type", "private")},
                       "from": {"id": cid, "is_bot": False}}
                text = kw.pop("text", None)
                if text is not None:
                    msg["text"] = text
                msg.update(kw)
                self.updates.append({"update_id": self._next, "message": msg})
                ids.append(self._next)
        return ids

    def push_raw(self, update: dict) -> int:
        with self.lock:
            self._next += 1
            self.updates.append({"update_id": self._next, **update})
            return self._next

    def tap(self, message_id: int, data: str, from_id: str | None = None,
            chat_id: str | None = None) -> int:
        """Queue a tap on a button of the bot's message `message_id`."""
        cid = int(chat_id or self.chat_id)
        with self.lock:
            msg = next((m for m in self.sent if m["_id"] == message_id), {})
        return self.push_raw({"callback_query": {
            "id": f"cq{message_id}{len(data)}", "data": data,
            "from": {"id": int(from_id or cid), "is_bot": False},
            "message": {"message_id": message_id, "chat": {"id": cid, "type": "private"},
                        "text": msg.get("text", ""), "date": int(time.time())}}})

    def buttons(self, text: str) -> list[list[dict]]:
        """The buttons on the last bubble with this text."""
        with self.lock:
            m = [m for m in self.sent if m["text"] == text][-1]
        return (m.get("reply_markup") or {}).get("inline_keyboard") or []

    def texts(self, chat_id: str | None = None) -> list[str]:
        with self.lock:
            return [m["text"] for m in self.sent
                    if chat_id is None or str(m["chat_id"]) == str(chat_id)]

    def sent_id(self, text: str) -> int:
        """The message_id of the last bubble with this text."""
        with self.lock:
            return [m["_id"] for m in self.sent if m["text"] == text][-1]

    def rings(self) -> list[str]:
        """The texts that arrived with sound."""
        with self.lock:
            return [m["text"] for m in self.sent if not m.get("disable_notification")]

    def confirmed(self, update_id: int) -> bool:
        """True when a getUpdates request carried an offset above this update."""
        with self.lock:
            return any(int(p.get("offset") or 0) > update_id for p in self.polls)
