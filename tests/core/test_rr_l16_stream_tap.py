"""Stream tap scheduling from threads other than the engine loop (GRIP-5)."""

from __future__ import annotations

import asyncio
import threading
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


def _run_stream_scenario() -> dict[str, Any]:
    registry = GripRegistry()
    out = registry.add("Out", "")
    grok = Grok(registry)
    seen: dict[str, Any] = {"cancelled": False}

    async def events(_: AsyncStreamTapParams, cancel_event: asyncio.Event) -> AsyncIterator[str]:
        seen["loop"] = asyncio.get_running_loop()
        try:
            yield "opened"
            await cancel_event.wait()
        finally:
            seen["cancelled"] = True

    tap = create_async_stream_multi_tap(
        provides=[out],
        request_key_of=lambda _params: "shared",
        subscribe=events,
        map_event=lambda _params, event: {out: event},
        cleanup_delay_ms=0,
    )
    grok.main_home_context.register_tap(tap)
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(out, ctx)
    unsubscribe = drip.subscribe_priority(lambda _value: None)

    _until_sync(lambda: drip.get() == "opened")
    unsubscribe()
    _until_sync(lambda: seen["cancelled"])
    seen["engine_loop"] = grok.get_async_loop()
    grok.close()
    return seen


def test_stream_opens_for_a_synchronous_caller_under_loop_debug() -> None:
    """With asyncio debug on, scheduling from a foreign thread raises."""
    registry = GripRegistry()
    engine_loop = Grok(registry).get_async_loop()
    was_debug = engine_loop.get_debug()
    engine_loop.call_soon_threadsafe(engine_loop.set_debug, True)
    try:
        _until_sync(engine_loop.get_debug)
        seen = _run_stream_scenario()
    finally:
        engine_loop.call_soon_threadsafe(engine_loop.set_debug, was_debug)
    assert seen["loop"] is seen["engine_loop"]


def test_stream_opens_on_engine_loop_for_a_foreign_thread_caller() -> None:
    errors: list[BaseException] = []
    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result.update(_run_stream_scenario())
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    if errors:
        raise errors[0]
    assert result["loop"] is result["engine_loop"]


def test_stream_runs_on_engine_loop_inside_asyncio_run() -> None:
    async def scenario() -> dict[str, Any]:
        return await asyncio.to_thread(_run_stream_scenario)

    seen = asyncio.run(scenario())
    assert seen["loop"] is seen["engine_loop"]
