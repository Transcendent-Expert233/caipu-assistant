from PySide6.QtWidgets import QMessageBox,QDialog,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QDoubleSpinBox,QInputDialog
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as Buttons
from .data_workspace import table,set_row,button
from application.position_scan import groups,reference,dataset,METRICS
from processing.position_identity import value,geometry,series_label,series_role,UNKNOWN_ROLE
from .peak_groups import PeakGroups

class PositionScanDialog(QDialog):
    def __init__(self,parent,data,records,previous=None):
        super().__init__(parent);self.setWindowTitle("位移扫描绘图");self.resize(790,550)
        self.data=data;self.records=records;self.origins=[str(geometry(r.metadata) or '未核实') for r in records]
        self.previous=previous or {};cfg=self.previous.get('settings',{})
        self.peak_groups={tuple(q['peak']):q['group'] for q in self.previous.get('group_map',[])}
        box=QVBoxLayout(self)
        def combo(options,current):
            w=QComboBox()
            for name,key in options:w.addItem(name,key)
            w.setCurrentIndex(max(0,w.findData(current)));return w
        def row(*ws):
            h=QHBoxLayout()
            for w in ws:h.addWidget(QLabel(w) if isinstance(w,str) else w)
            h.addStretch();box.addLayout(h)
        self.basis=combo([('实际位置','actual'),('目标位置','target')],cfg.get('basis','actual'))
        self.unit=combo([('mm','mm'),('μm','μm')],cfg.get('unit','mm'))
        self.mode=combo([('直接使用位移台坐标','direct'),('使用指定位置为零点','relative')],cfg.get('zero_mode','direct'))
        self.metric_combo=combo([(v,k) for k,v in METRICS.items()],self.previous.get('metric','peak_intensity'))
        self.join=combo([('分次绘制',False),('合并相容任务',True)],cfg.get('merge',False))
        self.zero=QDoubleSpinBox();self.zero.setRange(-1e6,1e6);self.zero.setDecimals(9);self.zero.setSuffix(' mm');self.zero.setValue(cfg.get('zero_mm',0))
        row('横坐标',self.basis,self.unit,'绘图量',self.metric_combo);row(self.mode,self.zero,button('从数据点选择零点',self.pick))
        row(self.join,button('设置峰区间归并…',self.map_peaks))
        self.rows=table(['来源','设备 / 轴','系列身份','峰','控制器位置（mm）','绘图坐标']);box.addWidget(self.rows)
        self.notice=QLabel();self.notice.setWordWrap(True);box.addWidget(self.notice)
        self.buttons=Buttons(Buttons.StandardButton.Ok|Buttons.StandardButton.Cancel);box.addWidget(self.buttons)
        self.buttons.accepted.connect(self.apply);self.buttons.rejected.connect(self.reject)
        for w in (self.basis,self.unit,self.mode,self.metric_combo,self.join):w.currentIndexChanged.connect(self.refresh)
        self.zero.valueChanged.connect(self.refresh);self.refresh()
    def pick(self):
        pairs=[(i,value(r.metadata,self.basis.currentData())) for i,r in enumerate(self.records)]
        opts=[f"{i+1}. {self.records[i].display_name} · {v:g} mm" for i,v in pairs if v is not None]
        if not opts:return
        name,ok=QInputDialog.getItem(self,'选择绘图零点','按当前实际/目标基准选择：',opts,0,False)
        if ok:self.mode.setCurrentIndex(1);self.zero.setValue(value(self.records[int(name.split('.')[0])-1].metadata,self.basis.currentData()))
    def map_peaks(self):
        dlg=PeakGroups(self)
        if dlg.exec():self.peak_groups=dlg.mapping;self.refresh()
    def config(self):return dict(basis=self.basis.currentData(),unit=self.unit.currentData(),zero_mode=self.mode.currentData(),zero_mm=self.zero.value(),merge=self.join.currentData())
    def refresh(self,*_):
        cfg=self.config();rel=cfg['zero_mode']=='relative';self.zero.setEnabled(rel);self.rows.setRowCount(len(self.records))
        groups_,miss=groups(self.records,cfg['basis'],self.metric_combo.currentData(),self.peak_groups,cfg['merge'])
        for i,r in enumerate(self.records):
            v=value(r.metadata,cfg['basis']);x=None if v is None else (v-(cfg['zero_mm'] if rel else 0))*(1000 if cfg['unit']=='μm' else 1)
            set_row(self.rows,i,(r.display_name,self.origins[i],series_label(r.metadata),r.peak_label,'—' if v is None else f'{v:.10g}','—' if x is None else f"{x:.10g} {cfg['unit']}"))
        unknown=sum(series_role(r.metadata)==UNKNOWN_ROLE for r in self.records)
        self.notice.setText(f"{len(groups_)} 条曲线；缺少可信坐标或绘图量而未纳入：{miss} 点。"
                            "样品/参考、IR BG、NIR BG 及不同设备、轴、强度基准分别建曲线。"
                            +(f" {unknown} 点的系列身份待核实，不跨任务合并。" if unknown else ""))
        self.buttons.button(Buttons.StandardButton.Ok).setEnabled(bool(groups_))
    def apply(self):
        cfg=self.config();metric=self.metric_combo.currentData();gg,_=groups(self.records,cfg['basis'],metric,self.peak_groups,cfg['merge'])
        self.datasets=[]
        try:
            for key,rs in gg.items():
                m=rs[0].metadata;name=self.peak_groups.get(rs[0].peak_key,{}).get('name') or rs[0].peak_label
                label=f"{name} · {m['position_stage_serial']} Axis {m['position_axis']} · {series_label(m)}"+(f" · {str(key[-1])[:8]}" if key[-1] else '')
                if self.previous.get('name') and len(gg)==1:label=self.previous['name']
                self.datasets.append(dataset(self.data,reference(rs,cfg,metric,label,self.peak_groups),rs))
        except (ValueError,RuntimeError,IndexError,KeyError) as exc:
            QMessageBox.warning(self,"位移扫描来源无法核对",str(exc));return
        self.accept()
