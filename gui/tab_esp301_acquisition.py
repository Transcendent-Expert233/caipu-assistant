"""ESP301 acquisition page. All positions on this page are controller mm."""
from decimal import Decimal
from functools import lru_cache
from threading import Event
from time import monotonic
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QLabel, QPushButton, QGroupBox, QCheckBox, QLineEdit,
                               QVBoxLayout, QHBoxLayout, QMessageBox, QWidget, QButtonGroup, QRadioButton)
from gui.widgets.no_wheel_spinbox import NoWheelDoubleSpinBox as Spin
from gui.widgets.ui_layouts import add_labeled_widget_row, add_left_aligned_action_row
from gui.widgets.button_styles import style_auxiliary_action_button
from gui.widgets.device_status_badge import DeviceStatusBadge
from gui.widgets import theme
from gui.tab_numbered_acquisition import NumberedAcquisitionTab
from gui.elliptec_panel import DeviceJob
from gui.esp301_thread import Esp301AcquisitionThread, point_name
from hardware.esp301_service import finite
from utils.acquisition_naming import validate_output_path


class RangePoints:
    """One compact decimal plan for both preview and actual targets; no float accumulation."""
    def __init__(self, a, b, d):
        a,b,d=map(lambda x: Decimal(str(finite(x))), (a,b,d))
        if d<=0:raise ValueError("扫描步长必须大于 0 mm")
        self.a=a; self.d=d if b>=a else -d
        self.count=int(abs(b-a)//d)+1
    def __len__(self):return self.count
    def __getitem__(self, i):
        if i<0:i+=self.count
        if not 0<=i<self.count:raise IndexError(i)
        return float(self.a + i*self.d)


@lru_cache(maxsize=8)
def scan_points(mode,a,b,step,explicit):
    if mode=='range':return RangePoints(a,b,step)
    fields=re.split(r'[,，;；\s]+',explicit.strip())
    if not explicit.strip() or not all(re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?',v) for v in fields):
        raise ValueError("请按执行顺序输入以空格或逗号分隔的位置数值（mm），勿混写单位。")
    return tuple(finite(v) for v in fields)


def spin(value,lo,hi,decimals):
    w=Spin();w.setDecimals(decimals);w.setRange(lo,hi);w.setValue(value)
    w.setSingleStep(max(10**-decimals,min(1,abs(value))));w.setMaximumWidth(138)
    return w


def row(layout,*widgets):
    r=QHBoxLayout()
    for w in widgets:r.addWidget(QLabel(w) if isinstance(w,str) else w)
    r.addStretch();layout.addLayout(r)
    return r


class Esp301Tab(NumberedAcquisitionTab):
    project_mode='esp301'
    page_title = "ESP301 电动位移台联动采谱"
    page_description = "需同时连接 LightField 和 ESP301 电动位移台。支持固定位置采谱及逐位置联动采谱。"
    def __init__(self,config,lf,*,project,project_tags):
        self.stage=getattr(project.setup.runtime,'esp301',None)
        self.manual_job=None;self.manual_stop=Event();self._poll=None;self._next_poll=0.
        self._preflight=False;self._resolved={};self._last_preview=None
        self.task_phase = "空闲"  # UI-independent status for the task overview.
        super().__init__(config,lf,project=project,project_tags=project_tags)

    def _build_ui(self):
        super()._build_ui()
        self.stagebadge=DeviceStatusBadge("ESP301");self.axis_label=QLabel("运动轴：未连接");self.tp=QLabel("当前位置：未读取")
        status=self.connection_status.parentWidget().layout()
        for i in range(status.count()):
            line=status.itemAt(i).layout()
            if line is not None and line.indexOf(self.connection_status)>=0:
                line.insertWidget(1,self.stagebadge);break
        line=QHBoxLayout()
        for child in (self.axis_label,self.tp):line.addWidget(child)
        line.addStretch()
        outer=self.layout();outer.insertLayout(outer.count()-1,line)
        self.summary=QLabel();self.summary.setWordWrap(True)
        outer.insertWidget(outer.count()-1,self.summary)
        self.box=QGroupBox("电动位移台设置");box=QVBoxLayout(self.box);box.setSpacing(7)
        self.ident=QLabel();self.ident.setWordWrap(True);box.addWidget(self.ident)
        self.target=spin(0,-1e6,1e6,5);self.go=QPushButton("移动至目标位置")
        self.increment=spin(.001,.00001,1e6,5);self.plus=QPushButton("向正方向");self.minus=QPushButton("向负方向")
        for control in (self.go, self.plus, self.minus):
            style_auxiliary_action_button(control)
        for control in (self.target, self.increment):
            control.setSuffix(" mm")
        add_left_aligned_action_row(box, [QLabel("目标位置："), self.target, self.go])
        add_left_aligned_action_row(box, [QLabel("相对移动量："), self.increment, self.minus, self.plus])
        self.scan=QCheckBox("启用联动扫描")
        # Highlight the mode switch, retaining the shared checked/unchecked indicators.
        self.scan.setStyleSheet(
            "QCheckBox { padding: 5px 9px; background: #e5f0fa; border: 1px solid #b7d3e8;"
            " border-radius: 4px; font-weight: bold; }"
        )
        box.addWidget(self.scan, alignment=Qt.AlignmentFlag.AlignLeft)
        self.scanbox=QWidget();sg=QVBoxLayout(self.scanbox);sg.setContentsMargins(0,0,0,0);box.addWidget(self.scanbox)
        self.range_mode_radio=QRadioButton("起始位置、终止位置及步长")
        self.sequence_mode_radio=QRadioButton("自定义位置序列")
        modes=QButtonGroup(self)
        for radio in (self.range_mode_radio,self.sequence_mode_radio):modes.addButton(radio)
        sg.addWidget(self.range_mode_radio, alignment=Qt.AlignmentFlag.AlignLeft)
        self.a=spin(0,-1e6,1e6,5);self.b=spin(0,-1e6,1e6,5);self.step=spin(1,.00001,1e6,5)
        for control in (self.a,self.b,self.step):control.setSuffix(" mm")
        self.rangebox=QWidget();rg=QVBoxLayout(self.rangebox);rg.setContentsMargins(0,0,0,0)
        row(rg,"起始位置：",self.a,"终止位置：",self.b,"步长：",self.step)
        sg.addWidget(self.rangebox)
        self.seqbox=QWidget();sl=QHBoxLayout(self.seqbox);sl.setContentsMargins(0,0,0,0)
        self.sequence=QLineEdit();self.sequence.setPlaceholderText("单位 mm，例如：1.00000, 0.99800, 1.00500")
        sl.addWidget(self.sequence_mode_radio);sl.addWidget(self.sequence,1);sg.addWidget(self.seqbox)
        self.settle=spin(.5,0,1e5,3);self.timeout=spin(30,.1,1e6,1);self.tol=spin(.001,.00001,1e5,5)
        self.settle.setSuffix(" s");self.timeout.setSuffix(" s");self.tol.setSuffix(" mm")
        add_labeled_widget_row(sg, "到位后稳定等待：", self.settle)
        note=QLabel("位移台移动完成并等待该时间后，才开始 LightField 采谱。");note.setWordWrap(True);sg.addWidget(note)
        add_labeled_widget_row(sg, "到位超时：", self.timeout)
        add_labeled_widget_row(sg, "定位容差：", self.tol)
        self.sequence_preview=QLabel();self.sequence_preview.setWordWrap(True)
        add_labeled_widget_row(sg,"位移序列预览：",self.sequence_preview)
        content=self.scroll_content.layout();content.insertWidget(1,self.box)
        cfg=self.config_manager
        legacy=cfg.get("position_length_format",None)!='mm-v1'
        for k in ('target','increment','a','b','step','settle','timeout','tol'):
            w=getattr(self,k);stored=cfg.get("position_"+k,None)
            if stored is not None:
                v=float(stored)
                if legacy and (k=='increment' or k=='step' and cfg.get('position_unit','mm') in ('μm','µm')):v/=1000
                w.setValue(v)
        (self.sequence_mode_radio if cfg.get('position_plan_mode','range')=='explicit' else self.range_mode_radio).setChecked(True)
        self.sequence.setText(str(cfg.get('position_sequence','')))
        old_include=bool(cfg.get('position_include',True))
        self.preset_position.setChecked(bool(cfg.get('position_include_preset',old_include)))
        self.free_position.setChecked(bool(cfg.get('position_include_free',old_include)))
        self.scan.setChecked(bool(cfg.get('position_scan',False)))
        for w in (self.scan,self.preset_position,self.free_position):w.toggled.connect(self.changed)
        self.sequence.textChanged.connect(self.changed);self.range_mode_radio.toggled.connect(self.changed);self.sequence_mode_radio.toggled.connect(self.changed)
        for w in (self.a,self.b,self.step,self.tol,self.settle,self.timeout,self.exposure_spin,self.exposures_per_frame_spin,self.frames_spin):w.valueChanged.connect(self.changed)
        self.go.clicked.connect(lambda:self.manual('go'));self.minus.clicked.connect(lambda:self.manual('-'));self.plus.clicked.connect(lambda:self.manual('+'))
        self.changed()

    def _build_naming_group(self):
        group=super()._build_naming_group()
        dynamic=QGroupBox("位移台动态命名")
        layout=QVBoxLayout(dynamic)
        self.preset_position=QCheckBox("预设格式命名中包含每次采谱的动态位移台位置")
        self.free_position=QCheckBox("自由词组命名中自动追加每次采谱的动态位移台位置")
        for option in (self.preset_position,self.free_position):
            option.setChecked(True);layout.addWidget(option)
        note=QLabel("扫描使用目标位置，定点采谱使用采集前实测位置；单位均为 mm。")
        note.setWordWrap(True);layout.addWidget(note)
        group.layout().addWidget(dynamic)
        return group

    def _include_position(self):
        return (self.preset_position if self.naming_tabs.currentIndex()==0 else self.free_position).isChecked()

    def _form_values(self):
        vals=super()._form_values()
        if hasattr(self,'scan'):
            vals.update({"position_"+k:getattr(self,k).value() for k in ('target','increment','a','b','step','settle','timeout','tol')})
            vals.update(position_length_format='mm-v1',position_unit='mm',position_scan=self.scan.isChecked(),
                        position_plan_mode=self._plan_mode(),position_sequence=self.sequence.text(),position_include_preset=self.preset_position.isChecked(),position_include_free=self.free_position.isChecked())
        return vals

    def _plan_mode(self):
        return 'explicit' if self.sequence_mode_radio.isChecked() else 'range'

    def _points(self):
        return scan_points(self._plan_mode(),self.a.value(),self.b.value(),self.step.value(),self.sequence.text())

    def changed(self,*_):
        yes=self.scan.isChecked();self.scanbox.setVisible(yes);self.summary.setVisible(yes)
        self.rangebox.setEnabled(self._plan_mode()=='range');self.sequence.setEnabled(self._plan_mode()=='explicit')
        self.start_button.setText("开始联动采谱" if yes else "开始采谱")
        if yes:
            try:
                pts=self._points();n=len(pts);ids=range(n) if n<=8 else (0,1,2,None,n-2,n-1)
                seq=' → '.join('…' if i is None else f'{pts[i]:.5f}' for i in ids)
                preview=f"{n} 点：{seq} mm"
                self.summary.setText("位移序列 · "+preview)
                self.sequence_preview.setText(preview)
            except (ValueError,OverflowError) as exc:
                self.summary.setText(str(exc));self.sequence_preview.setText(str(exc))
        self.update_preview()

    def _actual(self):
        s=self.stage
        if self._preflight and self._preview_session==s.session:return self._preview_tp
        latest=s.last if s and s.is_connected and not s.fault and not s.uncertain else None
        if latest is None or monotonic()-s.last_read_at>2.5:return None
        return latest['tp']

    def _planned_names(self,exp,round_no):
        if not hasattr(self,'scan'):yield from super()._planned_names(exp,round_no);return
        pts=self._points() if self.scan.isChecked() else [self._actual()]
        suffix=self._current_suffix();include=self._include_position()
        for i,pos in enumerate(pts):
            yield point_name(exp,round_no+i,suffix,pos,include)

    def _check_planned_paths(self,folder,experiment_type,round_number):
        # Cheap live path preview even for a very long step plan. Before
        # exposure every actual name is validated, not only these endpoints.
        if not hasattr(self,'scan') or not self.scan.isChecked():return super()._check_planned_paths(folder,experiment_type,round_number)
        pts=self._points();ids=(0,len(pts)-1);paths=[];errors=[]
        for i in ids:
            name=point_name(experiment_type,round_number+i,self._current_suffix(),pts[i],self._include_position())
            paths.append(str(folder / (name+'.spe')));errors.extend(validate_output_path(folder,name))
        return max(paths,key=len),errors

    def update_preview(self):
        super().update_preview()
        if hasattr(self,'scan') and hasattr(self,'preset_position') and self._preview_base_name and self._include_position():
            try:
                x=self._points()[0] if self.scan.isChecked() else self._actual()
                if x is None: self.filename_preview.setText(self._preview_base_name+'-pos <采集前实读>.spe')
                else:
                    exp,r=map(int,self._preview_base_name.split('-',2)[:2])
                    name=point_name(exp,r,self._current_suffix(),x,True)
                    self.filename_preview.setText(name+'.spe')
            except (ValueError,OverflowError) as exc:self.filename_preview.setText(str(exc))

    def _refresh_connection_status(self):
        super()._refresh_connection_status()
        s=self.stage
        if not s or not hasattr(self,'stagebadge'):return
        connected=s.is_connected;session=s.session
        idle=bool(connected and not self.is_acquiring and not self._preflight and not self._external_busy() and not s.owned and not s.uncertain and not s.fault)
        now=monotonic()
        if self._poll and self._poll[1].done():
            old,future=self._poll;self._poll=None
            try:future.result()
            except Exception:pass  # Formal operations perform strict checks; no periodic dialogs.
        if self.isVisible() and idle and self._poll is None and now>=self._next_poll:
            self._next_poll=now+.70;future=s.idle_position_read(session)
            if future is not None:self._poll=(session,future)
        self.stagebadge.set_status('error' if s.fault or s.uncertain else 'connected' if connected else 'disconnected')
        self.axis_label.setText(f"运动轴：Axis {s.axis}" if connected else "运动轴：未连接")
        x=self._actual();self.tp.setText(f"当前位置：{x:.5f} mm" if x is not None else "当前位置：未读取")
        info=s.info
        self.ident.setText((f"{info['model']} · SN {info['serial']} · 控制器限位 {info['lo']:.5f} 至 {info['hi']:.5f} mm"+
                            ("；4H：控制器未启用软件限位检查" if info['zs']==4 else "")) if connected and info else "尚未连接位移台")
        latest=s.last
        can=idle and x is not None and latest is not None and not latest['faults']
        if idle and not can and self.hardware_notice.isHidden():
            # A stale read is not a new configuration step. Show why Start is
            # already disabled; do not alter the formal setup/snapshot guard.
            detail = "；".join(map(str,latest['faults'])) if latest and latest['faults'] else "正在等待读取本次连接的实际位置。"
            self.hardware_notice_text.setText("ESP301 电动位移台："+detail)
            self.hardware_notice.show()
        for w in (self.go,self.plus,self.minus):w.setEnabled(can)
        self.start_button.setEnabled(self.start_button.isEnabled() and can)
        key=session,x
        if key!=self._last_preview:
            self._last_preview=key
            if hasattr(self,'connection_timer') and not self.is_acquiring and not self._preflight and not self.scan.isChecked():self.update_preview()

    @property
    def is_acquiring(self):return bool(self.manual_job) or super().is_acquiring

    def manual(self,op):
        if self.is_acquiring or self._external_busy():return
        try:
            goal=self.target.value() if op=='go' else self.increment.value()*(1 if op=='+' else -1)
            session=self.stage.session;tol,settle,timeout=(w.value() for w in (self.tol,self.settle,self.timeout))
            gate=self.project.setup.runtime.gate;token=gate.reserve('esp301.manual')
        except Exception as e:QMessageBox.warning(self,"位置调节",str(e));return
        self.manual_stop=Event()
        def work():
            try:
                with gate.authorize(token):
                    bounds=self.stage.command_limits
                    self.stage.validate(bounds,[],session)
                    return self.stage.move(goal,bounds,tol,settle,timeout,self.manual_stop,relative=op!='go')
            finally:gate.release(token)
        self.progress_bar.setRange(0,0)  # Previous scan counts do not measure manual motion.
        self.manual_job=DeviceJob(work,self);self.task_phase="正在移动位移台。";self.log_panel.append(self.task_phase)
        self.manual_job.completed.connect(self.manual_result);self.manual_job.finished.connect(self.manual_done)
        self._set_acquiring_state(True);self.manual_job.start()

    def manual_result(self,value,error):
        self.task_phase=f"位移调节未完成：{error}" if error else f"已到位，当前位置 {value['tp']:.5f} mm"
        self.log_panel.append(self.task_phase)

    def manual_done(self):
        self.manual_job.deleteLater();self.manual_job=None;self._next_poll=0.
        self._set_acquiring_state(False);self._refresh_connection_status()

    def request_stop(self):
        if self.manual_job:
            self.manual_stop.set();self.task_phase="已请求停止，等待位移台确认状态。";self.log_panel.append(self.task_phase);return
        super().request_stop()
        worker = self.acquisition_thread
        if worker and worker.project_stop.is_set():
            self.task_phase="已请求停止，等待采集与设备状态确认。"

    def start_acquisition(self):
        if self._preflight:return
        self._preview_tp=self._actual();self._preview_session=self.stage.session
        if self._preview_tp is None:
            QMessageBox.warning(self,"位移采集","当前实读位置尚未更新，请等待位置状态恢复后再开始。");return
        self._preflight=True;self._resolved={}
        try:
            if self.scan.isChecked():self._points()
            super().start_acquisition()
        except (ValueError,OverflowError) as exc:QMessageBox.warning(self,"位移采集",str(exc))
        finally:self._preflight=False;self._next_poll=0.

    def _confirm_acquisition_preflight(self,folder,suffix,**_):
        n=len(self._points()) if self.scan.isChecked() else 1
        if n>10000:
            # Each per-point sidecar preserves the whole planned coordinate
            # series; even the shortest legal numeric JSON value costs 2 B.
            from shutil import disk_usage
            if 2*n*n>disk_usage(folder).free:
                raise ValueError("剩余磁盘空间不足以保存每点的完整扫描序列，请分段采集。")
        return super()._confirm_acquisition_preflight(folder,suffix,scan_count=n,settle_seconds=self.settle.value())

    def _initial_target_name(self,exp,round_no,suffix):
        pos=self._points()[0] if self.scan.isChecked() else self._actual()
        return point_name(exp,round_no,suffix,pos,self._include_position())

    def _resolve_duplicate(self,folder,base_name):
        if not self.project or not self.scan.isChecked():return super()._resolve_duplicate(folder,base_name)
        # Validate every planned name, including middle/repeated coordinates,
        # before any PA or LightField request. Keep the existing repeat dialog.
        exp=self.experiment_type_spin.value();r=self._current_round_number(folder,refresh=True)
        occupied=self.project.data.spectra.occupied_acquisition_names(folder)
        first=None
        for i,name in enumerate(self._planned_names(exp,r)):
            if problems:=validate_output_path(folder,name):raise ValueError('；'.join(problems))
            resolved=self.project.rename_if_needed(self,folder,name,occupied=name.casefold() in occupied)
            if not resolved:return None,{}
            if resolved!=name:self._resolved[name]=resolved
            if i==0:first=resolved
        return first,{}

    def _configure_request(self,r):
        if self._preview_session!=self.stage.session:raise ValueError('ESP301 会话已改变，请重新确认当前轴及位置。')
        targets=list(self._points()) if self.scan.isChecked() else []
        lo,hi=self.stage.command_limits
        if any(not lo<=t<=hi for t in targets):raise ValueError("扫描目标不在实读 SL/SR 范围内。")
        r['position_config']=dict(preview_tp=self._actual(),preview_name=self._initial_target_name(r['metadata']['experiment_type_number'],r['metadata']['round_number'],self._current_suffix()),
            session=self.stage.session,targets=targets,suffix=self._current_suffix(),resolved_names=self._resolved.copy(),
            include_position=self._include_position(),tol=self.tol.value(),settle=self.settle.value(),timeout=self.timeout.value())

    def _make_thread(self,r,plan):
        self.progress_bar.setRange(0,0)  # The worker supplies this run's count at its first point.
        self.task_phase="正在准备采谱。"
        t=Esp301AcquisitionThread(self.stage,self.lightfield_controller,r,parent=self,project_plan=plan)
        t.progress.connect(self.show_point);t.confirmed_filename.connect(self.filename_preview.setText);return t

    def show_point(self,i,n,phase):
        self.progress_bar.setRange(0,n);self.progress_bar.setValue(i if phase=='已登记' else i-1)
        message=f"{i}/{n} · {phase}"
        if not (self.acquisition_thread and self.acquisition_thread.project_stop.is_set()):
            self.task_phase = message
        self.log_panel.append(message)

    def _on_acquisition_result(self, result):
        self.task_phase = str(result.get("message") or "请查看采谱结果。")
        super()._on_acquisition_result(result)

    def _on_acquisition_thread_finished(self):
        super()._on_acquisition_thread_finished();self._next_poll=0.
