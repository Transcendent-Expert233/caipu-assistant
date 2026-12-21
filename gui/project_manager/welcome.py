"""The landing page and reusable project-manager action cards."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QWidget

from app_info import APP_VERSION
from gui.widgets import theme
from utils.app_paths import resource_path


def action_card(title, description, asset, callback):
    button = QPushButton()
    button.setAccessibleName(title)
    button.setAccessibleDescription(description)
    button.setMinimumHeight(69)
    theme.mark(button, "caipuShortcut")
    if asset in {"open_project", "import_project", "sync_project"}:
        theme.style_button(button, "auxiliary")
    layout = QGridLayout(button)
    layout.setContentsMargins(12, 6, 12, 6)
    icon = QLabel()
    image = QIcon(str(resource_path("icons", "project_actions", asset + ".svg")))
    icon.setPixmap(image.pixmap(QSize(28, 28), button.devicePixelRatioF()))
    layout.addWidget(icon, 0, 0, 2, 1)
    for row, (value, role) in enumerate(((title, "title"), (description, "detail"))):
        caption = QLabel(value)
        caption.setWordWrap(True)
        theme.mark(caption, "caipuShortcutText", role)
        layout.addWidget(caption, row, 1)
    for child in button.findChildren(QLabel):
        child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    layout.setColumnStretch(1, 1)
    button.clicked.connect(lambda _checked=False: callback())
    return button


class BrandHeader(QWidget):
    """Compact header for the single project home."""

    def __init__(self, show_info):
        super().__init__()
        self.original_logo = QPixmap(str(resource_path("images", "caipu_assistant_logo_cat.png")))
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(theme.color("surface")))
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        layout = QGridLayout(self)
        layout.setContentsMargins(10, 0, 10, 8)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(2, 1)
        self.logo = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.logo.setAccessibleName("采谱小助手 Caipu Assistant")
        layout.addWidget(self.logo, 0, 1)
        tagline = QLabel(f"面向科研实验的光谱采集、处理与分析工具  ·  {APP_VERSION}")
        tagline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(tagline, 1, 1)
        info = QPushButton("程序说明")
        info.clicked.connect(show_info)
        layout.addWidget(info, 0, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        dpr = self.devicePixelRatioF()
        image = self.original_logo.scaled(round(390 * dpr), round(126 * dpr),
                                          Qt.AspectRatioMode.KeepAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation)
        image.setDevicePixelRatio(dpr)
        self.logo.setFixedHeight(round(image.height() / dpr))
        self.logo.setPixmap(image)
