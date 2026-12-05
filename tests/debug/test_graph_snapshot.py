"""Exercise relationship mapping and snapshot export without a desktop window."""

from pathlib import Path
import json

from grip_core import GripRegistry, Grok, create_atom_value_tap


def test_snapshot_tracks_stable_relationships_and_changed_values(tmp_path: Path):
    from grip_core.debug import GraphModel

    registry = GripRegistry()
    description = registry.add("Description", "")
    grok = Grok(registry)
    child = grok.main_presentation_context.create_child(context_id="demo-editor")
    tap = create_atom_value_tap(description, initial="a" * 500)
    grok.main_home_context.register_tap(tap)
    drip = grok.query(description, child)
    try:
        model = GraphModel(grok)
        first = model.refresh()
        original = first.snapshot.nodes.drips[0]
        assert original.value_preview.endswith("...")
        assert len(original.value_preview) < 500
        assert not first.changed_values

        child_row = next(row for row in first.contexts if row.key == original.dest_context)
        consumer = next(row for row in child_row.children if row.key == original.key)
        assert original.provider_tap in consumer.relationship
        assert "Parents:" in child_row.relationship

        tap.set("new value")
        assert drip.get() == "new value"
        updated = model.refresh()
        assert updated.changed_values == {original.key}
        path = tmp_path / "snapshot.json"
        updated.write_json(path)
        data = json.loads(path.read_text())
        assert data["nodes"]["drips"][0]["value"] == "new value"
        assert data["timestamp_iso"] == updated.snapshot.timestamp_iso
        assert model.refresh().changed_values == set()
    finally:
        grok.close()
