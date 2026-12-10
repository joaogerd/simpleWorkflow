from __future__ import annotations

import signal
import time

import pytest

from simpleworkflow.termination import (
    TerminationRequest,
    interruptible_sleep,
    worker_termination,
)


def test_poll_wait_observes_termination_without_full_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = TerminationRequest()
    sleeps: list[float] = []

    def interrupt(seconds: float) -> None:
        sleeps.append(seconds)
        request.signum = signal.SIGTERM

    monkeypatch.setattr(time, "sleep", interrupt)
    with worker_termination(request), pytest.raises(KeyboardInterrupt):
        interruptible_sleep(300)
    assert sleeps and max(sleeps) <= 0.1
