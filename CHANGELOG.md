# Changelog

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
- `getMe` at start: a refused token stops with a clear line.

Changed behaviour:

- `after_reply` also runs, with `failed=True`, when a turn raises an unexpected exception. `Toolbox.turn.crashed` is then True.
- `Toolbox.close()` may return texts. The chat sends them before Telegram closes.
- `Chat.notify` and the fixed lines no longer reset the running turn's bubble count.
- `Chat.serve` writes its pid only after it holds the lock.
- `Telegram.peek` returns None when the read fails.

Action for a 0.1 app: none is needed. An app that overrides `close()` and returns a value other than a list of texts must return None.
