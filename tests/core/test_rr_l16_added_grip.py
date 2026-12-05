"""Adding a grip to a settled async tap destination (AsyncTap half of GRIP-7).

Lane L16 needs this before GRIP-3: once fetches run on the engine loop, a
fetch can settle between two ``query()`` calls on the same context, and the
second query must not restart the request.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from grip_core.core.async_tap import AsyncTapParams, create_async_tap
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.grok import Grok


async def _until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.005)


def test_querying_another_grip_of_a_settled_destination_does_not_refetch() -> None:
    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        extra = registry.add("Extra", 0)
        state_grip = registry.add("State", value_type=object)
        grok = Grok(registry)

        fetches = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal fetches
            fetches += 1
            await asyncio.sleep(0)
            return {out: 100 + fetches, extra: 200 + fetches}

        tap = create_async_tap(provides=[out, extra], state_grip=state_grip, fetcher=fetcher)
        grok.main_home_context.register_tap(tap)
        ctx = grok.main_presentation_context.create_child()

        out_drip = grok.query(out, ctx)
        await _until(lambda: out_drip.get() == 101)

        seen: list[Any] = []
        out_drip.subscribe_priority(seen.append)

        state_drip = grok.query(state_grip, ctx)
        extra_drip = grok.query(extra, ctx)
        await asyncio.sleep(0.05)

        assert fetches == 1
        assert out_drip.get() == 101
        assert extra_drip.get() == 201
        assert state_drip.get().state.type == "success"
        assert seen == [101]
        grok.close()

    asyncio.run(scenario())
