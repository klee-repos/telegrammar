"""telegrammar: a Telegram chat agent that texts like a person.

    from telegrammar import Chat, Config, Toolbox, tool, Unnamed

    class Tools(Toolbox):
        @tool("How many widgets are in stock.")
        def stock(self) -> dict:
            return {"widgets": 12}

    Chat(Config(name="shop", token=..., owner_chats=["123"], state_dir="state"),
         Tools()).serve()
"""

__version__ = "0.3.0"

from .chat import Chat, Config, Incoming, Lines, Tap  # noqa: E402
from .memory import Memory, Recorder  # noqa: E402
from .reading import Question, Reader  # noqa: E402
from .runtime import AgentError, ClaudeCLI, TurnResult  # noqa: E402
from .telegram import Telegram, TelegramError  # noqa: E402
from .tools import Message, NextTurn, Refuse, Toolbox, Unnamed, command, tool  # noqa: E402

__all__ = ["Chat", "Config", "Incoming", "Lines", "Tap", "Memory", "Recorder", "AgentError",
           "ClaudeCLI", "TurnResult", "Telegram", "TelegramError", "Message", "NextTurn",
           "Refuse", "Toolbox", "Unnamed", "command", "tool", "Question", "Reader"]
