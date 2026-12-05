"""Exercise the reusable viewer without importing any demo package."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from grip_core import GripRegistry, Grok, create_atom_value_tap


def test_core_and_graph_model_import_without_qt() -> None:
    code = (
        "import sys; import grip_core; from grip_core.debug import GraphModel; "
        "assert 'PySide6' not in sys.modules"
    )
    result = subprocess.run([sys.executable, "-c", code], env=os.environ.copy(),
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_standalone_view_refreshes_and_exports_current_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QFileDialog, QTreeWidgetItemIterator
    from grip_core.debug.qt import GripGraphView

    app = QApplication.instance() or QApplication([])
    registry = GripRegistry()
    meter = registry.add("Meter", 0)
    grok = Grok(registry)
    tap = create_atom_value_tap(meter, initial=10)
    grok.main_home_context.register_tap(tap)
    drip = grok.query(meter)
    assert drip.get() == 10

    viewer = GripGraphView(grok, refresh_interval_ms=None)
    try:
        viewer.show()
        app.processEvents()
        assert viewer.tree.topLevelItemCount() > 0
        assert viewer.frame is not None
        tap.set(12)
        viewer.refresh()
        current = viewer.frame
        assert len(current.changed_values) == 1

        changed = []
        iterator = QTreeWidgetItemIterator(viewer.tree)
        while item := iterator.value():
            if item.data(1, Qt.ItemDataRole.UserRole):
                changed.append(item)
            iterator += 1
        assert len(changed) == 1
        assert changed[0].text(1) == "12"
        assert "Provider:" in changed[0].text(2)

        destination = tmp_path / "graph.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(destination), "JSON"))
        viewer.prompt_save()
        payload = json.loads(destination.read_text())
        assert payload["timestamp_iso"] == current.snapshot.timestamp_iso
        assert payload["nodes"]["drips"][0]["value"] == 12
    finally:
        viewer.close()
        grok.close()
