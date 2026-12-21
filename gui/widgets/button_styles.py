"""Shared geometry and semantic colors for workflow actions."""

from PySide6.QtWidgets import QPushButton, QSizePolicy

from gui.widgets import theme

ACTION_BUTTON_HEIGHT = 38


def _apply(button: QPushButton, role: str) -> None:
    theme.install_theme()
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.setFixedHeight(ACTION_BUTTON_HEIGHT)
    theme.style_button(button, role)


def style_primary_action_button(button: QPushButton) -> None:
    _apply(button, "primary")


def style_auxiliary_action_button(button: QPushButton) -> None:
    _apply(button, "auxiliary")


def style_workflow_export_button(button: QPushButton) -> None:
    _apply(button, "export")


def style_workflow_continue_button(button: QPushButton) -> None:
    style_primary_action_button(button)


def style_workflow_skip_button(button: QPushButton) -> None:
    _apply(button, "skip")


def style_workflow_end_button(button: QPushButton) -> None:
    _apply(button, "neutral")
