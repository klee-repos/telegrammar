"""Test helpers for apps built on telegrammar: a fake Bot API, a fake `claude` and a fake
reader of the owner's words.

    from telegrammar.testing import FakeTelegram, FakeReader, FAKE_CLAUDE
"""
import os
import stat
from pathlib import Path

from .faketelegram import CHAT, TOKEN, FakeTelegram
from .reader import FakeReader

FAKE_CLAUDE = str(Path(__file__).with_name("fake_claude.py"))
_mode = os.stat(FAKE_CLAUDE).st_mode
if not _mode & stat.S_IXUSR:
    try:
        os.chmod(FAKE_CLAUDE, _mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass

__all__ = ["FakeTelegram", "FakeReader", "FAKE_CLAUDE", "CHAT", "TOKEN"]
