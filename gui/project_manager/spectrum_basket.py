"""Confirmation and basket tools for the shared project data browser."""

from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QListWidget, QListWidgetItem, QDialog, QHBoxLayout, QLabel, QLineEdit, QToolButton, QVBoxLayout, QWidget
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from .data_workspace import ProjectDataWorkspace, button, set_row, table


class ExperimentChecks(QListWidget):
    range_checked = Signal(list, bool)

    def __init__(self):
        super().__init__()
        from .plot_import_controls import CheckRanges
        self.ranges = CheckRanges(self, whole_row=True)
        self.ranges.toggled.connect(self.range_checked.emit)


class SpectrumSelectionDialog(QDialog):
    def __init__(self, parent, data, *, single=False, quick=False, preferred="raw", preferred_ids=()):
        super().__init__(parent)
        self.single = single
        self.preferred_ids = frozenset(preferred_ids)
        self.preferred = preferred
        self.advanced_enabled = not quick
        self.experiment_labels = {key: label for key, label, _ in data.catalog.experiments()}
        self.setWindowTitle("项目数据浏览 · 选择一条光谱" if single else "项目数据浏览 · 选择光谱")
        self.resize(1120, 760)
        layout = QVBoxLayout(self)
        workspace = ProjectDataWorkspace(data, None, selection_mode=True)
        self.browser = workspace.explorer
        self.quick_tools = QHBoxLayout()
        self.source = QComboBox()
        self.source.addItem("原始 SPE", "spectrum:raw")
        from application.project_catalog import stage_label
        known = {row["stage"] for row in self.browser.objects.values() if row["kind"] in {"processing", "peak"}}
        if preferred != "raw":
            known.add(preferred)
        for stage in sorted(known - {"raw"}):
            self.source.addItem(stage_label(stage), f"result:{stage}")
        excel_stages = {row.get("locator_stage", "unknown") for row in self.browser.objects.values()
                        if row["kind"] == "workbook"}
        for stage in sorted(excel_stages):
            self.source.addItem("Excel · " + (stage_label(stage) if stage != "unknown" else "阶段未知"), f"workbook:{stage}")
        self.source.setCurrentIndex(max(0, self.source.findData(f"result:{preferred}")))
        self.experiment_filter = ExperimentChecks()
        self.experiment_filter.setMaximumHeight(135)
        self.quick_groups = set()
        self.quick_choices = {}
        self.quick_key = None
        for key, label in [*self.experiment_labels.items(), ("", "未归属")]:
            item = QListWidgetItem(label, self.experiment_filter)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Checked if single else Qt.CheckState.Unchecked)
        self.quick_tools.addWidget(QLabel("来源 / 阶段"))
        self.quick_tools.addWidget(self.source)
        self.upstream_only = QCheckBox("仅当前上游")
        self.upstream_only.setChecked(bool(preferred_ids))
        self.upstream_only.setToolTip("只显示从当前处理路径识别出的上游结果。取消可选其他任务同阶段的结果。")
        self.quick_tools.addWidget(self.upstream_only)
        self.quick_tools.addWidget(QLabel("实验类型（多选）"))
        category_panel = QVBoxLayout()
        category_actions = QHBoxLayout()
        self.experiment_search = QLineEdit()
        self.experiment_search.setPlaceholderText("检索实验类型")
        self.experiment_search.textChanged.connect(self._filter_experiments)
        category_actions.addWidget(self.experiment_search, 1)
        for caption, operation in (("全选可见", "all"), ("反选可见", "invert"), ("清空可见", "none")):
            action = button(caption, lambda checked=False, mode=operation: self._change_visible(mode))
            action.setVisible(not single)
            category_actions.addWidget(action)
        category_panel.addLayout(category_actions)
        category_panel.addWidget(self.experiment_filter)
        self.quick_tools.addLayout(category_panel, 1)
        self.quick_header = QWidget()
        self.quick_header.setLayout(self.quick_tools)
        self.quick_header.setVisible(quick)
        layout.addWidget(self.quick_header)
        layout.addWidget(workspace, 1)
        self.advanced = QToolButton()
        self.advanced.setText("高级选择（混合数据来源）")
        self.advanced.setCheckable(True)
        self.advanced.setVisible(quick)
        layout.addWidget(self.advanced)
        toolbar = QHBoxLayout()
        self.expand = QToolButton()
        self.expand.setText("已选光谱")
        self.expand.setCheckable(True)
        self.expand.setChecked(True)
        toolbar.addWidget(self.expand)
        self.count = QLabel()
        self.count.setWordWrap(True)
        toolbar.addWidget(self.count, 1)
        layout.addLayout(toolbar)
        self.basket = table(("名称", "关联实验类型", "来源类型", "处理阶段 / 版本"))
        self.basket.setMaximumHeight(144)
        layout.addWidget(self.basket)
        actions = QHBoxLayout()
        actions.addWidget(button("移除所选", self.remove))
        actions.addWidget(button("定位并查看详情", self.locate))
        actions.addStretch()
        self.basket_actions = QWidget()
        self.basket_actions.setLayout(actions)
        layout.addWidget(self.basket_actions)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.confirm = controls.button(QDialogButtonBox.StandardButton.Ok)
        self.confirm.setText("确认作为处理输入")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)
        self.expand.toggled.connect(self.basket.setVisible)
        self.expand.toggled.connect(self.basket_actions.setVisible)
        self.basket.cellDoubleClicked.connect(lambda *_: self.locate())
        self.browser.selection_updated.connect(self.update_basket)
        self.advanced.toggled.connect(self.set_advanced)
        self.source.currentIndexChanged.connect(self.apply_quick_filter)
        self.upstream_only.toggled.connect(self.apply_quick_filter)
        self.experiment_filter.itemChanged.connect(
            lambda item: self._change_groups([self.experiment_filter.row(item)], item.checkState() == Qt.CheckState.Checked))
        self.experiment_filter.range_checked.connect(self._change_groups)
        self.set_advanced(not quick)

    def _active_source(self, row):
        kind, stage = (self.source.currentData() or "spectrum:raw").split(":", 1)
        if kind == "result":
            return row["kind"] in {"processing", "peak"} and row["stage"] == stage
        if kind == "workbook":
            return row["kind"] == "workbook" and row.get("locator_stage", "unknown") == stage
        return row["kind"] == "spectrum"

    def _filter_experiments(self, value):
        for index in range(self.experiment_filter.count()):
            item = self.experiment_filter.item(index)
            item.setHidden(value.casefold().strip() not in item.text().casefold())

    def _change_visible(self, mode):
        rows = [i for i in range(self.experiment_filter.count()) if not self.experiment_filter.item(i).isHidden()]
        if mode == "invert":
            off = [i for i in rows if self._group_at(i) in self.quick_groups]
            self._change_groups(off, False)
            self._change_groups(sorted(set(rows) - set(off)), True)
        else:
            self._change_groups(rows, mode == "all")

    def _group_at(self, index):
        return self.experiment_filter.item(index).data(Qt.ItemDataRole.UserRole)

    def _compatible(self, row):
        return self._active_source(row) and (not self.quick_key[1] or row["id"] in self.preferred_ids)

    def _group_members(self, groups):
        return {row["id"] for row in self.browser.objects.values() if self._compatible(row)
                and groups.intersection(row["experiment_ids"] or ("",))}

    def _change_groups(self, indices, checked):
        groups = {self._group_at(i) for i in indices if not self.experiment_filter.item(i).isHidden()}
        if self.single:
            with QSignalBlocker(self.experiment_filter):
                for i in indices:
                    self.experiment_filter.item(i).setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.apply_quick_filter()
            return
        existing = self.browser.selected.copy()
        if checked:
            # Shared rows already made available by a selected group retain manual exclusions.
            member_ids = self._group_members(groups) - self._group_members(self.quick_groups - groups)
            self.quick_groups.update(groups)
            self.apply_quick_filter()
            self.browser.select_ids(existing | member_ids)
        else:
            self.quick_groups.difference_update(groups)
            removed = self._group_members(groups) - self._group_members(self.quick_groups)
            self.apply_quick_filter()
            self.browser.select_ids(existing - removed)
        self.update_basket()

    def apply_quick_filter(self, *_):
        if self.advanced_enabled:
            return
        restrict = bool(self.preferred_ids) and self.source.currentData() == f"result:{self.preferred}"
        self.upstream_only.setVisible(restrict)
        key = (self.source.currentData(), restrict and self.upstream_only.isChecked())
        if key != self.quick_key:
            self.quick_key = key
            self.quick_groups = self.quick_choices.setdefault(key, set())
        if self.single:
            experiments = {self._group_at(i) for i in range(self.experiment_filter.count())
                           if self.experiment_filter.item(i).checkState() == Qt.CheckState.Checked}
        else:
            experiments = self.quick_groups
        self.browser.quick_filter = lambda row: self._compatible(row) and bool(
            experiments.intersection(row["experiment_ids"] or [""]))
        self.browser.filter_rows()
        self.update_basket()

    def _update_group_checks(self):
        if self.single or self.advanced_enabled or not self.quick_key:
            return
        totals = Counter()
        picked = Counter()
        for row in self.browser.objects.values():
            if self._compatible(row):
                groups = row["experiment_ids"] or ("",)
                totals.update(groups)
                if row["id"] in self.browser.selected:
                    picked.update(groups)
        with QSignalBlocker(self.experiment_filter):
            for index in range(self.experiment_filter.count()):
                item = self.experiment_filter.item(index)
                group = self._group_at(index)
                state = Qt.CheckState.Unchecked
                if group in self.quick_groups:
                    state = Qt.CheckState.Checked if picked[group] == totals[group] and totals[group] else Qt.CheckState.PartiallyChecked
                if item.checkState() != state:
                    item.setCheckState(state)

    def set_advanced(self, enabled):
        self.advanced_enabled = enabled
        self.quick_header.setVisible(not enabled)
        self.browser.tree.parentWidget().setVisible(enabled)
        self.expand.setVisible(enabled)
        self.basket.setVisible(enabled and self.expand.isChecked())
        self.basket_actions.setVisible(enabled and self.expand.isChecked())
        self.browser.stage_filter.setEnabled(enabled)
        self.browser.stage_filter.setVisible(enabled and self.browser.stage_filter.count() > 1)
        self.browser.quick_filter = None
        if enabled:
            self.browser.filter_rows()
        else:
            self.browser.tree.setCurrentItem(self.browser.nodes["all"])
            self.browser.stage_filter.setCurrentIndex(0)
            if not self.single:
                restrict = bool(self.preferred_ids) and self.source.currentData() == f"result:{self.preferred}"
                key = self.source.currentData(), restrict and self.upstream_only.isChecked()
                self.quick_key = key
                self.quick_groups = self.quick_choices.setdefault(key, set())
                for row in self.browser.selection():
                    if self._compatible(row):
                        self.quick_groups.update(row["experiment_ids"] or ("",))
            self.apply_quick_filter()
        self.update_basket()

    def selected_rows(self):
        rows = self.browser.selection()
        return rows if self.advanced_enabled else [row for row in rows if self.browser.quick_filter and self.browser.quick_filter(row)]

    def update_basket(self):
        self._update_group_checks()
        rows = self.selected_rows()
        groups = Counter(label for row in rows for label in (
            [self.experiment_labels.get(key, "未归属") for key in row["experiment_ids"]] or ["未归属"]
        ))
        text = " · ".join(f"{name} {count} 条" for name, count in groups.items())
        self.count.setText(f"共 {len(rows)} 条 · {len(groups)} 个实验分组")
        self.count.setToolTip(text)

        self.basket.setRowCount(len(rows))
        for i, row in enumerate(rows):
            set_row(self.basket, i, (row["title"], row["experiment"], row["kind_text"],
                                     row["stage_text"]))
        processed = any(row["kind"] in {"processing", "peak"} or
                        row.get("locator_stage") not in {None, "unknown", "imported", "imported_excel"}
                        for row in rows)
        if processed:
            text = "选择包含已有处理结果。操作将作用于所选版本，重复执行可能改变结果。"
        elif any(row["kind"] == "workbook" for row in rows):
            text = "部分 Excel 光谱的处理阶段可能未知，可按实验需要继续。"
        else:
            text = ""
        if not self.advanced_enabled and not self.browser.visible_ids:
            text = "当前来源或实验类型没有可用数据，可选择其他已有来源或实验类型。"
        self.notice.setText(text)
        self.notice.setVisible(bool(text))
        self.confirm.setEnabled(len(rows) == 1 if self.single else bool(rows))
        self.confirm.setToolTip("请选择一条光谱" if self.single else "")

    def remove(self):
        rows = self.browser.selection()
        indices = {item.row() for item in self.basket.selectionModel().selectedRows()}
        self.browser.select_ids(self.browser.selected - {rows[index]["id"] for index in indices})

    def locate(self):
        from PySide6.QtWidgets import QInputDialog

        rows = self.browser.selection()
        index = self.basket.currentRow()
        if not 0 <= index < len(rows):
            return
        row = rows[index]
        current = self.browser.category()[0]
        if row["id"] in self.browser.visible_ids:
            self.browser.locate(row["id"], current, preserve_selection=True)
            return
        keys = self.browser.locations(row)
        if len(keys) > 1:
            labels = [self.browser.location_title(key) for key in keys]
            choice, ok = QInputDialog.getItem(self, "选择查看位置", "实验类型和数据类别", labels, 0, False)
            if not ok:
                return
            keys = [keys[labels.index(choice)]]
        self.browser.locate(row["id"], keys[0], preserve_selection=True)
