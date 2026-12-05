from __future__ import annotations

from dataclasses import dataclass

import pytest

from grip_core.core.atom_tap import create_multi_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.query_evaluator import EvaluationDelta, TapAttribution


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


def test_register_tap_factory_builds_and_publishes() -> None:
    registry = GripRegistry()
    out = registry.add("Out", 0)
    grok = Grok(registry)

    factory = CountingFactory(provides=(out,), value=7)
    grok.main_home_context.register_tap(factory)

    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(out, ctx)

    assert drip.get() == 7
    assert factory.build_count == 1


def test_delta_add_remove_with_factory_key_and_producer_tap_fallback() -> None:
    registry = GripRegistry()
    out = registry.add("Out", 0)
    grok = Grok(registry)

    factory = CountingFactory(provides=(out,), value=42)
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(out, ctx)

    add_delta = EvaluationDelta(
        added={
            factory: TapAttribution(
                producer_tap=factory,
                score=1,
                binding_id="add",
                attributed_grips={out},
            )
        },
        removed={},
    )
    grok.apply_producer_delta(ctx, add_delta)

    assert drip.get() == 42
    assert factory.build_count == 1
    built_tap = _resolved_tap(ctx, out)
    assert built_tap is not None

    remove_delta = EvaluationDelta(
        added={},
        removed={
            factory: TapAttribution(
                producer_tap=built_tap,
                score=1,
                binding_id="remove",
                attributed_grips={out},
            )
        },
    )
    grok.apply_producer_delta(ctx, remove_delta)

    assert _resolved_tap(ctx, out) is None

    grok.apply_producer_delta(ctx, add_delta)
    assert factory.build_count == 2


def test_overlap_rejected_before_factory_build_or_partial_registration() -> None:
    registry = GripRegistry()
    occupied = registry.add("Occupied", 0)
    available = registry.add("Available", 0)
    grok = Grok(registry)
    context = grok.main_home_context
    accepted = create_multi_atom_value_tap({occupied: 11})
    context.register_tap(accepted)

    rejected = CountingFactory(provides=(available, occupied), value=22)
    with pytest.raises(ValueError, match="already has a producer"):
        context.register_tap(rejected)
    assert rejected.build_count == 0
    assert grok.query(occupied).get() == 11
    assert grok.query(available).get() == 0

    rejected_tap = create_multi_atom_value_tap({available: 33, occupied: 44})
    with pytest.raises(ValueError, match="already has a producer"):
        context.register_tap(rejected_tap)
    assert rejected_tap.get_home_context() is None
    assert grok.query(occupied).get() == 11
    assert grok.query(available).get() == 0


def test_same_producer_can_register_again_but_cannot_attach_to_another_home() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    context = grok.main_home_context
    factory = CountingFactory(provides=(value,), value=7)
    context.register_tap(factory)
    context.register_tap(factory)

    assert factory.build_count == 1
    assert grok.query(value).get() == 7
    tap = _resolved_tap(grok.main_presentation_context, value)
    assert tap is not None
    with pytest.raises(ValueError, match="already attached"):
        grok.create_context().register_tap(tap)
    assert tap.get_home_context() is context
