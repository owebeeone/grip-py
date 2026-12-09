"""Qt tree presentation of contexts, providers, and value changes."""

from collections.abc import Iterator
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QHideEvent, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from grip_core import Grok

from .snapshot import GraphFrame, GraphModel, GraphRow

__all__ = ["GripGraphView"]


def _walk(tree: QTreeWidget) -> Iterator[QTreeWidgetItem]:
    """Yield every row depth first, parents before children.

    Deliberately not ``QTreeWidgetItemIterator``: PySide never deletes the C++
    iterators it creates, and each one stays registered on the tree's model with
    a pointer to the row it stopped on. Rebuilding the tree frees those rows, so
    leaked iterators pointed at freed memory and crashed Qt (seen on Windows).
    """
    stack = [tree.topLevelItem(i) for i in reversed(range(tree.topLevelItemCount()))]
    while stack:
        item = stack.pop()
        yield item
        stack.extend(item.child(i) for i in reversed(range(item.childCount())))


class GripGraphView(QWidget):
    """Embed in an existing Qt app or show as a standalone widget."""

    def __init__(
        self,
        grok: Grok,
        parent: QWidget | None = None,
        *,
        refresh_interval_ms: int | None = 700,
    ) -> None:
        super().__init__(parent)
        if refresh_interval_ms is not None and refresh_interval_ms <= 0:
            raise ValueError("refresh_interval_ms must be positive or None")
        self._model = GraphModel(grok)
        self._refresh_interval = refresh_interval_ms
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self.setWindowTitle("GRIP graph")
        self.frame: GraphFrame | None = None
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("inspector:graph-tree")
        self.tree.setHeaderLabels(["Context or node", "Value", "Relationships"])
        self.tree.setAccessibleName("GRIP context graph")
        self.tree.setAlternatingRowColors(True)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        refresh = QPushButton("Refresh", self)
        refresh.setObjectName("inspector:refresh")
        refresh.clicked.connect(self.refresh)
        save = QPushButton("Dump Graph", self)
        save.clicked.connect(lambda: self.prompt_save())
        fit = QCheckBox("Fit columns", self)
        fit.setChecked(True)
        fit.toggled.connect(self._fit_columns)
        self._fit_columns(True)
        controls = QHBoxLayout()
        controls.addWidget(refresh)
        controls.addWidget(save)
        controls.addWidget(fit)
        controls.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        layout.addWidget(self.tree)

    def _fit_columns(self, enabled: bool) -> None:
        header = self.tree.header()
        if enabled:
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()
        if self._refresh_interval is not None:
            self._timer.start(self._refresh_interval)

    def hideEvent(self, event: QHideEvent) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def refresh(self) -> GraphFrame:
        """Capture and display the latest state of the inspected runtime."""
        frame = self._model.refresh()
        self._display(frame)
        self.frame = frame
        return frame

    def prompt_save(self, *, fresh: bool = False, parent: QWidget | None = None) -> None:
        """Save the visible snapshot, or capture a fresh frame for export."""
        owner = parent if parent is not None else self
        frame = self._model.refresh() if fresh or self.frame is None else self.frame
        path, _ = QFileDialog.getSaveFileName(owner, "Dump Graph", "grip-graph.json", "JSON (*.json)")
        if path:
            try:
                frame.write_json(Path(path))
            except (OSError, ValueError) as error:
                QMessageBox.warning(owner, "Graph could not be saved", str(error))

    def _display(self, frame: GraphFrame) -> None:
        was_empty = self.frame is None
        expanded = {
            item.data(0, Qt.ItemDataRole.UserRole)
            for item in _walk(self.tree)
            if item.childCount() and item.isExpanded()
        }
        selection = self.tree.currentItem()
        selected_key = selection.data(0, Qt.ItemDataRole.UserRole) if selection is not None else None
        scroll = self.tree.verticalScrollBar().value()
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.clear()
            for row in frame.contexts:
                item = self._item(row, frame)
                self.tree.addTopLevelItem(item)
                item.setExpanded(was_empty or row.key in expanded)
            for item in _walk(self.tree):
                if item.data(0, Qt.ItemDataRole.UserRole) == selected_key:
                    self.tree.setCurrentItem(item)
                    break
            self.tree.verticalScrollBar().setValue(scroll)
        finally:
            self.tree.setUpdatesEnabled(True)
        summary = frame.snapshot.summary
        self.status.setText(
            f"{summary.live_context_count} live contexts · {summary.tap_count} providers · "
            f"{summary.drip_count} consumers · {len(frame.changed_values)} changed values"
        )

    def _item(self, row: GraphRow, frame: GraphFrame) -> QTreeWidgetItem:
        item = QTreeWidgetItem([row.name, row.value, row.relationship])
        item.setData(0, Qt.ItemDataRole.UserRole, row.key)
        item.setToolTip(0, row.name)
        item.setToolTip(1, row.value)
        item.setToolTip(2, row.relationship)
        if row.key in frame.changed_values:
            item.setData(1, Qt.ItemDataRole.UserRole, True)
            item.setBackground(1, self.palette().brush(QPalette.ColorRole.Highlight))
            item.setForeground(1, self.palette().brush(QPalette.ColorRole.HighlightedText))
            item.setToolTip(1, f"Changed: {row.value}")
        item.addChildren([self._item(child, frame) for child in row.children])
        return item
