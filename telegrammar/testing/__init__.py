"""Test helpers for apps built on telegrammar: a fake Bot API and a fake `claude`.

    from telegrammar.testing import FakeTelegram, FAKE_CLAUDE
"""
import os
import stat
from pathlib import Path

from .faketelegram import CHAT, TOKEN, FakeTelegram

FAKE_CLAUDE = str(Path(__file__).with_name("fake_claude.py"))
_mode = os.stat(FAKE_CLAUDE).st_mode
if not _mode & stat.S_IXUSR:
    try:
        os.chmod(FAKE_CLAUDE, _mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass

__all__ = ["FakeTelegram", "FAKE_CLAUDE", "CHAT", "TOKEN"]
