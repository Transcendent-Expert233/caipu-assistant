"""Compact name and dirty-state readout for the free-plot command row."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QLabel, QSizePolicy


class PlotPlanCaption(QLabel):
    """Use the space left by command buttons, not the wrapped QLabel size hint."""

    def __init__(self):
        super().__init__()
        self._name = ""
        self._dirty = False
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self):
        return QSize(0, self.sizeHint().height())

    def set_caption(self, name, dirty):
        self._name = name or "未命名绘图方案"
        self._dirty = dirty
        full = self._name + (" · 待保存" if dirty else "")
        self.setToolTip(full)
        self.setAccessibleName(full)
        self._update_display()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_display()

    def _update_display(self):
        metrics, width = self.fontMetrics(), self.contentsRect().width()
        suffix = " · 待保存" if self._dirty else ""
        # Preserve the dirty indication even when the name must be shortened.
        name = " ".join(self._name.splitlines())
        if metrics.horizontalAdvance(name + suffix) <= width:
            displayed = name + suffix
        elif suffix and width < metrics.horizontalAdvance("…" + suffix):
            displayed = metrics.elidedText("待保存", Qt.TextElideMode.ElideRight, width)
        else:
            displayed = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle,
                                            max(0, width - metrics.horizontalAdvance(suffix))) + suffix
        if self.text() != displayed:
            self.setText(displayed)
