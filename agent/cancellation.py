"""Cooperative cancellation for one chat request, scoped to its worker thread.

A stopped request cannot silently continue to SQL execution or chat-history
writes. Ollama generation is streamed so its HTTP response can close early.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event
from typing import Iterator


class CancelledGeneration(Exception):
    """The user stopped this request; do not save a generated answer."""


_current_cancel: ContextVar[Event | None] = ContextVar("atlas_cancel", default=None)


@contextmanager
def cancellation_scope(event: Event) -> Iterator[None]:
    token = _current_cancel.set(event)
    try:
        yield
    finally:
        _current_cancel.reset(token)


def get_cancel_event() -> Event | None:
    return _current_cancel.get()


def check_cancelled() -> None:
    event = _current_cancel.get()
    if event is not None and event.is_set():
        raise CancelledGeneration("Generation stopped by the user.")
