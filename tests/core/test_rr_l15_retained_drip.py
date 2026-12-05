"""GRIP-4: a retained drip comes back to life when it is subscribed again."""

from __future__ import annotations

import time
from typing import Any

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry


def _wait_until(predicate, timeout: float = 1.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


def _setup() -> tuple[Grok, Any, Any]:
    registry = GripRegistry()
    count = registry.add("Count", 0)
    grok = Grok(registry)
    tap = create_atom_value_tap(count, initial=1)
    grok.main_home_context.register_tap(tap)
    return grok, count, tap


def test_retained_drip_receives_updates_after_resubscribe() -> None:
    grok, count, tap = _setup()
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(count, ctx)

    seen: list[Any] = []
    unsubscribe = drip.subscribe(seen.append)
    tap.set(2)
    _wait_until(lambda: seen[-1:] == [2])
    unsubscribe()
    _wait_until(lambda: count not in ctx.get_context_node().get_consumers())

    seen2: list[Any] = []
    unsubscribe2 = drip.subscribe(seen2.append)
    tap.set(3)
    _wait_until(lambda: seen2[-1:] == [3])
    assert drip.get() == 3
    unsubscribe2()


def test_fresh_query_returns_the_retained_drip() -> None:
    grok, count, tap = _setup()
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(count, ctx)

    unsubscribe = drip.subscribe(lambda _v: None)
    tap.set(2)
    unsubscribe()
    _wait_until(lambda: count not in ctx.get_context_node().get_consumers())

    tap.set(3)
    again = grok.query(count, ctx)
    assert again is drip
    assert again.get() == 3


def test_stale_zero_subscriber_cleanup_does_not_remove_a_revived_drip() -> None:
    grok, count, tap = _setup()
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(count, ctx)

    unsubscribe = drip.subscribe(lambda _v: None)
    unsubscribe()
    _wait_until(lambda: count not in ctx.get_context_node().get_consumers())

    seen: list[Any] = []
    unsubscribe2 = drip.subscribe(seen.append)
    grok.flush()
    assert ctx.get_context_node().get_consumers().get(count) is drip
    tap.set(4)
    _wait_until(lambda: seen[-1:] == [4])
    unsubscribe2()
