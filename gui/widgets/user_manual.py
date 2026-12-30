"""Resolve the manual shipped with this running edition and use the Windows PDF association."""
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from utils.app_paths import resource_path

def open_manual():
    path = resource_path("manual", "user_manual.pdf")
    if not path.is_file():
        return False, "说明书不存在", f"说明书文件不存在：{path}"
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        return False, "打开说明书失败", "尝试打开说明书 PDF 失败。请检查系统是否安装了默认 PDF 阅读器。"
    return True, "", "已打开说明书 PDF。"
