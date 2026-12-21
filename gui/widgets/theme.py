"""Shared Fluent 2 colors, styles and compact Qt Widgets layout helpers."""

from utils.windows_paths import disk
import json
from functools import lru_cache
from string import Template
from sys import platform

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QAbstractSpinBox, QApplication, QBoxLayout, QComboBox, QGroupBox, QLabel, QLineEdit, QPushButton, QStyledItemDelegate, QStyle, QStyleOptionViewItem, QTabWidget, QVBoxLayout, QWidget

from utils.app_paths import resource_path


@lru_cache(maxsize=1)
def tokens():
    return json.loads(disk(resource_path("theme", "tokens.json")).read_text(encoding="utf-8"))


def color(name):
    return tokens()["colors"][name]


def metric(name):
    return tokens()["metrics"][name]


def mark(widget, key, value="true"):
    if widget.property(key) != value:
        widget.setProperty(key, value)
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()


def install_theme():
    app = QApplication.instance()
    if app.property("caipuThemeLoaded"):
        return
    template = disk(resource_path("theme", "controls.qss.in")).read_text(encoding="utf-8")
    spec = tokens()
    stylesheet = Template(template).substitute(
        spec["colors"] | spec["metrics"] | spec["typography_pt"] | {
            "check_icon": resource_path("theme", "indicators", "checked.svg").as_posix(),
            "partial_icon": resource_path("theme", "indicators", "partial.svg").as_posix(),
        }
    )
    app.setStyleSheet(app.styleSheet() + "\n" + stylesheet)
    app.setPalette(_page_palette(app))
    if platform == "win32":
        _font(app, "compact")
    from gui.widgets.page_wheel import PageWheelRouter

    app.page_wheel_router = PageWheelRouter(app)
    app.installEventFilter(app.page_wheel_router)
    app.section_styler = SectionStyler(app)
    app.installEventFilter(app.section_styler)
    app.item_focus_router = ItemFocusRouter(app)
    app.installEventFilter(app.item_focus_router)
    app.setProperty("caipuThemeLoaded", True)


def _page_palette(widget):
    palette = QPalette(widget.palette())
    role = QPalette.ColorRole
    for name, token in (
        ("Window", "window"), ("WindowText", "ink"), ("Base", "surface"),
        ("AlternateBase", "subtle"), ("Text", "ink"), ("Button", "surface"),
        ("ButtonText", "ink"), ("Highlight", "selected"), ("HighlightedText", "selected_ink"),
        ("PlaceholderText", "muted"), ("Accent", "focus"), ("Link", "export"),
    ):
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            palette.setColor(group, getattr(role, name), QColor(color(token)))
    for target in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, target, QColor(color("disabled_ink")))
    palette.setColor(QPalette.ColorGroup.Disabled, role.Base, QColor(color("disabled")))
    return palette


def _font(widget, size, weight=None):
    font = QFont(widget.font())
    if platform == "win32":
        font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"])
    font.setPointSizeF(tokens()["typography_pt"][size])
    if weight is not None:
        font.setWeight(weight)
    widget.setFont(font)


def heading(label, level="page"):
    label.setStyleSheet("")
    _font(label, level, QFont.Weight.DemiBold)
    mark(label, "caipuHeading")
    if level == "page":
        mark(label, "caipuPageHeading")
    if level == "section":
        mark(label, "caipuSectionHeading")


def set_status(label, state):
    mark(label, "caipuStatus", state)


STATUS_TOKENS = {
    **dict.fromkeys(("available", "succeeded", "completed", "connected", "success", "INFO"), "primary"),
    **dict.fromkeys(("running", "active", "connecting", "processing"), "export"),
    **dict.fromkeys(("incomplete", "modified", "pending_removal", "partial", "unresolved",
                     "nonconverged", "attention", "WARNING"), "skip"),
    **dict.fromkeys(("conflicts", "failed", "missing", "error", "ERROR"), "danger"),
}


def status_token(state):
    return STATUS_TOKENS.get(state, "muted")


@lru_cache(maxsize=8)
def _status_icon(token):
    pixmap = QPixmap(8, 8)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color(token)))
        painter.drawEllipse(0, 0, 8, 8)
    return QIcon(pixmap)


def status_icon(state):
    return _status_icon(status_token(state))


def style_button(button, role):
    """Replace the equivalent legacy presentation while retaining hit areas."""
    button.setStyleSheet("")
    mark(button, "caipuAction", role)
    if role != "neutral":
        _font(button, "compact", QFont.Weight.Bold)
    height = metric({
        "neutral": "control_height",
        "caution": "control_height",
        "auxiliary": "control_height",
        "danger": "safe_exit_height",
    }.get(role, "prominent_height"))
    min_height = max(button.minimumHeight(), height, button.fontMetrics().height() + 10)
    if button.maximumHeight() < min_height:
        button.setMaximumHeight(min_height)
    button.setMinimumHeight(min_height)

    # Several controls have a tuned minimum width. Leave their layout policy
    # and button-group behavior intact rather than reassigning widths here.
    button.updateGeometry()


class CheckFocusDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        item = QStyleOptionViewItem(option)
        if index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.state &= ~QStyle.StateFlag.State_MouseOver
            if not self.parent().property("caipuKeyboardFocus") == "true":
                item.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, item, index)


class ItemFocusRouter(QObject):
    """Keep mouse check marks and keyboard navigation visually distinct."""
    def eventFilter(self, receiver, event):
        view = receiver if isinstance(receiver, QAbstractItemView) else (
            receiver.parentWidget() if isinstance(receiver, QWidget) else None)
        if not isinstance(view, QAbstractItemView):
            return False
        if event.type() == QEvent.Type.Show and type(view.itemDelegate()) is QStyledItemDelegate:
            view.setItemDelegate(CheckFocusDelegate(view))
        if event.type() == QEvent.Type.MouseButtonPress:
            mark(view, "caipuKeyboardFocus", "false")
        elif event.type() == QEvent.Type.KeyPress or (event.type() == QEvent.Type.FocusIn and event.reason() != Qt.FocusReason.MouseFocusReason):
            mark(view, "caipuKeyboardFocus", "true")
        return False


class SectionStyler(QObject):
    def eventFilter(self, receiver, event):
        if event.type() == QEvent.Type.Show and isinstance(receiver, QGroupBox):
            style_group(receiver)
        return False


def style_group(group):
    if not group.title() or group.property("caipuSection"):
        return
    ancestor = group.parentWidget()
    while ancestor is not None and not isinstance(ancestor, QGroupBox):
        ancestor = ancestor.parentWidget()
    level = "secondary" if ancestor is not None or group.property("caipuSubgroup") else "primary"
    layout = group.layout()
    group.setStyleSheet("")
    if layout is not None and not group.isCheckable():
        if not isinstance(layout, QBoxLayout) or layout.direction() != QBoxLayout.Direction.TopToBottom:
            # Keep existing grid/row positions and give the heading its own full-width row.
            body = QWidget(group)
            body.setLayout(layout)
            layout.setContentsMargins(0, 0, 0, 0)
            layout = QVBoxLayout(group)
            layout.addWidget(body)
        title = group.title()
        header = QLabel(title, group)
        header.setTextFormat(Qt.TextFormat.PlainText)
        header.setWordWrap(True)
        _font(header, "section" if level == "primary" else "compact", QFont.Weight.DemiBold)
        mark(header, "caipuSectionHeader", level)
        layout.insertWidget(0, header)
        if not group.accessibleName():
            group.setAccessibleName(title)
        group.setTitle("")
        mark(group, "caipuCustomHeader")
    mark(group, "caipuSection", level)
    # QGroupBox caches insets from its style before dynamic properties are set.
    QApplication.sendEvent(group, QEvent(QEvent.Type.StyleChange))
    if layout is not None:
        inset = metric("section_inset")
        layout.setContentsMargins(inset, 12, inset, 8)
        layout.setSpacing(metric("gap_control"))


def apply_page(widget, *, groups=(), include_groups=False):
    if widget.property("caipuPage"):
        return
    install_theme()
    mark(widget, "caipuPage")
    widget.setAutoFillBackground(True)
    widget.setPalette(_page_palette(widget))
    _font(widget, "compact")
    if include_groups:
        groups = widget.findChildren(QGroupBox)
    for group in groups:
        style_group(group)
    for tabs in widget.findChildren(QTabWidget):
        tabs.tabBar().setUsesScrollButtons(True)
    for field in widget.findChildren(QLineEdit):
        if not isinstance(field.parentWidget(), (QComboBox, QAbstractSpinBox)) and not field.styleSheet():
            mark(field, "caipuField")
    for button in widget.findChildren(QPushButton):
        if not button.property("caipuAction") and not button.styleSheet():
            style_button(button, "neutral")


class ResponsiveRows(QWidget):
    """Keep two control groups inline when they fit, stacked otherwise."""

    def __init__(self, first, second, *, wrap=True, expand_first=False, spacing=None):
        super().__init__()
        self._first = first
        self._second = second
        self._wrap = wrap
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(metric("gap_control") if spacing is None else spacing)
        self._row.addLayout(first, 1 if expand_first else 0)
        self._row.addLayout(second)
        if not expand_first:
            self._row.addStretch(1)

    def enable_wrapping(self):
        self._wrap = True
        self._reflow(self.width())
        self.updateGeometry()

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if self._wrap:
            return QSize(max(self._first.minimumSize().width(), self._second.minimumSize().width()), size.height())
        return size

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._wrap:
            self._reflow(event.size().width())

    def _reflow(self, width):
        inline_width = self._first.minimumSize().width() + self._second.minimumSize().width() + self._row.spacing()
        direction = QBoxLayout.Direction.LeftToRight if width >= inline_width else QBoxLayout.Direction.TopToBottom
        if self._row.direction() != direction:
            self._row.setDirection(direction)
            self.updateGeometry()
