# -*- coding: utf-8 -*-

"""让鼠标滚轮专用于页面滚动的输入控件。

滚轮事件交给父级滚动区域处理；数值与选项通过键盘、上下按钮或
下拉列表显式设置。
"""

from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QSpinBox,
)


class NoWheelSpinBox(QSpinBox):
    """将滚轮事件交给父级滚动区域的整数输入框。"""

    def wheelEvent(self, event):
        event.ignore()


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    """将滚轮事件交给父级滚动区域的浮点输入框。"""

    def wheelEvent(self, event):
        event.ignore()


class NoWheelComboBox(QComboBox):
    """将滚轮事件交给父级滚动区域的下拉选择框。"""

    def wheelEvent(self, event):
        event.ignore()
