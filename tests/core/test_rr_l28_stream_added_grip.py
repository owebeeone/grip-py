"""Adding a grip to a stream tap destination (stream tap half of GRIP-7).

A consumer that queries a further grip of an ``AsyncStreamMultiTap`` from a
context that is already a destination gets the cached latest event replayed
for that grip, and no new stream is opened.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from grip_core.core.async_stream_tap import AsyncStreamTapParams, create_async_stream_multi_tap
from grip_core.core.grip import GripRegistry
from grip_core.core.grok import Grok


def _until_sync(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        time.sleep(0.005)


def test_added_grip_gets_the_latest_stream_event_without_a_new_stream() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    status = registry.add("Status", "none")
    grok = Grok(registry)
    opened: list[int] = []

    async def events(_: AsyncStreamTapParams, cancel_event: asyncio.Event) -> AsyncIterator[int]:
        opened.append(1)
        yield 42
        await cancel_event.wait()

    tap = create_async_stream_multi_tap(
        provides=[value, status],
        request_key_of=lambda _params: "shared",
        subscribe=events,
        map_event=lambda _params, event: {value: event, status: "live"},
        cleanup_delay_ms=0,
    )
    grok.main_home_context.register_tap(tap)
    try:
        ctx = grok.main_presentation_context.create_child()
        value_drip = grok.query(value, ctx)
        _until_sync(lambda: value_drip.get() == 42)

        seen: list[Any] = []
        value_drip.subscribe_priority(seen.append)

        status_drip = grok.query(status, ctx)
        assert status_drip.get() == "live"
        time.sleep(0.05)
        assert opened == [1]
        assert value_drip.get() == 42
        assert seen == [42]  # the initial delivery on subscribe, nothing more
    finally:
        grok.close()
