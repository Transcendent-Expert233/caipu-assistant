"""Confirm a plotting-only, pinned mechanical-angle table before creating layers."""

from math import isfinite

from PySide6.QtCore import Qt, QTimer, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QMessageBox, QVBoxLayout,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.angle_scan import METRICS, scan_dataset, scan_reference
from processing.scan_basis import seconds_label
from application.angle_scan_plan import basis_label, scale, source_group, plan_curves
from infrastructure.project.files import ProjectError
from .data_workspace import button, set_row, table


class AngleScanDialog(QDialog):
    def __init__(self, parent, data, records, *, previous=None):
        super().__init__(parent)
        self.data, self.records = data, list(records)
        self.previous = previous
        self.peak_groups={tuple(item["peak"]):dict(item["group"]) for item in (previous or {}).get("group_map",[])}
        self.datasets = []
        self.group_settings, self.names = {}, {}
        self.omitted = set()
        self._plan_keys = []
        self.setWindowTitle("角度扫描数据 · 机械角度表")
        self.resize(1100, 780)
        layout = QVBoxLayout(self)
        desc = QLabel("按下表顺序绘制，保留重复角、负角和跨圈读数；不排序、不平均、不自动闭合。")
        layout.addWidget(desc)
        form = QFormLayout()
        self.group_mode = QComboBox()
        for key, title in (("merge", "合并为一条扫描曲线（每个峰区间和相容单位分别生成）"),
                           ("affiliation", "按实验、采集轮次和器件分别生成"), ("custom", "自定义分组（双击下表分组列）")):
            self.group_mode.addItem(title, key)
        form.addRow("曲线生成方式", self.group_mode)
        form.addRow("绘图峰分组",button("设置峰区间归并…",self.set_peak_groups))
        self.metric_combo = QComboBox()
        for key, title in METRICS.items():
            self.metric_combo.addItem(title, key)
        self.mode = QComboBox()
        for key, title in (("mechanical", "直接使用机械角度"), ("polarizer", "旋转线偏振片"), ("hwp", "旋转半波片＋固定偏振片")):
            self.mode.addItem(title, key)
        self.direction = QComboBox()
        self.direction.addItem("机械角度增加 = 逆时针（正方向）", True)
        self.direction.addItem("机械角度增加 = 顺时针（负方向）", False)
        self.axis, self.relative = self._spin(), self._spin()
        for title, widget in (("绘图量", self.metric_combo), ("角度解释", self.mode), ("机械角度方向", self.direction),
                              ("偏振片透光轴与 s 轴夹角（°）", self.axis), ("初始快轴相对夹角（°）", self.relative)):
            form.addRow(title, widget)
        self.mode.currentIndexChanged.connect(lambda: self._mode_changed(form))
        self._mode_changed(form)
        layout.addLayout(form)
        self.rows = table(["来源记录", "峰区间", "分组 / 来源归属", "自动角度（°）", "使用角度（°）", "角度来源"])
        self.rows.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.rows.setRowCount(len(self.records))
        memberships = data.catalog.memberships()
        self.labels = {key: label for key, label, _ in data.catalog.experiments()}
        self.automatic, self.identities, self.origins = [], [], []
        for i, record in enumerate(self.records):
            meta = record.metadata
            identity = source_group(record, memberships)
            self.identities.append(identity)
            experiment = " / ".join(self.labels.get(k, "实验类型") for k in identity[0]) or identity[1] or "未归属"
            group = f"{experiment} · {identity[2] or '轮次未知'} · {identity[3] or '器件未知'}"
            self.origins.append(group)
            value = record.mechanical_angle_deg
            value = value if value is not None and isfinite(value) else None
            self.automatic.append(value)
            display = "" if value is None else f"{value:.12g}"
            saved_angle = previous["mechanical"][i] if previous and i<len(previous["mechanical"]) else display
            saved_groups = (previous or {}).get("custom_groups") or []
            custom = saved_groups[i] if i < len(saved_groups) else group
            set_row(self.rows, i, (record.display_name, record.peak_label, custom, display, saved_angle,
                                   meta.get("actual_angle_source") or ("实际角度" if meta.get("actual_angle_deg") is not None else "已有角度或目标角度" if value is not None else "缺失")))
            for c in range(self.rows.columnCount()):
                cell = self.rows.item(i,c)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable if c != 4 else cell.flags() | Qt.ItemFlag.ItemIsEditable)
            self.rows.item(i,0).setToolTip(str(record.source_file))
            self.rows.item(i,2).setToolTip("固定来源：" + group)
        for col,width in enumerate((230,205,215,105,120,155)):
            self.rows.setColumnWidth(col,width)
        layout.addWidget(self.rows, 2)
        row = QHBoxLayout()
        self.start, self.step = self._spin(), self._spin()
        self.step.setValue(10)
        row.addWidget(QLabel("起始角（°）"))
        row.addWidget(self.start)
        row.addWidget(QLabel("步长（°）"))
        row.addWidget(self.step)
        row.addWidget(button("按顺序填写所选行", self.fill))
        row.addWidget(button("恢复自动解析", self.reset))
        row.addWidget(button("设置所选曲线参数", self.edit_group))
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(QLabel("生成计划（勾选需要的曲线，双击修改名称；范围为机械读数）"))
        self.plan = table(["图层名称", "有效点数", "机械角范围（°）", "峰区间 / 绘图量", "说明"])
        self.plan.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        for col,width in enumerate((240,75,145,260,290)):
            self.plan.setColumnWidth(col,width)
        layout.addWidget(self.plan, 1)
        self.notice = QLabel()
        layout.addWidget(self.notice)
        if previous:
            settings = previous["settings"]
            for combo,key in ((self.metric_combo,previous["metric"]), (self.mode,settings["mode"]),
                              (self.direction,settings["ccw"]), (self.group_mode,previous.get("grouping_mode","merge"))):
                combo.setCurrentIndex(max(0, combo.findData(key)))
            self.axis.setValue(settings.get("axis",0))
            self.relative.setValue(settings.get("relative",0))
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.refresh_plan)
        self.group_mode.currentIndexChanged.connect(self._group_changed)
        self.rows.itemChanged.connect(lambda *_: self.timer.start())
        self.metric_combo.currentIndexChanged.connect(lambda *_: self.timer.start())
        self.plan.itemChanged.connect(self._rename)
        self._group_changed()
        if previous and len(self._plans)==1:
            self.names[self._plans[0].key] = previous.get("name") or self._plans[0].name
            self.refresh_plan()
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.apply)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def set_peak_groups(self):
        from .peak_groups import PeakGroups
        editor=PeakGroups(self)
        if editor.exec()==editor.DialogCode.Accepted:
            self.peak_groups=editor.mapping;self.refresh_plan()
            if self.previous and len(self._plans)==1 and self._plans[0].key not in self.names:
                self.names[self._plans[0].key]=self.previous["name"];self.refresh_plan()

    def _group_changed(self):
        with QSignalBlocker(self.rows):
            for i in range(len(self.records)):
                cell = self.rows.item(i,2)
                cell.setFlags((cell.flags() | Qt.ItemFlag.ItemIsEditable) if self.group_mode.currentData()=="custom"
                              else cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.refresh_plan()

    def _rename(self, item):
        if item.column()==0 and item.row()<len(self._plan_keys):
            key = self._plan_keys[item.row()]
            self.names[key] = item.text().strip()
            if item.checkState() == Qt.CheckState.Checked:
                self.omitted.discard(key)
            else:
                self.omitted.add(key)
            self._update_count()

    def refresh_plan(self):
        self.timer.stop()
        self._plans, self._skipped = plan_curves(
            self.records, [self.rows.item(i,4).text() for i in range(len(self.records))],
            mode=self.group_mode.currentData(), identities=self.identities,
            group_names=[self.rows.item(i,2).text().strip() for i in range(len(self.records))],
            metric=self.metric_combo.currentData(), labels=self.labels, overrides=self.names,peak_groups=self.peak_groups)
        self._plan_keys = [p.key for p in self._plans]
        with QSignalBlocker(self.plan):
            self.plan.setRowCount(len(self._plans))
            for i,p in enumerate(self._plans):
                r = self.records[p.rows[0]]
                low,high = min(p.angles),max(p.angles)
                actual = scale(r)
                basis_text = basis_label(p.key[1], actual)
                if actual and actual[0] == "time":
                    headline = f"目标 {seconds_label(actual[1])} s"
                elif actual and actual[0] == "ratio":
                    prefix = f"样品 {seconds_label(actual[1][1])} s · " if actual[1][0] == "time" else ""
                    headline = prefix + "参考 " + actual[2].split(":")[-1][:10]
                else:
                    headline = "原强度" if actual else "基准未知"
                explanation = "；".join(p.warnings) or "按表序"
                group_name=self.peak_groups.get(r.peak_key,{}).get("name") or r.peak_label
                metric_text = f"{group_name} · {self.metric_combo.currentText()} · {basis_text}"
                set_row(self.plan,i,(p.name,len(p.rows),f"{low:g} ～ {high:g}",metric_text,
                                    f"{headline}；{explanation}"))
                self.plan.item(i,3).setToolTip(metric_text)
                self.plan.item(i,4).setToolTip(f"{basis_text}；{explanation}")
                name_item = self.plan.item(i,0)
                name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable)
                name_item.setCheckState(Qt.CheckState.Unchecked if p.key in self.omitted else Qt.CheckState.Checked)
                for c in range(1,self.plan.columnCount()):
                    cell = self.plan.item(i,c)
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self._update_count()

    def _update_count(self):
        selected = [p for p in self._plans if p.key not in self.omitted]
        self.notice.setText(f"预计生成 {len(selected)} 个图层 · {sum(len(p.rows) for p in selected)} 个有效点 · 缺角度或绘图量 {len(self._skipped)} 条")

    @staticmethod
    def _spin():
        widget = QDoubleSpinBox()
        widget.setRange(-1000000, 1000000)
        widget.setDecimals(6)
        return widget

    def _mode_changed(self, form):
        form.setRowVisible(self.axis, self.mode.currentData() != "mechanical")
        form.setRowVisible(self.relative, self.mode.currentData() == "hwp")

    def fill(self):
        selected = sorted({item.row() for item in self.rows.selectedIndexes()})
        for index, row in enumerate(selected or range(len(self.records))):
            self.rows.item(row, 4).setText(f"{self.start.value() + index*self.step.value():.12g}")

    def reset(self):
        for row, angle in enumerate(self.automatic):
            self.rows.item(row, 4).setText("" if angle is None else f"{angle:.12g}")

    def edit_group(self):
        row = self.rows.currentRow()
        if row < 0:
            return
        self.refresh_plan()
        plan = next((p for p in self._plans if row in p.rows), None)
        if plan is None:
            return
        group = plan.key
        dialog = QDialog(self)
        dialog.setWindowTitle(f"曲线参数 · {plan.name}")
        form = QFormLayout(dialog)
        mode, direction = QComboBox(), QComboBox()
        for index in range(self.mode.count()):
            mode.addItem(self.mode.itemText(index), self.mode.itemData(index))
        for index in range(self.direction.count()):
            direction.addItem(self.direction.itemText(index), self.direction.itemData(index))
        axis, relative = self._spin(), self._spin()
        previous = self.group_settings.get(group, {"mode": self.mode.currentData(), "ccw": self.direction.currentData(),
                                                   "axis": self.axis.value(), "relative": self.relative.value()})
        mode.setCurrentIndex(mode.findData(previous["mode"]))
        direction.setCurrentIndex(direction.findData(previous["ccw"]))
        axis.setValue(previous["axis"])
        relative.setValue(previous["relative"])
        form.addRow("角度解释", mode)
        form.addRow("机械角度方向", direction)
        form.addRow("偏振片透光轴与 s 轴夹角（°）", axis)
        form.addRow("初始快轴相对夹角（°）", relative)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.group_settings[group] = {"mode": mode.currentData(), "ccw": direction.currentData(),
                                          "axis": axis.value(), "relative": relative.value()}

    def apply(self):
        self.refresh_plan()
        selected = [p for p in self._plans if p.key not in self.omitted]
        if not selected:
            QMessageBox.information(self, "角度扫描数据", "请勾选至少一条具备有效角度和绘图量的曲线。")
            return
        if any(not p.name.strip() or (self.group_mode.currentData()=="custom" and not p.key[2]) for p in selected):
            QMessageBox.information(self, "角度扫描数据", "请输入非空的图层名称及自定义组名。")
            return
        if self._skipped:
            items = [self.records[i].display_name for i in self._skipped[:8]]
            if QMessageBox.question(self, "排除缺失点", f"{len(self._skipped)} 条记录缺角度或绘图量：\n" + "\n".join(items) +
                                    "\n仅绘制其余有效点？", defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        risks = []
        for p in selected:
            if any(w != "部分波片架来源未知，请核对机械角基准" for w in p.warnings):
                origins = list(dict.fromkeys(self.origins[i] for i in p.rows))
                risks.append(f"{p.name}：" + "；".join(p.warnings) + "（" + " / ".join(origins[:4]) + (" 等" if len(origins)>4 else "") + "）")
        if risks and QMessageBox.question(self, "确认扫描分组",
                    "\n".join(risks[:6]) + f"\n\n请核对表中来源。按当前计划生成 {len(selected)} 条曲线？选择“否”可修改分组。",
                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        guard = getattr(self.parent(), "_import_guard", None)
        if guard and not self.previous and not guard().allow(layers=len(selected), scan=True):
            return
        settings = {"mode": self.mode.currentData(), "ccw": self.direction.currentData(),
                    "axis": self.axis.value(), "relative": self.relative.value()}
        generated = []
        try:
            for p in selected:
                records = [self.records[i] for i in p.rows]
                angle0 = p.angles[0]
                if self.previous:
                    old_reference = self.previous["settings"].get("reference_angle")
                    if old_reference is not None and (self.previous.get("preserve_reference") or old_reference != self.previous["mechanical"][0]):
                        angle0 = old_reference
                group_options = {**self.group_settings.get(p.key,settings), "reference_angle":angle0}
                from processing.controller_identity import facts
                group_options["confirmed_controller_serials"] = facts(records)[1]
                ref = scan_reference(records, p.angles, group_options, self.metric_combo.currentData(), p.name)
                ref["scan"].update(grouping_mode=self.group_mode.currentData(), value_basis=p.key[1],
                                   group=self.rows.item(p.rows[0],2).text(),
                                   custom_groups=[self.rows.item(i,2).text() for i in p.rows],
                                   affiliations=[self.identities[i] for i in p.rows])
                ref["scan"]["original_peaks"]=[list(r.peak_key) for r in records]
                ref["scan"]["detected_positions"]=[r.peak_ir_wavenumber_cm for r in records]
                ref["scan"]["group_map"]=[{"peak":list(k),"group":dict(v)} for k,v in self.peak_groups.items() if k in {r.peak_key for r in records}]
                ref["scan"]["plot_peak_group"]=self.peak_groups.get(records[0].peak_key)
                generated.append(scan_dataset(self.data,ref,records))
        except (ProjectError, ValueError, IndexError) as exc:
            QMessageBox.warning(self,"角度扫描数据",str(exc))
            return
        self.datasets = generated
        self.accept()
