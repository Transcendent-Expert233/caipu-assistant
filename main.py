# -*- coding: utf-8 -*-

import sys

from app_info import APP_NAME, APP_VERSION, WINDOWS_APP_ID
from utils.app_paths import resource_path
from utils.runtime_diagnostics import install_exception_hooks

# 在加载 GUI 与硬件模块前启用未捕获异常记录。
install_exception_hooks()


def _set_windows_app_identity():
    """设置 Windows 应用标识，使任务栏使用采谱小助手自身的图标和分组。"""

    if sys.platform != "win32":
        return

    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            WINDOWS_APP_ID
        )
    except Exception:
        # 应用标识只影响 Windows 外观，不影响程序功能。
        pass


def _normalize_application_font(app):
    """把像素字体转换为具有有效 pointSize 的应用字体，供 Qt/Matplotlib 统一使用。"""

    from PySide6.QtGui import QFontInfo

    font = app.font()
    if font.pointSize() > 0:
        return
    actual_size = QFontInfo(font).pointSize()
    if actual_size <= 0:
        actual_size = 9
    font.setPointSize(int(actual_size))
    app.setFont(font)


def main():
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from utils.config_manager import ConfigManager
    from gui.main_window import MainWindow
    from gui.widgets.message_boxes import install_chinese_qt_translations

    _set_windows_app_identity()

    app = QApplication(sys.argv)
    install_chinese_qt_translations(app)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)

    icon_path = resource_path("icons", "app.ico")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    _normalize_application_font(app)

    config_manager = ConfigManager()

    window = MainWindow(config_manager)
    if icon_path.exists():
        window.setWindowIcon(QIcon(str(icon_path)))
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
