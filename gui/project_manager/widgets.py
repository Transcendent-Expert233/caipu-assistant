"""Shared project-window UI parts and directory dialog."""

from datetime import datetime
from pathlib import Path
from utils.windows_paths import disk

from PySide6.QtCore import QItemSelectionModel, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from gui.widgets import theme
from gui.widgets.ui_layouts import add_labeled_widget_row


def heading(text, level="page"):
    label = QLabel(text)
    theme.heading(label, level)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def label(text):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


from utils.local_clock import local_time


def selected_ids(table, rows, key):
    return {rows[index.row()][key] for index in table.selectionModel().selectedRows()
            if index.row() < len(rows)}


def restore_selected_ids(table, rows, key, selected):
    selection = table.selectionModel()
    selection.clearSelection()
    flags = QItemSelectionModel.SelectionFlag
    for index, row in enumerate(rows):
        if row[key] in selected:
            selection.select(table.model().index(index, 0), flags.Select | flags.Rows)


def documents_directory():
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    if location and Path(location).is_dir():
        return Path(location)
    return Path.home()


def project_template_directory(template_id, documents):
    return documents


class DestinationDialog(QDialog):
    def __init__(self, parent, title, directory, *, kind, default_name=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        self.name = QLineEdit(default_name)
        add_labeled_widget_row(layout, "项目文件夹名称", self.name, label_width=143)
        self.directory = QLineEdit(str(directory))
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.directory, 1)
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        add_labeled_widget_row(layout, "保存到", container, label_width=143)
        self.description = QLineEdit()
        self.options = QComboBox()
        if kind == "create":
            add_labeled_widget_row(layout, "项目简介", self.description, label_width=143)
            self.options.addItem("公开版模板", "public")
            add_labeled_widget_row(layout, "项目模板", self.options, label_width=143)
            self.template_default_directory = str(directory)
            self._update_template_directory(directory)
            self.options.currentIndexChanged.connect(
                lambda _: self._update_template_directory(directory)
            )
        elif kind == "copy":
            self.options.addItem("完整复制项目", False)
            self.options.addItem("仅复制配置并创建空白项目", True)
            add_labeled_widget_row(layout, "复制内容", self.options, label_width=143)
        self.hint = label("")
        layout.addWidget(self.hint)
        actions = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        actions.accepted.connect(self._accept_destination)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def _update_template_directory(self, documents):
        previous = self.template_default_directory
        self.template_default_directory = str(project_template_directory(
            self.options.currentData(), documents
        ))
        if self.directory.text() == previous:
            self.directory.setText(self.template_default_directory)

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择保存位置", self.directory.text())
        if chosen:
            self.directory.setText(chosen)

    def _accept_destination(self):
        name = self.name.text().strip()
        parent = self.directory.text().strip()
        if (
            not name or name in {".", ".."} or name.endswith(".")
            or any(ch in '\\/<>:"|?*' or ord(ch) < 32 for ch in name)
        ):
            self.hint.setText("请输入有效的项目文件夹名称。")
            return
        if not parent or not disk(Path(parent).expanduser()).is_dir():
            self.hint.setText("请选择已存在的保存位置。")
            return
        self.accept()

    def destination(self):
        return Path(self.directory.text().strip()).expanduser() / self.name.text().strip()
