# telegrammar

A Telegram chat agent that texts like a person. You write the tools; telegrammar runs Claude
with them and handles the conversation: short paced bubbles, an emoji reaction on every
message, a "one sec, checking" before slow work, memory of the last day, and actions that wait
for your yes — typed or tapped.

```python
from telegrammar import Chat, Config, Toolbox, Unnamed, tool

class Shop(Toolbox):
    @tool("How many tins of each tea are in stock.")
    def stock(self):
        return {"green": 12, "black": 3}

    @tool("Order more tins of a tea.", action=True, ask="order {count} tins of {tea}")
    def order(self, tea: str, count: int):
        if tea not in " ".join(self.turn.owner_texts) and not self.confirmed:
            raise Unnamed("The owner did not name the tea.")   # code asks first
        self.acted(tea, f"Ordered {count} tins of {tea}.")
        return {"done": True, "fact": f"Ordered {count} tins of {tea}."}

Chat(Config(name="teabot", token=TOKEN, owner_chats=["123456"], state_dir="state",
            persona="You run a small tea shop."), Shop()).serve()
```

You text "order 5 more of that". The bot answers in its own words, then asks
**"Just to be sure: order 5 tins of black? Say yes and I'll do it."** with Yes and No buttons.
A tap on Yes runs it at once. A typed "yes" works too, but only as the very next message. The
model can never confirm by itself.

See `examples/tea_shop.py` for a whole bot. To try one turn in a terminal:
`python examples/tea_shop.py ask "how much black tea is left?"`.

## What it needs

- Python 3.11+ and `httpx`.
- The `claude` command line on the PATH, logged in (`CLAUDE_CODE_OAUTH_TOKEN` or
  `ANTHROPIC_API_KEY`). Each turn runs `claude -p` with built-in tools off and only your tools
  allowed.
- A bot token from @BotFather and your own chat id. Only the chats in `owner_chats` are
  answered.

## How it fits together

| Piece | What it does | You change it with |
| --- | --- | --- |
| `Toolbox` | Your tools (`@tool`), the prompt lines of each turn (`context`), bubbles after the reply (`after_reply`), unasked messages (`on_poll`), your own buttons (`on_tap`) | a subclass |
| `Config` | Name, token, owners, model, persona, timings, every fixed text (`Lines`) | fields |
| `voice.md` | The base voice: short bubbles, plain text, lead with the answer, no filler | `persona` adds your domain; `base_voice=False` drops it |
| `Chat` | Polling, auth, stale and forwarded messages, reactions, typing, bubbles, confirmations, taps | `run`, `serve`, `ask` |
| `Memory` | `chat.db`: the last day of messages, lasting notes, the offset | `Recorder` lets your other processes record what they send |
| `ClaudeCLI` | One fresh `claude -p` per turn, tools over MCP, proof that exactly your tools loaded | `runtime=` takes any object with the same `turn()` |
| `telegrammar.testing` | A fake Bot API and a fake `claude` that is a real MCP client | your app's tests |

## Rules it keeps

- A forwarded message never reaches the model. A message that waited while the bot was away
  (3 minutes) does not run; the bot says so.
- The Telegram offset is saved before a turn runs, so a crash never runs a message twice.
- The model's answer is dropped unless the run proves that exactly your tools loaded.
- When an action ran and the reply doesn't mention it, code sends the action's fact itself.
- A stop signal lets the running tool finish and send its result first.
- Anything that looks like a bot token or key is scrubbed from every message.

## Tests

```
pip install -e '.[test]'
pytest
```
