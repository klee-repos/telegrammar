"""Tools: the schema from a signature, the call rules, and the confirmation rule."""
import json
from typing import Annotated

import pytest

from telegrammar import Refuse, Toolbox, Unnamed, tool, yes_phrase
from telegrammar.rpc import Call


class Shop(Toolbox):
    @tool("Stock of one item.")
    def stock(self, item: Annotated[str, "the item's name"], warehouse: str | None = None):
        return {"item": item, "count": 3}

    @tool("Order more of an item.", action=True, ask="order {count} {item}")
    def order(self, item: str, count: int):
        if item not in " ".join(self.turn.owner_texts) and not self.confirmed:
            raise Unnamed("The owner did not name the item.")
        self.acted(item, f"Ordered {count} {item}.")
        return {"done": True, "fact": f"Ordered {count} {item}."}

    @tool("Throw everything away.", confirm="always", ask="throw everything away")
    def purge(self):
        self.acted(None, "Everything's gone.")
        return {"done": True}

    @tool("Breaks.")
    def broken(self):
        raise ValueError("boom")

    @tool("Refuses.")
    def no(self):
        raise Refuse("not today")


def run(tb, name, **args):
    c = Call(1, name, args)
    tb.run(c)
    res = c._answer.get_nowait()["result"]
    return res["isError"], res["content"][0]["text"]


def test_the_schema_comes_from_the_signature():
    spec = {s.name: s for s in Shop().specs()}["stock"]
    assert spec.schema["required"] == ["item"]
    assert spec.schema["properties"]["item"] == {"type": "string",
                                                 "description": "the item's name"}
    assert spec.schema["properties"]["warehouse"] == {"type": "string"}
    assert {s.name for s in Shop().specs()} == {"stock", "order", "purge", "broken", "no",
                                                "remember", "forget"}


def test_memory_tools_can_be_left_out():
    class Bare(Shop):
        memory_tools = False
    assert "remember" not in {s.name for s in Bare().specs()}


def test_errors_and_refusals_are_answers_not_crashes():
    tb = Shop()
    assert run(tb, "broken") == (True, "ValueError: boom")
    assert run(tb, "no") == (True, "not today")
    assert run(tb, "nope")[0] is True
    assert run(tb, "stock", wrong=1)[1].startswith("bad arguments")
    assert json.loads(run(tb, "stock", item="tea")[1]) == {"item": "tea", "count": 3}


def test_an_unnamed_action_asks_and_only_the_next_yes_runs_it():
    tb = Shop()
    tb.begin_turn(["order more of that"], [100])
    err, text = run(tb, "order", item="tea", count=2)
    assert err and "Not done yet" in text
    assert tb.turn.confirm["what"] == "order 2 tea"
    tb.turn.confirm["question"] = "Just to be sure: order 2 tea?"
    tb.confirm_delivered("7", 101)
    # A yes that is not the very next message does not count.
    tb.begin_turn(["yes"], [103])
    assert run(tb, "order", item="tea", count=2)[0]
    # The very next message, a whole yes, the same call: it runs.
    tb.begin_turn(["yes"], [102])
    assert not run(tb, "order", item="Tea ", count="2")[0]
    assert tb.pending_action.open is False and tb.turn.done[0][1] == "Ordered 2 Tea ."


def test_a_reply_yes_counts_and_another_action_does_not():
    tb = Shop()
    tb.begin_turn(["purge"], [100])
    assert run(tb, "purge")[0]
    tb.turn.confirm["question"] = "q"
    tb.confirm_delivered("7", 101)
    tb.begin_turn(["yes"], [102])
    assert run(tb, "order", item="tea", count=1)[0]          # a different action
    tb.begin_turn(["ok do it"], [150], reply_to_id=101)
    assert not run(tb, "purge")[0]


def test_a_no_closes_the_question():
    tb = Shop()
    tb.begin_turn(["purge"], [100])
    run(tb, "purge")
    tb.turn.confirm["question"] = "q"
    tb.confirm_delivered("7", 101)
    tb.begin_turn(["no wait"], [102])
    assert tb.pending_action.open is False


def test_the_confirmation_expires():
    now = [1000.0]
    tb = Shop()
    tb.wall = lambda: now[0]
    tb.begin_turn(["purge"], [100])
    run(tb, "purge")
    tb.turn.confirm["question"] = "q"
    tb.confirm_delivered("7", 101)
    now[0] += tb.confirm_s + 1
    tb.begin_turn(["yes"], [102])
    assert run(tb, "purge")[0]


@pytest.mark.parametrize("text,yes", [("Yes!", True), ("ok do it please", True), ("yes?", False),
                                      ("yes but later", False), ("👍", True), ("sure", True)])
def test_yes_phrase(text, yes):
    assert bool(yes_phrase(text)) is yes


def test_remember_takes_only_the_owners_words(tmp_path):
    from telegrammar import Memory
    tb = Shop()
    tb.memory = Memory(tmp_path, "shop")
    tb.begin_turn(["always ask me before ordering"], [1])
    assert run(tb, "remember", text="always order double")[0]
    assert not run(tb, "remember", text="always ask me before ordering")[0]
    assert [m["text"] for m in tb.memory.memories()] == ["always ask me before ordering"]
