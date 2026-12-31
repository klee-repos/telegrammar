#!/usr/bin/env python3
"""A stand-in for `claude -p` in an app's chat tests. It is a real MCP client.

It checks its flags as the chat must give them, reads the prompt on stdin, starts the MCP
server that `--mcp-config` names (telegrammar's relay), and makes real `tools/call` requests. So
the tools run in the real chat process; no tool result is made up here. It prints the line
shapes of `claude --output-format stream-json` that the chat reads.

Use it as the binary: `Config(claude_bin=telegrammar.testing.FAKE_CLAUDE, ...)`.

$FAKE_CHAT_PLAN names a JSON plan: {"steps": [{"match": "text", "calls": [...], "say": "..."}]}.
The first unused step whose `match` is in the owner's message (case ignored) runs once.
A call is {"tool": NAME, "args": {...}, "sleep_after": seconds, "say_before": TEXT,
"call_first": bool}. "say_before" prints a text line before the tool_use line, with the same
message id (the real shape). "call_first" makes
the MCP call before the tool_use line is printed (a race the chat must survive). In args,
"$GO_CODE" is the
code after `go` in the owner's message, and "$LAST_CODE" is the `code` of the last tool result.
A step with "replay": FILE prints that file byte for byte in place of a run.
With no plan step, it calls no tool and answers "Hello.".
A reading call (reading.py: `--output-format json` with the reading prompt) is answered from the
plan's "reads" table (testing/reader.py says its shape), with no step used.
Every run appends {"argv", "env", "owner", "prompt"} as one line to $FAKE_CHAT_LOG.
$FAKE_CHAT_BUILTINS (a comma list) names the built-in tools the chat must allow; they join the
init tool list. $FAKE_CHAT_REJECT names a flag: with it in argv, the fake exits 1 with
"error: unknown option '<flag>'", as an older claude does.
A step with "sleep_before_result": seconds waits after its calls, before the result line.
A step with "error_result": TEXT prints an error result line with that text and exits 1.
"""
import json
import os
import re
import subprocess
import sys
import time

# Run as a script (Config(claude_bin=FAKE_CLAUDE)), it finds its own package by path.
if not __package__:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))

BUILTINS = [b for b in os.environ.get("FAKE_CHAT_BUILTINS", "").split(",") if b]
NEED = (("--tools", ",".join(BUILTINS)), ("--setting-sources", ""),
        ("--output-format", "stream-json"))
FLAGS = ("-p", "--strict-mcp-config", "--verbose", "--no-session-persistence")


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


class Client:
    """A minimal MCP client over the stdio of the server process."""

    def __init__(self, command: list[str]) -> None:
        self.p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True)
        self.n = 0

    def ask(self, method: str, params: dict | None = None, mid=None) -> dict:
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n if mid is None else mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise ConnectionError("the server closed")
        return json.loads(line)

    def tell(self, method: str) -> None:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.p.stdin.flush()

    def close(self) -> None:
        try:
            self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.p.kill()


def subst(args: dict, owner: str, last_code: str | None) -> dict:
    go = re.search(r"\bgo\s+([0-9a-fA-F]{6})\b", owner, re.I)
    res = {}
    for k, v in args.items():
        if v == "$GO_CODE":
            v = go.group(1) if go else "nocode"
        elif v == "$LAST_CODE":
            v = last_code or "nocode"
        res[k] = v
    return res


def read_reply(argv: list[str]) -> int | None:
    """A reading call, answered from the plan's "reads". None when this is not one."""
    # A turn streams its output; a reading asks for one json result. The package is imported
    # only then, so a turn starts as fast as before and an app's timing tests still hold.
    if "--system-prompt" not in argv or ("--output-format", "json") not in zip(argv, argv[1:]):
        return None
    from telegrammar.reading import PROMPT
    from telegrammar.testing.reader import answer
    if argv[argv.index("--system-prompt") + 1] != PROMPT:
        return None
    q = json.loads(sys.stdin.read())
    path = os.environ.get("FAKE_CHAT_PLAN")
    table = json.load(open(path)).get("reads", {}) if path and os.path.exists(path) else {}
    word = answer(table, q["action"], "\n".join(q["owner_message"]), q.get("bot_asked", ""))
    log = os.environ.get("FAKE_CHAT_READS")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps({"question": q, "answer": word}) + "\n")
    out({"type": "result", "subtype": "success", "is_error": False, "result": word,
         "total_cost_usd": 0})
    return 0


def main() -> int:
    argv = sys.argv[1:]
    read = read_reply(argv)
    if read is not None:
        return read
    reject = os.environ.get("FAKE_CHAT_REJECT")
    if reject and reject in argv:
        log = os.environ.get("FAKE_CHAT_LOG")
        if log:
            with open(log, "a") as fh:
                fh.write(json.dumps({"argv": argv, "rejected": reject}) + "\n")
        print(f"error: unknown option '{reject}'", file=sys.stderr)
        return 1
    for flag, value in NEED:
        if flag not in argv or argv[argv.index(flag) + 1] != value:
            print(f"fake claude: the flag {flag} {value!r} is missing", file=sys.stderr)
            return 1
    for flag in FLAGS:
        if flag not in argv:
            print(f"fake claude: the flag {flag} is missing", file=sys.stderr)
            return 1
    allowed = argv[argv.index("--allowedTools") + 1] if "--allowedTools" in argv else ""
    names = allowed.split(",")
    if not names[0].startswith("mcp__") or sorted(names[1:]) != sorted(BUILTINS):
        print("fake claude: --allowedTools must name the app's MCP server and exactly "
              "FAKE_CHAT_BUILTINS", file=sys.stderr)
        return 1
    prompt = sys.stdin.read()
    owner = prompt.split("The owner's new message:\n", 1)[-1].strip()
    log = os.environ.get("FAKE_CHAT_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps({"argv": argv, "env": sorted(os.environ), "owner": owner,
                                 "prompt": prompt}) + "\n")
    step = None
    plan_path = os.environ.get("FAKE_CHAT_PLAN")
    if plan_path and os.path.exists(plan_path):
        plan = json.load(open(plan_path))
        used_path = plan_path + ".used"
        used = set(json.load(open(used_path))) if os.path.exists(used_path) else set()
        for n, s in enumerate(plan.get("steps", [])):
            if n not in used and s.get("match", "").lower() in owner.lower():
                step = s
                used.add(n)
                json.dump(sorted(used), open(used_path, "w"))
                break
    if step and step.get("replay"):
        sys.stdout.write(open(step["replay"]).read())
        sys.stdout.flush()
        return 0
    if step and step.get("fail") == "exit":
        print("fake claude: failure", file=sys.stderr)
        return 1
    cfg = json.loads(argv[argv.index("--mcp-config") + 1])
    (name, server), = cfg["mcpServers"].items()
    tools: list[str] = []
    status = "connected"
    client = None
    try:
        client = Client([server["command"], *server.get("args", [])])
        # The real client probes this first and gets "no method" (tests/fixtures/chat).
        client.ask("server/discover", {"_meta": {}}, mid="server-discover-probe-1")
        client.ask("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                  "clientInfo": {"name": "fake-claude", "version": "0"}})
        client.tell("notifications/initialized")
        tools = [f"mcp__{name}__{t['name']}" for t in client.ask("tools/list")["result"]["tools"]]
    except Exception:  # noqa: BLE001 - as the real one: no tools, and it still answers
        status = "failed"
    extra = (step or {}).get("extra_tools") or []
    out({"type": "system", "subtype": "init", "tools": tools + BUILTINS + extra, "model": "fake",
         "mcp_servers": [{"name": name, "status": status, "source": "dynamic"}],
         "permissionMode": "default"})
    results: list[dict] = []
    last_code = None
    calls = (step or {}).get("calls")
    turns = 1
    for n, c in enumerate(calls or []):
        if status != "connected":
            break
        args = subst(c.get("args", {}), owner, last_code)
        tid = f"toolu_fake_{n}"
        mid = f"msg_fake_{n}"
        if c.get("say_before"):
            out({"type": "assistant", "message": {"id": mid, "role": "assistant", "content": [
                {"type": "text", "text": c["say_before"]}]}})
        use = {"type": "assistant", "message": {"id": mid, "role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": f"mcp__{name}__{c['tool']}", "input": args}]}}
        if c.get("call_first"):
            time.sleep(0.3)                       # the text line is read before the call
            res = client.ask("tools/call", {"name": c["tool"], "arguments": args,
                                            "_meta": {"claudecode/toolUseId": tid}})["result"]
            out(use)
        else:
            out(use)
            res = client.ask("tools/call", {"name": c["tool"], "arguments": args,
                                            "_meta": {"claudecode/toolUseId": tid}})["result"]
        text = res["content"][0]["text"]
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text
        if isinstance(parsed, dict) and parsed.get("code"):
            last_code = parsed["code"]
        results.append({"tool": c["tool"], "is_error": res.get("isError"), "result": parsed})
        out({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": res["content"],
             "is_error": res.get("isError")}]}})
        turns += 1
        if c.get("sleep_after"):
            time.sleep(float(c["sleep_after"]))
    if client is not None:
        client.close()
    rlog = os.environ.get("FAKE_CHAT_RESULTS")
    if rlog:
        with open(rlog, "a") as fh:
            fh.write(json.dumps({"owner": owner, "results": results}, default=str) + "\n")
    if step and step.get("sleep_before_result"):
        time.sleep(float(step["sleep_before_result"]))
    if step and step.get("error_result"):
        # As claude does on "Not logged in" or a usage limit: an error result line, then exit 1.
        out({"type": "result", "subtype": "success", "is_error": True,
             "result": step["error_result"], "total_cost_usd": 0, "num_turns": turns})
        return 1
    say = step["say"] if step and "say" in step else "Hello."
    out({"type": "assistant", "message": {"id": "msg_fake_final", "role": "assistant",
                                          "content": [{"type": "text", "text": say}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": say,
         "total_cost_usd": 0.001, "num_turns": turns})
    return 0


if __name__ == "__main__":
    sys.exit(main())
