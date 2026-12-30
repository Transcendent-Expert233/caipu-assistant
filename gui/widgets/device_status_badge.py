"""Compact device status with a readable label and a themed indicator."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from gui.widgets import theme
from hardware.lightfield_service import pending_release_details


class DeviceStatusBadge(QWidget):
    LABELS = {
        "disconnected": "未连接",
        "connecting": "正在连接",
        "connected": "已连接",
        "error": "状态异常",
        "warning": "待确认",
    }

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self.device = device
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.metric("gap_control"))
        if device:
            row.addWidget(QLabel(device))
        self._pill = QFrame()
        pill = QHBoxLayout(self._pill)
        pill.setContentsMargins(8, 3, 8, 3)
        pill.setSpacing(6)
        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        self._label = QLabel()
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        theme.mark(self._label, "caipuDeviceBadgeText")
        pill.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        pill.addWidget(self._label)
        row.addWidget(self._pill)
        row.addStretch()
        self.set_status("disconnected")

    def set_status(self, state, text=None):
        default_text = self.LABELS[state]
        self._label.setText(text if text is not None else default_text)
        self.setAccessibleName(f"{self.device} 连接状态：{self._label.text()}" if self.device else self._label.text())
        theme.mark(self._pill, "caipuDeviceBadge", state)
        theme.mark(self._dot, "caipuDeviceDot", state)

    def text(self):
        return f"{self.device}：{self._label.text()}" if self.device else self._label.text()


    def refresh_from_controller(self, controller, source=None):
        """Mirror transient setup feedback while reading the controller for action state."""
        try:
            if pending_release_details(controller):
                self.set_status("error", "释放失败")
                return False
            connected = bool(controller is not None and controller.is_connected)
        except Exception:
            self.set_status("error")
            return False
        if source is not None and source._pill.property("caipuDeviceBadge") in {"connecting", "error"}:
            self.set_status(source._pill.property("caipuDeviceBadge"), source._label.text())
        elif controller is None:
            self.set_status("error", "控制器不可用")
        else:
            self.set_status("connected" if connected else "disconnected")
        return connected
