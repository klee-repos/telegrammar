#!/usr/bin/env python3
"""Mutation proofs: each mutant breaks one rule in a copy of the package; the named tests must
then fail. A mutant whose target text is missing stops with "mutant target missing". First,
the named tests run once without a mutant and must pass. A mutant run counts only when pytest
exits 1 (tests failed); exit 2, 4 or 5 is a FAIL.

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
    "zero-row-drops-history": ("chat.py", "                    first_id = (rid or None) if first_id is None else first_id",
                               "                    first_id = rid if first_id is None else first_id",
                               ["tests/test_v02.py::test_a_text_the_poll_could_not_store_keeps_the_history"]),
    "error-result-lost": ("runtime.py", "        if result is not None:\n            rec[\"output\"] = result\n",
                          "        if False:\n            rec[\"output\"] = result\n",
                          ["tests/test_v02.py::test_an_error_result_before_exit_1_keeps_its_text"]),
    "token-exit-1": ("chat.py", "                raise SystemExit(2) from None",
                     "                raise SystemExit(why) from None",
                     ["tests/test_v02.py::test_a_refused_token_logs_once_and_exits_2",
                      "tests/test_v02.py::test_a_bad_token_stops_with_a_clear_line"]),
    "failed-peek-refreshes": ("chat.py", "        if not self._peek_failed:\n            self._last_poll = self.wall()",
                              "        if True:\n            self._last_poll = self.wall()",
                              ["tests/test_v02.py::test_a_peek_that_fails_in_a_turn_keeps_the_last_good_poll"]),
    "handled-save-unguarded": ("chat.py", "                except Exception as exc:  # noqa: BLE001  the set in memory still holds them",
                               "                except ZeroDivisionError as exc:  # noqa: BLE001  the set in memory still holds them",
                               ["tests/test_v02.py::test_a_handled_ids_save_that_fails_does_not_stop_the_chat"]),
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
    # Both guards against a re-delivery go: the one in sort() and the one after intake_add.
    "redelivery-runs": ("chat.py", ("                    if row is None:\n                        continue      # stored before",
                                    "                    self.memory.intake_seen(cid, mid):"),
                        ("                    if False:\n                        continue      # stored before",
                         "                    False:"),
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
    "sigterm-acted-replays": ("chat.py", 'elif exc.kind == "stopped" and not acted and \\\n',
                              'elif exc.kind == "stopped" and \\\n',
                              ["tests/test_v02.py::test_sigterm_after_a_tool_sends_cut_off_and_does_not_replay"]),
    "stop-keeps-question": ("chat.py", "                    if pa is not None and pa.open:\n                        # The 0.1 rule",
                            "                    if False:\n                        # The 0.1 rule",
                            ["tests/test_v02.py::test_stop_closes_an_open_question"]),
    "no-stop-late": ("chat.py", "            if late_stop and not failed:\n", "            if False:\n",
                     ["tests/test_v02.py::test_stop_after_the_runtime_returns_says_stop_late"]),
    "peek-taps-always-stale": ("chat.py", "stale = self._good_poll()\n            for u in ups:",
                               "stale = True\n            for u in ups:",
                               ["tests/test_v02.py::test_a_tap_deep_in_a_long_turn_is_fresh"]),
    "late-peek-runs-tap": ("chat.py", "                            if not (self._running and self._turn_no == turn_no) or \\\n                                    uid in self._peeked",
                           "                            if False or \\\n                                    uid in self._peeked",
                           ["tests/test_v02.py::test_a_late_peek_does_not_run_a_tap_twice"]),
    "bring-up-not-busy": ("chat.py", "            ran = self._bring_up()", "            self._bring_up()",
                          ["tests/test_v02.py::test_a_bring_up_turn_counts_as_busy"]),
    "expired-reaches-on-message": ("chat.py", "                if r[\"time_ms\"] < cutoff:\n                    trace.emit(\"chat.intake_expired\"",
                                   "                if False:\n                    trace.emit(\"chat.intake_expired\"",
                                   ["tests/test_v02.py::test_an_expired_received_row_never_reaches_on_message"]),
    "answer-not-read": ("tools.py", "        return (next_one or reply) and self.read_answer(pa) == YES",
                        "        return next_one or reply",
                        ["tests/test_reading.py::test_anything_but_a_yes_runs_nothing"]),
    "yes-anywhere": ("tools.py", "        return (next_one or reply) and self.read_answer(pa) == YES",
                     "        return self.read_answer(pa) == YES",
                     ["tests/test_reading.py::test_a_yes_out_of_place_is_not_read_for_the_question"]),
    "no-keeps-open": ("tools.py", "self.read_answer(pa) == NO:\n            pa.open = False",
                      "self.read_answer(pa) == NO:\n            pa.open = True",
                      ["tests/test_reading.py::test_a_no_closes_the_question_so_a_later_reply_cannot_confirm_it"]),
    "loose-verdict": ("reading.py", "    return word if word in (YES, NO, NEITHER) else UNREAD",
                      "    return YES if YES in word else word",
                      ["tests/test_reading.py::test_only_the_three_words_count"]),
    "reader-with-tools": ("reading.py", '               "--tools", "", "--strict-mcp-config"',
                          '               "--tools", "default", "--strict-mcp-config"',
                          ["tests/test_reading.py::test_the_reader_runs_claude_with_no_tools"]),
    "reader-full-env": ("reading.py", "env={**child_env(self.drop_env), **self.extra_env,",
                        "env={**child_env(()), **self.extra_env,",
                        ["tests/test_reading.py::test_the_reader_gets_no_secret_of_the_app"]),
}


def run(name: str, file: str, old: str, new: str, tests: list[str]) -> bool:
    with tempfile.TemporaryDirectory(prefix=f"tgm-mutant-{name}-") as tmp:
        ign = shutil.ignore_patterns("__pycache__", ".pytest_cache")
        dst = Path(tmp) / "telegrammar"
        shutil.copytree(ROOT / "telegrammar", dst, ignore=ign)
        shutil.copytree(ROOT / "tests", Path(tmp) / "tests", ignore=ign)
        shutil.copy(ROOT / "pyproject.toml", tmp)
        src = (dst / file).read_text()
        olds, news = (old, new) if isinstance(old, tuple) else ((old,), (new,))
        for o, n in zip(olds, news):
            if src.count(o) != 1:
                print(f"FAIL {name}: mutant target missing: telegrammar/{file}")
                return False
            src = src.replace(o, n)
        (dst / file).write_text(src)
        env = {**os.environ, "PYTHONPATH": tmp}
        probe = subprocess.run([sys.executable, "-c", "import telegrammar; print(telegrammar.__file__)"],
                               cwd=tmp, env=env, capture_output=True, text=True).stdout.strip()
        if not probe.startswith(str(Path(tmp).resolve())) and not probe.startswith(tmp):
            print(f"FAIL {name}: the mutant copy is not the one imported ({probe})")
            return False
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                            *tests], cwd=tmp, env=env, capture_output=True, text=True)
        if r.returncode not in (0, 1):
            print(f"FAIL {name}: pytest exit {r.returncode} is not a test failure "
                  f"(4 = unknown test id, 2 = collection error or interrupt, 5 = no tests)")
            return False
        red = r.returncode == 1
        print(f"{'PASS' if red else 'FAIL'} {name}: the tests "
              f"{'fail with the mutant' if red else 'still pass with the mutant'}")
        return red


def main() -> int:
    # Baseline: every named test passes without a mutant, so a red mutant run means the mutant.
    ids = sorted({t for (_f, _o, _n, tests) in MUTANTS.values() for t in tests})
    base = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *ids],
                          cwd=ROOT, capture_output=True, text=True)
    if base.returncode != 0:
        print(f"FAIL baseline: the named tests do not pass without a mutant "
              f"(pytest exit {base.returncode})")
        print(base.stdout[-2000:])
        return 1
    ok = True
    for name, (file, old, new, tests) in MUTANTS.items():
        ok = run(name, file, old, new, tests) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
