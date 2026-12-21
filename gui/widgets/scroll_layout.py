# -*- coding: utf-8 -*-

"""统一的页面级与表格级滚动条样式和行为。"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import Qt
from gui.widgets import theme
from PySide6.QtWidgets import QFrame, QScrollArea


@lru_cache(maxsize=2)
def _scrollbar_style(page):
    width, margin, handle = (14, 2, 30) if page else (9, 1, 24)
    track, border, thumb, hover = (
        theme.color(token) for token in ("scroll_track", "divider", "scroll_thumb", "scroll_hover")
    )
    rules = []
    for direction, thickness, length in (("vertical", "width", "height"), ("horizontal", "height", "width")):
        rules.append(f"""
QScrollBar:{direction} {{
    background: {track}; {thickness}: {width}px; margin: {margin}px;
    border: 1px solid {border}; border-radius: 5px;
}}
QScrollBar::handle:{direction} {{
    background: {thumb}; min-{length}: {handle}px; margin: {margin}px; border-radius: 3px;
}}
QScrollBar::handle:{direction}:hover {{ background: {hover}; }}
QScrollBar::add-line:{direction}, QScrollBar::sub-line:{direction} {{
    {length}: 0; border: none; background: none;
}}
QScrollBar::add-page:{direction}, QScrollBar::sub-page:{direction} {{ background: transparent; }}
""")
    return "".join(rules)


def configure_page_scroll_area(scroll_area: QScrollArea) -> QScrollArea:
    """Configure a whole-page scroll area.

    Page scroll bars are deliberately wider and blue. Horizontal scrolling is
    enabled only when a page contains a row of controls wider than the viewport;
    vertical scrolling remains available for short windows and long pages.
    """
    scroll_area.setWidgetResizable(True)
    scroll_area.setFrameShape(QFrame.Shape.NoFrame)
    scroll_area.setObjectName("pageScrollArea")
    scroll_area.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded
    )
    scroll_area.setVerticalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded
    )
    scroll_area.setStyleSheet(
        "QScrollArea#pageScrollArea { border: none; background: transparent; }"
    )
    vertical = scroll_area.verticalScrollBar()
    vertical.setObjectName("pageVerticalScrollBar")
    vertical.setToolTip("页面纵向滚动：浏览当前页面上方或下方未显示的内容。")
    vertical.setStyleSheet(_scrollbar_style(True))

    horizontal = scroll_area.horizontalScrollBar()
    horizontal.setObjectName("pageHorizontalScrollBar")
    horizontal.setToolTip("页面横向滚动：查看当前页面右侧暂未显示的控件。")
    horizontal.setStyleSheet(_scrollbar_style(True))
    return scroll_area


def configure_table_scrollbars(table) -> None:
    """Give table-only scroll bars a thinner neutral-grey appearance."""
    for orientation, label in (
        (Qt.Orientation.Horizontal, "表格横向滚动：浏览当前表格的其他列。"),
        (Qt.Orientation.Vertical, "表格纵向滚动：浏览当前表格的其他行。"),
    ):
        if orientation == Qt.Orientation.Horizontal:
            bar = table.horizontalScrollBar()
        else:
            bar = table.verticalScrollBar()
        bar.setObjectName(
            "tableHorizontalScrollBar"
            if orientation == Qt.Orientation.Horizontal
            else "tableVerticalScrollBar"
        )
        bar.setToolTip(label)
        bar.setStyleSheet(_scrollbar_style(False))
