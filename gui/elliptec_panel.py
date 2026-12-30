"""User-initiated Elliptec settings; constructing the page never enumerates ports."""
from PySide6.QtCore import QThread, Signal, Qt
from PySide6.QtWidgets import QGroupBox, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy
from gui.widgets.no_wheel_spinbox import NoWheelComboBox, NoWheelSpinBox
from gui.widgets.device_status_badge import DeviceStatusBadge
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets import theme


class DeviceJob(QThread):
    completed = Signal(object, str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.completed.emit(self.fn(), "")
        except Exception as exc:
            self.completed.emit(None, str(exc))


class ElliptecPanel(QGroupBox):
    def __init__(self, home):
        super().__init__("ELL14K 设置（使用 ELL14K 电动波片架时进行设置）")
        self.home = home
        self.service = home.project_setup.runtime.elliptec
        self.job = None
        self.candidates = {}
        self.port = NoWheelComboBox()
        self.port.setEditable(True)
        self.port.setEditText(home.config_manager.get("elliptec_port",""))
        self.address = NoWheelSpinBox()
        self.address.setRange(0,15)
        try:
            self.address.setValue(int(home.config_manager.get("elliptec_address","0")))
        except (ValueError,TypeError):
            self.address.setValue(0)
        self.badge = DeviceStatusBadge("ELL14K")
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        box = QVBoxLayout(self)
        self.buttons = {}
        def add_button(row, op, caption):
            button = QPushButton(caption)
            theme.style_button(button, "primary" if op in {"connect","discover"} else "secondary")
            button.clicked.connect(lambda checked=False, which=op:self.start(which))
            self.buttons[op] = button
            if row is not None:
                row.addWidget(button)
        ports = QHBoxLayout()
        ports.addWidget(QLabel("COM 端口："))
        self.port.setMinimumContentsLength(7)
        ports.addWidget(self.port)
        add_button(ports, "refresh", "刷新端口")
        ports.addStretch(); box.addLayout(ports)
        discovery = QHBoxLayout()
        add_button(discovery, "discover", "自动识别"); discovery.addStretch(); box.addLayout(discovery)
        addr = QHBoxLayout()
        addr.addWidget(QLabel("通信地址：")); addr.addWidget(self.address)
        tip = QLabel('<span style="color:#b52828">*</span> 默认通信地址一般正确，不需要修改。')
        tip.setWordWrap(False); tip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred); addr.addWidget(tip); addr.addStretch(); box.addLayout(addr)
        connection = QHBoxLayout()
        add_button(connection,"connect","连接 ELL14K"); connection.addStretch(); box.addLayout(connection)
        add_button(None, "disconnect", "断开 ELL14K")  # Added to the hardware page's common action row.
        add_button(box, "recover", "释放探测串口")
        box.setAlignment(self.buttons["recover"], Qt.AlignmentFlag.AlignLeft)
        self.detail.hide()
        box.addWidget(self.detail)
        state = QHBoxLayout(); state.addWidget(self.badge); state.addStretch(); box.addLayout(state)
        self.port.currentTextChanged.connect(self.changed)
        self.address.valueChanged.connect(lambda *_:self.candidates.clear())
        self.address.valueChanged.connect(self.changed)
        self.sync()

    def changed(self,*_):
        self.home.project_setup.confirmed_elliptec = None
        self.sync()

    def sync(self):
        svc = self.service
        idle = not self.job and not self.home.is_connecting and not self.home._acquisition_is_active()
        self.port.setEnabled(bool(idle and not svc.holds_port and not svc.fault))
        self.address.setEnabled(self.port.isEnabled())
        probe_fault = bool(svc.fault and svc.holds_port and svc.last_identity is None)
        self.buttons["recover"].setVisible(probe_fault)
        for op,button in self.buttons.items():
            allowed = (probe_fault if op == "recover" else
                       svc.holds_port and svc.last_identity is not None if op == "disconnect" else
                       not svc.fault and not svc.holds_port)
            button.setEnabled(bool(idle and allowed))
        self.badge.set_status("connecting" if self.job else "error" if svc.fault else "connected" if svc.is_connected else "disconnected")
        if not svc.fault and self.detail.text().startswith("状态待人工核查："):
            self.detail.clear()
        if svc.fault:
            self.detail.setText("状态待人工核查："+svc.fault + ("。请释放探测串口。" if probe_fault else
                                "。请检查供电及连接，待原设备静止后重试「断开 ELL14K」，再按需连接。"))
        self.detail.setVisible(bool(self.detail.text()))

    def start(self,op):
        h,svc = self.home,self.service
        if self.job or h._acquisition_is_active() or h.is_connecting:
            return
        port = self.port.currentText().strip().upper()
        address = self.address.value()
        expected = self.candidates.get(port,"")
        if op=="connect" and not ask_yes_no(self,"确认连接 ELL14K",f"读取并核验 {port}、地址 {address} 的设备身份？"):
            return
        if op not in self.buttons or not self.buttons[op].isEnabled():
            return
        if op=="recover" and not ask_yes_no(self,"确认释放探测串口",
                "只尝试释放残留句柄，不连接、执行 homing 或驱动这个候选设备。请确认后继续。",warning=True):
            return
        funcs = {"refresh":svc.list_ports,"discover":lambda:svc.discover(address),
                 "connect":lambda:svc.connect(port,address,expected),"disconnect":lambda:h.project_setup.runtime.disconnect_device("elliptec"),
                 "recover":svc.release_probe_port}
        self.op = op
        self.job = DeviceJob(funcs[op], self)
        self.job.completed.connect(self.done)
        self.job.finished.connect(self.finished)
        self.sync(); self.home._refresh_project_setup(); self.job.start()

    def done(self,result,error):
        if error:
            self.detail.setText(error+"；如端口被占用，请先关闭占用此端口的 Elliptec 软件。")
            self.home.log_panel.append(self.detail.text())
            return
        op = self.op
        if op=="discover" and not result[0]:
            self.candidates.clear()
            self.detail.setText("未识别到 ELL14K。可刷新后手动选择 COM 端口并点击「连接 ELL14K」核验身份。" + " ".join(result[1]))
            self.home.log_panel.append(self.detail.text()); return
        if op in {"refresh","discover"}:
            selected = self.port.currentText()
            rows, notes = (result,[]) if op=="refresh" else result
            ports = rows if op=="refresh" else [r.port for r in rows]
            self.port.clear(); self.port.addItems(ports)
            self.port.setCurrentIndex(0 if len(ports)==1 else -1)
            if op=="refresh" and selected in ports:
                self.port.setCurrentText(selected)
            if op=="discover":
                self.candidates = {r.port:r.serial for r in rows}
            self.detail.setText(("候选："+"；".join(f"{r.port} {r.model} SN {r.serial}" for r in rows)
                                if rows and op=="discover" else f"共 {len(ports)} 个端口")
                                + ("。请明确选择设备再连接。" if len(ports)>1 else "。") + " ".join(notes))
        elif op=="recover" and self.service.last_identity is None:
            self.candidates.clear()
            self.home.project_setup.confirmed_elliptec = None
            self.detail.setText("探测串口已释放。没有建立设备连接；请明确选择后点击连接。")
        elif op=="connect":
            ident = self.service.last_identity
            self.home.config_manager.update_many({"elliptec_port":ident.port,"elliptec_address":str(ident.address),
                                                 "elliptec_serial_number":ident.serial})
            self.home.project_setup.confirmed_elliptec = None
            self.detail.setText(f"{ident.port} · 地址 {ident.address} · 实测 {ident.model} · SN {ident.serial}；采谱前请确认硬件设置。")
        else:
            self.detail.setText(result[1]); self.home.project_setup.confirmed_elliptec = None
        self.home.log_panel.append(self.detail.text())

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.sync()
        self.home._refresh_project_setup()
