"""A settled error's tracebacks are text notes, one for each error in its chain."""

from __future__ import annotations

import traceback

from api.compute.traceback_text import keep_tracebacks_as_text


def _write_row() -> None:
    raise OSError("disk full")


def _save_row() -> None:
    try:
        _write_row()
    except OSError as exc:
        raise RuntimeError("row not saved") from exc


def _raised_by(raising) -> Exception:
    try:
        raising()
    except Exception as exc:
        return exc
    raise AssertionError("expected a raise")


def test_every_error_in_the_chain_swaps_its_traceback_for_a_note():
    error = _raised_by(_save_row)

    keep_tracebacks_as_text(error)

    assert error.__traceback__ is None
    assert error.__cause__ is not None
    assert error.__cause__.__traceback__ is None
    printed = "".join(traceback.format_exception(error))
    assert "in _save_row" in printed
    assert "in _write_row" in printed
    assert str(error) == "row not saved"


def test_an_error_raised_again_keeps_the_note_of_its_first_raise():
    error = _raised_by(_write_row)
    keep_tracebacks_as_text(error)
    notes = list(error.__notes__)

    def raise_again() -> None:
        raise error

    _raised_by(raise_again)
    keep_tracebacks_as_text(error)

    assert error.__traceback__ is None
    assert error.__notes__ == notes


def test_an_error_that_was_never_raised_gets_no_note():
    error = RuntimeError("aborted")

    keep_tracebacks_as_text(error)

    assert not hasattr(error, "__notes__")


def test_errors_that_name_each_other_are_each_visited_once():
    first, second = _raised_by(_write_row), _raised_by(_write_row)
    first.__cause__, second.__cause__ = second, first

    keep_tracebacks_as_text(first)

    assert first.__traceback__ is None
    assert second.__traceback__ is None
