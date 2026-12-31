"""The whole chat against a fake Bot API on loopback and a fake `claude` that is a real MCP
client: the tools run for real in this process."""
import json
import threading
import time

import pytest

from telegrammar import Chat, Config, Toolbox, Unnamed, tool
from telegrammar.testing import FAKE_CLAUDE, FakeTelegram


class Shop(Toolbox):
    def __init__(self):
        super().__init__()
        self.orders = []

    def context(self):
        return [f"Orders so far: {len(self.orders)}."]

    @tool("Stock of one item.")
    def stock(self, item: str):
        return {"item": item, "count": 3}

    @tool("Order more of an item.", action=True, ask="order {count} {item}")
    def order(self, item: str, count: int):
        if item.lower() not in " ".join(self.turn.owner_texts).lower() and not self.confirmed:
            raise Unnamed("The owner did not name the item.")
        self.orders.append((item, int(count)))
        fact = f"Ordered {count} {item}."
        self.acted(item, fact)
        return {"done": True, "fact": fact}

    def on_tap(self, data, tap):
        if data == "app:hello":
            tap.answer("hi!")
            return True
        return False


@pytest.fixture
def world(tmp_path, monkeypatch):
    tg = FakeTelegram().start()
    plan = tmp_path / "plan.json"
    monkeypatch.setenv("FAKE_CHAT_PLAN", str(plan))
    monkeypatch.setenv("FAKE_CHAT_LOG", str(tmp_path / "claude.log"))
    cfg = Config(name="shop", token=tg.token, owner_chats=[tg.chat_id], state_dir=tmp_path / "s",
                 api=tg.url, claude_bin=FAKE_CLAUDE, react_model="off", timeout_s=30)
    tools = Shop()
    chat = Chat(cfg, tools)
    chat.cfg.peek_every_s = 0.2

    def set_plan(*steps):
        plan.write_text(json.dumps({"steps": list(steps), "reads": {"yes": "yes"}}))
        (tmp_path / "plan.json.used").unlink(missing_ok=True)

    def step():
        """One poll and its turns."""
        off = chat.memory.kv_get("telegram_offset")
        chat.poll_once(int(off) if off else None, 0.0)

    yield tg, chat, tools, set_plan, step, tmp_path
    chat.close()
    tg.stop()


def test_a_reply_goes_out_as_bubbles_with_one_sound_and_a_reaction(world):
    tg, chat, tools, set_plan, step, tmp = world
    set_plan({"match": "how", "calls": [{"tool": "stock", "args": {"item": "tea"}}],
              "say": "We've got 3 tea left.\n\nWant more?"})
    tg.push("how much tea?")
    step()
    assert tg.texts() == ["We've got 3 tea left.", "Want more?"]
    assert tg.rings() == ["We've got 3 tea left."]
    assert len(tg.reactions) == 1
    prompt = json.loads((tmp / "claude.log").read_text().splitlines()[-1])["prompt"]
    assert "Orders so far: 0." in prompt and prompt.endswith("how much tea?")
    # The owner's text and the bubbles are remembered for the next turn.
    assert [r["who"] for r in chat.memory.recent(0)] == ["owner", "shop", "shop"]


def test_interim_text_goes_out_before_the_tool_and_is_not_said_twice(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "tea", "calls": [{"tool": "stock", "args": {"item": "tea"},
                                         "say_before": "one sec, checking"}],
              "say": "one sec, checking\n\n3 left."})
    tg.push("tea?")
    step()
    assert tg.texts() == ["one sec, checking", "3 left."]


def test_a_named_action_runs_and_its_fact_is_sent_when_the_reply_leaves_it_out(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "order", "calls": [{"tool": "order", "args": {"item": "tea", "count": 2}}],
              "say": "On it."})
    tg.push("order 2 tea")
    step()
    assert tools.orders == [("tea", 2)]
    assert tg.texts() == ["On it.", "Ordered 2 tea."]


def test_an_unnamed_action_asks_with_buttons_and_a_typed_yes_runs_it(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "more of that", "calls": [{"tool": "order", "args": {"item": "tea",
                                                                            "count": 2}}],
              "say": "Sure."},
             {"match": "yes", "calls": [{"tool": "order", "args": {"item": "tea", "count": 2}}],
              "say": "Ordered 2 tea."})
    tg.push("order 2 more of that")
    step()
    q = "Just to be sure: order 2 tea? Say yes and I'll do it."
    assert tg.texts() == ["Sure.", q] and tools.orders == []
    assert [b["text"] for b in tg.buttons(q)[0]] == ["Yes", "No"]
    tg.push("yes")
    step()
    assert tools.orders == [("tea", 2)]
    # The buttons of the answered question are gone.
    assert tg.markups[-1]["message_id"] == tg.sent_id(q)
    assert tg.markups[-1]["reply_markup"] == {"inline_keyboard": []}


def test_a_yes_that_is_not_the_next_message_does_not_run_it(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "more of that", "calls": [{"tool": "order", "args": {"item": "tea",
                                                                            "count": 2}}],
              "say": "Sure."},
             {"match": "yes", "calls": [{"tool": "order", "args": {"item": "tea", "count": 2}}],
              "say": "ok"})
    tg.push("order 2 more of that")
    step()
    tg.push("hmm")             # the fake answers "Hello." and takes a message id in between
    step()
    tg.push("yes")
    step()
    assert tools.orders == []


def test_a_tap_on_yes_runs_the_action_with_no_model_turn(world):
    tg, chat, tools, set_plan, step, tmp = world
    set_plan({"match": "more of that", "calls": [{"tool": "order", "args": {"item": "tea",
                                                                            "count": 2}}],
              "say": "Sure."})
    tg.push("order 2 more of that")
    step()
    q = "Just to be sure: order 2 tea? Say yes and I'll do it."
    runs = len((tmp / "claude.log").read_text().splitlines())
    tg.tap(tg.sent_id(q), tg.buttons(q)[0][0]["callback_data"])
    step()
    assert tools.orders == [("tea", 2)]
    assert tg.texts()[-1] == "Ordered 2 tea."
    assert len((tmp / "claude.log").read_text().splitlines()) == runs
    assert tg.markups[-1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "✓ Yes"
    # A second tap on the same button runs nothing again.
    tg.tap(tg.sent_id(q), tg.buttons(q)[0][0]["callback_data"])
    step()
    assert tools.orders == [("tea", 2)]
    assert tg.tap_answers[-1].get("show_alert") is True


def test_a_tap_on_no_drops_it(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "more of that", "calls": [{"tool": "order", "args": {"item": "tea",
                                                                            "count": 2}}],
              "say": "Sure."})
    tg.push("order 2 more of that")
    step()
    q = "Just to be sure: order 2 tea? Say yes and I'll do it."
    tg.tap(tg.sent_id(q), tg.buttons(q)[0][1]["callback_data"])
    step()
    assert tools.orders == [] and tg.texts()[-1] == "OK, I won't."
    assert tools.pending_action.open is False


def test_a_tap_from_someone_else_or_with_a_wrong_nonce_does_nothing(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "more of that", "calls": [{"tool": "order", "args": {"item": "tea",
                                                                            "count": 2}}],
              "say": "Sure."})
    tg.push("order 2 more of that")
    step()
    q = "Just to be sure: order 2 tea? Say yes and I'll do it."
    tg.tap(tg.sent_id(q), tg.buttons(q)[0][0]["callback_data"], from_id="999")
    step()
    tg.tap(tg.sent_id(q), "tg:deadbeef:y")
    step()
    assert tools.orders == [] and tools.pending_action.open is True


def test_the_apps_own_buttons_go_to_on_tap(world):
    tg, chat, tools, set_plan, step, _ = world
    tg.push("hi")
    step()
    tg.tap(tg.sent_id("Hello."), "app:hello")
    step()
    assert tg.tap_answers[-1]["text"] == "hi!"


def test_forwarded_stale_and_non_text_messages_get_fixed_answers(world):
    tg, chat, tools, set_plan, step, tmp = world
    tg.push("do it", forward_origin={"type": "user"})
    tg.push("old one", date=time.time() - 3600)
    tg.push(None, photo=[{"file_id": "x"}])
    tg.push("hi", chat_id="555")                            # a stranger: no answer at all
    step()
    assert tg.texts() == [chat.cfg.lines.forwarded, chat.cfg.lines.not_text,
                          chat.cfg.lines.stale]
    assert not (tmp / "claude.log").exists()


def test_a_tools_proof_failure_drops_the_answer(world):
    tg, chat, tools, set_plan, step, _ = world
    set_plan({"match": "hi", "extra_tools": ["Bash"], "say": "I ran Bash."})
    tg.push("hi")
    step()
    assert tg.texts() == [chat.cfg.lines.no_tools]


def test_the_offset_is_saved_before_the_turn(world):
    tg, chat, tools, set_plan, step, _ = world
    uid = tg.push("hi")
    step()
    assert int(chat.memory.kv_get("telegram_offset")) == uid + 1


def test_ask_runs_one_turn_in_a_terminal(tmp_path, monkeypatch):
    monkeypatch.delenv("FAKE_CHAT_PLAN", raising=False)
    cfg = Config(name="shop", token="x", owner_chats=["1"], state_dir=tmp_path,
                 claude_bin=FAKE_CLAUDE)
    chat = Chat(cfg, Shop(), telegram=None, log=lambda _: None)
    try:
        assert chat.ask("hi") == ["Hello."]
    finally:
        chat.close()


def test_the_system_prompt_layers_voice_memory_and_persona():
    p = Config(name="shop", token="x", owner_chats=["1"], state_dir="/tmp",
               persona="## Shop\n\nYou run a tea shop.").system_prompt()
    assert p.startswith("You are shop. You text with your owner")
    assert "## Memory" in p and p.rstrip().endswith("You run a tea shop.")
