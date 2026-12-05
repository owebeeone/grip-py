"""Regression tests for async tap fetch lifecycle (release readiness lane L16)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from grip_core.core.async_tap import (
    AsyncRequestState,
    AsyncTapController,
    AsyncTapParams,
    create_async_tap,
)
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.grok import Grok


async def _until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.005)


def test_aborted_fetch_is_not_reported_as_success() -> None:
    """GRIP-6: a cancelled fetch must not run the success completion."""

    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        state_grip = registry.add("State", value_type=object)
        controller_grip = registry.add("Controller", value_type=object)
        grok = Grok(registry)

        started = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal started
            started += 1
            await asyncio.sleep(10)
            return {out: 99}

        tap = create_async_tap(
            provides=[out],
            state_grip=state_grip,
            controller_grip=controller_grip,
            fetcher=fetcher,
        )
        grok.main_home_context.register_tap(tap)
        ctx = grok.main_presentation_context.create_child()
        drip = grok.query(out, ctx)
        controller_drip = grok.query(controller_grip, ctx)

        await _until(lambda: started == 1 and controller_drip.get() is not None)
        controller: AsyncTapController = controller_drip.get()
        controller.abort()
        await asyncio.sleep(0.05)

        request_state: AsyncRequestState = tap.get_request_state(ctx)
        assert request_state.state.type != "success"
        assert request_state.state.retrieved_at is None
        assert drip.get() == 0
        assert started == 1
        grok.close()

    asyncio.run(scenario())


def test_retry_during_fetch_starts_a_new_fetch() -> None:
    """GRIP-6: retry() must not join the in-flight task it just cancelled."""

    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        controller_grip = registry.add("Controller", value_type=object)
        grok = Grok(registry)

        started = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal started
            started += 1
            if started == 1:
                await asyncio.sleep(10)
                return {out: 1}
            await asyncio.sleep(0.01)
            return {out: 42}

        tap = create_async_tap(
            provides=[out],
            controller_grip=controller_grip,
            fetcher=fetcher,
        )
        grok.main_home_context.register_tap(tap)
        ctx = grok.main_presentation_context.create_child()
        drip = grok.query(out, ctx)
        controller_drip = grok.query(controller_grip, ctx)

        await _until(lambda: started == 1 and controller_drip.get() is not None)
        controller_drip.get().retry()

        await _until(lambda: drip.get() == 42)
        assert started == 2
        assert tap.get_request_state(ctx).state.type == "success"
        grok.close()

    asyncio.run(scenario())
