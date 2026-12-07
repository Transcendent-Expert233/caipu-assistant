# -*- coding: utf-8 -*-

from datetime import datetime
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QPlainTextEdit, QPushButton, QHBoxLayout, QSizePolicy
)


class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)

        self.clear_button = QPushButton("清空日志")
        self.clear_button.clicked.connect(self.clear)

        button_layout = QHBoxLayout()
        button_layout.addWidget(self.clear_button)
        button_layout.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setMinimumHeight(160)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        layout.addWidget(self.log_edit, 1)
        layout.addLayout(button_layout)

    def append(self, message):
        now = datetime.now().strftime("%H:%M:%S")
        self.log_edit.appendPlainText(f"[{now}] {message}")

        # 每次新增日志后都滚动到最下方，确保最新状态始终可见。
        scrollbar = self.log_edit.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def clear(self):
        self.log_edit.clear()
