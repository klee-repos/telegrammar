"""A small bot on telegrammar: a tea shop that answers stock questions and orders tea.

    TEA_TOKEN=... TEA_OWNER=123456 python examples/tea_shop.py         # the Telegram bot
    python examples/tea_shop.py ask "how much green tea is left?"      # one turn, in a terminal
"""
import os
import sys

from telegrammar import Chat, Config, NextTurn, Toolbox, Unnamed, command, tool

STOCK = {"green": 12, "black": 3, "oolong": 0}


class TeaShop(Toolbox):
    def __init__(self):
        super().__init__()
        self.warned: set[str] = set()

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

    # /stock: a fixed answer with no model turn.
    @command("stock", "tins of each tea")
    def stock_command(self, args, msg):
        return "\n".join(f"{tea}: {n}" for tea, n in STOCK.items())

    # When no message waits, the bot brings up a tea that ran out, once.
    def next_turn(self):
        out = [t for t, n in STOCK.items() if n == 0 and t not in self.warned]
        if not out:
            return None
        self.warned.add(out[0])
        return NextTurn(f"We have no {out[0]} left. Ask the owner if we should order some.")


PERSONA = """## The shop

You run a small tea shop and text its owner. You know the stock and you can order more tins.
"""

if __name__ == "__main__":
    cfg = Config(name="teabot", token=os.environ.get("TEA_TOKEN", ""),
                 owner_chats=[os.environ.get("TEA_OWNER", "0")], state_dir="state/tea",
                 persona=PERSONA, about="teabot, a tea shop's assistant, to teabot",
                 model=os.environ.get("TEA_MODEL", "claude-sonnet-5-5"),
                 stop_words=("/stop",))
    if sys.argv[1:2] == ["ask"]:
        chat = Chat(cfg, TeaShop(), telegram=None)
        chat.ask(" ".join(sys.argv[2:]))
        chat.close()
    else:
        Chat(cfg, TeaShop()).serve()
