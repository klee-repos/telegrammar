"""A reader for tests: the test says what each owner message means. No words are read.

A table maps a whole owner message (several messages of one turn joined by "\\n") to:

- "yes": a yes to the question the code asked (it says nothing when no question was asked);
- "no": it turns the action down;
- "unread": the reading failed;
- a list of parts of actions: it asks for each action that holds one of them.

A message that is not in the table says nothing ("neither").
"""

from __future__ import annotations

from typing import Any, Mapping

from ..reading import NEITHER, NO, UNREAD, YES, Question


def answer(table: Mapping[str, Any], action: str, message: str, asked: str = "") -> str:
    says = table.get(message)
    if says == "yes":
        return YES if asked else NEITHER
    if says in (NO, UNREAD):
        return says
    if isinstance(says, (list, tuple)):
        return YES if any(part in action for part in says) else NEITHER
    return NEITHER


class FakeReader:
    """`tools.reader = FakeReader({...})`, or `Chat(..., reader=FakeReader({...}))`. Every
    question it got is in `questions`."""

    def __init__(self, table: Mapping[str, Any] | None = None) -> None:
        self.table = dict(table or {})
        self.questions: list[Question] = []

    def __call__(self, q: Question) -> str:
        self.questions.append(q)
        return answer(self.table, q.action, "\n".join(q.message), q.asked)
