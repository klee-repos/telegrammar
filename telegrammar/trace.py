"""Where telegrammar's records go.

Every step of a turn emits one structured record (`emit`): the prompt, each tool call, each
send, each reaction. By default they go to the standard `logging` module, as JSON, under the
logger "telegrammar". An app that has its own trace log calls `set_sink(fn)` once at start;
`fn(kind, severity, fields)` then gets every record instead.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from typing import Any, Callable, Iterator

Sink = Callable[[str, str, dict[str, Any]], None]
# span(kind, severity, new_trace, fields) -> a context manager that yields the record dict.
SpanFactory = Callable[[str, str, bool, dict[str, Any]], Any]

_log = logging.getLogger("telegrammar")
LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "NOTICE": logging.INFO,
          "WARNING": logging.WARNING, "ERROR": logging.ERROR}


def _default(kind: str, severity: str, fields: dict[str, Any]) -> None:
    if _log.isEnabledFor(LEVELS.get(severity, logging.INFO)):
        _log.log(LEVELS.get(severity, logging.INFO), "%s %s", kind,
                 json.dumps(fields, default=str)[:8000])


_sink: Sink = _default
_span: SpanFactory | None = None


def set_sink(fn: Sink | None, span: SpanFactory | None = None) -> None:
    """Send every record to `fn`; None restores the logging default. `span`: the app's own
    span factory, for a trace log that groups the records of one turn (`new_trace`)."""
    global _sink, _span
    _sink = fn or _default
    _span = span


def emit(kind: str, severity: str = "INFO", **fields: Any) -> None:
    """One record. It never raises: a trace must never cost a message."""
    try:
        _sink(kind, severity, fields)
    except Exception:  # noqa: BLE001
        pass


def span(kind: str, severity: str = "INFO", new_trace: bool = False,
         **fields: Any) -> Any:
    """A record for a block of work: the caller adds fields to the dict it gets; the record
    goes out when the block ends, with its duration and any error. `new_trace`: this block
    starts a new trace (one turn, one tap) in an app's span factory."""
    if _span is not None:
        return _span(kind, severity, new_trace, dict(fields))
    return _default_span(kind, severity, **fields)


@contextlib.contextmanager
def _default_span(kind: str, severity: str = "INFO", **fields: Any) -> Iterator[dict[str, Any]]:
    rec: dict[str, Any] = dict(fields)
    started = time.monotonic()
    try:
        yield rec
    except BaseException as exc:
        rec["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        rec["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
        emit(kind, "WARNING" if "error" in rec else severity, **rec)
