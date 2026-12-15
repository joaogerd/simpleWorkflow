"""Cooperative termination for an attached TUI workflow worker."""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator


@dataclass
class TerminationRequest:
    signum: int | None = None


_current: ContextVar[TerminationRequest | None] = ContextVar(
    "termination_request", default=None
)


@contextmanager
def worker_termination(request: TerminationRequest) -> Iterator[None]:
    token = _current.set(request)
    try:
        yield
    finally:
        _current.reset(token)


def current_request() -> TerminationRequest | None:
    return _current.get()


def requested_signal() -> int | None:
    request = current_request()
    return request.signum if request is not None else None


def interruptible_sleep(seconds: float) -> None:
    """Preserve normal polling, but respond promptly to attached termination."""
    if current_request() is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while True:
        if requested_signal() is not None:
            raise KeyboardInterrupt
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))
