"""Searchable paged provenance rows; navigation requires an explicit button."""
import json
from PySide6.QtWidgets import (QDialog,QLineEdit,QVBoxLayout,QHBoxLayout,QTableWidget,QTableWidgetItem,QPushButton,QLabel,QAbstractItemView)
from PySide6.QtCore import Qt
from application.project_catalog import RELATIONS
from gui.widgets.history_graph import STATUS

def show_collection(binding,node):
    dialog=QDialog(binding.page);dialog.setWindowTitle("来源集合 · "+node.title);dialog.resize(800,480)
    layout=QVBoxLayout(dialog);search=QLineEdit();search.setPlaceholderText("检索光谱、实验、峰区间或工作表");layout.addWidget(search)
    table=QTableWidget(0,6);table.setHorizontalHeaderLabels(["实验类型","光谱 / 结果","类别","峰区间 / 通道","角色","状态"])
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);layout.addWidget(table)
    bar=QHBoxLayout();layout.addLayout(bar)
    prev,nxt,more,up,loc=[QPushButton(s) for s in ("上一页","下一页","来源详情","查看上游关系","在项目数据中定位")]
    page=QLabel()
    for x in (prev,nxt,page,more,up,loc):bar.addWidget(x)
    rows=node.record["members"];state=[[],0]
    def current():return state[0][state[1]+table.currentRow()] if table.currentRow()>=0 else None
    def render(offset=0):
        pattern=search.text().strip().casefold()
        entries=[r for r in rows if not pattern or pattern in str(list(r.values())).casefold()]
        offset=max(0,min(offset,max(0,len(entries)-1)))//75*75;state[:]=entries,offset
        part=entries[offset:offset+75];table.setRowCount(len(part))
        for i,r in enumerate(part):
            for j,v in enumerate((r["experiment"],r["name"],r["category"],str(r["peak"] or r["channel"] or "—"),RELATIONS.get(r["role"],r["role"]),STATUS.get(r["status"],r["status"])+(" · 已逻辑回收，文件仍保留" if r.get("logically_recycled") else ""))):
                item=QTableWidgetItem(str(v));item.setToolTip(str(v));table.setItem(i,j,item)
        if part:table.selectRow(0)
        page.setText(f"{offset+1 if part else 0}–{offset+len(part)} / {len(entries)}")
        prev.setEnabled(offset>0);nxt.setEnabled(offset+75<len(entries))
        for b in (more,up,loc):b.setEnabled(bool(part))
    def details():
        r=current()
        if r:binding._detail_dialog(json.dumps(r,ensure_ascii=False,indent=2))
    def upstream():
        r=current()
        if not r:return
        lines=[];offset=0
        while True:
            page,more=binding.data.catalog.relations(r["id"],"up",offset=offset,size=150)
            lines.extend(str(v.get("title","来源信息不完整"))+" · "+RELATIONS.get(v["role"],v["role"]) for v in page)
            if not more:break
            offset+=150
        binding._detail_dialog("\n".join(lines) or "没有已登记的上游来源。")
    def locate():
        r=current();workspace=getattr(binding.page.window(),"workspace",None)
        if workspace and r and r["id"]:
            row=binding.data.catalog.object(r["id"]);dialog.accept();workspace.navigate("data")
            from PySide6.QtCore import QTimer
            def perform():
                if "data" in workspace.pages:workspace.pages["data"].locate_object(row)
            QTimer.singleShot(100,workspace,perform)
    search.textChanged.connect(lambda _:render());prev.clicked.connect(lambda:render(state[1]-75));nxt.clicked.connect(lambda:render(state[1]+75))
    more.clicked.connect(details);up.clicked.connect(upstream);loc.clicked.connect(locate)
    loc.setVisible(getattr(binding.page.window(),"workspace",None) is not None);render();dialog.exec()
