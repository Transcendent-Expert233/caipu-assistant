# -*- coding: utf-8 -*-
"""Shared button styles for primary and workflow actions."""

from PySide6.QtWidgets import QPushButton, QSizePolicy


PRIMARY_ACTION_BUTTON_STYLE = (
    "QPushButton {"
    "background-color:#2e7d32;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 18px;border:1px solid #1b5e20;"
    "border-radius:5px;"
    "}"
    "QPushButton:hover {background-color:#1b5e20;}"
    "QPushButton:pressed {background-color:#145218;}"
    "QPushButton:disabled {background-color:#bdbdbd;color:#eeeeee;border-color:#bdbdbd;}"
)

ACTION_BUTTON_HEIGHT = 38

WORKFLOW_EXPORT_BUTTON_STYLE = (
    "QPushButton {"
    "background-color:#1976d2;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 18px;border:1px solid #0d47a1;"
    "border-radius:5px;"
    "}"
    "QPushButton:hover {background-color:#1565c0;}"
    "QPushButton:pressed {background-color:#0d47a1;}"
    "QPushButton:disabled {background-color:#bdbdbd;color:#eeeeee;border-color:#bdbdbd;}"
)

WORKFLOW_SKIP_BUTTON_STYLE = (
    "QPushButton {"
    "background-color:#ef6c00;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 18px;border:1px solid #e65100;"
    "border-radius:5px;"
    "}"
    "QPushButton:hover {background-color:#e65100;}"
    "QPushButton:pressed {background-color:#bf360c;}"
    "QPushButton:disabled {background-color:#bdbdbd;color:#eeeeee;border-color:#bdbdbd;}"
)

WORKFLOW_END_BUTTON_STYLE = (
    "QPushButton {"
    "background-color:#757575;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 18px;border:1px solid #616161;"
    "border-radius:5px;"
    "}"
    "QPushButton:hover {background-color:#616161;}"
    "QPushButton:pressed {background-color:#424242;}"
    "QPushButton:disabled {background-color:#bdbdbd;color:#eeeeee;border-color:#bdbdbd;}"
)


def _apply_compact_action_geometry(button: QPushButton) -> None:
    """Keep action buttons at their natural text width and a shared height.

    A QPushButton's default horizontal size policy can consume surplus layout
    space. Fixed size policy makes its width follow the styled sizeHint, while
    the shared height keeps adjacent actions visually aligned.
    """
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.setFixedHeight(ACTION_BUTTON_HEIGHT)


def _apply_workflow_button_style(button: QPushButton, style: str) -> None:
    """Apply compact shared geometry and one semantic color to a workflow button."""
    button.setStyleSheet(style)
    _apply_compact_action_geometry(button)


def style_primary_action_button(button: QPushButton) -> None:
    """Apply the standard green style at natural content width and shared height."""
    button.setStyleSheet(PRIMARY_ACTION_BUTTON_STYLE)
    _apply_compact_action_geometry(button)


def style_workflow_export_button(button: QPushButton) -> None:
    """Style the independent export branch in a multi-step workflow."""
    _apply_workflow_button_style(button, WORKFLOW_EXPORT_BUTTON_STYLE)


def style_workflow_continue_button(button: QPushButton) -> None:
    """Style the main green action that advances the workflow."""
    _apply_workflow_button_style(button, PRIMARY_ACTION_BUTTON_STYLE)


def style_workflow_skip_button(button: QPushButton) -> None:
    """Style the orange action that skips or abandons the current step."""
    _apply_workflow_button_style(button, WORKFLOW_SKIP_BUTTON_STYLE)


def style_workflow_end_button(button: QPushButton) -> None:
    """Style a neutral action that ends the analysis workflow."""
    _apply_workflow_button_style(button, WORKFLOW_END_BUTTON_STYLE)


SAFE_EXIT_BUTTON_STYLE = (
    "QPushButton {"
    "background-color:#c62828;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 14px;border:1px solid #8e0000;"
    "border-radius:6px;"
    "}"
    "QPushButton:hover {background-color:#b71c1c;}"
    "QPushButton:pressed {background-color:#8e0000;}"
    "QPushButton:disabled {background-color:#bdbdbd;color:#eeeeee;border-color:#bdbdbd;}"
)


def style_safe_exit_button(button: QPushButton) -> None:
    """Style the critical resource-release action as a prominent full-width bar."""
    button.setStyleSheet(SAFE_EXIT_BUTTON_STYLE)
    button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    button.setFixedHeight(42)
