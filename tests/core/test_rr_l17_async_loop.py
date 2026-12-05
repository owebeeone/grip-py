"""GRIP-12: the shared loop thread must not report ready before its loop runs."""

from __future__ import annotations

import asyncio
import time

import pytest

from grip_core.core import async_loop
from grip_core.core.async_loop import _AsyncLoopThread


def test_get_loop_returns_a_running_loop_even_when_run_forever_starts_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_new_event_loop = asyncio.new_event_loop

    def slow_start_new_event_loop() -> asyncio.AbstractEventLoop:
        loop = original_new_event_loop()
        original_run_forever = loop.run_forever

        def delayed_run_forever() -> None:
            # Widen the window between loop creation and run_forever(), which
            # `python -X dev` opens naturally.
            time.sleep(0.2)
            original_run_forever()

        loop.run_forever = delayed_run_forever  # type: ignore[method-assign]
        return loop

    monkeypatch.setattr(async_loop.asyncio, "new_event_loop", slow_start_new_event_loop)
    thread = _AsyncLoopThread()
    try:
        loop = thread.get_loop()
        assert loop.is_running()
    finally:
        monkeypatch.undo()
        thread.shutdown(timeout_s=5.0)


def test_get_loop_raises_instead_of_hanging_when_loop_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_new_event_loop() -> asyncio.AbstractEventLoop:
        raise OSError("cannot create loop")

    monkeypatch.setattr(async_loop.asyncio, "new_event_loop", failing_new_event_loop)
    thread = _AsyncLoopThread()
    try:
        with pytest.raises(RuntimeError, match="failed to initialize"):
            thread._ready.wait(timeout=5.0)
            if not thread._ready.is_set():
                pytest.fail("loop thread never signalled readiness")
            thread.get_loop()
    finally:
        monkeypatch.undo()
        thread.shutdown(timeout_s=5.0)
