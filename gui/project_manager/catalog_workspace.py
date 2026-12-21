"""Paged project browsing, saved queries and version-aware navigation."""

from PySide6.QtCore import QItemSelectionModel, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
    QTabWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.catalog_order import ORDER_OPTIONS, normalize_order
from application.project_catalog import (
    CATALOG_KINDS, KEYWORD_SCOPES, PLOT_KINDS, RANGES, RELATIONS, SEARCH_FIELDS, stage_label, category_label,
)
from application.project_processing import STAGES
from gui.widgets import theme
from gui.widgets.action_icons import icon
from gui.widgets.scroll_layout import configure_page_scroll_area
from gui.widgets.message_boxes import ask_yes_no
from infrastructure.project.files import ProjectError
from .catalog_presentation import basic_info, object_title, readable_log
from .plot_import_controls import CheckRanges
from .data_workspace import SPECTRUM_STATUS, button, set_row, table
from .widgets import heading, local_time, restore_selected_ids, selected_ids

PAGE_SIZE = 50
STATUS = {**SPECTRUM_STATUS, "succeeded": "成功", "completed": "已完成", "partial": "部分完成",
          "nonconverged": "未收敛", "failed": "失败", "skipped": "已跳过", "running": "进行中",
          "aborted": "中断", "archived": "已归档", "imported": "已导入"}
ROLE = Qt.ItemDataRole.UserRole
MATCH_LABELS = {"contains": "包含", "equals": "等于", "missing": "未记录",
                "on": "当天", "since": "自当日起", "until": "早于当日"}


def pick_named(parent, store, title, *, rows=None):
    if rows is None:
        rows = store.list()
    if not rows:
        QMessageBox.information(parent, title, "当前项目还没有保存此类方案。")
        return None
    labels = [f"{row['name']} · {local_time(row.get('updated_at'))} · {index + 1}" for index, row in enumerate(rows)]
    chosen, ok = QInputDialog.getItem(parent, title, "项目内名称", labels, editable=False)
    return rows[labels.index(chosen)] if ok else None


class CatalogTable(QWidget):
    focus_changed = Signal(object)
    activate_requested = Signal(object)
    order_changed = Signal(str)

    def __init__(self, catalog, *, checkable=False):
        super().__init__()
        self.catalog = catalog
        self.filters = {}
        self.page = 0
        self.count = 0
        self.rows = []
        self.checkable = checkable
        self.checked = {}
        self.plot_average = False
        self.painting = False
        self.widgets = table((["加入"] if checkable else []) + ["名称", "类别", "所属实验类型", "状态", "时间"])
        for index, width in enumerate(([52] if checkable else []) + [335, 105, 235, 96, 156]):
            self.widgets.setColumnWidth(index, width)
        self.widgets.horizontalHeader().sectionClicked.connect(self._sort_column)
        self.widgets.itemSelectionChanged.connect(lambda: self.focus_changed.emit(self.current()))
        self.widgets.cellDoubleClicked.connect(lambda *_: self.activate_requested.emit(self.current()))
        if checkable:
            self.widgets.itemChanged.connect(self._checked_changed)
            self.ranges = CheckRanges(self.widgets)
            self.ranges.toggled.connect(self._check_rows)
            self.ranges.finished.connect(self._update_total)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.widgets, 1)
        footer = QHBoxLayout()
        self.previous = button("上一页", lambda: self.turn(-1))
        self.following = button("下一页", lambda: self.turn(1))
        self.total = QLabel()
        footer.addWidget(self.previous)
        footer.addWidget(self.following)
        footer.addWidget(self.total)
        if checkable:
            footer.addWidget(button("勾选本页", lambda: self.check_page(True)))
            footer.addWidget(button("取消勾选本页", lambda: self.check_page(False)))
        footer.addStretch()
        column.addLayout(footer)

    def _sort_column(self, index):
        current = normalize_order(self.filters.get("sort"))
        if index == int(self.checkable):
            mode = "title_desc" if current == "title" else "title"
        elif index == self.widgets.columnCount()-1:
            mode = "earliest" if current == "recent" else "recent"
        else:
            return
        self.search({**self.filters, "sort": mode})
        self.order_changed.emit(mode)

    def _checked_changed(self, item):
        if self.painting or item.column() != 0 or item.row() >= len(self.rows):
            return
        self._remember(self.rows[item.row()], item.checkState() == Qt.CheckState.Checked)
        self._update_total()

    def _check_rows(self, indices, checked):
        self.ranges.set_rows(indices, checked)
        for idx in indices:
            self._remember(self.rows[idx], checked)

    def check_page(self, checked):
        self._check_rows(range(len(self.rows)), checked)
        self._update_total()

    def _remember(self, row, checked):
        if checked:
            self.checked[(row["id"], bool(row.get("plot_average")))] = row
        else:
            self.checked.pop((row["id"], bool(row.get("plot_average"))), None)

    def _update_total(self):
        pages = max(1, (self.count + PAGE_SIZE - 1) // PAGE_SIZE)
        suffix = f" · 已勾选 {len(self.checked)} 项" if self.checkable else ""
        self.total.setText(f"{self.count} 项 · 第 {self.page + 1} / {pages} 页{suffix}"
                           if self.count else "没有匹配的数据。")
        self.previous.setEnabled(self.page > 0)
        self.following.setEnabled((self.page + 1) * PAGE_SIZE < self.count)

    def turn(self, delta):
        self.page = max(0, self.page + delta)
        self.reload()

    def current(self):
        index = self.widgets.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def selection(self):
        if self.checkable:
            return list(self.checked.values())
        selected = sorted({cell.row() for cell in self.widgets.selectedIndexes()})
        return [self.rows[index] for index in selected if index < len(self.rows)]

    def search(self, filters):
        self.filters = filters
        self.page = 0
        self.reload()

    def reload(self):
        if self.checkable:
            self.ranges.reset()
        previous = self.current()
        selection = selected_ids(self.widgets, self.rows, "id")
        vertical = self.widgets.verticalScrollBar()
        offset = vertical.value()
        rows, count = self.catalog.query(self.filters, page=self.page, size=PAGE_SIZE)
        if not rows and self.page:
            self.page = max(0, (count - 1) // PAGE_SIZE)
            rows, count = self.catalog.query(self.filters, page=self.page, size=PAGE_SIZE)
        if self.plot_average:
            rows = [{**row, "plot_average": True} for row in rows]
        self.rows, self.count = rows, count
        self.painting = True
        self.widgets.blockSignals(True)
        try:
            kinds = set(self.filters.get("kinds", ()))
            title = "采集时间" if kinds == {"spectrum"} else "生成时间" if kinds and "spectrum" not in kinds else "时间"
            self.widgets.horizontalHeaderItem(self.widgets.columnCount() - 1).setText(title)
            self.widgets.setRowCount(len(rows))
            for index, row in enumerate(rows):
                title = object_title(row)
                values = [title, category_label(row), row["experiment"],
                          STATUS.get(row["status"], row["status"]),
                          local_time(row["business_time"]) if row.get("business_time") else "未知"]
                set_row(self.widgets, index, ([""] if self.checkable else []) + values)
                cell = self.widgets.item(index, int(self.checkable))
                object_icon = {"experiment": "experiment_folder", "spectrum": "file_spe", "workbook": "file_excel",
                               "processing": "processing_result", "peak": "processing_result", "ellipse": "analysis_result",
                               "qwp": "analysis_result", "chi2": "analysis_result", "fit": "analysis_result", "plot": "plot_scheme"}.get(row["kind"])
                if object_icon:
                    cell.setIcon(icon(object_icon))
                cell.setToolTip(f"{title}\n{row.get('path', '')}\n{row['id']}")
                if row["status"]:
                    self.widgets.item(index, 3 + int(self.checkable)).setIcon(theme.status_icon(row["status"]))
                if row.get("search_matches"):
                    cell = self.widgets.item(index, int(self.checkable))
                    cell.setToolTip(f"{title}\n匹配字段：{'、'.join(row['search_matches'])}")
                if self.checkable:
                    item = self.widgets.item(index, 0)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if (row["id"], bool(row.get("plot_average"))) in self.checked else Qt.CheckState.Unchecked)
            if rows:
                restore = next((index for index, row in enumerate(rows) if previous and row["id"] == previous["id"]), 0)
                restore_selected_ids(self.widgets, rows, "id", selection or {rows[restore]["id"]})
                if not self.widgets.selectionModel().hasSelection():
                    self.widgets.selectRow(restore)
                self.widgets.selectionModel().setCurrentIndex(
                    self.widgets.model().index(restore, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
                vertical.setValue(offset if previous and rows[restore]["id"] == previous["id"] else 0)
        finally:
            self.widgets.blockSignals(False)
            self.painting = False
        self._update_total()
        self.focus_changed.emit(self.current())


def select_catalog_sources(parent, catalog, *, accept_rows=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("选择项目绘图数据")
    dialog.resize(1110, 595)
    column = QVBoxLayout(dialog)
    row = QHBoxLayout()
    phrase = QLineEdit()
    phrase.setPlaceholderText("名称、样品、任务、分支或版本")
    categories = QComboBox()
    categories.addItem("全部可绘图数据", "")
    categories.addItem("原始 SPE 数据", "spectrum")
    categories.addItem("未处理帧平均谱", "raw_average")
    categories.setItemData(2, "直接对 SPE 中的原始采集帧取平均，未经宇宙射线去除和时间归一化，仅用于自由绘图。", Qt.ItemDataRole.ToolTipRole)
    for stage in ("cosmic_cleaned", "time_normalized", "background_corrected", "smoothed", "reference_normalized", "workbook"):
        categories.addItem(category_label({"kind": "processing", "stage": stage}), ("processing", stage))
    for kind in PLOT_KINDS:
        if kind not in {"spectrum", "processing"}:
            categories.addItem(CATALOG_KINDS[kind], kind)
    listing = CatalogTable(catalog, checkable=True)

    def search(*_):
        selected = categories.currentData()
        listing.plot_average = selected == "raw_average"
        filters = {"text": phrase.text().strip(), "kinds": PLOT_KINDS}
        if isinstance(selected, (tuple, list)):
            filters.update(kinds=[selected[0]])
            if selected[1] == "time_normalized":
                filters["stages"] = ["time_normalized", "cosmic_time_normalized"]
            else:
                filters["stage"] = selected[1]
        elif selected:
            filters["kinds"] = ["spectrum" if listing.plot_average else selected]
        listing.search(filters)

    row.addWidget(phrase, 1)
    row.addWidget(categories)
    row.addWidget(button("搜索", search, primary=True))
    column.addLayout(row)
    note = QLabel("在勾选列按住拖动可连续勾选或取消，Shift 可选范围。本页按钮不影响其他页已勾选的来源。")
    column.addWidget(note)
    column.addWidget(listing, 1)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    def accept_selection():
        if accept_rows is None or accept_rows(listing.selection()):
            dialog.accept()
    buttons.accepted.connect(accept_selection)
    buttons.rejected.connect(dialog.reject)
    column.addWidget(buttons)
    phrase.returnPressed.connect(search)
    categories.currentIndexChanged.connect(search)
    search()
    try:
        return listing.selection() if dialog.exec() == QDialog.DialogCode.Accepted else []
    finally:
        dialog.deleteLater()


class CatalogWorkspace(QWidget):
    action_requested = Signal(str, object)
    locate_requested = Signal(object)

    def __init__(self, catalog):
        super().__init__()
        self.catalog = catalog
        self.saved_filter = None
        self.focus_id = None
        self.relation_root = None
        self.last_error = None
        outer = QVBoxLayout(self)
        search_row = QHBoxLayout()
        self.keyword_scope = QComboBox()
        self.keyword_scope.addItem("全部字段", "")
        for field in KEYWORD_SCOPES:
            self.keyword_scope.addItem(SEARCH_FIELDS[field], field)
        self.keyword_scope.setToolTip("选择关键词匹配的字段。多个词用空格隔开。")
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("搜索文件名、样品、处理记录或备注")
        self.keyword.returnPressed.connect(self.search)
        search_row.addWidget(self.keyword, 1)
        search_row.addWidget(button("搜索", self.search, primary=True))
        search_row.addWidget(button("清除条件", self.clear))
        self.advanced_toggle = QCheckBox("高级筛选")
        search_row.addWidget(self.advanced_toggle)
        outer.addLayout(search_row)
        basic = QHBoxLayout()
        outer.addLayout(basic)
        filters = QWidget()
        column = QVBoxLayout(filters)
        form = QFormLayout()
        form.addRow("关键词字段", self.keyword_scope)
        self.controls = {}
        self.categories = QComboBox()
        self.categories.addItem("全部", "")
        for key, name in CATALOG_KINDS.items():
            self.categories.addItem(name, key)
        basic.addWidget(QLabel("数据类别"))
        basic.addWidget(self.categories, 1)
        for key, label in (("experiment", "实验类型"), ("tag", "自定义标签")):
            control = QComboBox()
            control.setEditable(key != "experiment")
            control.setMinimumWidth(120)
            self.controls[key] = control
            if key == "experiment":
                basic.addWidget(QLabel(label))
                basic.addWidget(control, 1)
            else:
                form.addRow(label, control)
        for key, label in (("task", "处理任务"), ("branch", "分支"), ("notes", "备注包含"),
                           ("since", "自当日起"), ("until", "早于当日")):
            control = QLineEdit()
            if key in {"since", "until"}:
                control.setPlaceholderText("YYYY-MM-DD")
            control.returnPressed.connect(self.search)
            self.controls[key] = control
            form.addRow(label, control)
        self.status = QComboBox()
        self.status.addItem("全部", "")
        for key, label in STATUS.items():
            self.status.addItem(label, key)
        basic.addWidget(QLabel("状态"))
        basic.addWidget(self.status, 1)
        self.order = QComboBox()
        for key, label in ORDER_OPTIONS:
            self.order.addItem(label, key)
        basic.addWidget(QLabel("排序"))
        basic.addWidget(self.order, 1)
        column.addLayout(form)
        presets = QHBoxLayout()
        for caption, action in (("保存筛选", self.save_filter), ("载入筛选", self.load_filter),
                                ("删除筛选", self.delete_filter)):
            presets.addWidget(button(caption, action))
        presets.addStretch()
        column.addLayout(presets)
        column.addWidget(heading("字段筛选", "section"))
        self.field_filters = table(["字段", "匹配", "值"])
        self.field_filters.setMaximumHeight(112)
        for index, width in enumerate((75, 62, 100)):
            self.field_filters.setColumnWidth(index, width)
        column.addWidget(self.field_filters)
        field_buttons = QHBoxLayout()
        field_buttons.addWidget(button("添加条件", self.add_field_filter))
        field_buttons.addWidget(button("移除条件", self.remove_field_filters))
        column.addLayout(field_buttons)
        column.addWidget(heading("数值范围", "section"))
        self.ranges = table(["字段", "下限", "上限"])
        self.ranges.setMaximumHeight(160)
        for i, width in enumerate((96, 51, 51)):
            self.ranges.setColumnWidth(i, width)
        column.addWidget(self.ranges)
        buttons = QHBoxLayout()
        buttons.addWidget(button("添加", self.add_range))
        buttons.addWidget(button("移除", self.remove_ranges))
        column.addLayout(buttons)
        column.addStretch()
        filter_scroll = configure_page_scroll_area(QScrollArea())
        filter_scroll.setWidget(filters)
        filter_scroll.setMaximumHeight(300)
        self.advanced_panel = filter_scroll
        outer.addWidget(filter_scroll)
        filter_scroll.hide()
        self.advanced_toggle.toggled.connect(filter_scroll.setVisible)
        pane = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(pane, 1)
        self.listing = CatalogTable(catalog)
        self.listing.order_changed.connect(lambda value: self.order.setCurrentIndex(self.order.findData(value)))
        self.listing.focus_changed.connect(self.show_item)
        self.listing.activate_requested.connect(lambda row: self.dispatch("open", [row] if row else []))
        pane.addWidget(self.listing)
        detail = QWidget()
        details = QVBoxLayout(detail)
        self.detail_title = QLabel("请选择数据")
        self.detail_title.setWordWrap(True)
        details.addWidget(self.detail_title)
        self.tabs = QTabWidget()
        self.base = self._text_tab("基本信息")
        self.lineage = QTreeWidget()
        self.lineage.setHeaderLabels(["关联数据", "数据类型"])
        self.lineage.setColumnWidth(0, 245)
        self.lineage.itemExpanded.connect(self.expand_relation)
        self.lineage.itemDoubleClicked.connect(self.open_relation)
        self.tabs.addTab(self.lineage, "关系追溯")
        self.history = self._text_tab("操作记录")
        self.tabs.currentChanged.connect(self.fill_detail)
        details.addWidget(self.tabs, 1)
        acts = QHBoxLayout()
        self.open_item = button("打开", lambda: self.dispatch("open"), primary=True)
        self.locate_item = button("在数据浏览中定位", self.locate_current)
        self.folder = button("打开目录", lambda: self.dispatch("folder"))
        acts.addWidget(self.open_item)
        acts.addWidget(self.locate_item)
        acts.addWidget(self.folder)
        details.addLayout(acts)
        acts2 = QHBoxLayout()
        self.tag_button = button("标签及备注", self.annotate)
        acts2.addWidget(self.tag_button)
        details.addLayout(acts2)
        pane.addWidget(detail)
        pane.setSizes([660, 360])
        pane.setStretchFactor(0, 2)
        pane.setStretchFactor(1, 1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        outer.addWidget(self.summary)
        self.reload()

    def _text_tab(self, label):
        view = QPlainTextEdit()
        view.setReadOnly(True)
        self.tabs.addTab(view, label)
        return view

    def reload(self):
        choices = self.catalog.options()
        types = self.controls["experiment"]
        keep = types.currentData()
        types.clear()
        types.addItem("全部实验类型", "")
        for key, label, _ in self.catalog.experiments():
            types.addItem(label, key)
        types.setCurrentIndex(max(0, types.findData(keep)))
        tags = self.controls["tag"]
        keep = tags.currentText()
        tags.clear()
        tags.addItems(["", *choices["tags"]])
        tags.setCurrentText(keep)
        self.listing.reload()

    def _read_filters(self):
        from datetime import date
        values = {"text": self.keyword.text().strip(), "sort": self.order.currentData(),
                  "status": self.status.currentData(), "kinds": [self.categories.currentData()] if self.categories.currentData() else []}
        values["experiment_id"] = self.controls["experiment"].currentData()
        for key, control in self.controls.items():
            if key == "experiment":
                continue
            text = (control.currentText() if isinstance(control, QComboBox) else control.text()).strip()
            if text and key in {"since", "until"}:
                text = date.fromisoformat(text).isoformat()
            if text:
                values[key] = text
        values["text_scope"] = self.keyword_scope.currentData()
        values["fields"] = [self.field_filters.item(row, 0).data(ROLE)
                             for row in range(self.field_filters.rowCount())]
        values["ranges"] = [
            (self.ranges.item(row, 0).data(ROLE),
             self.ranges.item(row, 1).data(ROLE), self.ranges.item(row, 2).data(ROLE))
            for row in range(self.ranges.rowCount())
        ]
        return values

    def search(self):
        try:
            filters = self._read_filters()
            self.listing.search(filters)
        except (ValueError, RuntimeError) as exc:
            self.summary.setText(str(exc))
            return
        numeric = [f"{RANGES[field][0]} {low if low is not None else '不限'} – {high if high is not None else '不限'}"
                   for field, low, high in filters["ranges"]]
        keys = {"experiment": "实验类型", "task": "任务", "branch": "分支", "tag": "自定义标签",
                "notes": "备注", "since": "自当日起", "until": "早于当日"}
        conditions = [f"{label} {filters[key]}" for key, label in keys.items() if key in filters]
        description = " · ".join([*numeric, *conditions, *(
            f"{SEARCH_FIELDS[field]} {MATCH_LABELS[operation]} {value}".strip()
            for field, operation, value in filters["fields"]
        )])
        self.summary.setText(description or "按当前项目记录查询。")

    def _fill_filters(self, values):
        self.keyword.setText(values.get("text", ""))
        self.keyword_scope.setCurrentIndex(max(0, self.keyword_scope.findData(values.get("text_scope", ""))))
        self.field_filters.setRowCount(0)
        for field, operator, value in values.get("fields", []):
            if field in SEARCH_FIELDS and operator in MATCH_LABELS:
                self._append_field_filter(field, operator, value)
        self.categories.setCurrentIndex(max(0, self.categories.findData(next(iter(values.get("kinds", [])), ""))))
        self.status.setCurrentIndex(max(0, self.status.findData(values.get("status", ""))))
        self.order.setCurrentIndex(max(0, self.order.findData(normalize_order(values.get("sort")))))
        for key, widget in self.controls.items():
            if key == "experiment":
                chosen = values.get("experiment_id")
                if not chosen and values.get("experiment"):
                    matches = [eid for eid, _, name in self.catalog.experiments() if name == values["experiment"]]
                    if len(matches) == 1:
                        chosen = matches[0]
                widget.setCurrentIndex(max(0, widget.findData(chosen)))
                continue
            setter = widget.setCurrentText if isinstance(widget, QComboBox) else widget.setText
            setter(values.get(key, ""))
        self.ranges.setRowCount(0)
        for field, low, high in values.get("ranges", []):
            self._append_range(field, low, high)
        self.search()

    def clear(self):
        self.saved_filter = None
        self._fill_filters({})

    def _append_field_filter(self, field, operator, value):
        row = self.field_filters.rowCount()
        self.field_filters.insertRow(row)
        set_row(self.field_filters, row, (SEARCH_FIELDS[field], MATCH_LABELS[operator],
                                         CATALOG_KINDS.get(value, value) if field == "kind" else
                                         stage_label(value) if field == "stage" and value else value))
        self.field_filters.item(row, 0).setData(ROLE, (field, operator, value))

    def add_field_filter(self):
        from datetime import date

        dialog = QDialog(self)
        dialog.setWindowTitle("添加字段筛选")
        form = QFormLayout(dialog)
        field, operator, choice = QComboBox(), QComboBox(), QComboBox()
        text = QLineEdit()
        for key, caption in SEARCH_FIELDS.items():
            field.addItem(caption, key)
        form.addRow("字段", field)
        form.addRow("匹配方式", operator)
        form.addRow("值", text)
        form.addRow("可选值", choice)
        feedback = QLabel()
        form.addRow(feedback)

        def update_input():
            key = field.currentData()
            categorical = key in {"kind", "stage"}
            needs_value = operator.currentData() != "missing"
            for widget, show in ((choice, categorical and needs_value),
                                 (text, not categorical and needs_value)):
                widget.setVisible(show)
                form.labelForField(widget).setVisible(show)
            text.setPlaceholderText("YYYY-MM-DD" if key == "date" else "")

        def update_field():
            key = field.currentData()
            options = (("on", "since", "until") if key == "date" else
                       ("equals", "missing") if key in {"kind", "stage"} else
                       ("equals", "contains", "missing") if key == "polarization" else
                       ("contains", "equals", "missing"))
            operator.clear()
            for mode in options:
                operator.addItem(MATCH_LABELS[mode], mode)
            choice.clear()
            if key == "kind":
                for value, caption in CATALOG_KINDS.items():
                    choice.addItem(caption, value)
            if key == "stage":
                choice.addItem("原始 SPE", "raw")
                for value in STAGES:
                    choice.addItem(stage_label(value), value)
            update_input()

        def accept():
            key, mode = field.currentData(), operator.currentData()
            value = "" if mode == "missing" else (
                choice.currentData() if key in {"kind", "stage"} else text.text().strip()
            )
            try:
                if mode != "missing" and not value:
                    raise ValueError
                if key == "date":
                    value = date.fromisoformat(value).isoformat()
            except ValueError:
                feedback.setText("请输入有效的日期（YYYY-MM-DD）。" if key == "date" else "请输入筛选值。")
                return
            self._append_field_filter(key, mode, value)
            dialog.accept()

        field.currentIndexChanged.connect(update_field)
        operator.currentIndexChanged.connect(update_input)
        update_field()
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.search()

    def remove_field_filters(self):
        for row in reversed(sorted({item.row() for item in self.field_filters.selectedIndexes()})):
            self.field_filters.removeRow(row)
        self.search()

    def _append_range(self, field, lower, upper):
        row = self.ranges.rowCount()
        self.ranges.insertRow(row)
        for column, (text, payload) in enumerate(((RANGES[field][0], field), (lower, lower), (upper, upper))):
            item = QTableWidgetItem("" if text is None else str(text))
            item.setData(ROLE, payload)
            self.ranges.setItem(row, column, item)

    def add_range(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("添加数值筛选")
        form = QFormLayout(dialog)
        combo = QComboBox()
        for key, (label, _) in RANGES.items():
            combo.addItem(label, key)
        low, high = QLineEdit(), QLineEdit()
        for entry in (low, high):
            entry.setPlaceholderText("可留空")
        form.addRow("字段", combo)
        form.addRow("下限", low)
        form.addRow("上限", high)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            from math import isfinite
            try:
                values = [float(entry.text()) if entry.text().strip() else None for entry in (low, high)]
                if any(value is not None and not isfinite(value) for value in values):
                    raise ValueError
            except ValueError:
                self.summary.setText("请输入有限数值。")
                return
            self._append_range(combo.currentData(), *values)
            self.search()

    def remove_ranges(self):
        for row in reversed(sorted({item.row() for item in self.ranges.selectedIndexes()})):
            self.ranges.removeRow(row)
        self.search()

    def save_filter(self):
        name, ok = QInputDialog.getText(self, "保存筛选条件", "名称",
                                       text=self.saved_filter["name"] if self.saved_filter else "")
        if not ok:
            return
        try:
            identifier = self.catalog.filters.save(name, self._read_filters(),
                                                   self.saved_filter["id"] if self.saved_filter else None)
            self.saved_filter = {"id": identifier, "name": name.strip()}
            self.summary.setText(f"已保存筛选条件 · {name.strip()}")
        except (ValueError, RuntimeError) as exc:
            self.summary.setText(str(exc))

    def load_filter(self):
        saved = pick_named(self, self.catalog.filters, "载入筛选条件")
        if saved:
            self.saved_filter = saved
            self._fill_filters(self.catalog.filters.load(saved["id"])[1])

    def delete_filter(self):
        saved = pick_named(self, self.catalog.filters, "删除筛选条件")
        if saved and ask_yes_no(self, "删除筛选条件", f"删除「{saved['name']}」？"):
            self.catalog.filters.delete(saved["id"])
            if self.saved_filter and self.saved_filter["id"] == saved["id"]:
                self.saved_filter = None

    def dispatch(self, action, rows=None):
        rows = rows if rows is not None else self.listing.selection()
        if rows:
            if action not in {"plot", "next"}:
                rows = rows[:1]
            self.action_requested.emit(action, rows)

    def show_item(self, row):
        self.focus_id = None if row is None else row["id"]
        self.relation_root = None
        self.detail_title.setText("请选择数据" if row is None else
                                  f"{category_label(row)} · {object_title(row)}")
        kind = row["kind"] if row else ""
        self.open_item.setEnabled(kind in {*PLOT_KINDS, "plot", "step", "branch", "task"})
        self.locate_item.setEnabled(row is not None)
        self.folder.setEnabled(bool(row and row["path"]))
        self.tag_button.setEnabled(kind in {"spectrum", "processing", "peak", "step", "task", "branch", "experiment", "acquisition"})
        self.fill_detail()

    def locate_current(self):
        if self.focus_id is None:
            return
        try:
            row = self.catalog.object(self.focus_id)
        except ProjectError as exc:
            self.summary.setText(str(exc))
        else:
            self.locate_requested.emit(row)

    def fill_detail(self, *_):
        index = self.tabs.currentIndex()
        if self.focus_id is None:
            self.base.clear()
            self.history.clear()
            self.lineage.clear()
            return
        try:
            if index == 1:
                if self.relation_root == self.focus_id:
                    return
                self.relation_root = self.focus_id
                self.lineage.clear()
                for direction, text in (("up", "上游来源"), ("down", "下游引用")):
                    node = QTreeWidgetItem([text])
                    node.setData(0, ROLE, ("list", self.focus_id, direction, 0, (self.focus_id,)))
                    node.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                    self.lineage.addTopLevelItem(node)
            elif index == 2:
                rows = self.catalog.recent_object_logs(self.focus_id)
                self.history.setPlainText("\n\n".join(f"{local_time(row['created_at'])} · {readable_log(row['summary'])}" for row in rows)
                                          or "没有登记在此对象下的操作记录。")
            else:
                details, metadata = self.catalog.details(self.focus_id)
                self.base.setPlainText(basic_info(details, metadata, STATUS))
        except (ValueError, RuntimeError, OSError) as exc:
            self.summary.setText(str(exc))

    def expand_relation(self, item):
        data = item.data(0, ROLE)
        if not data or data[0] != "list" or item.childCount():
            return
        _, identifier, direction, offset, ancestors = data
        children, more = self.catalog.relations(identifier, direction, offset=offset)
        for row in children:
            child = QTreeWidgetItem([f"{RELATIONS.get(row['role'], row['role'])} · {object_title(row)}",
                                     category_label(row)])
            child.setData(0, ROLE, ("node", row["id"]))
            child.setToolTip(0, row["id"])
            item.addChild(child)
            if row["id"] not in ancestors:
                group = QTreeWidgetItem(["继续追溯"])
                group.setData(0, ROLE, ("list", row["id"], direction, 0, (*ancestors, row["id"])))
                group.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                child.addChild(group)
        if more:
            next_page = QTreeWidgetItem(["更多记录"])
            next_page.setData(0, ROLE, ("list", identifier, direction, offset+len(children), ancestors))
            next_page.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            item.addChild(next_page)

    def open_relation(self, item, _):
        data = item.data(0, ROLE)
        if not data or data[0] != "node":
            return
        details, meta = self.catalog.details(data[1])
        dialog = QDialog(self)
        dialog.setWindowTitle("关联数据详情")
        dialog.resize(750, 570)
        column = QVBoxLayout(dialog)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(basic_info(details, meta, STATUS))
        column.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        jump = buttons.addButton("打开对应工作区", QDialogButtonBox.ButtonRole.ActionRole)
        def open_item():
            dialog.accept()
            self.dispatch("open", [details])
        jump.setEnabled(details["kind"] in {*PLOT_KINDS, "plot", "step", "branch", "task"})
        jump.clicked.connect(open_item)
        column.addWidget(buttons)
        dialog.exec()

    def annotate(self):
        if self.focus_id is None:
            return
        tags, _ = self.catalog.annotations(self.focus_id)
        dialog = QDialog(self)
        dialog.setWindowTitle("标签及备注")
        form = QFormLayout(dialog)
        labels = QLineEdit("，".join(tags))
        note = QPlainTextEdit()
        form.addRow("标签（逗号分隔）", labels)
        form.addRow("追加备注", note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.catalog.annotate(self.focus_id, labels.text().replace("，", ",").split(","), note.toPlainText())
            self.reload()
