"""The `claude` runtime: the tool proof on the init line, the child environment, the timeout."""
import json

import pytest

from telegrammar.rpc import ToolServer, ToolSpec
from telegrammar.runtime import AgentError, ClaudeCLI, check_init, child_env
from telegrammar.testing import FAKE_CLAUDE

SPECS = [ToolSpec("stock", "Stock.", {"type": "object", "properties": {}})]
WANT = {"mcp__shop__stock"}


def init(tools, servers=None):
    return {"type": "system", "subtype": "init", "tools": tools,
            "mcp_servers": servers or [{"name": "shop", "status": "connected"}]}


def test_the_init_line_must_prove_exactly_the_apps_tools():
    assert check_init(init(["mcp__shop__stock"]), WANT, "shop") is None
    assert "extra ['Read']" in check_init(init(["mcp__shop__stock", "Read"]), WANT, "shop")
    assert "missing" in check_init(init([]), WANT, "shop")
    assert "not connected" in check_init(
        init(["mcp__shop__stock"], [{"name": "shop", "status": "failed"}]), WANT, "shop")
    assert check_init(init(["mcp__shop__stock"], [{"name": "evil", "status": "connected"}]),
                      WANT, "shop") is not None


def test_the_child_environment_drops_the_apps_names(monkeypatch):
    monkeypatch.setenv("SHOP_KEY", "secret")
    monkeypatch.setenv("TELEGRAM_TOKEN", "1:secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "keep")
    env = child_env(("SHOP_", "TELEGRAM"))
    assert "SHOP_KEY" not in env and "TELEGRAM_TOKEN" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "keep"


def test_a_turn_runs_the_tool_calls_in_this_thread(tmp_path, monkeypatch):
    plan = tmp_path / "p.json"
    plan.write_text(json.dumps({"steps": [{"match": "", "calls": [{"tool": "stock"}],
                                           "say": "3 left"}]}))
    monkeypatch.setenv("FAKE_CHAT_PLAN", str(plan))
    server = ToolServer(SPECS, "shop")
    seen = []
    try:
        res = ClaudeCLI("sys", "m", FAKE_CLAUDE, 20).turn(
            "The owner's new message:\nhi", server,
            lambda call: (seen.append(call.name), call.answer("{}")))
    finally:
        server.close()
    assert res.text == "3 left" and seen == ["stock"]


def test_a_missing_binary_and_a_timeout_are_agent_errors(tmp_path, monkeypatch):
    server = ToolServer(SPECS, "shop")
    try:
        with pytest.raises(AgentError):
            ClaudeCLI("sys", "m", str(tmp_path / "nope"), 5).turn("x", server, lambda c: None)
        plan = tmp_path / "p.json"
        plan.write_text(json.dumps({"steps": [{"match": "", "calls": [
            {"tool": "stock", "sleep_after": 5}]}]}))
        monkeypatch.setenv("FAKE_CHAT_PLAN", str(plan))
        with pytest.raises(AgentError) as e:
            ClaudeCLI("sys", "m", FAKE_CLAUDE, 1.5).turn(
                "x", server, lambda call: call.answer("{}"))
        assert e.value.kind == "timeout"
    finally:
        server.close()
