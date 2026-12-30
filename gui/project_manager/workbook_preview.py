"""Read-only, paged inspection, separate from plotting and from project intake."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog,QLabel,QComboBox,QVBoxLayout,QHBoxLayout,QTableWidgetItem,QMessageBox
from application.project_service import ProjectService
from gui.spectrum_analysis.analysis_worker import start_analysis_task, has_running_analysis_tasks
from gui.widgets.message_boxes import ask_yes_no
from .data_workspace import table,button
from processing.workbook_profile import profile,page,SHEETS
from processing.workbook_profile import metadata_sheet
from .workbook_plot_choices import PlotChoice, identity, usable, valid
from processing.excel_fields import describe_context,local_context

def read(root,key,sheet,offset,progress=None):
    with ProjectService.open_active(root) as service:
        path,kind,options=service.spectra.workbook_selection(key)
        if sheet is None:return profile(path)
        return page(path,sheet,offset)
def plot_rows(service, key, sheet=None):
    ref = {"kind": "workbook", "id": key}
    if sheet is not None:
        if metadata_sheet(sheet):
            return []
        ref["preview_sheet"] = sheet
    try:
        datasets = service.plots.datasets(ref)
    except ValueError as exc:
        if str(exc) not in {"此结果表仅有摘要、没有可绘制的成对科学数据。", "未找到包含至少两列有效数值的工作表。"}:
            raise
        return []
    return [item for ds in datasets if (item := usable(ds, "cartesian")) is not None
            and (sheet is None or identity(item)[0] == sheet)]


def read_plot_rows(root, key, sheet=None, progress=None):
    with ProjectService.open_active(root) as service:
        return plot_rows(service, key, sheet)


def recognize(root,key,commit,progress=None):
    with ProjectService.open_active(root) as service:return service.spectra.reidentify(key,commit=commit)

class WorkbookPreview(QDialog):
    def __init__(self,parent,data,row):
        super().__init__(parent);self.data=data;self.root=data.context.root;self.key=row["id"];self._info_title=row["title"]+" · "+str(row.get("experiment") or "未归属");self.offset=0;self.token=0;self.requested=None
        self.setWindowTitle("工作簿只读预览 · "+row["title"]);self.resize(840,570)
        layout=QVBoxLayout(self);self.caption=QLabel(row["title"]+" · "+str(row.get("experiment") or "未归属"));self.caption.setWordWrap(True);layout.addWidget(self.caption)
        self.sheet=QComboBox();layout.addWidget(self.sheet);self.grid=table([]);layout.addWidget(self.grid,1);self.status=QLabel("读取工作簿结构…");self.status.setWordWrap(True);layout.addWidget(self.status)
        self.previous=button("上一页",lambda:self.turn(-100));self.following=button("下一页",lambda:self.turn(100))
        line=QHBoxLayout();layout.addLayout(line)
        for w in [self.previous,self.following,button("重新识别数据类型",self.recognize),button("关闭",self.reject)]:line.addWidget(w)
        line=QHBoxLayout();layout.addLayout(line)
        self.to_plot = button("转到自由绘图", self.whole_book, primary=True)
        self.current_plot = button("绘制当前工作表", self.current_sheet)
        for control in (self.to_plot, self.current_plot):
            control.setEnabled(False); line.addWidget(control)
        self.book_rows = None
        self.scoped = None
        self.scope_generation = 0
        self.probing = False
        self.selection = None
        self.sheet.currentIndexChanged.connect(lambda *_:self.turn(None));self.finished.connect(self.invalidate)
        QTimer.singleShot(0,lambda:self.work(read,(None,0),self.info))
    def invalidate(self,*_):
        self.token += 1; self.scope_generation += 1
    def work(self,func,args,callback,on_error=None):
        self.token+=1;n=self.token
        start_analysis_task(self,func,self.root,self.key,*args,on_result=lambda r:callback(r) if n==self.token else None,on_error=lambda e:(on_error or self.status.setText)(e) if n==self.token else None)
    def info(self,info):
        self.book_rows=None;self.scoped=None;self.info_packet=info;self.caption.setToolTip(self.caption.text())
        self.caption.setText(self._info_title+" · "+info["label"]+" · "+(info["version"] or "版本未记录"))
        self.sheet.blockSignals(True);self.sheet.clear()
        for s in info["sheets"]:self.sheet.addItem(SHEETS.get(s,s)+(f"（{s}）" if s in SHEETS else ""),s)
        self.sheet.setCurrentIndex(self.sheet.findData(info["primary"]));self.sheet.blockSignals(False);self.turn(None)
    def turn(self,step):
        if not self.sheet.currentData():return
        self.offset=0 if step is None else max(0,self.offset+step)
        self.previous.setEnabled(False);self.following.setEnabled(False);self.status.setText("正在读取当前页…")
        s = self.sheet.currentData()
        self.to_plot.setEnabled(False); self.current_plot.setEnabled(False)
        self.current_plot.setToolTip("正在核对当前工作表。")
        if step is None:
            self.scope_generation += 1
            self.scoped = None; self.probing = False
        if metadata_sheet(s) or (self.info_packet["facets"] == ["freeplot"] and not s.startswith("图层_")):
            self.scoped = []
        elif self.book_rows is not None:
            self.scoped = [r for r in self.book_rows if identity(r)[0] == s]
        self.work(read,(s,self.offset),self.page_loaded)

    def page_loaded(self, packet):
        self.show_page(packet)
        self.to_plot.setEnabled(True)
        if self.scoped is None and not packet[1]:
            self.scoped = []
        if self.scoped is not None:
            self.scope_ready(self.scoped)
        elif not self.probing:
            # Always display the first bounded page before inspecting a whole sheet.
            generation = self.scope_generation
            sheet = self.sheet.currentData()
            self.probing = True
            def done(rows, problem=""):
                if generation == self.scope_generation:
                    self.scope_ready(rows, problem)
            def probe():
                if generation == self.scope_generation:
                    start_analysis_task(self, read_plot_rows, self.root, self.key, sheet,
                                        on_result=done, on_error=lambda message: done([], message))
            QTimer.singleShot(0, self, probe)

    def scope_ready(self, rows, problem=""):
        self.scoped = rows
        self.probing = False
        self.current_plot.setEnabled(bool(self.scoped))
        tip = "仅使用当前工作表中的有效数据。" if self.scoped else "当前工作表没有可绘制的成对有效数值。"
        if metadata_sheet(self.sheet.currentData()):
            tip = "摘要、说明或配置工作表不作为绘图数据。"
        self.current_plot.setToolTip(problem or tip)
    def show_page(self,packet):
        headers,rows,more=packet;s=self.sheet.currentData()
        context=local_context(headers,rows,self.info_packet.get("sheet_contexts",{}).get(s,{}))
        self.grid.clear();self.grid.setColumnCount(len(headers));self.grid.setRowCount(len(rows))
        for i,h in enumerate(headers):
            m=describe_context(h,s,context);cell=QTableWidgetItem(str(h or f"列 {i+1}"));cell.setToolTip(f"{m.label} · {m.unit} · {m.role} {m.note}");self.grid.setHorizontalHeaderItem(i,cell)
        for j,r in enumerate(rows):
            for i,v in enumerate(r):
                text="" if v is None else str(v);cell=QTableWidgetItem(text);cell.setToolTip(text);self.grid.setItem(j,i,cell)
        self.status.setText(f"显示记录 {self.offset+1} 至 {self.offset+len(rows)}，每页最多 100 条。" if rows else "此工作表没有数据行。")
        if rows and self.info_packet["kind"] in {"historical_fit","historical_polarization"}:
            hint={"EllipsePlotData":"建议直角坐标：s/x 对 p/y，等比例。","FitCurveData":"建议直角坐标：等效角与拟合量。","PolarPlotData":"建议极坐标：等效检偏角与拟合量。","OverlayPlotData":"实测点与拟合量按数据类型独立列出。"}
            if s in hint:self.status.setText(self.status.text()+" "+hint[s])
        self.previous.setEnabled(self.offset>0);self.following.setEnabled(more)
    def recognize(self):
        if getattr(self.data,"structure_busy",lambda:False)():
            self.status.setText("采谱期间不能重新登记工作簿。");return
        def choice(info):
            if ask_yes_no(self,"确认就地更新类别",info["label"]+"："+("；".join(info["evidence"]) or "无专业结果格式证据。")+"\\n保留原文件、归属、ID 和已有引用。"):
                self.work(recognize,(True,),self.info)
        self.work(recognize,(False,),choice)
    def whole_book(self):
        if self.book_rows is not None:
            self.choose(self.book_rows)
            return
        self.status.setText("正在核对整个工作簿中的绘图数据…")
        self.to_plot.setEnabled(False)
        def ready(rows):
            self.book_rows = rows
            self.to_plot.setEnabled(True)
            if not rows:
                self.status.setText("整个工作簿没有可绘制的成对有效数值。")
                return
            self.status.setText("已读取可绘图系列，可选择图形。")
            # Open modal UI only after control returns to the event loop.
            token = self.token
            QTimer.singleShot(0, self, lambda: self.choose(rows) if self.token == token else None)
        def failed(message):
            self.to_plot.setEnabled(True); self.status.setText(message)
        self.work(read_plot_rows, (), ready, failed)

    def current_sheet(self):
        if self.scoped:
            self.choose(self.scoped, self.sheet.currentData())

    def choose(self, rows, current=None):
        from .plot_dialogs import select_series
        if not rows:
            self.status.setText("没有可绘制的成对有效数值。")
            return
        chooser = PlotChoice(self, rows, self.info_packet, current)
        try:
            if chooser.exec() != QDialog.DialogCode.Accepted:
                return
            route, recommended = chooser.selected()
        finally:
            chooser.deleteLater()
        groups = [[d] for d in route.rows] if recommended else [route.rows]
        selected, x, y, labels = select_series(self, groups, polar=route.mode == "polar")
        if not selected:
            return
        if not all(valid(d, x or d.preferred[0], y or d.preferred[1], route.mode) for d in selected):
            self.status.setText("所选 X、Y 必须不同且含同一行的有效数值；极坐标还需要明确角度单位。")
            return
        self.selection = (route, selected, x, y, labels)
        generation = self.token
        def finish():
            if generation != self.token:
                return
            if has_running_analysis_tasks(self):
                # A superseded page read can still be releasing its read-only service.
                self.status.setText("正在结束工作簿读取，请稍候…")
                QTimer.singleShot(40, self, finish)
            else:
                self.accept()
        finish()

    def plot(self,kind):
        if self.sheet.currentData():self.requested=(kind,self.sheet.currentData());self.accept()
def show_preview(workspace,row):
    dlg=WorkbookPreview(workspace,workspace.data,row)
    try:
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selection:
            return
        route, selected, x, y, labels = dlg.selection
    finally:
        dlg.deleteLater()
    workspace.navigate("plotting")
    tabs = workspace.pages["plotting"]
    target = tabs.target({"settings": {"kind": route.mode}})
    tabs.setCurrentWidget(target)
    if target._idle():
        target._reset_import_guard()
        target.add_datasets(selected, x, y, labels, preview_route=route)
