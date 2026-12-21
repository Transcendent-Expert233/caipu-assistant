"""Route wheels over embedded controls to the surrounding page."""

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QAbstractSpinBox, QComboBox, QScrollArea, QWidget,
)


class PageWheelRouter(QObject):
    def eventFilter(self, receiver, event):
        if event.type() != QEvent.Type.Wheel or not isinstance(receiver, QWidget):
            return False
        if receiver.window().windowType() == Qt.WindowType.Popup:
            return False
        parent = receiver
        protected = False
        while parent is not None:
            if parent.property("caipuLocalWheel"):
                return False
            if isinstance(parent, (QComboBox, QAbstractSpinBox, QAbstractItemView, FigureCanvasQTAgg)):
                protected = True
            if protected and isinstance(parent, QScrollArea) and parent.objectName() == "pageScrollArea":
                bar = parent.verticalScrollBar()
                delta = event.pixelDelta().y() or event.angleDelta().y()
                if bar.isVisible() and ((delta < 0 and bar.value() < bar.maximum()) or
                                        (delta > 0 and bar.value() > bar.minimum())):
                    forwarded = QWheelEvent(
                        bar.mapFromGlobal(event.globalPosition()), event.globalPosition(),
                        event.pixelDelta(), event.angleDelta(), event.buttons(),
                        event.modifiers(), event.phase(), event.inverted(),
                        event.source(), event.pointingDevice(),
                    )
                    QApplication.sendEvent(bar, forwarded)
                    return True
            parent = parent.parentWidget()
        return protected
