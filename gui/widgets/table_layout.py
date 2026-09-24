# -*- coding: utf-8 -*-

"""Reusable table sizing helpers for wide, horizontally scrollable tables."""

from __future__ import annotations

from collections.abc import Mapping, Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget


def _header_text_width(table: QTableWidget, column: int) -> int:
    item = table.horizontalHeaderItem(column)
    text = item.text() if item is not None else ""
    if not text:
        return 0
    metrics = table.horizontalHeader().fontMetrics()
    return metrics.horizontalAdvance(text) + 32


def apply_table_column_widths(
    table: QTableWidget,
    minimum_widths: Mapping[int, int],
    *,
    content_columns: Iterable[int] = (),
) -> None:
    """Apply readable column widths without shrinking the table to its viewport.

    ``minimum_widths`` defines the normal working width of each column. Header text
    can expand a column further, and ``content_columns`` may expand according to
    current cell contents. If the resulting table is wider than the viewport,
    Qt exposes the horizontal scroll bar instead of compressing columns.
    """

    content_columns = set(content_columns)
    for column, minimum in minimum_widths.items():
        width = max(int(minimum), _header_text_width(table, column))
        if column in content_columns:
            table.resizeColumnToContents(column)
            width = max(width, table.columnWidth(column))
        table.setColumnWidth(column, width)


def configure_scrollable_table(
    table: QTableWidget,
    minimum_widths: Mapping[int, int],
    *,
    content_columns: Iterable[int] = (),
) -> None:
    """Configure a table for full-text columns with horizontal scrolling as needed."""

    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideNone)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setSectionsMovable(False)
    header.setMinimumSectionSize(64)
    for column in range(table.columnCount()):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)

    apply_table_column_widths(
        table,
        minimum_widths,
        content_columns=content_columns,
    )
