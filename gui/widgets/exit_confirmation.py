"""Shared confirmation dialog and connection-status wording."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout

from gui.widgets import theme


def device_status(probe):
    """Return None when a connection state cannot be safely established."""
    try:
        return bool(probe())
    except Exception:
        return None


class ExitDialog(QDialog):
    def __init__(self, parent, lightfield=False, kinesis=False, *, blocked="", elliptec=False, esp301=False, lightfield_release_pending=False):
        super().__init__(parent)
        self.setObjectName("exitConfirmation")
        active = lightfield is not False or kinesis is not False or elliptec is not False or esp301 is not False
        title = ("暂时无法退出" if blocked else
                 "确认安全退出" if active else "确认退出采谱小助手")
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(24, 24))
        header.addWidget(icon)
        caption = QLabel(title)
        theme.heading(caption, "section")
        header.addWidget(caption, 1)
        layout.addLayout(header)

        if blocked:
            lines = (blocked,)
        elif lightfield_release_pending:
            lines = ("LightField 上次释放未确认，程序仍持有原 Automation。",
                     "确认后将核查上次断开 LightField 的结果；失效代理不会再次请求释放。")
            if kinesis is True:
                lines += ("Kinesis 波片旋转架也将断开。",)
            elif kinesis is None:
                lines += ("Kinesis 状态暂时无法确认，将按安全退出流程核查。",)
        elif lightfield is None or kinesis is None or elliptec is None or esp301 is None:
            lines = (
                "暂时无法读取设备连接状态。",
                "确认后将尝试断开设备；如果操作失败，程序会保持打开。",
            )
        else:
            lines = {
                (False, False): (
                    "当前未连接 LightField 或 Kinesis。",
                    "确认后将保存并关闭当前项目（如已打开）。",
                ),
                (True, False): (
                    "当前已连接 LightField。",
                    "确认后将关闭 LightField 主程序，并保存、关闭当前项目（如已打开）。",
                ),
                (False, True): (
                    "当前已连接 Kinesis 波片旋转架。",
                    "确认后将断开波片旋转架连接，并保存、关闭当前项目（如已打开）。",
                ),
                (True, True): (
                    "当前已连接 LightField 和 Kinesis 波片旋转架。",
                    "确认后将关闭 LightField 主程序、断开波片旋转架连接，并保存、关闭当前项目（如已打开）。",
                ),
            }[(lightfield, kinesis)]
        if not blocked and elliptec is True:
            lines = (*lines,"已连接 ELL14K；确认退出后将释放其串口。")
        if not blocked and esp301 is not False:
            lines += ("将核查并释放 ESP301 会话，不移动位移台。" if esp301 is None else "已连接 ESP301；确认后将释放会话，不移动位移台。",)
        for line in lines:
            body = QLabel(line)
            body.setTextFormat(Qt.TextFormat.PlainText)
            body.setWordWrap(True)
            layout.addWidget(body)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        theme.mark(divider, "caipuDivider")
        layout.addWidget(divider)
        buttons = QHBoxLayout()
        stay = QPushButton("返回程序" if blocked else "继续使用")
        stay.clicked.connect(self.reject)
        stay.setDefault(True)
        buttons.addWidget(stay, 1)
        if not blocked:
            confirm = QPushButton("确认退出")
            theme.style_button(confirm, "danger")
            confirm.setAutoDefault(False)
            confirm.clicked.connect(self.accept)
            buttons.addWidget(confirm, 1)
        layout.addLayout(buttons)
        stay.setFocus()
