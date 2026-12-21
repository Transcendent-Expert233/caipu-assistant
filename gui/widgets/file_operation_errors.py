"""Readable summaries for managed-file failures."""

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QVBoxLayout
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from gui.widgets.action_icons import decorate


def file_errors(parent, title, failures):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(650, 420)
    layout = QVBoxLayout(dialog)
    summary = QLabel(f"{len(failures)} 项未完成。请检查文件是否可用、目标目录权限及路径长度，再重试失败项。")
    summary.setWordWrap(True)
    layout.addWidget(summary)
    names = QListWidget()
    names.setMaximumHeight(120)
    for name, _ in failures:
        item = QListWidgetItem(name if len(name) <= 68 else f"{name[:42]}…{name[-24:]}", names)
        item.setToolTip(name)
    layout.addWidget(names)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setPlainText("\n\n".join(f"{name}\n{reason}" for name, reason in failures))
    details.setAccessibleName("失败文件与技术详情")
    layout.addWidget(details, 1)
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    copy = actions.addButton("复制详情", QDialogButtonBox.ButtonRole.ActionRole)
    decorate(copy, "copy_error")
    copy.clicked.connect(lambda: QApplication.clipboard().setText(details.toPlainText()))
    actions.rejected.connect(dialog.reject)
    layout.addWidget(actions)
    dialog.exec()
