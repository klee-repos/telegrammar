"""The tool server of the chat process: MCP over a Unix socket.

`claude` reaches it through telegrammar/relay.py. A socket thread answers the protocol methods
itself. It never runs a tool: it puts each `tools/call` on a queue and waits. The MAIN thread
of the chat takes the call, runs the handler and answers. So an app's database connections and clients
are used by one thread only (a SQLite connection refuses a second one).
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Any

# The protocol version for a client that names none.
PROTOCOL = "2025-06-18"


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]

    def listing(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}


def reply(mid: Any, result: Any = None, error: tuple[int, str] | None = None) -> dict:
    out: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
    if error is not None:
        out["error"] = {"code": error[0], "message": error[1]}
    else:
        out["result"] = result
    return out


def tool_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def handle(msg: Any, tools: list[ToolSpec], server: str = "tools") -> dict | None:
    """The answer to one protocol message that needs no tool run, or None for a notification.
    `tools/call` is not handled here: the caller queues it for the main thread."""
    if not isinstance(msg, dict):
        return reply(None, error=(-32600, "not a request"))
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None                          # a notification gets no answer
    if method == "initialize":
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        return reply(mid, {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                           "capabilities": {"tools": {}},
                           "serverInfo": {"name": server, "version": "1"}})
    if method == "tools/list":
        return reply(mid, {"tools": [t.listing() for t in tools]})
    if method == "ping":
        return reply(mid, {})
    return reply(mid, error=(-32601, f"no method {method}"))


@dataclass
class Call:
    """One `tools/call` that waits for the main thread."""
    mid: Any
    name: str
    args: dict[str, Any]
    _answer: "queue.Queue[dict]" = field(default_factory=lambda: queue.Queue(1))
    done: bool = False

    def answer(self, text: str, is_error: bool = False) -> None:
        if not self.done:
            self.done = True
            self._answer.put(reply(self.mid, tool_result(text, is_error)))


class ToolServer:
    def __init__(self, tools: list[ToolSpec], name: str = "tools") -> None:
        self.tools = tools
        self.name = name
        self.calls: "queue.Queue[Call]" = queue.Queue()
        self._closed = False
        self._open = False               # a turn runs: tool calls are taken
        self._gate = threading.Lock()    # joins the test of `_open` and the queue
        self._listen()

    def _listen(self) -> None:
        # A private directory (0700): only this user can reach the socket.
        self.dir = tempfile.mkdtemp(prefix=f"{self.name}-chat-")
        os.chmod(self.dir, 0o700)
        self.path = os.path.join(self.dir, "tools.sock")
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(self.path)
        self._sock.listen(4)
        threading.Thread(target=self._accept, args=(self._sock,), daemon=True).start()

    def _stop_listening(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)    # Linux: this ends a blocked accept
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def names(self) -> set[str]:
        return {f"mcp__{self.name}__{t.name}" for t in self.tools}

    def relay_command(self, python: str) -> list[str]:
        return [python, os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.py"),
                self.path]

    def mcp_config(self, python: str) -> str:
        """The config of one turn. The OS deletes old files in /tmp (Debian: after 10 days),
        also the socket of a process that still listens on it: then a new socket is made."""
        if not os.path.exists(self.path):
            self._stop_listening()
            self._listen()
        cmd = self.relay_command(python)
        return json.dumps({"mcpServers": {self.name: {"command": cmd[0], "args": cmd[1:]}}})

    def next_call(self, timeout: float) -> Call | None:
        try:
            return self.calls.get(timeout=timeout)
        except queue.Empty:
            return None

    def _drain(self, why: str) -> None:
        while True:
            try:
                self.calls.get_nowait().answer(why, is_error=True)
            except queue.Empty:
                return

    def open_turn(self) -> None:
        """A new turn starts with an empty queue: a call that came between two turns is
        answered with an error and never runs under the next message of the owner."""
        with self._gate:
            self._drain("the turn ended")
            self._open = True

    def refuse_pending(self, why: str) -> None:
        """The turn ended: answer every call that still waits, and take no new one until the
        next turn opens."""
        with self._gate:
            self._open = False
            self._drain(why)

    def close(self) -> None:
        self._closed = True
        self.refuse_pending("the chat process stops")
        self._stop_listening()

    # ------------------------------------------------------------------ socket threads
    def _accept(self, sock: socket.socket) -> None:
        while not self._closed:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            with conn, conn.makefile("rb") as rf:
                for raw in rf:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        out: dict | None = reply(None, error=(-32700, "not JSON"))
                    else:
                        out = self._one(msg)
                    if out is not None:
                        conn.sendall(json.dumps(out).encode() + b"\n")
        except OSError:
            pass

    def _one(self, msg: Any) -> dict | None:
        if isinstance(msg, dict) and msg.get("method") == "tools/call" and \
                msg.get("id") is not None:
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            args = params.get("arguments")
            call = Call(msg["id"], str(params.get("name") or ""),
                        args if isinstance(args, dict) else {})
            with self._gate:
                if self._closed or not self._open:
                    return reply(msg["id"], tool_result("no turn is open; the tool did not run",
                                                        True))
                self.calls.put(call)
            return call._answer.get()
        return handle(msg, self.tools, self.name)
