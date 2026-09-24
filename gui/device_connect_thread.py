# -*- coding: utf-8 -*-

from PySide6.QtCore import QThread, Signal


class DeviceConnectThread(QThread):
    """
    设备连接在后台线程执行，PySide 主界面持续处理用户事件。

    connect_function 应当是类似：
        controller.connect

    它应返回：
        (bool, str)
    """

    result_ready = Signal(bool, str)

    def __init__(
        self,
        connect_function,
        device_path,
        parent=None,
    ):
        super().__init__(parent)

        self.connect_function = connect_function
        self.device_path = str(device_path)

    def run(self):
        try:
            ok, message = self.connect_function(
                self.device_path
            )

            self.result_ready.emit(
                bool(ok),
                str(message),
            )

        except Exception as exc:
            self.result_ready.emit(
                False,
                "后台连接发生异常："
                f"{type(exc).__name__}: {exc}",
            )
