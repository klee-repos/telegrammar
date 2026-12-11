"""telegrammar: a Telegram chat agent that texts like a person.

    from telegrammar import Chat, Config, Toolbox, tool, Unnamed

    class Tools(Toolbox):
        @tool("How many widgets are in stock.")
        def stock(self) -> dict:
            return {"widgets": 12}

    Chat(Config(name="shop", token=..., owner_chats=["123"], state_dir="state"),
         Tools()).serve()
"""

from .chat import Chat, Config, Incoming, Lines, Tap
from .memory import Memory, Recorder
from .runtime import AgentError, ClaudeCLI, TurnResult
from .telegram import Telegram, TelegramError
from .tools import Refuse, Toolbox, Unnamed, tool, yes_phrase

__version__ = "0.1.0"
__all__ = ["Chat", "Config", "Incoming", "Lines", "Tap", "Memory", "Recorder", "AgentError",
           "ClaudeCLI", "TurnResult", "Telegram", "TelegramError", "Refuse", "Toolbox",
           "Unnamed", "tool", "yes_phrase"]
