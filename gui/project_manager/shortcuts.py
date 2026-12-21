"""Compact, responsive overview actions using standard accessible buttons."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from gui.widgets import theme
from .sections import SECTIONS, SHORTCUTS, section_icon


class ShortcutGrid(QWidget):
    def __init__(self, navigate):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.buttons = []
        self.columns = 0
        for key, description in SHORTCUTS.items():
            button = QPushButton()
            button.setAccessibleName(SECTIONS[key])
            button.setAccessibleDescription(description)
            button.setFixedHeight(84)
            theme.mark(button, "caipuShortcut")
            content = QGridLayout(button)
            content.setContentsMargins(10, 6, 10, 6)
            art = QLabel()
            art.setPixmap(section_icon(key).pixmap(QSize(30, 30), self.devicePixelRatioF()))
            content.addWidget(art, 0, 0, 2, 1)
            for row, value in enumerate((SECTIONS[key], description)):
                caption = QLabel(value)
                caption.setWordWrap(True)
                caption.setMinimumWidth(0)
                caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                theme.mark(caption, "caipuShortcutText", "title" if row == 0 else "detail")
                content.addWidget(caption, row, 1)
            art.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            content.setColumnStretch(1, 1)
            button.clicked.connect(lambda _checked=False, section=key: navigate(section))
            self.buttons.append(button)
        self._arrange(2)

    def minimumSizeHint(self):
        return QSize(180, self.grid.minimumSize().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange(max(1, min(4, (event.size().width() + 8) // 218)))

    def _arrange(self, columns):
        if self.columns == columns:
            return
        self.columns = columns
        for index, button in enumerate(self.buttons):
            self.grid.removeWidget(button)
            self.grid.addWidget(button, index // columns, index % columns)
        for column in range(4):
            self.grid.setColumnStretch(column, int(column < columns))
        self.updateGeometry()
