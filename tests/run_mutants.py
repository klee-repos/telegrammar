#!/usr/bin/env python3
"""Mutation proofs: each mutant breaks one rule in a copy of the package; the named tests must
then fail. A mutant whose target text is missing stops with "mutant target missing", so a
refactor can never turn a proof into a silent pass.

    python3 tests/run_mutants.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# name: (file, old text, new text, tests that must fail)
MUTANTS = {
    "any-chat": ("chat.py", 'return chat.get("type") == "private" and str(chat.get("id")) in chats',
                 "return True", ["tests/test_v02.py::test_a_stranger_gets_the_line_once"]),
    "forwarded-runs": ("chat.py", 'FORWARD_KEYS = ("forward_origin", "forward_date", "forward_from", '
                       '"forward_from_chat",\n                "forward_sender_name", "via_bot")',
                       "FORWARD_KEYS = ()", ["tests/test_chat.py"]),
    "stale-runs": ("chat.py", "    return age - busy_s > stale_s", "    return False",
                   ["tests/test_chat.py"]),
    "tools-unchecked": ("runtime.py", '    servers = line.get("mcp_servers")\n',
                        '    return None\n    servers = line.get("mcp_servers")\n',
                        ["tests/test_runtime.py"]),
    "child-full-env": ("runtime.py", "    return {k: v for k, v in os.environ.items() if not any(k.startswith(p) for p in drop)}",
                       "    return dict(os.environ)", ["tests/test_runtime.py"]),
    "stop-word-ignored": ("chat.py", 'return c is not None and "/" + c[0] in self.cfg.stop_words',
                          "return False",
                          ["tests/test_v02.py::test_stop_during_a_turn_with_reactions_off"]),
    "redelivery-runs": ("chat.py", "                    if row is None:\n                        continue      # stored before",
                        "                    if False:\n                        continue      # stored before",
                        ["tests/test_v02.py::test_at_least_once_drops_a_redelivered_update"]),
    "tap-never-stale": ("chat.py", "stale = prev is None or now - prev > self.cfg.tap_stale_s",
                        "stale = False",
                        ["tests/test_v02.py::test_the_first_tap_with_no_saved_poll_is_stale",
                         "tests/test_v02.py::test_a_saved_old_poll_time_makes_a_yes_tap_stale"]),
    "turn-during-tap": ("chat.py", "            while self._side_n > 0:\n                self._side_cv.wait(1.0)",
                        "            pass",
                        ["tests/test_v02.py::test_a_slow_tap_runs_once_and_the_next_turn_waits"]),
    "sigterm-says-line": ("chat.py", "                    self._replay = True\n                    parts = []",
                          "                    parts = [self.cfg.lines.stopped_nothing]",
                          ["tests/test_v02.py::test_sigterm_before_any_tool_replays_and_says_nothing"]),
    "dispatched-reruns": ("chat.py", "            self.memory.intake_set([r[\"id\"]], \"queued\")\n        for r in self.memory.intake_rows(\"received\"):",
                          "            self.memory.intake_set([r[\"id\"]], \"received\")\n        for r in self.memory.intake_rows(\"received\"):",
                          ["tests/test_v02.py::test_a_dispatched_row_at_start_runs_once_with_no_second_on_message"]),
}


def run(name: str, file: str, old: str, new: str, tests: list[str]) -> bool:
    with tempfile.TemporaryDirectory(prefix=f"tgm-mutant-{name}-") as tmp:
        ign = shutil.ignore_patterns("__pycache__", ".pytest_cache")
        dst = Path(tmp) / "telegrammar"
        shutil.copytree(ROOT / "telegrammar", dst, ignore=ign)
        shutil.copytree(ROOT / "tests", Path(tmp) / "tests", ignore=ign)
        shutil.copy(ROOT / "pyproject.toml", tmp)
        src = (dst / file).read_text()
        if src.count(old) != 1:
            print(f"FAIL {name}: mutant target missing: telegrammar/{file}")
            return False
        (dst / file).write_text(src.replace(old, new))
        env = {**os.environ, "PYTHONPATH": tmp}
        probe = subprocess.run([sys.executable, "-c", "import telegrammar; print(telegrammar.__file__)"],
                               cwd=tmp, env=env, capture_output=True, text=True).stdout.strip()
        if not probe.startswith(str(Path(tmp).resolve())) and not probe.startswith(tmp):
            print(f"FAIL {name}: the mutant copy is not the one imported ({probe})")
            return False
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                            *tests], cwd=tmp, env=env, capture_output=True, text=True)
        red = r.returncode != 0
        print(f"{'PASS' if red else 'FAIL'} {name}: the tests "
              f"{'fail with the mutant' if red else 'still pass with the mutant'}")
        return red


def main() -> int:
    ok = True
    for name, (file, old, new, tests) in MUTANTS.items():
        ok = run(name, file, old, new, tests) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
