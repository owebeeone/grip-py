from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import pytest

from grip_core.core.atom_tap import create_atom_value_tap, create_multi_atom_value_tap
from grip_core.core.drip import Drip
from grip_core.core.function_tap import create_function_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.matcher import TapMatcher
from grip_core.core.query import with_one_of
from grip_core.core.query_evaluator import QueryBinding


@dataclass(eq=False)
class CountingFactory:
    provides: tuple[Grip[int], ...]
    value: int
    build_count: int = 0

    def build(self):
        self.build_count += 1
        return create_multi_atom_value_tap({self.provides[0]: self.value})


def _resolved_tap(ctx, grip: Grip[int]):
    node = ctx.get_context_node()
    provider = node.get_resolved_providers().get(grip)
    if provider is None:
        return None
    producer = provider.get_producers().get(grip)
    return producer.tap if producer is not None else None


def _wait_until(predicate, timeout: float = 1.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


def test_tap_matcher_switches_taps_based_on_home_query_values(grok: Grok) -> None:
    registry = grok.get_registry()
    selector = registry.add("Selector", "none")
    out = registry.add("Out", 0)

    home = grok.main_home_context
    presentation = grok.main_presentation_context.create_child()

    selector_source = create_atom_value_tap(selector, initial="none")
    home.register_tap(selector_source)

    tap_a = create_multi_atom_value_tap({out: 1})
    tap_b = create_multi_atom_value_tap({out: 2})

    matcher = TapMatcher(home, presentation)
    matcher.add_binding(
        QueryBinding(id="a", query=with_one_of(selector, "a").build(), tap=tap_a, base_score=1)
    )
    matcher.add_binding(
        QueryBinding(id="b", query=with_one_of(selector, "b").build(), tap=tap_b, base_score=1)
    )

    drip = grok.query(out, presentation)
    assert drip.get() == 0

    selector_source.set("a")
    _wait_until(lambda: drip.get() == 1 and _resolved_tap(presentation, out) is tap_a)
    assert drip.get() == 1
    assert _resolved_tap(presentation, out) is tap_a

    selector_source.set("b")
    _wait_until(lambda: drip.get() == 2 and _resolved_tap(presentation, out) is tap_b)
    assert drip.get() == 2
    assert _resolved_tap(presentation, out) is tap_b

    selector_source.set("none")
    _wait_until(lambda: _resolved_tap(presentation, out) is None)
    assert _resolved_tap(presentation, out) is None


def test_tap_matcher_supports_factory_bindings() -> None:
    registry = GripRegistry()
    selector = registry.add("Selector", "none")
    out = registry.add("Out", 0)
    grok = Grok(registry)

    home = grok.main_home_context
    presentation = grok.main_presentation_context.create_child()

    selector_source = create_atom_value_tap(selector, initial="none")
    home.register_tap(selector_source)

    factory = CountingFactory(provides=(out,), value=9)

    matcher = TapMatcher(home, presentation)
    matcher.add_binding(
        QueryBinding(
            id="factory",
            query=with_one_of(selector, "x").build(),
            tap=factory,
            base_score=1,
        )
    )

    try:
        drip = grok.query(out, presentation)
        assert drip.get() == 0

        selector_source.set("x")
        _wait_until(lambda: drip.get() == 9)
        assert drip.get() == 9
        assert factory.build_count == 1

        selector_source.set("none")
        _wait_until(lambda: _resolved_tap(presentation, out) is None)
        assert _resolved_tap(presentation, out) is None

        selector_source.set("x")
        _wait_until(lambda: drip.get() == 9 and factory.build_count == 2)
        assert drip.get() == 9
        assert factory.build_count == 2
    finally:
        matcher.remove_binding("factory")
        grok.close()


@pytest.mark.parametrize("on_engine_loop", [False, True])
@pytest.mark.parametrize("switch_on_last", [False, True])
def test_matcher_replaces_tap_during_destination_subscription(
    grok: Grok, on_engine_loop: bool, switch_on_last: bool
) -> None:
    """A switch can finish before subscribe_async returns its cleanup handle."""
    registry = grok.get_registry()
    selector = registry.add("Selector", "on")
    first = registry.add("First", 10)
    second = registry.add("Second", 20)
    out = registry.add("Out", 0)
    presentation = grok.main_presentation_context
    matcher = TapMatcher(grok.main_home_context, presentation)
    query = with_one_of(selector, "on").build()
    old = create_function_tap(
        provides=[out],
        destination_param_grips=[first, second],
        compute=lambda _args: {out: 1},
    )
    replacement = create_atom_value_tap(out, initial=2)
    matcher.add_binding(QueryBinding(id="old", query=query, tap=old, base_score=1))
    if switch_on_last:
        # Fall back to a parent to catch stale resolved-provider bookkeeping.
        grok.main_home_context.register_tap(replacement)
    else:
        matcher.add_binding(QueryBinding(id="new", query=query, tap=replacement))

    # From a caller thread remove_binding hands off to the engine and waits.
    # On the loop itself the same switch is reentrant.
    params = [grok.query(grip, presentation) for grip in (first, second)]
    trigger = params[-1] if switch_on_last else params[0]
    trigger.add_on_first_subscriber(lambda: matcher.remove_binding("old"))

    async def query_on_loop() -> Drip[int]:
        return grok.query(out, presentation)

    if on_engine_loop:
        query_future = asyncio.run_coroutine_threadsafe(query_on_loop(), grok.get_async_loop())
        drip = query_future.result(timeout=2)
    else:
        drip = grok.query(out, presentation)

    assert drip.get() == 2
    replacement.set(3)
    assert drip.get() == 3
    assert _resolved_tap(presentation, out) is replacement
    assert old.get_home_context() is None
    assert not any(param.has_subscribers() for param in params)
    assert not old._destination_param_unsubscribers
    assert not old._destination_param_values
