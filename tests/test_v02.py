"""0.2.0: commands, on_message, stop words, taps and messages during a turn, at-least-once
intake, stale taps, proactive turns, and the start step. Each test runs the real Chat against
the fake Bot API and the fake `claude` (a real MCP client in a subprocess)."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from telegrammar import Chat, Config, NextTurn, Toolbox, Unnamed, command, tool, trace
from telegrammar.runtime import ClaudeCLI
from telegrammar.testing import FAKE_CLAUDE, FakeTelegram


# What the test says each typed answer means (testing/reader.py); no words are read.
READS = {"yes": "yes", "ship it": "yes"}


class Shop(Toolbox):
    def __init__(self):
        super().__init__()
        self.orders = []
        self.seen = []            # on_message texts
        self.taps = []            # (data, wall, stale, from_id)
        self.sent = []            # on_sent
        self.reacted = []         # on_reaction
        self.after = []           # after_reply calls: (failed, crashed, stopped, proactive)
        self.bring = None
        self.tap_sleep = 0.0
        self.boom = False

    @tool("Stock of one item.")
    def stock(self, item: str):
        if self.boom:
            raise SystemExit("not a tool error")   # escapes Toolbox.run? no: caught below
        return {"item": item, "count": 3}

    @tool("Order more of an item.", action=True, ask="order {count} {item}")
    def order(self, item: str, count: int):
        if item.lower() not in " ".join(self.turn.owner_texts).lower() and not self.confirmed:
            raise Unnamed("The owner did not name the item.")
        self.orders.append((item, int(count)))
        self.acted(item, f"Ordered {count} {item}.")
        return {"done": True}

    @command("orders", "how many orders so far")
    def cmd_orders(self, args, msg):
        return f"{len(self.orders)} orders."

    def on_message(self, msg):
        self.seen.append((msg.text, msg.during_turn))
        if msg.text.lower() == "approve card":
            msg.react("👍")
            msg.reply("Card approved.")
            return True
        return False

    def on_tap(self, data, tap):
        if data.startswith("app:"):
            time.sleep(self.tap_sleep)
            self.taps.append((data, time.time(), tap.stale, tap.from_id))
            tap.answer("ok")
            return True
        return False

    def on_sent(self, chat_id, text, kind, ids):
        self.sent.append((text, kind))

    def on_reaction(self, chat_id, mid, emoji):
        self.reacted.append((mid, emoji))

    def after_reply(self, send, failed):
        t = self.turn
        self.after.append((failed, t.crashed, t.stopped_by_owner, t.proactive))
        return False

    def next_turn(self):
        b, self.bring = self.bring, None
        return b

    def on_error(self, exc):
        return "My own error line." if "custom" in str(exc) else None

    def close(self):
        return ["Shop is closing."]


def make(tmp_path, tg, **kw):
    cfg = Config(name="shop", token=tg.token, owner_chats=[tg.chat_id],
                 state_dir=tmp_path / "s", api=tg.url, claude_bin=FAKE_CLAUDE,
                 react_model="off", timeout_s=30, **kw)
    tools = Shop()
    chat = Chat(cfg, tools)
    chat.cfg.peek_every_s = 0.2
    return chat, tools


@pytest.fixture
def env(tmp_path, monkeypatch):
    tg = FakeTelegram().start()
    plan = tmp_path / "plan.json"
    monkeypatch.setenv("FAKE_CHAT_PLAN", str(plan))
    monkeypatch.setenv("FAKE_CHAT_LOG", str(tmp_path / "claude.log"))
    chats = []

    def set_plan(*steps):
        plan.write_text(json.dumps({"steps": list(steps), "reads": READS}))
        (tmp_path / "plan.json.used").unlink(missing_ok=True)

    def new(**kw):
        chat, tools = make(tmp_path, tg, **kw)
        chats.append(chat)
        return chat, tools

    def step(chat):
        chat.poll_once(chat._load_offset(), 0.0)

    def runs():
        p = tmp_path / "claude.log"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    yield tg, new, set_plan, step, runs, tmp_path
    for c in chats:
        try:
            c.stop.set()
            c.close()
        except Exception:
            pass
    tg.stop()


def background(chat):
    th = threading.Thread(target=chat.run, daemon=True)
    th.start()
    return th


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------------- F1
def test_offset_callables_are_used_and_saved_before_the_turn(env):
    tg, new, set_plan, step, runs, tmp = env
    store = {"off": None, "saved_at_turn": None}
    chat, tools = new(offset_load=lambda: store["off"],
                      offset_save=lambda o: store.__setitem__("off", o))
    orig = chat.turn

    def spy(inc, bring_up=None):
        store["saved_at_turn"] = store["off"]
        return orig(inc, bring_up)
    chat.turn = spy
    uid = tg.push("hi")
    step(chat)
    assert store["off"] == uid + 1 and store["saved_at_turn"] == uid + 1
    assert chat.memory.kv_get("telegram_offset") is None


def test_the_span_factory_gets_new_trace_for_a_turn(env):
    tg, new, set_plan, step, runs, tmp = env
    import contextlib
    got = []

    @contextlib.contextmanager
    def factory(kind, severity, new_trace, fields):
        got.append((kind, new_trace))
        yield dict(fields)
    trace.set_sink(lambda *a: None, span=factory)
    try:
        chat, tools = new()
        tg.push("hi")
        step(chat)
    finally:
        trace.set_sink(None)
    assert ("chat.turn", True) in got


# ---------------------------------------------------------------------- F2
def test_an_answer_read_as_yes_confirms(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "more", "calls": [{"tool": "order", "args": {"item": "oolong", "count": 2}}],
              "say": "Sure."},
             {"match": "ship it", "calls": [{"tool": "order", "args": {"item": "oolong", "count": 2}}],
              "say": "Done."})
    tg.push("get me more")
    step(chat)
    assert tools.orders == []
    tg.push("ship it")
    step(chat)
    assert tools.orders == [("oolong", 2)]


def test_close_texts_reach_the_owner(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    chat.close()
    assert "Shop is closing." in tg.texts()


def test_after_reply_runs_when_the_turn_raises(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()

    class Boom:
        def turn(self, *a, **k):
            raise KeyError("bad")
    chat.runtime = Boom()
    tg.push("hi")
    step(chat)
    assert tools.after == [(True, True, False, False)]
    assert tg.texts() == [chat.cfg.lines.stopped_nothing]


def test_max_turns_flag_and_retry_without_it(env, monkeypatch):
    tg, new, set_plan, step, runs, tmp = env
    monkeypatch.setenv("FAKE_CHAT_REJECT", "--max-turns")
    chat, tools = new(max_turns=5)
    warned = []
    trace.set_sink(lambda k, s, f: warned.append(k) if s == "WARNING" else None)
    try:
        tg.push("hi")
        step(chat)
    finally:
        trace.set_sink(None)
    log = runs()
    assert len(log) == 2 and "--max-turns" in log[0]["argv"] and "--max-turns" not in log[1]["argv"]
    assert warned.count("chat.max_turns_unknown") == 1
    assert tg.texts() == ["Hello."]


def test_builtin_tools_join_the_flags_and_the_proof(env, monkeypatch):
    tg, new, set_plan, step, runs, tmp = env
    monkeypatch.setenv("FAKE_CHAT_BUILTINS", "WebSearch")
    chat, tools = new(builtin_tools=("WebSearch",))
    cmd = chat.runtime.command("{}", "shop")
    assert cmd[cmd.index("--tools") + 1] == "WebSearch"
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__shop,WebSearch"
    tg.push("hi")
    step(chat)
    assert tg.texts() == ["Hello."]
    assert ClaudeCLI("p", "m").command("{}", "x")[4:6] == ["--tools", ""]


def test_config_rejects_bad_values():
    base = dict(name="x", token="t", owner_chats=["1"], state_dir="/tmp/x")
    with pytest.raises(ValueError, match="Config.intake must be"):
        Config(**base, intake="maybe")
    with pytest.raises(ValueError, match="poll_s"):
        Config(**base, poll_s=0)
    with pytest.raises(ValueError, match="stop word"):
        Config(**base, stop_words=("stop",))


# ---------------------------------------------------------------------- F3
def test_a_command_runs_with_no_model_turn(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    tg.push("/orders")
    step(chat)
    assert tg.texts() == ["0 orders."] and runs() == []
    tg.push("/help")
    step(chat)
    assert "/orders - how many orders so far" in tg.texts()[-1]
    assert "/stop" in tg.texts()[-1] and runs() == []


def test_on_message_consumes_and_reacts_with_no_turn(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    tg.push("approve card")
    step(chat)
    assert tg.texts() == ["Card approved."] and runs() == []
    assert [r["reaction"][0]["emoji"] for r in tg.reactions] == ["👍"]
    assert tools.reacted and tools.reacted[0][1] == "👍"
    tg.push("hello")
    step(chat)
    assert tg.texts()[-1] == "Hello." and len(runs()) == 1


def test_a_stop_word_with_no_turn_says_idle(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    tg.push("/stop")
    step(chat)
    assert tg.texts() == [chat.cfg.lines.stop_idle] and runs() == []


# ---------------------------------------------------------------------- F4
def test_stop_during_a_turn_with_reactions_off(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(reactions=False)
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 4}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    time.sleep(0.5)
    tg.push("/stop")
    assert wait_for(lambda: chat.cfg.lines.stop_done in tg.texts())
    time.sleep(1.5)
    texts = tg.texts()
    assert texts.count(chat.cfg.lines.stop_done) == 1
    assert chat.cfg.lines.stop_idle not in texts and "Done." not in texts
    assert tools.after[-1][2] is True
    chat.stop.set()
    th.join(timeout=30)


def test_an_app_tap_during_a_turn_runs_at_once(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 4}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    tg.tap(card, "app:go")
    assert wait_for(lambda: tools.taps, timeout=10)
    assert "Done." not in tg.texts()        # the tap ran while the turn still ran
    assert wait_for(lambda: "Done." in tg.texts())
    assert len(tools.taps) == 1 and tools.taps[0][3] == tg.chat_id
    assert tools.taps[0][2] is False        # a tap in a turn is not stale (F4)
    chat.stop.set()
    th.join(timeout=30)


def test_a_slow_tap_runs_once_and_the_next_turn_waits(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    tools.tap_sleep = 4.0
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    set_plan({"match": "first", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                           "sleep_after": 1.5}], "say": "One."},
             {"match": "second", "say": "Two."})
    th = background(chat)
    tg.push("first")
    assert wait_for(lambda: len(runs()) == 1)
    tg.tap(card, "app:go")
    time.sleep(0.6)
    tg.push("second")
    assert wait_for(lambda: "Two." in tg.texts(), timeout=30)
    assert len(tools.taps) == 1
    second_start = [r for r in runs() if "second" in r["owner"]]
    assert second_start
    # The second turn started after the tap ended.
    log_t = os.path.getmtime(tmp / "claude.log")
    assert tools.taps[0][1] <= log_t
    chat.stop.set()
    th.join(timeout=30)


def test_a_strangers_tap_during_a_turn_is_refused(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 2}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    tg.tap(card, "app:go", from_id="999")
    assert wait_for(lambda: "Done." in tg.texts())
    time.sleep(1.0)
    assert tools.taps == []
    chat.stop.set()
    th.join(timeout=30)


def test_a_message_during_a_turn_is_handled_at_once_or_waits_once(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(messages_during_turn=True)
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 4}], "say": "Done."},
             {"match": "news", "say": "No news."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    tg.push("approve card")
    assert wait_for(lambda: "Card approved." in tg.texts(), timeout=10)
    assert "Done." not in tg.texts()
    tg.push("what's the news")
    assert wait_for(lambda: "No news." in tg.texts(), timeout=30)
    time.sleep(1.0)
    assert [t for t, _ in tools.seen].count("what's the news") == 1
    assert [t for t, _ in tools.seen].count("approve card") == 1
    assert sum("news" in r["owner"] for r in runs()) == 1
    chat.stop.set()
    th.join(timeout=30)


def test_an_off_turn_send_leaves_the_turn_alone(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "hi", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                        "say_before": "One sec."}], "say": "Three tea."})
    orig = tools.stock

    def stock(item):
        chat.notify("An alert from elsewhere.")
        return orig(item)
    tools.stock = stock
    tg.push("hi")
    step(chat)
    assert tg.texts() == ["One sec.", "An alert from elsewhere.", "Three tea."]
    # The alert rings on its own; the turn's later bubble stays silent.
    assert tg.rings() == ["One sec.", "An alert from elsewhere."]
    assert chat._said == ["One sec.", "Three tea."]


# ---------------------------------------------------------------------- stale taps
def test_the_first_tap_with_no_saved_poll_is_stale(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    tg.tap(tg.sent_id("A card."), "app:go")
    step(chat)
    assert tools.taps[-1][2] is True
    tg.tap(tg.sent_id("A card."), "app:go")
    step(chat)
    assert tools.taps[-1][2] is False


def test_a_saved_old_poll_time_makes_a_yes_tap_stale(env):
    tg, new, set_plan, step, runs, tmp = env
    store = {"t": time.time() - 20 * 60}
    chat, tools = new(poll_time_load=lambda: store["t"],
                      poll_time_save=lambda t: store.__setitem__("t", t))
    set_plan({"match": "more", "calls": [{"tool": "order", "args": {"item": "oolong", "count": 2}}],
              "say": "Sure."})
    tg.push("get me more")
    step(chat)
    q = chat.cfg.lines.confirm.format(what="order 2 oolong")
    yes = tg.buttons(q)[0][0]["callback_data"]
    chat.close()
    chat2, tools2 = new(poll_time_load=lambda: store["t"],
                        poll_time_save=lambda t: store.__setitem__("t", t))
    chat2.tools.pending_action = tools.pending_action
    store["t"] = time.time() - 20 * 60          # the chat was down for 20 min
    chat2._start_step()
    tg.tap(tg.sent_id(q), yes)
    step(chat2)
    assert tools2.orders == []
    assert tg.tap_answers[-1]["text"] == chat2.cfg.lines.tap_offline


# ---------------------------------------------------------------------- F5
def test_at_least_once_drops_a_redelivered_update(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once")
    uid = tg.push("hello")
    with tg.lock:
        msg = dict(tg.updates[-1]["message"])
    step(chat)
    assert tg.texts() == ["Hello."]
    tg.push_raw({"message": msg})            # Telegram sends it again (an offset was lost)
    step(chat)
    assert tg.texts() == ["Hello."] and len(runs()) == 1
    assert [t for t, _ in tools.seen] == ["hello"]       # on_message ran once
    assert [r["status"] for r in chat.memory.intake_rows("answered")] == ["answered"]


def test_a_dispatched_row_at_start_runs_once_with_no_second_on_message(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once")
    rid = chat.memory.intake_add(tg.chat_id, 777, "what's new", None, None, time.time())
    chat.memory.intake_set([rid], "dispatched")      # on_message ran, then a crash
    chat._start_step()
    step(chat)
    assert tools.seen == []
    assert tg.texts() == ["Hello."] and len(runs()) == 1
    step(chat)
    assert len(runs()) == 1


def test_sigterm_before_any_tool_replays_and_says_nothing(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once")
    set_plan({"match": "slow", "sleep_before_result": 5, "say": "Late."})
    tg.push("slow one")
    threading.Timer(1.5, chat.stop.set).start()
    step(chat)
    assert tg.texts() == []
    assert [r["text"] for r in chat.memory.intake_rows("queued")] == ["slow one"]
    chat.close()
    chat2, tools2 = new(intake="at_least_once")
    set_plan({"match": "slow", "say": "Now."})
    chat2._start_step()
    step(chat2)
    assert tg.texts() == ["Shop is closing.", "Now."]
    assert chat2.memory.intake_rows("queued") == []


# ---------------------------------------------------------------------- F6
def test_next_turn_brings_something_up_with_its_token(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    tokens = []
    tools.context = lambda: [f"token={tools.turn.token}"] if tokens.append(tools.turn.token) \
        is None else []
    tools.bring = NextTurn("Tea stock is low.", token="item-7")
    step(chat)
    r = runs()[-1]
    assert "Nothing new from the owner. Bring this up:\nTea stock is low." in r["prompt"]
    assert "token=item-7" in r["prompt"] and tools.after[-1][3] is True


def test_a_failed_proactive_turn_sends_no_fixed_line(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()

    class Fail:
        def turn(self, *a, **k):
            from telegrammar import AgentError
            raise AgentError("boom", "failed")
    chat.runtime = Fail()
    tools.bring = NextTurn("x")
    step(chat)
    assert tg.texts() == []


def test_on_error_replaces_the_fixed_line(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()

    class Fail:
        def turn(self, *a, **k):
            from telegrammar import AgentError
            raise AgentError("custom trouble", "failed")
    chat.runtime = Fail()
    tg.push("hi")
    step(chat)
    assert tg.texts() == ["My own error line."]


def test_on_sent_sees_every_bubble(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "hi", "say": "One.\n\nTwo."})
    tg.push("hi")
    step(chat)
    assert tools.sent == [("One.", "reply"), ("Two.", "reply")]


def test_a_stranger_gets_the_line_once(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    chat.cfg.lines.not_authorized = "Not authorized. Your chat id is {chat_id}."
    tg.push("hi", chat_id="555")
    tg.push("hi again", chat_id="555")
    step(chat)
    assert tg.texts("555") == ["Not authorized. Your chat id is 555."] and runs() == []
    # The line to a stranger is not in the owner's history.
    assert all("Not authorized" not in r["text"] for r in chat.memory.recent(0))


def test_message_ids_show_in_the_prompt(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(show_message_ids=True)
    tg.push("hi")
    with tg.lock:
        mid = tg.updates[-1]["message"]["message_id"]
    step(chat)
    assert f"[message_id {mid}] hi" in runs()[-1]["prompt"]


# ---------------------------------------------------------------------- the start step
def test_run_sets_the_command_menu_once(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    th = background(chat)
    assert wait_for(lambda: any(c[0] == "setMyCommands" for c in tg.calls))
    chat.stop.set()
    th.join(timeout=30)
    menus = [b for m, b in tg.calls if m == "setMyCommands"]
    assert len(menus) == 1
    names = [c["command"] for c in menus[0]["commands"]]
    assert names == ["orders", "help", "stop"]


def test_a_bad_token_stops_with_a_clear_line(env, tmp_path):
    tg, new, set_plan, step, runs, tmp = env
    cfg = Config(name="shop", token="bad:token", owner_chats=[tg.chat_id],
                 state_dir=tmp_path / "x", api=tg.url, claude_bin=FAKE_CLAUDE,
                 react_model="off")
    chat = Chat(cfg, Shop())
    with pytest.raises(SystemExit) as ex:
        chat.run()
    chat.close()
    assert ex.value.code == 2


def test_a_second_serve_keeps_the_first_pid(tmp_path):
    state = tmp_path / "s"
    state.mkdir()
    lock = state / "chat.lock"
    code = ("import sys, time\n"
            "from telegrammar import Chat, Config, Toolbox\n"
            f"c = Chat(Config(name='x', token='1:a', owner_chats=['1'], state_dir={str(state)!r},"
            " api='http://127.0.0.1:9', react_model='off'), Toolbox())\n"
            "c.run = lambda: time.sleep(5)\n"
            "c.serve()\n")
    first = subprocess.Popen([sys.executable, "-c", code])
    assert wait_for(lambda: lock.exists() and lock.read_text().strip() == str(first.pid), 10)
    second = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            timeout=30)
    assert second.returncode != 0 and "another x chat runs" in second.stderr
    assert lock.read_text().strip() == str(first.pid)
    first.kill()
    first.wait()


# ---------------------------------------------------------------------- R2 regressions
def test_stop_closes_an_open_question(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "more", "calls": [{"tool": "order", "args": {"item": "oolong", "count": 2}}],
              "say": "Sure."})
    tg.push("get me more")
    step(chat)
    q = chat.cfg.lines.confirm.format(what="order 2 oolong")
    yes = tg.buttons(q)[0][0]["callback_data"]
    tg.push("/stop")
    step(chat)
    assert tg.texts()[-1] == chat.cfg.lines.tap_cancelled
    tg.tap(tg.sent_id(q), yes)
    step(chat)
    assert tools.orders == []
    assert tg.tap_answers[-1]["text"] == chat.cfg.lines.tap_expired


def test_stop_in_the_turn_that_asks_sends_no_question(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "more", "calls": [{"tool": "order", "args": {"item": "oolong", "count": 2},
                                          "sleep_after": 4}], "say": "Sure."})
    th = background(chat)
    tg.push("get me more")
    assert wait_for(lambda: len(runs()) == 1)
    time.sleep(0.8)
    tg.push("/stop")
    assert wait_for(lambda: chat.cfg.lines.stop_done in tg.texts())
    time.sleep(1.0)
    q = chat.cfg.lines.confirm.format(what="order 2 oolong")
    assert q not in tg.texts()
    pa = tools.pending_action
    assert pa is None or not pa.open
    chat.stop.set()
    th.join(timeout=30)


def test_stop_after_the_runtime_returns_says_stop_late(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    set_plan({"match": "hi", "say": "Done."})
    orig = chat.runtime.turn

    def slow(*a, **k):
        res = orig(*a, **k)
        time.sleep(3)
        return res
    chat.runtime.turn = slow
    th = background(chat)
    tg.push("hi")
    assert wait_for(lambda: len(runs()) == 1)
    time.sleep(1.0)
    tg.push("/stop")
    assert wait_for(lambda: chat.cfg.lines.stop_late in tg.texts(), timeout=20)
    texts = tg.texts()
    assert "Done." in texts and texts.count(chat.cfg.lines.stop_late) == 1
    assert chat.cfg.lines.stop_done not in texts
    chat.stop.set()
    th.join(timeout=30)


def test_a_tap_deep_in_a_long_turn_is_fresh(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    chat.cfg.tap_stale_s = 1.0
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 4}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    time.sleep(2.5)
    tg.tap(card, "app:go")
    assert wait_for(lambda: tools.taps, timeout=10)
    assert tools.taps[0][2] is False
    chat.stop.set()
    th.join(timeout=30)


def test_a_late_peek_does_not_run_a_tap_twice(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    real_peek = chat.tg.peek
    hold = {"on": False}

    def slow_peek(offset):
        ups = real_peek(offset)
        if hold["on"] and ups:
            time.sleep(9)            # past the 6 s join: the turn has ended
        return ups
    chat.tg.peek = slow_peek
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 1}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    hold["on"] = True
    tg.tap(card, "app:go")
    time.sleep(14)
    assert len(tools.taps) == 1
    chat.stop.set()
    th.join(timeout=30)


def test_a_tap_taken_during_a_turn_does_not_run_after_a_restart(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(taps_during_turn=True)
    tools.tap_sleep = 3.0
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    card = tg.sent_id("A card.")
    set_plan({"match": "slow", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                          "sleep_after": 6}], "say": "Done."})
    th = background(chat)
    tg.push("slow one")
    assert wait_for(lambda: len(runs()) == 1)
    tg.tap(card, "app:go")
    time.sleep(1.0)
    chat.stop.set()                         # SIGTERM while the tap runs
    th.join(timeout=30)
    chat.close()
    assert len(tools.taps) == 1             # close waited for it
    chat2, tools2 = new(taps_during_turn=True)
    chat2._start_step()
    step(chat2)
    assert tools2.taps == []


def test_a_bring_up_turn_counts_as_busy(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(stale_s=2)
    tools.bring = NextTurn("Something.")
    orig = chat.runtime.turn

    def turn(*a, **k):
        if tools.turn.proactive:
            tg.push("are you there?")
            time.sleep(3)
        return orig(*a, **k)
    chat.runtime.turn = turn
    off, busy, _ = chat.poll_once(chat._load_offset(), 0.0)
    assert busy >= 3
    chat.poll_once(off, busy)
    assert chat.cfg.lines.stale not in tg.texts()
    assert sum("are you there" in r["owner"] for r in runs()) == 1


def test_sigterm_after_a_tool_sends_cut_off_and_does_not_replay(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once")
    set_plan({"match": "order", "calls": [{"tool": "order", "args": {"item": "tea", "count": 2},
                                           "sleep_after": 6}], "say": "Late."})
    tg.push("order 2 tea")

    def stop_after_tool():
        end = time.time() + 20
        while time.time() < end and not tools.orders:
            time.sleep(0.05)
        time.sleep(0.3)
        chat.stop.set()
    threading.Thread(target=stop_after_tool, daemon=True).start()
    step(chat)
    assert tools.orders == [("tea", 2)]
    assert tg.texts() == [chat.cfg.lines.cut_off, "Ordered 2 tea."]
    assert chat.memory.intake_rows("queued") == []
    chat.close()
    chat2, tools2 = new(intake="at_least_once")
    set_plan({"match": "order", "calls": [{"tool": "order", "args": {"item": "tea", "count": 2}}],
              "say": "Ordered."})
    chat2._start_step()
    step(chat2)
    assert len(runs()) == 1 and tools2.orders == []


def test_a_redelivered_stored_text_gets_no_stale_line(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once", stale_s=1)
    tg.push("hello")
    with tg.lock:
        msg = dict(tg.updates[-1]["message"])
    step(chat)
    msg["date"] = int(time.time()) - 300     # an old copy, as after a lost offset
    tg.push_raw({"message": msg})
    step(chat)
    assert chat.cfg.lines.stale not in tg.texts()
    assert [r for r in chat.memory.recent(0) if r["source"] == "stale"] == []


def test_an_expired_received_row_never_reaches_on_message(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new(intake="at_least_once", backlog_s=600)
    old = chat.memory.intake_add(tg.chat_id, 901, "approve card", None, None, time.time())
    chat.memory._db().execute("UPDATE intake SET time_ms=? WHERE id=?",
                              (int((time.time() - 7200) * 1000), old))
    young = chat.memory.intake_add(tg.chat_id, 902, "approve card", None, None, time.time())
    chat._start_step()
    assert tools.seen == [("approve card", False)]
    assert tg.texts().count(chat.cfg.lines.stale) == 1
    assert young is not None


def test_tap_stale_must_exceed_the_poll():
    with pytest.raises(ValueError, match="tap_stale_s"):
        Config(name="x", token="t", owner_chats=["1"], state_dir="/tmp/x", poll_s=20,
               tap_stale_s=25)


def test_a_strangers_tap_gets_an_empty_answer(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    tg.tap(tg.sent_id("A card."), "app:go", from_id="999")
    step(chat)
    assert tools.taps == [] and len(tg.tap_answers) == 1


# ---------------------------------------------------------------------- R3 fixes
def _sink(seen):
    trace.set_sink(lambda k, s, f: seen.append((k, s, f)))


def test_an_error_result_before_exit_1_keeps_its_text(env):
    # claude exits 1 after an error result line ("Not logged in"): the error names the cause.
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    errs = []
    tools.on_error = lambda exc: errs.append(str(exc))
    set_plan({"match": "hi", "error_result": "Not logged in · Please run /login"})
    tg.push("hi")
    step(chat)
    assert errs and "Not logged in" in errs[-1], errs


def test_a_refused_token_logs_once_and_exits_2(env, capsys):
    tg, new, set_plan, step, runs, tmp = env
    seen = []
    _sink(seen)
    cfg = Config(name="shop", token="bad:token", owner_chats=[tg.chat_id],
                 state_dir=tmp / "x", api=tg.url, claude_bin=FAKE_CLAUDE, react_model="off")
    chat = Chat(cfg, Shop())
    try:
        with pytest.raises(SystemExit) as ex:
            chat.run()
    finally:
        trace.set_sink(None)
        chat.close()
    assert ex.value.code == 2
    assert "refused the token" in capsys.readouterr().err
    assert [k for k, s, f in seen if k == "chat.token_refused" and s == "ERROR"]


def test_a_peek_that_fails_in_a_turn_keeps_the_last_good_poll(env):
    # Telegram was not reached during the turn: a tap read after it is stale.
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    clock = [time.time()]
    chat.wall = lambda: clock[0]
    step(chat)                                   # a good poll at clock[0]
    good = chat._last_poll

    def failed_peek(offset):
        clock[0] = good + 120                    # two minutes with no good poll
        return None
    chat.tg.peek = failed_peek
    set_plan({"match": "slow", "say": "Done.", "sleep_before_result": 1.0})
    tg.push("slow one")
    step(chat)
    assert tg.texts()[-1] == "Done."
    assert chat._last_poll == good
    chat.send_off(tg.chat_id, "A card.", buttons=[[{"text": "Go", "callback_data": "app:go"}]])
    tg.tap(tg.sent_id("A card."), "app:go")
    step(chat)
    assert tools.taps[-1][2] is True


def test_a_handled_ids_save_that_fails_does_not_stop_the_chat(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    real = chat.memory.kv_set

    def broken(key, value):
        if key == "telegram_handled_ids":
            raise OSError("disk is read-only")
        return real(key, value)
    chat.memory.kv_set = broken
    seen = []
    _sink(seen)
    try:
        tg.push("hello")
        step(chat)
    finally:
        trace.set_sink(None)
    assert tg.texts()[-1] == "Hello."
    assert [k for k, s, f in seen if k == "chat.handled_save_failed"]


def test_a_text_the_poll_could_not_store_keeps_the_history(env):
    tg, new, set_plan, step, runs, tmp = env
    chat, tools = new()
    tg.push("first words")
    step(chat)
    real = chat.memory.owner
    chat.memory.owner = lambda *a, **k: None       # chat.db cannot store the next text
    tg.push("second words")
    step(chat)
    chat.memory.owner = real
    assert "first words" in runs()[-1]["prompt"].split("The owner's new message")[0]


def test_the_tap_failed_line_never_says_nothing_changed():
    assert "nothing changed" not in Config(name="x", token="t", owner_chats=["1"],
                                           state_dir="/tmp/x").lines.tap_failed
