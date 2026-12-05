"""GRIP-1: taps are told when a destination leaves, after it has left."""

from __future__ import annotations

import asyncio
import gc
import time
import weakref
from typing import Any

from grip_core.core.async_tap import AsyncTapParams, create_async_tap
from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.function_tap import create_function_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import Grip, GripRegistry


def _wait_until(predicate, timeout: float = 1.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


def test_function_tap_releases_destination_params_after_last_unsubscribe() -> None:
    registry = GripRegistry()
    rid = registry.add("Rid", 0)
    out = registry.add("Out", 0)
    grok = Grok(registry)

    grok.main_home_context.register_tap(create_atom_value_tap(rid, initial=1))
    f_tap = create_function_tap(
        provides=[out], destination_param_grips=[rid], compute=lambda _args: {out: 1}
    )
    grok.main_home_context.register_tap(f_tap)

    child = grok.main_presentation_context.create_child()
    child_id = child.id
    unsubscribe = grok.query(out, child).subscribe(lambda _v: None)
    _wait_until(lambda: child_id in f_tap._destination_param_unsubscribers)

    unsubscribe()
    _wait_until(lambda: not f_tap._producer.get_destinations())
    grok.flush()

    assert child_id not in f_tap._destination_param_unsubscribers
    assert child_id not in f_tap._destination_param_values

    child_ref = weakref.ref(child)
    del child, unsubscribe

    # Cancelled param-subscription tasks finish on the loop thread shortly after.
    def collected() -> bool:
        gc.collect()
        return child_ref() is None

    _wait_until(collected)


def test_disconnect_of_one_grip_keeps_destination_params_for_the_other() -> None:
    registry = GripRegistry()
    rid = registry.add("Rid", 0)
    out1 = registry.add("Out1", 0)
    out2 = registry.add("Out2", 0)
    grok = Grok(registry)

    grok.main_home_context.register_tap(create_atom_value_tap(rid, initial=1))
    f_tap = create_function_tap(
        provides=[out1, out2],
        destination_param_grips=[rid],
        compute=lambda _args: {out1: 1, out2: 2},
    )
    grok.main_home_context.register_tap(f_tap)

    child = grok.main_presentation_context.create_child()
    grok.query(out1, child)
    grok.query(out2, child)
    assert child.id in f_tap._destination_param_unsubscribers

    child.get_context_node().remove_consumer_for_grip(out1)
    grok.flush()
    assert child.id in f_tap._destination_param_unsubscribers

    child.get_context_node().remove_consumer_for_grip(out2)
    grok.flush()
    assert child.id not in f_tap._destination_param_unsubscribers


def test_async_tap_stops_refreshing_after_last_unsubscribe() -> None:
    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        grok = Grok(registry)
        fetches = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal fetches
            fetches += 1
            return {out: fetches}

        tap = create_async_tap(
            provides=[out],
            fetcher=fetcher,
            cache_ttl_ms=100,
            refresh_before_expiry_ms=50,
            cleanup_delay_ms=0,
        )
        grok.main_home_context.register_tap(tap)

        child = grok.main_presentation_context.create_child()
        child_id = child.id
        unsubscribe = grok.query(out, child).subscribe(lambda _v: None)
        await asyncio.sleep(0.2)
        assert fetches >= 1

        unsubscribe()
        await asyncio.sleep(0.2)
        assert child_id not in tap._dest_context_by_id
        assert all(child_id not in ids for ids in tap._key_dest_ids.values())

        settled = fetches
        await asyncio.sleep(0.4)
        assert fetches == settled

    asyncio.run(scenario())
