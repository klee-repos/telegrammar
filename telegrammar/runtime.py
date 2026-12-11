"""One chat turn: Claude, run through the `claude` command line, with the app's tools and no
other.

`claude -p` gets the system prompt, the turn text on stdin, and one MCP server: the relay to
the tool socket of this process. Built-in tools are off (`--tools ""`), no settings and no
other MCP server load. The run happens in an empty directory, in its own process group, with
an environment that holds none of the app's secrets (`drop_env`).

The loop below runs in the MAIN thread. It reads the output lines of `claude` (a reader thread
only moves them to a queue) and runs each tool call itself, one at a time. So a tool handler
and the stop check never overlap: a handler that started always ends.

The model's text is trusted only if the `init` line proves the tools: exactly one server, the
app's, connected, and exactly the app's tool names. Without that proof the text is dropped,
because a model with no tools still writes an answer.

Interim text: `claude` prints one `assistant` line for each content block, and text that the
model writes before a tool call comes as its own line with the same message id as the
`tool_use` line after it. That text goes to the owner at once ("one sec, checking"), before the
tool runs. The final answer is the `result` line, which holds only the last message's text.

A runtime is anything with `turn(prompt, server, serve, stopping, interim) -> TurnResult`;
this one is `ClaudeCLI`.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from . import trace
from .rpc import Call, ToolServer

POLL_S = 0.1


class AgentError(RuntimeError):
    """The turn gave no answer that can be trusted. `kind`: tools, stopped, timeout, failed."""

    def __init__(self, text: str, kind: str = "failed") -> None:
        super().__init__(text)
        self.kind = kind


@dataclass
class TurnResult:
    text: str
    cost_usd: Decimal = Decimal(0)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    turns: int = 0
    interim: list[str] = field(default_factory=list)


def child_env(drop: tuple[str, ...] = ()) -> dict[str, str]:
    """The environment of `claude`: no name that starts with a prefix in `drop`. The relay
    needs none, and the model reads text that the owner did not write, so this process tree
    should hold no secret of the app."""
    return {k: v for k, v in os.environ.items() if not any(k.startswith(p) for p in drop)}


def check_init(line: dict[str, Any], want: set[str], server: str) -> str | None:
    """None when the init line proves the tools; else what differs."""
    servers = line.get("mcp_servers")
    if not isinstance(servers, list) or len(servers) != 1 or \
            servers[0].get("name") != server or servers[0].get("status") != "connected":
        return f"the tool server is not connected: {json.dumps(servers)[:300]}"
    have = set(line.get("tools") or [])
    if have != want:
        return (f"the tool list differs: extra {sorted(have - want)}, missing "
                f"{sorted(want - have)}")
    return None


class ClaudeCLI:
    """The `claude` command line as the runtime: one fresh process per turn, no session."""

    def __init__(self, system_prompt: str, model: str, binary: str = "claude",
                 timeout_s: float = 180.0, effort: str | None = None,
                 drop_env: tuple[str, ...] = (), builtin_tools: tuple[str, ...] = (),
                 max_turns: int | None = None, extra_env: dict[str, str] | None = None) -> None:
        """`builtin_tools`: built-in claude tools the model may use too ("WebSearch").
        `max_turns`: a cap on the model's steps (`--max-turns`). `extra_env`: names added to
        the child environment after `drop_env`."""
        self.builtin_tools = tuple(builtin_tools)
        self.max_turns = max_turns
        self.extra_env = dict(extra_env or {})
        self._max_turns_ok = True
        self.system_prompt = system_prompt
        self.model = model
        self.binary = binary
        self.timeout_s = timeout_s
        self.effort = effort
        self.drop_env = drop_env

    def command(self, mcp_config: str, server: str) -> list[str]:
        cmd = [self.binary, "-p", "--system-prompt", self.system_prompt,
               "--tools", ",".join(self.builtin_tools),
               "--setting-sources", "", "--strict-mcp-config", "--mcp-config", mcp_config,
               "--allowedTools", ",".join([f"mcp__{server}", *self.builtin_tools]),
               "--output-format", "stream-json", "--verbose",
               "--no-session-persistence", "--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        if self.max_turns and self._max_turns_ok:
            cmd += ["--max-turns", str(int(self.max_turns))]
        return cmd

    def turn(self, prompt: str, server: ToolServer, serve: Callable[[Call], None],
             stopping: Callable[[], bool] = lambda: False,
             interim: Callable[[str], None] | None = None) -> TurnResult:
        """One turn. The trace log gets the prompt, the tool calls, the answer and the cost.
        `interim(text)` sends text that the model wrote before a tool call; it must not raise."""
        rec: dict[str, Any] = {"model": self.model, "effort": self.effort, "prompt": prompt}
        started = time.monotonic()
        try:
            try:
                res = self._turn(prompt, server, serve, stopping, rec, interim)
            except AgentError as exc:
                if exc.kind != "flag":
                    raise
                # A claude that does not know --max-turns: no tool ran (no init line), so
                # the turn runs once more without the flag.
                self._max_turns_ok = False
                trace.emit("chat.max_turns_unknown", severity="WARNING", error=str(exc))
                rec["retried_without"] = "--max-turns"
                res = self._turn(prompt, server, serve, stopping, rec, interim)
            rec["text"] = res.text
            rec["cost_usd"] = res.cost_usd
            return res
        except AgentError as exc:
            rec["error"] = str(exc)
            rec["error_kind"] = exc.kind
            raise
        finally:
            rec["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            trace.emit("chat.agent_call", severity="WARNING" if "error" in rec else "INFO",
                          **rec)

    def _turn(self, prompt: str, server: ToolServer, serve: Callable[[Call], None],
              stopping: Callable[[], bool], rec: dict[str, Any],
              interim: Callable[[str], None] | None = None) -> TurnResult:
        cmd = self.command(server.mcp_config(sys.executable), server.name)
        system = cmd[cmd.index("--system-prompt") + 1]
        rec["prompt_sha256"] = hashlib.sha256(system.encode()).hexdigest()
        rec["argv"] = [("<system prompt: see prompt_sha256>" if a is system else a) for a in cmd]
        want = server.names() | set(self.builtin_tools)
        lines: "queue.Queue[str | None]" = queue.Queue()
        stderr_tail: list[str] = []
        server.open_turn()
        try:
            return self._run(cmd, prompt, server, serve, stopping, rec, want, lines, stderr_tail,
                             interim)
        finally:
            # Every way out closes the turn: no tool of this turn can run after it.
            server.refuse_pending("the turn ended")

    def _run(self, cmd: list[str], prompt: str, server: ToolServer,
             serve: Callable[[Call], None], stopping: Callable[[], bool], rec: dict[str, Any],
             want: set[str], lines: "queue.Queue[str | None]",
             stderr_tail: list[str],
             interim: Callable[[str], None] | None = None) -> TurnResult:
        with tempfile.TemporaryDirectory(prefix=f"{server.name}-chat-run-") as cwd:
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, cwd=cwd,
                                        env={**child_env(self.drop_env), **self.extra_env},
                                        start_new_session=True)
            except FileNotFoundError:
                raise AgentError(f"the agent command {self.binary!r} is not installed") from None
            except OSError as exc:
                raise AgentError(f"the agent command did not start: {exc}") from None

            def kill() -> None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass

            def read_out() -> None:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    lines.put(ln)
                lines.put(None)

            def read_err() -> None:
                assert proc.stderr is not None
                for ln in proc.stderr:
                    stderr_tail.append(ln)
                    del stderr_tail[:-40]

            def write_in() -> None:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(prompt)
                    proc.stdin.close()
                except OSError:
                    pass

            for fn in (read_out, read_err, write_in):
                threading.Thread(target=fn, daemon=True).start()
            deadline = time.monotonic() + self.timeout_s
            proved = False
            result: dict[str, Any] | None = None
            calls: list[dict[str, Any]] = []
            said: list[str] = []
            pending: dict[str, list[str]] = {}       # message id -> text not yet sent

            def flush(mid: str | None = None) -> None:
                for key in ([mid] if mid is not None else list(pending)):
                    text = "\n\n".join(t for t in pending.pop(key, []) if t.strip())
                    if text.strip() and interim is not None and proved:
                        said.append(text)
                        interim(text)
            try:
                eof = False
                while not eof:
                    # 1. Every output line that waits, in order.
                    try:
                        ln = lines.get(timeout=POLL_S)
                        while True:
                            if ln is None:
                                eof = True
                                break
                            obj = self._parse(ln)
                            if obj is not None:
                                kind = obj.get("type")
                                if kind == "system" and obj.get("subtype") == "init":
                                    diff = check_init(obj, want, server.name)
                                    rec["init"] = {"tools": obj.get("tools"),
                                                   "mcp_servers": obj.get("mcp_servers")}
                                    if diff:
                                        kill()
                                        raise AgentError(diff, "tools")
                                    proved = True
                                elif kind == "assistant":
                                    uses = self._tool_uses(obj)
                                    calls += uses
                                    self._buffer(obj, pending, rec)
                                    if uses:
                                        flush(self._message_id(obj))
                                elif kind == "result":
                                    result = obj
                            ln = lines.get_nowait()
                    except queue.Empty:
                        pass
                    if eof:
                        break
                    # 2. At most one tool call, and only after the tools are proved.
                    if proved:
                        call = server.next_call(0)
                        if call is not None:
                            # Text written before this call goes out before it runs.
                            flush()
                            serve(call)
                    # 3. The stop flag and the deadline, only between two steps.
                    if stopping():
                        kill()
                        raise AgentError("the chat process stops", "stopped")
                    if time.monotonic() > deadline:
                        kill()
                        raise AgentError(f"the agent gave no answer in {self.timeout_s:.0f} s",
                                         "timeout")
            finally:
                if proc.poll() is None and (result is None or not proved):
                    kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    kill()
        rec["returncode"] = proc.returncode
        rec["stderr"] = "".join(stderr_tail)[-4000:]
        rec["tool_calls"] = calls
        if not proved:
            err = rec["stderr"]
            if "--max-turns" in err and "unknown option" in err.lower():
                raise AgentError(err.strip()[-300:], "flag")
            raise AgentError("the agent never showed its tool list", "tools")
        if result is not None:
            rec["output"] = result
            # claude can exit 1 after an error result line ("Not logged in", a usage limit):
            # the result text names the cause, so it goes in the error before the exit code.
            if result.get("is_error") or result.get("subtype", "success") != "success":
                why = result.get("result") or result.get("subtype") or str(result)
                raise AgentError(f"the agent reported an error: {str(why)[-300:]}")
        if proc.returncode != 0:
            raise AgentError(f"the agent exited {proc.returncode}: {rec['stderr'].strip()[-300:]}")
        if result is None:
            raise AgentError("the agent gave no result line")
        text = result.get("result")
        if not isinstance(text, str) or not text.strip():
            raise AgentError("the agent gave an empty answer")
        try:
            cost = Decimal(str(result.get("total_cost_usd") or 0))
        except InvalidOperation:
            cost = Decimal(0)
        rec["interim"] = said
        return TurnResult(text=text, cost_usd=cost, tool_calls=calls,
                          turns=int(result.get("num_turns") or 0), interim=said)

    @staticmethod
    def _message_id(obj: dict[str, Any]) -> str | None:
        mid = (obj.get("message") or {}).get("id")
        return str(mid) if mid else None

    @classmethod
    def _buffer(cls, obj: dict[str, Any], pending: dict[str, list[str]],
                rec: dict[str, Any]) -> None:
        """Keep the text blocks of an assistant line until its message shows a tool_use."""
        content = (obj.get("message") or {}).get("content")
        if not isinstance(content, list):
            return
        texts = [b.get("text") for b in content
                 if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
        if not texts:
            return
        mid = cls._message_id(obj)
        if mid is None:
            rec.setdefault("interim_skipped", "an assistant line with no message id")
            return
        pending.setdefault(mid, []).extend(texts)

    @staticmethod
    def _parse(line: str) -> dict[str, Any] | None:
        line = line.strip()
        if not line:
            return None
        try:
            obj = json.loads(line)
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None

    @staticmethod
    def _tool_uses(obj: dict[str, Any]) -> list[dict[str, Any]]:
        content = (obj.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        return [{"name": b.get("name"), "input": b.get("input")} for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use"]
