"""The reading of the owner's words: what the model is asked, what its answer may do, and that
anything but a clear yes runs nothing. The model is stood in for; `tests/eval_reader.py` asks a
real one."""
import json
import stat
import sys

import pytest

from telegrammar import Question, Reader, Toolbox, Unnamed, tool
from telegrammar.reading import PROMPT, verdict
from telegrammar.rpc import Call
from telegrammar.testing import FAKE_CLAUDE, FakeReader


class Desk(Toolbox):
    def __init__(self):
        super().__init__()
        self.sold = []

    @tool("Sell.", action=True, ask="sell {coin} at the market")
    def sell(self, coin: str):
        if not self.confirmed and self.read_owner(f"sell {coin} at the market") != "yes":
            raise Unnamed("The owner did not ask to sell.")
        self.sold.append(coin)
        return {"done": True}


def run(tb, coin="NEAR"):
    c = Call(1, "sell", {"coin": coin})
    tb.run(c)
    res = c._answer.get_nowait()["result"]
    return not res["isError"]


def asked(reads, coin="NEAR"):
    """A desk whose question "sell NEAR?" reached the owner as message 101."""
    tb = Desk()
    tb.reader = FakeReader(reads)
    tb.begin_turn(["hmm"], [100])
    assert not run(tb, coin)
    tb.turn.confirm["question"] = f"Just to be sure: sell {coin} at the market?"
    tb.confirm_delivered("7", 101)
    tb.reader.questions.clear()
    return tb


@pytest.mark.parametrize("raw,word", [
    ("yes", "yes"), ("Yes.", "yes"), ("**no**", "no"), (" neither\n", "neither"),
    ("yes, they want it", "unread"), ("probably yes", "unread"), ("", "unread"), (None, "unread"),
])
def test_only_the_three_words_count(raw, word):
    assert verdict(raw) == word


@pytest.mark.parametrize("message", ["don't sell it", "should I sell it?", "banana"])
def test_anything_but_a_yes_runs_nothing(message):
    tb = asked({"don't sell it": "no"})
    tb.begin_turn([message], [102])
    assert not run(tb) and tb.sold == []


def test_the_reader_gets_the_action_the_question_and_the_message():
    tb = asked({"go for it": "yes"})
    tb.begin_turn(["go for it"], [102])
    assert run(tb) and tb.sold == ["NEAR"]
    # One reading for the turn: the check for a no and the check for a yes share it.
    assert tb.reader.questions == [Question(
        "sell NEAR at the market", ("go for it",),
        asked="Just to be sure: sell NEAR at the market?")]
    assert tb.pending_action.open is False


def test_a_no_closes_the_question_so_a_later_reply_cannot_confirm_it():
    tb = asked({"nah leave it": "no", "yes": "yes"})
    tb.begin_turn(["nah leave it"], [102])
    assert tb.pending_action.open is False
    tb.begin_turn(["yes"], [104], reply_to_id=101)
    assert not run(tb)


def test_an_unread_message_runs_nothing_and_leaves_the_question_open():
    tb = asked({"yes": "unread"})
    tb.begin_turn(["yes"], [102])
    assert not run(tb) and tb.pending_action.open is True


def test_a_yes_out_of_place_is_not_read_for_the_question():
    tb = asked({"yes": "yes"})
    tb.begin_turn(["yes"], [105])
    assert not run(tb) and tb.sold == []
    # Only the check for a no (and the tool's own check, with no question) reached the reader.
    assert [q.asked for q in tb.reader.questions] == [
        "Just to be sure: sell NEAR at the market?", ""]


def test_two_messages_are_never_a_yes_to_the_question():
    tb = asked({"yes\nand ETH": ["ETH"]})
    tb.begin_turn(["yes", "and ETH"], [102, 103])
    assert not run(tb)


def test_a_tap_and_a_turn_with_no_owner_text_read_nothing():
    tb = asked({})
    tb.begin_turn([], [], tapped=True)
    assert tb.read_owner("sell NEAR at the market") == "neither"
    c = Call(None, "sell", {"coin": "NEAR"})
    tb.run(c, confirmed=True)
    assert tb.sold == ["NEAR"] and tb.reader.questions == []


def test_a_reply_to_codes_own_question_is_not_shown_as_context():
    tb = asked({})
    tb.begin_turn(["sell it"], [110], replies=["Just to be sure: sell NEAR?", "NEAR is up 4%"],
                  reply_ids=[101, 90])
    assert not run(tb, "ETH")
    assert tb.reader.questions[-1].replied_to == ("NEAR is up 4%",)


def test_with_no_reader_nothing_counts_as_said():
    tb = Desk()
    tb.begin_turn(["sell NEAR"], [1])
    assert tb.read_owner("sell NEAR at the market") == "unread" and not run(tb)


# ---------------------------------------------------------------- the command-line reader
def test_the_reader_runs_claude_with_no_tools():
    cmd = Reader("m", "claude", effort="low").command()
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert cmd[cmd.index("--system-prompt") + 1] == PROMPT
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert cmd[-2:] == ["--effort", "low"]
    assert "--effort" not in Reader("m", effort=None).command()


def test_the_reader_reads_through_the_stand_in(tmp_path, monkeypatch):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"reads": {"dump it": ["sell NEAR"]}}))
    monkeypatch.setenv("FAKE_CHAT_PLAN", str(plan))
    read = Reader(binary=FAKE_CLAUDE)
    assert read(Question("sell NEAR at the market", ("dump it",))) == "yes"
    assert read(Question("sell ETH at the market", ("dump it",))) == "neither"


def stub(tmp_path, body):
    p = tmp_path / "claude"
    p.write_text(f"#!{sys.executable}\nimport os, sys, time, json\nsys.stdin.read()\n{body}\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


@pytest.mark.parametrize("body", [
    "sys.exit(1)",
    "print('not json')",
    "print(json.dumps({'is_error': True, 'result': 'yes'}))",
    "print(json.dumps({'result': 'yes, sell it'}))",
    "time.sleep(20)",
])
def test_a_reader_that_fails_is_unread(tmp_path, body):
    read = Reader(binary=stub(tmp_path, body), timeout_s=3)
    assert read(Question("sell NEAR", ("yes",))) == "unread"


def test_a_missing_binary_is_unread(tmp_path):
    assert Reader(binary=str(tmp_path / "none"))(Question("sell", ("yes",))) == "unread"


def test_the_reader_gets_no_secret_of_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_SECRET", "x")
    body = "print(json.dumps({'result': 'no' if 'DESK_SECRET' in os.environ else 'yes'}))"
    q = Question("sell NEAR", ("sell",))
    assert Reader(binary=stub(tmp_path, body), drop_env=("DESK_",))(q) == "yes"
    assert Reader(binary=stub(tmp_path, body))(q) == "no"


def test_the_chat_sets_the_reader_from_its_config(tmp_path):
    from telegrammar import Chat, Config
    cfg = Config(name="desk", token="t", owner_chats=["1"], state_dir=tmp_path,
                 claude_bin="my-claude", reader_model="m-1", reader_effort=None)
    chat = Chat(cfg, Desk(), telegram=None)
    assert (chat.tools.reader.binary, chat.tools.reader.model,
            chat.tools.reader.drop_env) == ("my-claude", "m-1", ("DESK_", "TELEGRAM"))
    own = FakeReader()
    assert Chat(cfg, Desk(), telegram=None, reader=own).tools.reader is own
