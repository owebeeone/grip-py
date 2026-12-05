"""GRIP-9: nodes of collected contexts are reaped; add_parent re-resolves locally."""

from __future__ import annotations

import gc
from typing import Any

import pytest

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry
from grip_core.core.tap_resolver import SimpleResolver


def test_nodes_of_collected_children_are_reaped_without_explicit_sweep() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    grok.main_home_context.register_tap(create_atom_value_tap(value, initial=1))
    parent = grok.main_presentation_context
    baseline = len(grok.get_graph())

    for _ in range(200):
        child = parent.create_child()
        assert grok.query(value, child).get() == 1
        del child
    gc.collect()

    survivor = parent.create_child()
    assert len(grok.get_graph()) == baseline + 1
    assert parent.get_context_node().get_children_nodes() == [survivor.get_context_node()]


def test_reaping_a_collected_id_keeps_its_live_replacement() -> None:
    grok = Grok(GripRegistry())
    parent = grok.main_presentation_context
    first = parent.create_child(context_id="same")
    del first
    second = parent.create_child(context_id="same")
    gc.collect()

    parent.create_child()
    assert grok.get_graph()["same"].get_context() is second
    assert second.get_context_node() in parent.get_context_node().get_children_nodes()


def test_add_parent_only_re_resolves_the_affected_subtree(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    grok.main_home_context.register_tap(create_atom_value_tap(value, initial=1))
    parent = grok.main_presentation_context
    unrelated = [parent.create_child() for _ in range(20)]
    for ctx in unrelated:
        grok.query(value, ctx)

    linked: list[Any] = []
    original = SimpleResolver._link_consumer

    def counting(self: SimpleResolver, node: Any, grip: Any) -> None:
        linked.append(node.id)
        original(self, node, grip)

    monkeypatch.setattr(SimpleResolver, "_link_consumer", counting)

    parent.create_child()
    assert linked == []


def test_add_parent_re_resolves_descendants() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    grok.main_home_context.register_tap(create_atom_value_tap(value, initial=1))

    mid = grok.main_presentation_context.create_child()
    leaf = mid.create_child()
    drip = grok.query(value, leaf)
    assert drip.get() == 1

    provider = grok.create_context()
    provider.register_tap(create_atom_value_tap(value, initial=9))
    mid.add_parent(provider, priority=-1)
    assert drip.get() == 9

    mid.unlink_parent(provider)
    assert drip.get() == 1
