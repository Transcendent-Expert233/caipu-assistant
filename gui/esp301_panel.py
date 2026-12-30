from PySide6.QtWidgets import QGroupBox,QHBoxLayout,QVBoxLayout,QLabel,QPushButton
from gui.widgets.no_wheel_spinbox import NoWheelComboBox
from gui.widgets.device_status_badge import DeviceStatusBadge
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets import theme
from gui.elliptec_panel import DeviceJob

class Esp301Panel(QGroupBox):
    def __init__(self,home):
        super().__init__("ESP301 设置（使用 ESP301 电动位移台时进行设置）")
        self.home=home;self.svc=home.project_setup.runtime.esp301;self.job=None
        box=QVBoxLayout(self)
        def row(*widgets):
            r=QHBoxLayout()
            for w in widgets:r.addWidget(w)
            r.addStretch();box.addLayout(r)
        row(QLabel("通信方式："),QLabel("GPIB"))
        self.resource=NoWheelComboBox();self.resource.setEditable(True)
        self.resource.setMinimumContentsLength(19);self.resource.setMaximumWidth(245)
        self.resource.setEditText(home.config_manager.get("esp301_resource",""))
        self.axis=NoWheelComboBox();self.axis.addItem("请选择",None)
        for a in (1,2):self.axis.addItem(f"Axis {a}",str(a))
        self.axis.setCurrentIndex(max(0,self.axis.findData(home.config_manager.get("esp301_axis",""))))
        self.buttons={}
        for op,caption in [('list','刷新资源'),('connect','连接 ESP301'),('disconnect','断开 ESP301'),('recover','现场核查后释放')]:
            b=QPushButton(caption);theme.style_button(b,'primary' if op=='connect' else 'secondary')
            b.clicked.connect(lambda _,o=op:self.start(o));self.buttons[op]=b
        row(QLabel("VISA 资源："),self.resource,self.buttons['list'])
        if home.config_manager.data.project_info()['template_id']=='lab':
            row(QLabel('<span style="color:#b52828">*</span> 默认 VISA 资源一般正确，不需要修改。'))
        row(QLabel("运动轴："),self.axis);row(self.buttons['connect'],self.buttons['recover'])
        self.detail=QLabel();self.detail.setWordWrap(True);box.addWidget(self.detail);self.detail.hide()
        self.badge=DeviceStatusBadge("ESP301");row(self.badge)
        if self.svc.is_connected:
            self.resource.setEditText(self.svc.resource);self.axis.setCurrentIndex(self.axis.findData(str(self.svc.axis)))
        self.sync()
    def sync(self):
        s=self.svc;idle=not self.job and not self.home._acquisition_is_active() and not self.home.is_connecting
        for w in [self.resource,self.axis,self.buttons['list'],self.buttons['connect']]:w.setEnabled(bool(idle and not s.holds_port))
        self.buttons['disconnect'].setEnabled(bool(idle and s.holds_port and not s.uncertain))
        self.buttons['recover'].setVisible(bool(s.uncertain));self.buttons['recover'].setEnabled(bool(idle))
        self.detail.setVisible(bool(self.detail.text()))
        self.badge.set_status('connecting' if self.job else 'error' if s.fault or s.uncertain else 'connected' if s.is_connected else 'disconnected')
    def start(self,op):
        if self.job or not self.buttons[op].isEnabled():return
        s=self.svc;res=self.resource.currentText().strip();axis=self.axis.currentData()
        if op=='recover' and not ask_yes_no(self,"仅在现场核实后继续","您已在现场核实该轴停止，且已排除其他控制程序？将记录人工核查并释放连接，不发送运动命令。",warning=True):return
        def act():
            if op=='list':return s.list_resources()
            if op=='connect':return s.connect(res,int(axis) if axis else None)
            if op=='recover':return s.recover(True)
            return self.home.project_setup.runtime.disconnect_device('esp301')
        self.job=DeviceJob(act,self)
        def done(value,error):
            if error:self.detail.setText(error+('；请核对 64 位 PyVISA、NI-VISA/NI-488.2。' if op=='list' else ''))
            elif op=='list':
                self.resource.clear();self.resource.addItems(value);self.resource.setEditText(res or (value[0] if len(value)==1 else ''));self.detail.setText(f"发现 {len(value)} 个资源，也可手填。")
            elif op=='connect':
                self.home.config_manager.update_many({"esp301_axis":str(axis),"esp301_resource":s.resource})
                self.detail.setText(f"{value['model']} · Axis {axis} · SN {value['serial']}"+
                    ("；控制器未启用软件限位检查（4H）" if value['zs']==4 else "")+
                    ("；"+"；".join(value['faults']) if value['faults'] else ""))
            else:self.detail.setText(value[1])
            self.home.log_panel.append(self.detail.text())
        self.job.completed.connect(done);self.job.finished.connect(self._finished);self.job.start();self.sync();self.home._refresh_project_setup()
    def _finished(self):
        self.job.deleteLater();self.job=None;self.sync();self.home._refresh_project_setup()
