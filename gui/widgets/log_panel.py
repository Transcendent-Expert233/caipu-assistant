# -*- coding: utf-8 -*-

from datetime import datetime
from PySide6.QtWidgets import QWidget, QVBoxLayout, QPlainTextEdit, QPushButton, QHBoxLayout


class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)

        self.clear_button = QPushButton("清空日志")
        self.clear_button.clicked.connect(self.clear)

        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(self.clear_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.log_edit)
        layout.addLayout(button_layout)

    def append(self, message):
        now = datetime.now().strftime("%H:%M:%S")
        self.log_edit.appendPlainText(f"[{now}] {message}")

    def clear(self):
        self.log_edit.clear()
