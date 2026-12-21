# -*- coding: utf-8 -*-

"""Reusable table sizing helpers for wide, horizontally scrollable tables."""

from __future__ import annotations

from collections.abc import Mapping, Iterable
import weakref

from PySide6.QtCore import QObject, QModelIndex, Qt, Slot, QEvent
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QStyledItemDelegate, QToolTip

from gui.widgets.scroll_layout import configure_table_scrollbars
from gui.widgets.theme import CheckFocusDelegate


def _header_text_width(table: QTableWidget, column: int) -> int:
    item = table.horizontalHeaderItem(column)
    text = item.text() if item is not None else ""
    if not text:
        return 0
    metrics = table.horizontalHeader().fontMetrics()
    return metrics.horizontalAdvance(text) + 32


class _ClippedTableDelegate(CheckFocusDelegate):
    """Clip painting to cells while allowing selected columns to keep full text."""

    def __init__(self, parent=None, no_elide_columns=()):
        super().__init__(parent)
        self.no_elide_columns = {int(value) for value in no_elide_columns}

    def set_no_elide_columns(self, columns=()):
        self.no_elide_columns = {int(value) for value in columns}

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = (
            Qt.TextElideMode.ElideNone
            if index.column() in self.no_elide_columns
            else Qt.TextElideMode.ElideRight
        )
        option.text = "；".join(option.text.splitlines())

    def paint(self, painter, option, index):
        painter.save()
        try:
            painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
            super().paint(painter, option, index)
        finally:
            painter.restore()

    def helpEvent(self, event, view, option, index):
        if event.type() == QEvent.Type.ToolTip and index.isValid():
            text = index.data(Qt.ItemDataRole.ToolTipRole) or index.data(Qt.ItemDataRole.DisplayRole)
            if text is not None and str(text):
                QToolTip.showText(event.globalPos(), str(text), view, option.rect)
                return True
        return super().helpEvent(event, view, option, index)


def apply_table_column_widths(
    table: QTableWidget,
    minimum_widths: Mapping[int, int],
    *,
    content_columns: Iterable[int] = (),
    unbounded_content_columns: Iterable[int] = (),
) -> None:
    """Reasonable automatic widths, without overwriting manual resizing.

    Content columns are normally bounded; selected filename columns may use
    their full measured width. Users can still drag any header divider.
    A changed header caption is treated as a new column.
    """
    content_columns = set(content_columns)
    unbounded_content_columns = set(unbounded_content_columns)
    previous = getattr(table, "_automatic_column_widths", {})
    current = {}
    for column, minimum in minimum_widths.items():
        if column >= table.columnCount():
            continue
        item = table.horizontalHeaderItem(column)
        caption = item.text() if item is not None else ""
        old = previous.get(column)
        if old and old[0] == caption and old[1] != table.columnWidth(column):
            current[column] = old  # user width; do not overwrite on refresh
            continue
        width = max(int(minimum), _header_text_width(table, column))
        if column in unbounded_content_columns:
            width = max(width, table.sizeHintForColumn(column))
        elif column in content_columns:
            width = max(width, min(600, table.sizeHintForColumn(column)))
        table.setColumnWidth(column, width)
        current[column] = (caption, table.columnWidth(column))
    table._automatic_column_widths = {**previous, **current}


def configure_scrollable_table(
    table: QTableWidget,
    minimum_widths: Mapping[int, int],
    *,
    content_columns: Iterable[int] = (),
    no_elide_columns: Iterable[int] = (),
) -> None:
    """Uniform clipped, independently scrollable and resizable table cells."""
    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideRight)
    delegate = table.itemDelegate()
    if not isinstance(delegate, _ClippedTableDelegate):
        delegate = _ClippedTableDelegate(table, no_elide_columns=no_elide_columns)
        table.setItemDelegate(delegate)
    else:
        delegate.set_no_elide_columns(no_elide_columns)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setSectionsMovable(False)
    header.setMinimumSectionSize(64)
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    header.setToolTip("拖动表头分隔线调整列宽，双击分隔线适应内容；横向滚动查看完整文字。")
    apply_table_column_widths(table, minimum_widths, content_columns=content_columns)
    configure_table_scrollbars(table)


class _TableHeightPolicyController(QObject):
    """Own the table-height signal connections for exactly the table's lifetime.

    The controller is a QObject child of the table. Qt therefore disconnects its
    slots when the table/controller is destroyed. A weak reference and guarded
    access additionally protect against a late signal during C++ teardown.
    """

    def __init__(
        self,
        table: QTableWidget,
        populated_min_height: int,
        empty_min_height: int,
    ) -> None:
        super().__init__(table)
        self._table_ref = weakref.ref(table)
        self._model = table.model()
        self._populated_min_height = populated_min_height
        self._empty_min_height = empty_min_height

        self._model.rowsInserted.connect(self._on_rows_inserted)
        self._model.rowsRemoved.connect(self._on_rows_removed)
        self._model.modelReset.connect(self._on_model_reset)
        table.destroyed.connect(self._disconnect_model_signals)
        self._update_height()

    def set_heights(self, populated_min_height: int, empty_min_height: int) -> None:
        self._populated_min_height = populated_min_height
        self._empty_min_height = empty_min_height
        self._update_height()

    @Slot(QModelIndex, int, int)
    def _on_rows_inserted(self, _parent, _first, _last) -> None:
        self._update_height()

    @Slot(QModelIndex, int, int)
    def _on_rows_removed(self, _parent, _first, _last) -> None:
        self._update_height()

    @Slot()
    def _on_model_reset(self) -> None:
        self._update_height()

    @Slot()
    def _update_height(self) -> None:
        table = self._table_ref()
        if table is None:
            return
        try:
            target = (
                self._populated_min_height
                if table.rowCount()
                else self._empty_min_height
            )
            if table.minimumHeight() != target:
                table.setMinimumHeight(target)
        except RuntimeError:
            # The Python wrapper can outlive its deleted Qt C++ object.
            # At that point the controller must become a no-op.
            return

    @Slot()
    def _disconnect_model_signals(self) -> None:
        """Disconnect explicitly when the owning table begins destruction."""
        try:
            self._model.rowsInserted.disconnect(self._on_rows_inserted)
            self._model.rowsRemoved.disconnect(self._on_rows_removed)
            self._model.modelReset.disconnect(self._on_model_reset)
        except (RuntimeError, TypeError):
            # The model may already be in its own QObject destruction path.
            pass


def configure_table_height_policy(
    table: QTableWidget,
    *,
    populated_min_height: int = 180,
    empty_min_height: int = 76,
) -> None:
    """Use a compact empty state and restore the working height when rows appear.

    A QObject child owns the model-signal connections. This makes the policy
    lifecycle-safe: callbacks cannot outlive the table that they update.
    """
    populated_min_height = max(80, int(populated_min_height))
    empty_min_height = max(48, min(int(empty_min_height), populated_min_height))

    controller = getattr(table, "_table_height_policy_controller", None)
    if controller is None:
        controller = _TableHeightPolicyController(
            table,
            populated_min_height,
            empty_min_height,
        )
        table._table_height_policy_controller = controller
    else:
        controller.set_heights(populated_min_height, empty_min_height)
