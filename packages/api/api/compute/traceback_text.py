"""Keep an error's tracebacks as text, so that holding the error holds no frames."""

from __future__ import annotations

import traceback

_NOTE_HEADING = "Raised at (most recent call last):\n"


def keep_tracebacks_as_text(error: BaseException) -> None:
    """Replace the live traceback of ``error``, and of each error it chains, with a note.

    A traceback holds its frames, each frame holds its callers, and all of them
    hold their locals. Formatting the error prints the note. An error that
    already has the note keeps that one: what raised it first is its origin.
    """
    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        link = pending.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        pending += (link.__cause__, link.__context__)
        if link.__traceback__ is None:
            continue
        if not any(note.startswith(_NOTE_HEADING) for note in getattr(link, "__notes__", ())):
            link.add_note(_NOTE_HEADING + "".join(traceback.format_tb(link.__traceback__)))
        link.with_traceback(None)
