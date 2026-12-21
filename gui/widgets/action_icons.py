from functools import lru_cache

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QScrollArea
from PySide6.QtSvg import QSvgRenderer

from utils.app_paths import resource_path


@lru_cache(maxsize=48)
def icon(name):
    return QIcon(str(resource_path("icons", "v1130", name + ".svg")))


def decorate(button, name, *, description=None):
    if name in {"save_result", "save_result_light", "export_result", "export_result_light", "to_plot", "open_folder"}:
        action = button.property("caipuAction")
        light = action in {"primary", "export"}
        stem = name.removesuffix("_light")
        base = icon(stem + "_light" if light and stem in {"save_result", "export_result"} else stem)
        selected = QIcon()
        data = resource_path("icons", "v1130", stem + ".svg").read_bytes()
        data = data.replace(b"#526983", b"#788795").replace(b"#27825E", b"#788795").replace(b"#2563EB", b"#788795").replace(b"#EAF2FC", b"none")
        renderer = QSvgRenderer(QByteArray(data))
        for size in (18, 24, 36, 48):
            pixmap = base.pixmap(size, size)
            selected.addPixmap(pixmap, QIcon.Mode.Normal)
            disabled = QPixmap(size, size)
            disabled.fill(Qt.GlobalColor.transparent)
            painter = QPainter(disabled)
            renderer.render(painter)
            painter.end()
            selected.addPixmap(disabled, QIcon.Mode.Disabled)
        button.setIcon(selected)
    else:
        button.setIcon(icon(name))
    button.setIconSize(QSize(18, 18))
    if description:
        button.setAccessibleName(description)
        button.setToolTip(description)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)


class LoadingRing(QLabel):
    def __init__(self):
        super().__init__()
        self.setFixedSize(26, 26)
        self.angle = 0
        self.graphic = icon("loading_ring")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start(45)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def advance(self):
        self.angle = (self.angle + 15) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self.angle)
        self.graphic.paint(painter, -12, -12, 24, 24)



def reveal_action(widget):
    """Reveal a restored action after layout, and briefly outline its position."""
    def mark():
        if not widget.isVisible():
            return
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(widget, 12, 28)
            parent = parent.parentWidget()
        timer = getattr(widget, "_location_timer", None)
        if timer is None:
            timer = QTimer(widget)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: style(False))
            widget._location_timer = timer

        style(True)
        timer.start(1650)

    def style(enabled):
        widget.setProperty("caipuLocated", enabled)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    QTimer.singleShot(0, widget, mark)
