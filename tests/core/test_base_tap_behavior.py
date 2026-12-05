from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.base_tap import BaseTap
from grip_core.core.grok import Grok
from grip_core.core.grip import Grip, GripRegistry


@dataclass
class ProduceEvent:
    dest_context_id: str | None
    home_value: Any
    dest_value: Any


def _wait_until(predicate, timeout: float = 1.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


class ParamEchoTap(BaseTap):
    def __init__(
        self,
        *,
        output: Grip[int],
        destination_param: Grip[int] | None = None,
        home_param: Grip[int] | None = None,
    ):
        destination_param_grips = (destination_param,) if destination_param is not None else ()
        home_param_grips = (home_param,) if home_param is not None else ()
        super().__init__(
            provides=(output,),
            destination_param_grips=destination_param_grips,
            home_param_grips=home_param_grips,
        )
        self.output = output
        self.destination_param = destination_param
        self.home_param = home_param
        self.events: list[ProduceEvent] = []

    def produce(self, *, dest_context=None) -> None:
        home_value = self.get_home_param_value(self.home_param) if self.home_param else None
        dest_value = None
        if self.destination_param is not None and dest_context is not None:
            dest_value = self.get_destination_param_value(dest_context, self.destination_param)

        event = ProduceEvent(
            dest_context_id=dest_context.id if dest_context is not None else None,
            home_value=home_value,
            dest_value=dest_value,
        )
        self.events.append(event)

        total = int(home_value or 0) + int(dest_value or 0)
        self.publish({self.output: total}, dest_context=dest_context)


def test_destination_param_change_recomputes_only_affected_destination():
    registry = GripRegistry()
    out = registry.add("Out", 0)
    dest_param = registry.add("DestParam", 0)
    grok = Grok(registry)

    c1 = grok.main_presentation_context.create_child()
    c2 = grok.main_presentation_context.create_child()

    c1_source = create_atom_value_tap(dest_param, initial=10)
    c2_source = create_atom_value_tap(dest_param, initial=20)
    c1.register_tap(c1_source)
    c2.register_tap(c2_source)

    tap = ParamEchoTap(output=out, destination_param=dest_param)
    grok.main_home_context.register_tap(tap)

    d1 = grok.query(out, c1)
    d2 = grok.query(out, c2)
    assert d1.get() == 10
    assert d2.get() == 20

    tap.events.clear()
    c1_source.set(33)

    _wait_until(lambda: d1.get() == 33)
    assert d1.get() == 33
    assert d2.get() == 20
    assert tap.events
    assert all(event.dest_context_id == c1.id for event in tap.events)


def test_home_param_change_recomputes_all_destinations():
    registry = GripRegistry()
    out = registry.add("Out", 0)
    home_param = registry.add("HomeParam", 0)
    grok = Grok(registry)

    home_source = create_atom_value_tap(home_param, initial=7)
    grok.main_home_context.register_tap(home_source)

    tap = ParamEchoTap(output=out, home_param=home_param)
    grok.main_home_context.register_tap(tap)

    c1 = grok.main_presentation_context.create_child()
    c2 = grok.main_presentation_context.create_child()
    d1 = grok.query(out, c1)
    d2 = grok.query(out, c2)
    assert d1.get() == 7
    assert d2.get() == 7

    tap.events.clear()
    home_source.set(12)

    _wait_until(lambda: d1.get() == 12 and d2.get() == 12)
    assert d1.get() == 12
    assert d2.get() == 12
    assert tap.events
    assert {event.dest_context_id for event in tap.events} == {None}


class LateResolvingPairTap(BaseTap):
    """Publishes two params that resolve together, like a tap draining a finished fetch.

    The first produce publishes the defaults. Later produces publish the resolved values,
    then wait until the consumer has received the new first param, so the delivery lands
    while the consumer is still binding its destination params.
    """

    def __init__(self, first: Grip[Any], second: Grip[Any], delivered: threading.Event):
        super().__init__(provides=(first, second))
        self.first = first
        self.second = second
        self.delivered = delivered
        self.produce_calls = 0

    def produce(self, *, dest_context=None) -> None:
        self.produce_calls += 1
        if self.produce_calls == 1:
            self.publish({self.first: None, self.second: None}, dest_context=dest_context)
            return
        self.publish({self.first: 1.5, self.second: 2.5}, dest_context=dest_context)
        self.delivered.wait(timeout=1.0)


class PairConsumerTap(BaseTap):
    def __init__(
        self,
        *,
        output: Grip[Any],
        first: Grip[Any],
        second: Grip[Any],
        delivered: threading.Event,
    ):
        super().__init__(provides=(output,), destination_param_grips=(first, second))
        self.output = output
        self.first = first
        self.delivered = delivered

    def produce(self, *, dest_context=None) -> None:
        return

    def produce_on_dest_params(self, dest_context, grip) -> None:
        if grip is self.first:
            self.delivered.set()


def test_destination_param_delivered_during_bind_is_not_overwritten_by_snapshot():
    registry = GripRegistry()
    out = registry.add("Out", value_type=float)
    first = registry.add("First", value_type=float)
    second = registry.add("Second", value_type=float)
    grok = Grok(registry)
    delivered = threading.Event()

    grok.main_home_context.register_tap(LateResolvingPairTap(first, second, delivered))
    consumer = PairConsumerTap(output=out, first=first, second=second, delivered=delivered)
    grok.main_home_context.register_tap(consumer)

    ctx = grok.main_presentation_context.create_child()
    try:
        grok.query(out, ctx)

        assert delivered.wait(timeout=1.0)
        assert consumer.get_destination_param_value(ctx, second) == 2.5
        assert consumer.get_destination_param_value(ctx, first) == 1.5
    finally:
        grok.close()


def _run_to_completion(coroutine) -> None:
    try:
        coroutine.send(None)
    except StopIteration:
        return
    raise AssertionError("callback awaited unexpectedly")


def test_subscribe_skip_initial_delivers_first_value_that_differs_from_snapshot():
    received: list[Any] = []
    initial_values: list[Any] = []

    def fake_subscribe(callback):
        for value in initial_values:
            _run_to_completion(callback(value))
        return lambda: None

    async def on_value(value: Any) -> None:
        received.append(value)

    # The first delivered value matches the snapshot: it is the initial echo and is skipped.
    initial_values[:] = [10, 11]
    BaseTap._subscribe_async_skip_initial(fake_subscribe, on_value, snapshot=10)
    assert received == [11]

    # The value changed between the snapshot and the subscription: it must not be dropped.
    received.clear()
    initial_values[:] = [11]
    BaseTap._subscribe_async_skip_initial(fake_subscribe, on_value, snapshot=10)
    assert received == [11]
