# -*- coding: utf-8 -*-

"""统一的页面级与表格级滚动条样式和行为。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea


_PAGE_SCROLLBAR_STYLE = """
QScrollBar:vertical {
    background: #eaf2f9;
    width: 14px;
    margin: 2px 2px 2px 2px;
    border: 1px solid #c6d8e7;
    border-radius: 6px;
}
QScrollBar::handle:vertical {
    background: #6f9fc2;
    min-height: 30px;
    margin: 2px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover { background: #397eae; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: #eaf2f9;
    height: 14px;
    margin: 2px 2px 2px 2px;
    border: 1px solid #c6d8e7;
    border-radius: 6px;
}
QScrollBar::handle:horizontal {
    background: #6f9fc2;
    min-width: 30px;
    margin: 2px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover { background: #397eae; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}
"""

_TABLE_SCROLLBAR_STYLE = """
QScrollBar:vertical {
    background: #f0f2f4;
    width: 9px;
    margin: 1px;
    border: 1px solid #d9dee3;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #aab4be;
    min-height: 24px;
    margin: 1px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover { background: #7f8c98; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: #f0f2f4;
    height: 9px;
    margin: 1px;
    border: 1px solid #d9dee3;
    border-radius: 4px;
}
QScrollBar::handle:horizontal {
    background: #aab4be;
    min-width: 24px;
    margin: 1px;
    border-radius: 3px;
}
QScrollBar::handle:horizontal:hover { background: #7f8c98; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}
"""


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
    vertical.setStyleSheet(_PAGE_SCROLLBAR_STYLE)

    horizontal = scroll_area.horizontalScrollBar()
    horizontal.setObjectName("pageHorizontalScrollBar")
    horizontal.setToolTip("页面横向滚动：查看当前页面右侧暂未显示的控件。")
    horizontal.setStyleSheet(_PAGE_SCROLLBAR_STYLE)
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
        bar.setStyleSheet(_TABLE_SCROLLBAR_STYLE)
