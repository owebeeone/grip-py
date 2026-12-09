from __future__ import annotations

import gc
import weakref

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.graph_dump import GraphDumpKeyRegistry, GraphDumpOptions, GripGraphDumper
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry


class _CallbackOwner:
    def invoke(self) -> None:
        pass

    def __repr__(self) -> str:
        raise AssertionError("A callback preview should not format its owner")


def test_graph_dump_includes_contexts_taps_and_drips() -> None:
    registry = GripRegistry()
    source = registry.add("Source", 0)
    out = registry.add("Out", 0)
    grok = Grok(registry)

    home_source = create_atom_value_tap(source, initial=5)
    out_source = create_atom_value_tap(out, initial=7)
    grok.main_home_context.register_tap(home_source)
    grok.main_home_context.register_tap(out_source)

    ctx = grok.main_presentation_context.create_child()
    drip = grok.query(out, ctx)
    assert drip.get() == 7

    dump = GripGraphDumper(grok).dump()

    assert dump.summary.context_count >= 3
    assert dump.summary.tap_count >= 1
    assert dump.summary.drip_count >= 1

    out_drips = [d for d in dump.nodes.drips if d.grip == "Grip(Out)"]
    assert out_drips
    assert out_drips[0].provider_tap is not None

    taps = dump.nodes.taps
    assert any(t.destinations for t in taps)


def test_graph_dump_previews_bound_method_by_name() -> None:
    registry = GripRegistry()
    callback = _CallbackOwner().invoke
    grip = registry.add("Callback", callback)
    grok = Grok(registry)
    try:
        grok.main_home_context.register_tap(create_atom_value_tap(grip, initial=callback))
        ctx = grok.main_presentation_context.create_child()
        grok.query(grip, ctx)

        dump = GripGraphDumper(grok).dump()

        assert [drip.value_preview for drip in dump.nodes.drips] == ["_CallbackOwner.invoke"]
    finally:
        grok.close()


def test_graph_dump_key_registry_is_stable_across_dumps() -> None:
    registry = GripRegistry()
    out = registry.add("Out", 0)
    grok = Grok(registry)

    grok.main_home_context.register_tap(create_atom_value_tap(out, initial=1))
    ctx = grok.main_presentation_context.create_child()
    grok.query(out, ctx)

    keys = GraphDumpKeyRegistry()
    dumper = GripGraphDumper(grok, keys=keys)

    d1 = dumper.dump()
    d2 = dumper.dump()

    assert sorted(c.key for c in d1.nodes.contexts) == sorted(c.key for c in d2.nodes.contexts)
    assert sorted(t.key for t in d1.nodes.taps) == sorted(t.key for t in d2.nodes.taps)
    assert sorted(d.key for d in d1.nodes.drips) == sorted(d.key for d in d2.nodes.drips)


def test_dump_reports_orphan_without_pruning_live_graph() -> None:
    grok = Grok(GripRegistry())
    parent = grok.main_presentation_context
    child = parent.create_child()
    child_node = child.get_context_node()
    grok._graph._nodes.pop(child.id)

    dump = GripGraphDumper(grok).dump()

    assert dump.summary.missing_nodes
    assert child_node in parent.get_context_node().get_children_nodes()


def test_dump_without_values_does_not_read_atom_state(monkeypatch) -> None:
    registry = GripRegistry()
    grip = registry.add("Value", "")
    grok = Grok(registry)
    tap = create_atom_value_tap(grip, initial="hidden")
    grok.main_home_context.register_tap(tap)
    reads = []

    def read():
        reads.append(True)
        return "hidden"

    monkeypatch.setattr(tap, "get", read)
    dump = GripGraphDumper(grok, opts=GraphDumpOptions(include_values=False)).dump()

    assert [node.state for node in dump.nodes.taps] == [None]
    assert not reads


def test_dump_key_registry_does_not_keep_populated_context_alive() -> None:
    registry = GripRegistry()
    grip = registry.add("Value", 0)
    grok = Grok(registry)
    ctx = grok.main_presentation_context.create_child()
    ctx.register_tap(create_atom_value_tap(grip, initial=42))
    assert grok.query(grip, ctx).get() == 42
    dumper = GripGraphDumper(grok)
    assert dumper.dump().summary.tap_count == 1

    context_ref = weakref.ref(ctx)
    del ctx
    gc.collect()
    grok.gc_sweep()

    assert context_ref() is None
    assert dumper.dump().summary.tap_count == 0
