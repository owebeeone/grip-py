"""GRIP-15: async drip subscriptions must not leave pending tasks to be destroyed."""

from __future__ import annotations

import asyncio
import gc
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.drip import Drip
from grip_core.core.grip import GripRegistry
from grip_core.core.grok import Grok
from grip_core.core.query import with_one_of
from grip_core.core.query_evaluator import QueryBinding


def _flush(loop: asyncio.AbstractEventLoop) -> None:
    for _ in range(3):
        done = threading.Event()
        loop.call_soon_threadsafe(done.set)
        assert done.wait(timeout=2)


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


@pytest.fixture
def loop_errors(grok: Grok) -> Iterator[list[dict[str, Any]]]:
    loop = grok.get_async_loop()
    records: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: records.append(context))
    try:
        yield records
    finally:
        loop.set_exception_handler(previous)


def _destroyed_pending(records: list[dict[str, Any]]) -> list[str]:
    return [
        str(record.get("task") or record.get("message"))
        for record in records
        if "destroyed but it is pending" in str(record.get("message", ""))
    ]


def test_abandoned_matching_context_is_collected_without_destroying_pending_tasks(
    grok: Grok,
    loop_errors: list[dict[str, Any]],
) -> None:
    registry = grok.get_registry()
    selector = registry.add("Selector", "x")
    out = registry.add("Out", 0)

    def create_scope() -> weakref.ReferenceType[Any]:
        scope = grok.main_presentation_context.get_or_create_matching_context("abandoned")
        scope.get_grip_home_context().register_tap(create_atom_value_tap(selector, initial="x"))
        scope.add_binding(
            QueryBinding(
                id="b",
                query=with_one_of(selector, "x").build(),
                tap=create_atom_value_tap(out, initial=1),
            )
        )
        return weakref.ref(scope.get_grip_home_context())

    home_ref = create_scope()
    loop = grok.get_async_loop()
    _flush(loop)
    gc.collect()
    _flush(loop)
    gc.collect()

    assert home_ref() is None
    assert _destroyed_pending(loop_errors) == []


def test_unreferenced_drip_subscription_is_collected_without_destroying_pending_tasks(
    grok: Grok,
    loop_errors: list[dict[str, Any]],
) -> None:
    loop = grok.get_async_loop()
    seen: list[Any] = []

    def subscribe() -> weakref.ReferenceType[Drip[int]]:
        drip: Drip[int] = Drip(1, loop=loop)

        async def on_value(value: int | None) -> None:
            seen.append(value)

        drip.subscribe_async(on_value)
        drip.next(2)
        return weakref.ref(drip)

    drip_ref = subscribe()
    _wait_until(lambda: seen == [1, 2])
    _flush(loop)
    gc.collect()
    _flush(loop)

    assert drip_ref() is None
    assert _destroyed_pending(loop_errors) == []


def test_unclosed_grok_with_subscriptions_is_collected_without_destroying_pending_tasks(
    grok: Grok,
    loop_errors: list[dict[str, Any]],
) -> None:
    def create_abandoned_grok() -> weakref.ReferenceType[Any]:
        registry = GripRegistry()
        selector = registry.add("Selector", "x")
        out = registry.add("Out", 0)
        abandoned = Grok(registry)
        scope = abandoned.main_presentation_context.get_or_create_matching_context("m")
        scope.get_grip_home_context().register_tap(create_atom_value_tap(selector, initial="x"))
        scope.add_binding(
            QueryBinding(
                id="b",
                query=with_one_of(selector, "x").build(),
                tap=create_atom_value_tap(out, initial=1),
            )
        )
        drip = abandoned.query(out, scope.get_grip_consumer_context())
        _wait_until(lambda: drip.get() == 1)
        return weakref.ref(scope.get_grip_home_context())

    home_ref = create_abandoned_grok()
    loop = grok.get_async_loop()
    _flush(loop)
    gc.collect()
    _flush(loop)
    gc.collect()
    _flush(loop)

    assert home_ref() is None
    assert _destroyed_pending(loop_errors) == []
    assert [r for r in loop_errors if "exception" in r] == []


def test_async_subscription_delivers_values_in_order_after_idle_periods(grok: Grok) -> None:
    loop = grok.get_async_loop()
    drip: Drip[int] = Drip(0, loop=loop)
    seen: list[int | None] = []

    async def on_value(value: int | None) -> None:
        await asyncio.sleep(0)
        seen.append(value)

    unsubscribe = drip.subscribe_async(on_value)
    for value in range(1, 6):
        drip.next(value)
    _wait_until(lambda: seen == [0, 1, 2, 3, 4, 5])
    _flush(loop)
    drip.next(6)
    _wait_until(lambda: seen[-1:] == [6])
    unsubscribe()
    drip.next(7)
    _flush(loop)
    assert seen == [0, 1, 2, 3, 4, 5, 6]
    assert not drip.has_subscribers()
