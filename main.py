# -*- coding: utf-8 -*-

import os
import sys

if os.name == "nt" and not getattr(sys, "frozen", False):
    # Bootstrap before importing project modules. This is a local importlib
    # search path, never a project identity, Qt filename or hardware argument.
    from pathlib import Path
    _app = str(Path(__file__).absolute().parent)
    _prefix = "\\\\?\\"
    if len(_app.encode("utf-16-le")) // 2 >= 180 and not _app.startswith(_prefix):
        _native = _prefix + "UNC\\" + _app[2:] if _app.startswith("\\\\") else _prefix + _app
        sys.path.insert(0, _native)

from utils.windows_paths import disk

from app_info import APP_NAME, APP_TITLE, APP_VERSION, WINDOWS_APP_ID
from utils.app_paths import resource_path
from utils.runtime_diagnostics import install_exception_hooks, install_qt_message_handler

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


def _use_light_appearance(app):
    """Use fixed light widget colors and ignore the platform color scheme."""

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPalette

    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    palette = QPalette(QColor("#efefef"), QColor("#f5f7fa"))
    role = QPalette.ColorRole
    for color_role, color in (
        (role.Base, "#ffffff"),
        (role.AlternateBase, "#f0f4fa"),
        (role.Highlight, "#2265a4"),
        (role.HighlightedText, "#ffffff"),
        (role.Link, "#175896"),
        (role.LinkVisited, "#644385"),
        (role.ToolTipBase, "#fff9e7"),
        (role.ToolTipText, "#20252b"),
        (role.PlaceholderText, "#59636e"),
    ):
        palette.setColor(color_role, QColor(color))
    for color_role in (role.Text, role.WindowText, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, color_role, QColor("#626b75"))
    app.setPalette(palette)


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

    from gui.widgets.message_boxes import install_chinese_qt_translations
    from gui.widgets.theme import install_theme

    _set_windows_app_identity()
    install_qt_message_handler()

    app = QApplication(sys.argv)
    _use_light_appearance(app)
    install_chinese_qt_translations(app)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_TITLE)
    app.setApplicationVersion(APP_VERSION)

    icon_path = resource_path("icons", "app.ico")
    if disk(icon_path).exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    _normalize_application_font(app)
    install_theme()

    if "--legacy-workspace" in sys.argv[1:]:
        from gui.main_window import MainWindow
        from utils.config_manager import ConfigManager

        config_manager = ConfigManager()
        window = MainWindow(config_manager)
    else:
        from gui.project_manager.window import ProjectWindow
        from utils.app_paths import app_config_path
        from utils.config_manager import ConfigManager
        from utils.tag_manager import TagManager

        # 程序可编辑配置与项目设置、本机设备配置分开；不迁移其他版本的文件。
        if not disk(app_config_path("app_config.json")).exists():
            ConfigManager()
        if not disk(app_config_path("naming_tags.json")).exists():
            TagManager()
        window = ProjectWindow()
    if disk(icon_path).exists():
        window.setWindowIcon(QIcon(str(icon_path)))
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--project"]:
        from application.project_cli import run

        sys.exit(run(sys.argv[2:]))
    main()
