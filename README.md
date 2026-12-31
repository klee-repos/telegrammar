<div align="center">

```text
▀█▀ █▀▀ █   █▀▀ █▀▀ █▀█ ▄▀▄ █▄ ▄█ █▄ ▄█ ▄▀▄ █▀█
 █  █▀  █   █▀  █ █ █▀▄ █▀█ █ ▀ █ █ ▀ █ █▀█ █▀▄
 ▀  ▀▀▀ ▀▀▀ ▀▀▀ ▀▀▀ ▀ ▀ ▀ ▀ ▀   ▀ ▀   ▀ ▀ ▀ ▀ ▀
```

<kbd><b>version</b> 0.1.0</kbd> <kbd><b>python</b> &gt;=3.11</kbd>

</div>

**telegrammar** is a Python library that runs a Telegram chat agent, so Claude answers your messages with your tools and texts back like a person.

You write the tools, and telegrammar runs the conversation. It sends short bubbles with a typing pause between them, and it puts an emoji reaction on every message. Before slow work it sends a "one sec, checking" line, and it remembers the last day. An action that changes something waits for your yes, as a tap on a button or a typed answer that a model reads.

## Install

telegrammar needs Python 3.11 or later and `httpx`.

```bash
# Install the library
pip install telegrammar

# Or work on it: clone the repository, then install it with pytest
git clone https://github.com/klee-repos/telegrammar.git
cd telegrammar
pip install -e '.[test]'
```

Each turn runs the `claude` command line. It must be on the PATH and logged in, with `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`. You also need a bot token from @BotFather and your own chat id.

## A first bot

The file `examples/tea_shop.py` is a whole bot. It answers stock questions and orders more tea.

```python
"""A small bot on telegrammar: a tea shop that answers stock questions and orders tea.

    TEA_TOKEN=... TEA_OWNER=123456 python examples/tea_shop.py         # the Telegram bot
    python examples/tea_shop.py ask "how much green tea is left?"      # one turn, in a terminal
"""
import os
import sys

from telegrammar import Chat, Config, Toolbox, Unnamed, tool

STOCK = {"green": 12, "black": 3, "oolong": 0}


class TeaShop(Toolbox):
    def context(self):
        return ["Teas we sell: " + ", ".join(STOCK) + "."]

    @tool("How many tins of each tea are in stock.")
    def stock(self):
        return dict(STOCK)

    @tool("Order more tins of one tea from the supplier.", action=True,
          ask="order {count} tins of {tea}")
    def order(self, tea: str, count: int):
        tea = tea.lower()
        if tea not in STOCK:
            raise Unnamed(f"We don't sell {tea}.")
        # The owner must have asked for it; else code asks "Just to be sure: ...?" with buttons.
        if not self.confirmed and self.read_owner(f"order {count} tins of {tea}") != "yes":
            raise Unnamed("The owner did not ask for this order.")
        STOCK[tea] += int(count)
        fact = f"Ordered {count} tins of {tea}; we'll have {STOCK[tea]}."
        self.acted(tea, fact)
        return {"done": True, "fact": fact}


PERSONA = """## The shop

You run a small tea shop and text its owner. You know the stock and you can order more tins.
"""

if __name__ == "__main__":
    cfg = Config(name="teabot", token=os.environ.get("TEA_TOKEN", ""),
                 owner_chats=[os.environ.get("TEA_OWNER", "0")], state_dir="state/tea",
                 persona=PERSONA, about="teabot, a tea shop's assistant, to teabot",
                 model=os.environ.get("TEA_MODEL", "claude-sonnet-5-5"))
    if sys.argv[1:2] == ["ask"]:
        chat = Chat(cfg, TeaShop(), telegram=None)
        chat.ask(" ".join(sys.argv[2:]))
        chat.close()
    else:
        Chat(cfg, TeaShop()).serve()
```

Try one turn in a terminal first. Nothing goes to Telegram, and the bot prints each bubble on its own line.

```bash
python examples/tea_shop.py ask "how much green tea is left?"
```

When that works, run it as a Telegram bot with your token and your chat id.

```bash
TEA_TOKEN=... TEA_OWNER=123456 python examples/tea_shop.py
```

## Commands, stop and topics of its own

`@command` gives the owner a fixed answer with no model turn. `/help` lists the commands, and `/stop` ends a running turn. The tea shop has both:

```python
@command("stock", "tins of each tea")
def stock_command(self, args, msg):
    return "\n".join(f"{tea}: {n}" for tea, n in STOCK.items())
```

`next_turn` lets the bot start a turn of its own when no message waits:

```python
def next_turn(self):
    out = [t for t, n in STOCK.items() if n == 0 and t not in self.warned]
    if not out:
        return None
    self.warned.add(out[0])
    return NextTurn(f"We have no {out[0]} left. Ask the owner if we should order some.")
```

## When the bot asks first

A tool raises `Unnamed` when the message does not say clearly what to do. Code then asks a question as the last bubble, with Yes and No buttons. In `tests/test_chat.py`, the owner writes "order 2 more of that", and the bot asks:

```text
Just to be sure: order 2 tea? Say yes and I'll do it.
```

A tap on Yes runs the action at once, with no model turn. A tap counts only for that question, from the owner, within 10 minutes. A typed answer also works, but only as the next message with nothing between, or as a reply to the question. The model that chats can never confirm an action by itself.

## Reading your words

telegrammar never matches your words against a list or a pattern, because "don't send it" holds "send it". A second model reads them. It has no tools, and it sees your message, one action that code wrote, and the facts that code passes. It answers `yes`, `no`, `neither` or `unread`. Only `yes` runs anything.

Your tool asks the same way with `self.read_owner(action, facts=...)`. Write the action as one plain sentence, with its numbers, and say when it cannot be undone:

```python
said = self.read_owner("sell all NEAR at the market. This cannot be undone",
                       facts=["Held: NEAR, ZEC."])
```

`Config.reader_model` picks the model. Each reading is one `claude -p` call of about a second. To test your tools, set `tools.reader = FakeReader({"sell it": ["sell all NEAR"]})`, which answers from your table. `python3 tests/eval_reader.py` asks a real model about some 270 typed messages.

## API

| Name | What it does | You change it with |
| --- | --- | --- |
| `Toolbox` | It holds your tools, marked with `@tool`. Its hooks add prompt lines (`context`), bubbles after the reply (`after_reply`), unasked messages (`on_poll`) and your own buttons (`on_tap`). | a subclass |
| `Config` | It holds the name, the token, the owners, the model, the persona, the timings and every fixed text (`Lines`). | its fields |
| `voice.md` | It is the base voice: short bubbles, plain text, the answer first and no filler. | `persona` adds your domain, and `base_voice=False` drops the base voice |
| `Chat` | It polls Telegram and runs each turn, with access checks, reactions, typing, bubbles, confirmations and taps. | `run`, `serve` or `ask` |
| `Memory` | It keeps `chat.db`: the last day of messages, the lasting notes and the Telegram offset. | `Recorder`, so your other processes record what they send |
| `ClaudeCLI` | It runs one fresh `claude -p` per turn, with your tools over MCP. It drops the answer unless exactly your tools loaded. | `runtime=`, which takes any object with the same `turn()` method |
| `Reader` | It asks a model with no tools what your message says about one action. | `Config.reader_model`, or `reader=`, which takes any `(Question) -> str` |
| `telegrammar.testing` | It gives a fake Bot API, a fake `claude` that is a real MCP client, and a `FakeReader`. | your app's tests |

### Hooks

telegrammar handles each owner text in this order: access check, stale check, store (at-least-once only), stop words, `@command`, `on_message`, the reading of an answer to an open question, and then the turn.

| Hook | Where | When it runs | Thread | Return |
| --- | --- | --- | --- | --- |
| `context()` | `Toolbox` | It runs at the start of each turn. | main | lines for the prompt |
| `after_reply(send, failed)` | `Toolbox` | It runs after the reply, and after a failed turn. | main | True when it asked a question |
| `on_poll()` | `Toolbox` | It runs after each poll. | main | texts to send |
| `@command("name", "help")` | `Toolbox` | It runs on `/name args`, before `on_message`. | main, or side worker | a text or None |
| `on_message(msg)` | `Toolbox` | It runs on each owner text, before a turn. | main, or side worker | True to consume the text |
| `on_tap(data, tap)` | `Toolbox` | It runs on a tap on your own button. | main, or side worker | True when handled |
| `next_turn()` | `Toolbox` | It runs when no owner text waits. | main | a `NextTurn`, or None |
| `on_sent`, `on_reaction` | `Toolbox` | They run after each bubble and each reaction. | any | nothing |
| `on_error(exc)` | `Toolbox` | It runs on a failed turn. | main | a text that replaces the fixed line |
| `close()` | `Toolbox` | It runs when the chat stops. | main | texts to send |
| `send(text)` | `Toolbox` | You call it from any hook, on any thread. | any | nothing |
| `set_sink(fn, span=)` | `trace` | You call it once at start. | any | nothing |

"Side worker" applies only with `taps_during_turn=True` or `messages_during_turn=True`. Then your taps and texts run at once while a turn runs, one at a time, and no turn starts until they end.

## Rules it keeps

- A forwarded message never reaches the model.
- Code never decides from a list of words or a pattern what your message means. A model reads it, and anything but a clear yes runs nothing.
- A message that waited while the bot was away does not run, and the bot says so. The limit is 3 minutes (`stale_s`).
- telegrammar saves the Telegram offset before a turn runs. With `intake="at_most_once"` (the default), a crash never runs a message twice. With `intake="at_least_once"`, telegrammar stores each text first, and a crash runs it once more after the restart.
- A tap that waited while the bot was offline is stale (`tap_stale_s`). The Yes button asks the owner to tap again.
- When an action ran and the reply does not name it, code sends the fact of the action itself.
- A stop signal lets the running tool finish and send its result first.
- telegrammar removes text that looks like a bot token or a key from every message.

## Tests

```bash
pip install -e '.[test]'
pytest
```

The tests use the fake Bot API and the fake `claude`, so they need no token and no network.
