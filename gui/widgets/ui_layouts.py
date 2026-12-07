# -*- coding: utf-8 -*-
"""Shared layout primitives used across analysis and fitting pages."""

from __future__ import annotations

from typing import Optional, Sequence

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


def apply_group_box_style(group: QGroupBox) -> None:
    """Apply the application's standard group-box typography in one place."""
    group.setStyleSheet(
        "QGroupBox{font-size:12pt;font-weight:bold;}"
        "QGroupBox *{font-size:9.75pt;font-weight:normal;}"
    )


def apply_subgroup_box_style(group: QGroupBox) -> None:
    """Apply the smaller, nested group-box typography used inside a main section."""
    group.setStyleSheet(
        "QGroupBox{font-size:10.5pt;font-weight:bold;}"
        "QGroupBox *{font-size:9.75pt;font-weight:normal;}"
    )


def add_labeled_widget_row(
    layout: QVBoxLayout,
    label_text: str,
    widget: QWidget,
    *,
    label_width: int = 190,
    expand_widget: Optional[bool] = None,
) -> QWidget:
    """Add a label/control row while respecting compact input-control geometry.

    Numeric spin boxes and ordinary combo boxes remain content-sized by default.
    Larger compound widgets, text fields and previews may expand to use the row.
    Callers can explicitly override this inference for controls such as a file
    selector whose contents should remain visible across the available width.
    """
    row = QWidget()
    row_layout = QHBoxLayout(row)
    row_layout.setContentsMargins(0, 2, 0, 2)
    row_layout.setSpacing(10)
    label = QLabel(label_text)
    label.setMinimumWidth(label_width)
    label.setMaximumWidth(label_width)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    row_layout.addWidget(label)

    if expand_widget is None:
        expand_widget = not isinstance(widget, (QAbstractSpinBox, QComboBox))

    policy = widget.sizePolicy()
    if expand_widget:
        policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
        widget.setSizePolicy(policy)
        row_layout.addWidget(widget, 1)
    else:
        policy.setHorizontalPolicy(QSizePolicy.Policy.Fixed)
        widget.setSizePolicy(policy)
        row_layout.addWidget(widget)
        row_layout.addStretch(1)

    layout.addWidget(row)
    return row


def add_checkbox_row(
    layout: QVBoxLayout,
    label_text: str,
    checkboxes: Sequence[QCheckBox],
    *,
    label_width: int = 190,
) -> QWidget:
    """Add a shared checkbox row for export options."""
    row = QWidget()
    row_layout = QHBoxLayout(row)
    row_layout.setContentsMargins(0, 2, 0, 2)
    row_layout.setSpacing(14)
    label = QLabel(label_text)
    label.setMinimumWidth(label_width)
    label.setMaximumWidth(label_width)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    row_layout.addWidget(label)
    for checkbox in checkboxes:
        row_layout.addWidget(checkbox)
    row_layout.addStretch(1)
    layout.addWidget(row)
    return row


def add_export_option_rows(
    layout: QVBoxLayout,
    content_checkboxes: Sequence[QCheckBox],
    *,
    additional_checkboxes: Sequence[QCheckBox] = (),
    location_checkbox: Optional[QCheckBox] = None,
) -> None:
    """Add the shared content, optional-content, and destination rows for exports.

    The checkbox objects and their checked states remain owned by the calling page;
    this helper only standardizes their presentation and row order.
    """
    if content_checkboxes:
        add_checkbox_row(layout, "导出内容：", list(content_checkboxes))
    if additional_checkboxes:
        add_checkbox_row(layout, "附加内容：", list(additional_checkboxes))
    if location_checkbox is not None:
        add_checkbox_row(layout, "保存位置：", [location_checkbox])


def add_left_aligned_action_row(
    layout: QVBoxLayout,
    widgets: Sequence[QWidget],
    *,
    spacing: int = 8,
    top_margin: int = 4,
) -> QHBoxLayout:
    """Append an action row aligned with the page's left-hand parameter column.

    Main actions, exports and workflow controls begin at the same visual
    origin as the parameters above them. Push buttons are kept at their natural
    width and a trailing stretch absorbs unused row space, preventing full-width
    buttons. Callers may keep status labels in a separate row when those labels
    should remain right-aligned.
    """
    row = QHBoxLayout()
    row.setContentsMargins(0, int(top_margin), 0, 0)
    row.setSpacing(int(spacing))
    for widget in widgets:
        if widget is None:
            continue
        if isinstance(widget, QPushButton):
            policy = widget.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Fixed)
            widget.setSizePolicy(policy)
        row.addWidget(widget)
    # The trailing stretch absorbs the row's spare width. Without it, a
    # QPushButton with the default Minimum policy can expand across the page.
    row.addStretch(1)
    layout.addLayout(row)
    return row


def add_output_action_row(
    layout: QVBoxLayout,
    buttons: Sequence[QWidget],
) -> QHBoxLayout:
    """Append a left-aligned row for processing and export actions."""
    return add_left_aligned_action_row(layout, buttons, spacing=8)


def add_workflow_action_row(
    layout: QVBoxLayout,
    buttons: Sequence[QWidget],
) -> QHBoxLayout:
    """Append a compact, left-aligned row for workflow actions.

    Shared button helpers apply a common height and semantic colors while
    preserving content-driven widths. This function standardizes alignment and
    spacing without changing callbacks or enabled states.
    """
    return add_left_aligned_action_row(layout, buttons, spacing=8)


def add_safe_exit_footer(layout: QVBoxLayout, button: QPushButton) -> QHBoxLayout:
    """Place the critical resource-release button in a consistent page footer.

    All major tabs use the same footer margins and a full-width button. The
    helper keeps the button anchored to the bottom of the page independently
    of the amount of scrollable content above it.
    """
    footer = QHBoxLayout()
    footer.setContentsMargins(4, 0, 4, 0)
    footer.setSpacing(0)

    policy = button.sizePolicy()
    policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
    policy.setVerticalPolicy(QSizePolicy.Policy.Fixed)
    button.setSizePolicy(policy)
    button.setFixedHeight(42)

    footer.addWidget(button, 1)
    layout.addLayout(footer)
    return footer


def create_export_settings_layout(group: QGroupBox) -> QVBoxLayout:
    """Create the common vertical layout used by analysis output/export sections."""
    layout = QVBoxLayout(group)
    layout.setContentsMargins(10, 12, 10, 10)
    layout.setSpacing(6)
    return layout
