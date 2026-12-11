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
        # The owner must name the tea; else code asks "Just to be sure: ...?" with buttons.
        if tea not in " ".join(self.turn.owner_texts).lower() and not self.confirmed:
            raise Unnamed("The owner did not name the tea.")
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
