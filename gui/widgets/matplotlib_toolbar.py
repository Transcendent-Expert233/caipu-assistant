# -*- coding: utf-8 -*-
"""Matplotlib Qt 导航工具栏的图标选择。

嵌入式工具栏优先使用 Matplotlib 提供的 SVG 图标；当对应 SVG 图标不可用时，
使用原始图标资源。
"""

from __future__ import annotations

from matplotlib.backends.backend_qtagg import NavigationToolbar2QT


class SvgPreferredNavigationToolbar(NavigationToolbar2QT):
    """优先使用 Matplotlib SVG 图标的导航工具栏。"""

    def _icon(self, name):
        text = str(name)
        if text.lower().endswith(".png"):
            svg_name = text[:-4] + ".svg"
            try:
                icon = super()._icon(svg_name)
                if not hasattr(icon, "isNull") or not icon.isNull():
                    return icon
            except Exception:
                pass
        return super()._icon(name)
