# Changelog

## 0.2.1

- First release on PyPI: `pip install telegrammar`. MIT license, package metadata. The code is the same as 0.2.0.

## 0.2.0

New:

- Slash commands (`@command`), `/help`, and the command menu (`setMyCommands` at start).
- `on_message`, `next_turn`, `on_sent`, `on_reaction`, `on_error` and `Toolbox.send`.
- Stop words (`/stop`): the owner stops a running turn.
- `taps_during_turn` and `messages_during_turn`, on one side worker.
- `intake="at_least_once"`: stored texts are the turn input, and a crash runs a text once more.
- `Tap.stale` and `Tap.from_id`. The last good poll time is kept on disk.
- `offset_load` and `offset_save`, `poll_time_load` and `poll_time_save`.
- `builtin_tools`, `max_turns` (with one retry without the flag on an older `claude`), `child_env`, `react_bin`, `poll_s`, `server_name`, `show_message_ids` and `Lines.not_authorized`.
- `trace.set_sink(fn, span=)`: a span factory gets `new_trace` for each turn and tap.
- `getMe` at start: a refused token (401) logs `chat.token_refused`, prints a clear line and exits with code 2. A systemd unit with `RestartPreventExitStatus=2` then stops, with no restart loop.

Changed behaviour:

- `after_reply` also runs, with `failed=True`, when a turn raises an unexpected exception. `Toolbox.turn.crashed` is then True.
- `Toolbox.close()` may return texts. The chat sends them before Telegram closes.
- `Chat.notify` and the fixed lines no longer reset the running turn's bubble count.
- `Chat.serve` writes its pid only after it holds the lock.
- `Telegram.peek` returns None when the read fails.
- An error result line from `claude` (for example "Not logged in") now names the cause in the error, also when `claude` exits 1 after it.
- A peek that fails during a turn keeps the last good poll time, so a tap read after the turn is stale.
- A failed save or load of the handled ids logs a warning, and the chat goes on.
- When the poll cannot store an owner text, the turn still gets the whole history.
- `Lines.tap_failed` no longer says "nothing changed": a tool can fail after it changed something.

Action for a 0.1 app: none is needed. An app that overrides `close()` and returns a value other than a list of texts must return None.
