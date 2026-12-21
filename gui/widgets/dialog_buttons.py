"""Chinese captions for Qt dialog buttons; Qt retains roles, shortcuts and results."""
from PySide6.QtCore import QLibraryInfo, QTranslator
from PySide6.QtWidgets import QApplication, QDialogButtonBox as QtDialogButtonBox

# Map by Qt identity, not the displayed text (which depends on the host).
# Also used by the application translator for Qt-owned internal dialogs.
_STANDARD = {
    "Ok": ("OK", "确定"), "Cancel": ("Cancel", "取消"),
    "Yes": ("Yes", "是"), "No": ("No", "否"),
    "Close": ("Close", "关闭"), "Retry": ("Retry", "重试"),
    "Ignore": ("Ignore", "忽略"), "Apply": ("Apply", "应用"),
    "Reset": ("Reset", "重置"), "RestoreDefaults": ("Restore Defaults", "恢复默认值"),
    "Save": ("Save", "保存"), "Open": ("Open", "打开"),
    "Discard": ("Discard", "放弃"), "Abort": ("Abort", "中止"),
    "Help": ("Help", "帮助"), "SaveAll": ("Save All", "全部保存"),
    "YesToAll": ("Yes to All", "全部是"), "NoToAll": ("No to All", "全部否"),
}
_STANDARD_CAPTIONS = {getattr(QtDialogButtonBox.StandardButton, key): pair[1]
                      for key, pair in _STANDARD.items()}
_STANDARD_WORDS = {en.casefold(): zh for en, zh in _STANDARD.values()}
_STANDARD_WORDS["don't save"] = "不保存"
_CONTEXT_WORDS = {
    "QMessageBox": {"show details": "显示详细信息", "hide details": "隐藏详细信息"},
    "QFileDialog": {"choose": "选择", "select folder": "选择文件夹"},
    "QColorDialog": {"pick screen color": "拾取屏幕颜色", "add to custom colors": "添加到自定义颜色"},
    "QFontDialog": {"strikeout": "删除线", "underline": "下划线"},
}
_QT_BUTTON_CONTEXTS = {"QPlatformTheme", "QDialogButtonBox", "QDialog", "QMessageBox",
                       "QFileDialog", "QColorDialog", "QFontDialog", "QProgressDialog",
                       "QInputDialog", "QGuiApplication", "QWindowsTheme"}

def qt_button_translation(context, source_text):
    """Return None for unknown text: allow qtbase/platform translations to run."""
    if context not in _QT_BUTTON_CONTEXTS:
        return None
    key = (source_text or "").replace("&", "").casefold().rstrip(".…")
    return _CONTEXT_WORDS.get(context, {}).get(key) or _STANDARD_WORDS.get(key)


class _ChineseQtFallbackTranslator(QTranslator):
    """Only override known Qt button chrome; never translate application data."""

    def isEmpty(self):
        # A Python translator has no binary catalogue of its own.
        return False

    def translate(self, context, source_text, disambiguation=None, n=-1):
        return qt_button_translation(context, source_text)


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


class ChineseDialogButtonBox(QtDialogButtonBox):
    """App-owned button box; local captions work even without a global translator.

    Keep Qt's standard buttons and platform order; never relabel a custom action.
    """
    def __init__(self, *args, **kwargs):
        # Embedders may construct a project page without going through main().
        app = QApplication.instance()
        if app is not None and not app.property("caipuChineseQtTranslationsInstalled"):
            install_chinese_qt_translations(app)
        super().__init__(*args, **kwargs)
        self._label_standard_buttons()

    def _label_standard_buttons(self):
        for btn in self.buttons():
            caption = _STANDARD_CAPTIONS.get(self.standardButton(btn))
            if caption:
                btn.setText(caption)

    def setStandardButtons(self, buttons):
        super().setStandardButtons(buttons)
        self._label_standard_buttons()

    def addButton(self, *args, **kwargs):
        button = super().addButton(*args, **kwargs)
        if button is not None:
            caption = _STANDARD_CAPTIONS.get(self.standardButton(button))
            if caption:
                button.setText(caption)
        return button
