# -*- coding: utf-8 -*-

"""统一中文 Qt 对话框翻译与确认对话框。"""

from __future__ import annotations

from PySide6.QtCore import QLibraryInfo, QTranslator
from PySide6.QtWidgets import QMessageBox


_QT_STANDARD_BUTTON_TRANSLATIONS = {
    "OK": "确定",
    "Ok": "确定",
    "&OK": "确定",
    "Cancel": "取消",
    "&Cancel": "取消",
    "Yes": "是",
    "&Yes": "是",
    "No": "否",
    "&No": "否",
    "Close": "关闭",
    "&Close": "关闭",
    "Retry": "重试",
    "&Retry": "重试",
    "Ignore": "忽略",
    "&Ignore": "忽略",
    "Apply": "应用",
    "&Apply": "应用",
    "Reset": "重置",
    "Restore Defaults": "恢复默认值",
    "Save": "保存",
    "Open": "打开",
    "Discard": "放弃",
    "Abort": "中止",
    "Help": "帮助",
    "Don't Save": "不保存",
    "Save All": "全部保存",
    "Yes to All": "全部是",
    "No to All": "全部否",
    "Show Details...": "显示详细信息",
    "Show Details…": "显示详细信息",
    "Show Details": "显示详细信息",
    "Hide Details...": "隐藏详细信息",
    "Hide Details…": "隐藏详细信息",
    "Hide Details": "隐藏详细信息",
}


class _ChineseQtFallbackTranslator(QTranslator):
    """Translate common Qt-generated button labels when a .qm entry is absent."""

    def translate(self, context, source_text, disambiguation=None, n=-1):
        return _QT_STANDARD_BUTTON_TRANSLATIONS.get(str(source_text or ""), "")


_INSTALLED_TRANSLATORS = []


def install_chinese_qt_translations(app) -> None:
    """Install Chinese translations for Qt-generated dialog and button text.

    The official qtbase translation is preferred for Qt's other built-in UI
    strings. A small explicit fallback guarantees the standard dialog labels
    used by this application remain Chinese if that translation file is absent
    or does not contain a particular source string.
    """
    if app.property("caipuChineseQtTranslationsInstalled"):
        return

    try:
        translations_path = QLibraryInfo.path(
            QLibraryInfo.LibraryPath.TranslationsPath
        )
        qtbase_translator = QTranslator(app)
        if translations_path and qtbase_translator.load(
            "qtbase_zh_CN.qm", translations_path
        ):
            app.installTranslator(qtbase_translator)
            _INSTALLED_TRANSLATORS.append(qtbase_translator)
    except Exception:
        # A missing or inaccessible optional .qm file must not prevent startup;
        # the explicit fallback below still translates the application's labels.
        pass

    # Install the fallback after qtbase so its exact labels take precedence.
    fallback_translator = _ChineseQtFallbackTranslator(app)
    app.installTranslator(fallback_translator)
    _INSTALLED_TRANSLATORS.append(fallback_translator)
    app.setProperty("caipuChineseQtTranslationsInstalled", True)


def ask_yes_no(
    parent,
    title: str,
    text: str,
    *,
    default_yes: bool = False,
    warning: bool = False,
) -> bool:
    """显示“是 / 否”确认框，并返回用户是否选择“是”。"""

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Question)
    box.setWindowTitle(str(title))
    box.setText(str(text))

    yes_button = box.addButton("是", QMessageBox.ButtonRole.YesRole)
    no_button = box.addButton("否", QMessageBox.ButtonRole.NoRole)
    box.setDefaultButton(yes_button if default_yes else no_button)
    box.setEscapeButton(no_button)
    box.exec()
    return box.clickedButton() is yes_button
