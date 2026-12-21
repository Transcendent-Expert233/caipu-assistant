"""Edit plotting-only peak groups on a private draft; OK is the sole publish point."""
from collections import defaultdict
from copy import deepcopy
from uuid import uuid4
from math import isfinite
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLineEdit,QLabel
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox
from .data_workspace import table,set_row,button

class PeakGroups(QDialog):
    def __init__(self,parent):
        super().__init__(parent);self.setWindowTitle("设置峰区间归并");self.resize(850,440);self.mapping=deepcopy(parent.peak_groups)
        self.source=defaultdict(list)
        for i,r in enumerate(parent.records):self.source[r.peak_key].append((r,parent.origins[i]))
        self.keys=list(self.source);layout=QVBoxLayout(self)
        msg=QLabel("只调整绘图分类，不修改寻峰结果。勾选原始区间并指定绘图峰组；区间重叠不代表物理峰相同。");msg.setWordWrap(True);layout.addWidget(msg)
        self.grid=table(["选择","原始峰区间","点数","实测峰位范围 / cm⁻¹","原始来源 / 实验类型","绘图峰分组"]);layout.addWidget(self.grid);self.grid.setRowCount(len(self.keys))
        self.name=QLineEdit();self.name.setPlaceholderText("绘图峰组名称，例如 P1050");layout.addWidget(self.name)
        self.status=QLabel();layout.addWidget(self.status);row=QHBoxLayout();layout.addLayout(row)
        for title,fn in [("勾选区间归入一组",self.assign),("仅修改组名",self.rename),("取消所选归并",self.unassign),("恢复原始分组",self.reset)]:row.addWidget(button(title,fn))
        box=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);box.accepted.connect(self.accept);box.rejected.connect(self.reject);layout.addWidget(box)
        self.draw()
    def draw(self):
        for i,k in enumerate(self.keys):
            records=self.source[k];positions=[r.peak_ir_wavenumber_cm for r,_ in records if r.peak_ir_wavenumber_cm is not None and isfinite(r.peak_ir_wavenumber_cm)]
            selected=self.grid.item(i,0) is not None and self.grid.item(i,0).checkState()==Qt.CheckState.Checked
            sources=list(dict.fromkeys((str(r.workbook_path.name) if hasattr(r.workbook_path,"name") else str(r.source_file))+" · "+origin for r,origin in records))
            set_row(self.grid,i,("",records[0][0].peak_label,len(records),f"{min(positions):g} – {max(positions):g}" if positions else "未记录"," / ".join(sources),self.mapping.get(k,{}).get("name","原始区间")))
            w=self.grid.item(i,0);w.setFlags(w.flags()|Qt.ItemFlag.ItemIsUserCheckable);w.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
    def selected(self):return [k for i,k in enumerate(self.keys) if self.grid.item(i,0).checkState()==Qt.CheckState.Checked]
    def assign(self):
        keys=self.selected();name=self.name.text().strip()
        if not keys or not name:self.status.setText("请勾选区间并输入非空组名。");return
        existing={self.mapping[k]["id"] for k in keys if k in self.mapping}
        g=next(iter(existing)) if len(existing)==1 else uuid4().hex
        for k in keys:self.mapping[k]={"id":g,"name":name}
        for k,v in self.mapping.items():
            if v["id"]==g:v["name"]=name
        self.draw()
    def rename(self):
        ids={self.mapping[k]["id"] for k in self.selected() if k in self.mapping};name=self.name.text().strip()
        if len(ids)!=1 or not name:self.status.setText("请在一个绘图峰组中勾选区间并输入新名称。");return
        for v in self.mapping.values():
            if v["id"] in ids:v["name"]=name
        self.draw()
    def unassign(self):
        for k in self.selected():self.mapping.pop(k,None)
        self.draw()
    def reset(self):self.mapping={};self.draw()
