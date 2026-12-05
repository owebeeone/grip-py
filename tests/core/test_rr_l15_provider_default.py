"""GRIP-8: a consumer that loses its provider falls back to the grip default."""

from __future__ import annotations

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry


def test_consumer_gets_grip_default_when_its_tap_is_unregistered() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)

    tap = create_atom_value_tap(value, initial=42)
    grok.main_home_context.register_tap(tap)
    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(value, ctx)
    assert drip.get() == 42

    grok.unregister_tap(tap)
    assert drip.get() == 0


def test_consumer_gets_grip_default_when_provider_parent_is_unlinked() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 7)
    grok = Grok(registry)

    provider = grok.main_presentation_context.create_child()
    provider.register_tap(create_atom_value_tap(value, initial=42))
    consumer = grok.main_presentation_context.create_child()
    consumer.add_parent(provider)
    drip = grok.query(value, consumer)
    assert drip.get() == 42

    consumer.unlink_parent(provider)
    assert drip.get() == 7


def test_consumer_switches_to_next_provider_when_nearest_is_removed() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)

    outer = create_atom_value_tap(value, initial=1)
    grok.main_home_context.register_tap(outer)
    mid = grok.main_presentation_context.create_child()
    inner = create_atom_value_tap(value, initial=2)
    mid.register_tap(inner)
    leaf = mid.create_child()
    drip = grok.query(value, leaf)
    assert drip.get() == 2

    grok.unregister_tap(inner)
    assert drip.get() == 1
