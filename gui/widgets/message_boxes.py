# -*- coding: utf-8 -*-

"""统一中文 Qt 对话框翻译与确认对话框。"""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox

# Keep the established public GUI-bootstrap entry point.
from gui.widgets.dialog_buttons import install_chinese_qt_translations


def ask_yes_no(
    parent,
    title: str,
    text: str,
    *,
    default_yes: bool = False,
    warning: bool = False,
    danger: bool = False,
) -> bool:
    """显示“是 / 否”确认框，并返回用户是否选择“是”。"""

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Question)
    box.setWindowTitle(str(title))
    box.setText(str(text))

    yes_button = box.addButton("是", QMessageBox.ButtonRole.YesRole)
    if danger:
        from gui.widgets import theme

        theme.style_button(yes_button, "danger")
    no_button = box.addButton("否", QMessageBox.ButtonRole.NoRole)
    box.setDefaultButton(yes_button if default_yes else no_button)
    box.setEscapeButton(no_button)
    box.exec()
    return box.clickedButton() is yes_button
