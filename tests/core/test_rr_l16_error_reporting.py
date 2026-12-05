"""Errors from fetchers, streams and queued tasks are reported (GRIP-13)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from grip_core.core.async_stream_tap import AsyncStreamTapParams, create_async_stream_multi_tap
from grip_core.core.async_tap import AsyncTapParams, create_async_tap
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.grok import Grok
from grip_core.core.task_queue import TaskQueue


def _until_sync(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        time.sleep(0.005)


def _records_with(caplog: pytest.LogCaptureFixture, exc: BaseException) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.exc_info is not None and record.exc_info[1] is exc
    ]


def test_fetcher_error_on_tap_without_state_grip_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = GripRegistry()
    out = registry.add("Out", 0)
    grok = Grok(registry)
    boom = RuntimeError("fetch failed")

    async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
        raise boom

    tap = create_async_tap(provides=[out], fetcher=fetcher)
    grok.main_home_context.register_tap(tap)
    ctx = grok.main_presentation_context.create_child()

    with caplog.at_level(logging.ERROR, logger="grip_core"):
        grok.query(out, ctx)
        _until_sync(lambda: bool(_records_with(caplog, boom)))
    grok.close()


def test_stream_error_without_on_error_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    registry = GripRegistry()
    out = registry.add("Out", "")
    grok = Grok(registry)
    boom = RuntimeError("stream failed")

    async def events(_: AsyncStreamTapParams, __: asyncio.Event) -> AsyncIterator[str]:
        raise boom
        yield ""  # pragma: no cover - makes this an async generator

    tap = create_async_stream_multi_tap(
        provides=[out],
        request_key_of=lambda _params: "shared",
        subscribe=events,
        map_event=lambda _params, event: {out: event},
    )
    grok.main_home_context.register_tap(tap)
    ctx = grok.main_presentation_context.create_child()

    with caplog.at_level(logging.ERROR, logger="grip_core"):
        grok.query(out, ctx)
        _until_sync(lambda: bool(_records_with(caplog, boom)))
    grok.close()


def test_task_queue_error_without_loop_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    queue = TaskQueue(auto_flush=False)
    boom = ValueError("task failed")
    ran: list[str] = []

    def failing() -> None:
        raise boom

    queue.submit(failing)
    queue.submit(lambda: ran.append("next"))
    with caplog.at_level(logging.ERROR, logger="grip_core"):
        queue.flush()

    assert ran == ["next"]
    assert _records_with(caplog, boom)


def test_task_queue_error_on_loop_passes_the_exception_to_the_handler() -> None:
    boom = ValueError("task failed")
    contexts: list[dict[str, Any]] = []

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: contexts.append(context))
        queue = TaskQueue(auto_flush=False, loop=loop)

        def failing() -> None:
            raise boom

        queue.submit(failing)
        queue.flush()

    asyncio.run(scenario())
    assert len(contexts) == 1
    assert contexts[0]["exception"] is boom
