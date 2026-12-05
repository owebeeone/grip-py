import gc
import weakref
from threading import Event

import pytest

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry


def test_gc_cleanup_removes_stale_children_references():
    registry = GripRegistry()
    grok = Grok(registry)

    main = grok.main_presentation_context
    child1 = main.create_child()
    child2 = main.create_child()

    main_node = main.get_context_node()
    graph = grok._graph  # internal test access

    child1_node = graph.get_node(child1)
    child2_node = graph.get_node(child2)

    assert child1_node is not None
    assert child2_node is not None

    graph.clear_context_node(child1_node)
    graph.clear_context_node(child2_node)
    graph._nodes.pop(child1.id, None)
    graph._nodes.pop(child2.id, None)

    graph.gc_sweep()

    assert len(main_node.get_children_nodes()) == 0


def test_snapshot_sanity_detects_orphaned_node_refs():
    registry = GripRegistry()
    grok = Grok(registry)

    main = grok.main_presentation_context
    child = main.create_child()

    graph = grok._graph
    main_node = main.get_context_node()
    graph._nodes.pop(child.id, None)

    sanity = grok.get_graph_sanity_check()
    assert any(node.id == child.id for node in sanity.missing_nodes)
    assert all(node.id != child.id for node in main_node.get_children_nodes())


@pytest.mark.parametrize("read_value", [False, True])
def test_abandoned_populated_matching_context_is_collected(read_value: bool) -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)

    def create_scope():
        scope = grok.main_presentation_context.get_or_create_matching_context("abandoned")
        home = scope.get_grip_home_context()
        presentation = scope.get_grip_consumer_context()
        home.register_tap(create_atom_value_tap(value, initial=42))
        if read_value:
            drip = grok.query(value, scope)
            unsubscribe = drip.subscribe(lambda _: None)
            assert drip.get() == 42
            unsubscribe()
        return {
            home.id: weakref.ref(home),
            presentation.id: weakref.ref(presentation),
        }

    refs = create_scope()
    flushed = Event()
    grok.get_async_loop().call_soon_threadsafe(flushed.set)
    assert flushed.wait(timeout=2)
    gc.collect()
    grok.gc_sweep()
    grok.gc_sweep()

    assert all(ref() is None for ref in refs.values())
    assert set(refs).isdisjoint(grok.get_graph())


@pytest.mark.parametrize("side", ["home", "consumer"])
def test_inner_context_keeps_matching_scope_initialized(side: str) -> None:
    grok = Grok(GripRegistry())
    parent = grok.main_presentation_context
    calls: list[str] = []

    def init(scope):
        calls.append(scope.get_grip_home_context().id)

    scope = parent.get_or_create_matching_context("persistent", init)
    inner = (
        scope.get_grip_home_context() if side == "home"
        else scope.get_grip_consumer_context()
    )
    scope_ref = weakref.ref(scope)
    del scope
    gc.collect()

    reopened = parent.get_or_create_matching_context("persistent", init)
    assert reopened is scope_ref()
    assert inner in (reopened.get_grip_home_context(), reopened.get_grip_consumer_context())
    assert len(calls) == 1


def test_keyed_child_replaces_collected_node_before_sweep() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    parent = grok.main_presentation_context
    child = parent.get_or_create_child_context("reopen")
    old_node = child.get_context_node()
    old_ref = weakref.ref(child)
    del child
    gc.collect()
    assert old_ref() is None

    reopened = parent.get_or_create_child_context("reopen")
    reopened.register_tap(create_atom_value_tap(value, initial=42))
    grok.gc_sweep()

    node = reopened.get_context_node()
    assert node is not old_node
    assert node.get_context() is reopened
    assert grok.get_graph()[reopened.id] is node
    assert parent.get_context_node().get_children_nodes() == [node]
    assert grok.query(value, reopened).get() == 42


def test_live_child_preserves_inherited_registrations() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    parent = grok.create_context()
    parent.register_tap(create_atom_value_tap(value, initial=42))
    child = parent.create_child()
    del parent
    gc.collect()

    assert grok.query(value, child).get() == 42


def test_retained_tap_owns_its_context_until_detached() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    context = grok.create_context()
    tap = create_atom_value_tap(value, initial=42)
    context.register_tap(tap)
    context_ref = weakref.ref(context)
    del context
    gc.collect()
    assert tap.get_home_context() is context_ref()
    assert context_ref() is not None

    grok.unregister_tap(tap)
    gc.collect()
    assert context_ref() is None
    assert tap.get() == 42


def test_retained_drip_keeps_populated_context_and_provider_alive() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    context = grok.create_context()
    tap = create_atom_value_tap(value, initial=42)
    context.register_tap(tap)
    context_ref = weakref.ref(context)
    tap_ref = weakref.ref(tap)
    drip = grok.query(value, context)
    del context, tap
    gc.collect()

    assert context_ref() is not None
    provider = tap_ref()
    assert provider is not None
    provider.set(43)
    assert drip.get() == 43

    del provider, drip
    gc.collect()
    assert context_ref() is None
