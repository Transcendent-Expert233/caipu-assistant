"""Virtual project folders with one ID-based selection across all views."""

import json
from collections import Counter

from pathlib import Path

from PySide6.QtCore import QSize, QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPlainTextEdit, QPushButton, QSplitter, QStyledItemDelegate, QStyle, QStyleOptionViewItem, QTableView, QToolButton, QTreeWidget, QTabBar,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from application.catalog_order import ORDER_OPTIONS, natural, order_rows, category_key, PROCESSING_CATEGORIES, ANALYSIS_CATEGORIES
from application.project_catalog import CATALOG_KINDS, PLOT_KINDS, RELATIONS, stage_label, category_label
from gui.spectrum_analysis.common_widgets import create_or_separator
from gui.widgets import theme
from gui.widgets.action_icons import decorate, icon
from gui.widgets.scroll_layout import configure_table_scrollbars
from infrastructure.project.files import ProjectError
from .widgets import local_time
from .catalog_presentation import note_lines
from utils.app_paths import resource_path

ROLE = Qt.ItemDataRole.UserRole
NEXT = {"spectrum", "processing", "peak", "chi2", "fit", "step"}
PLOTTABLE = frozenset(PLOT_KINDS)
OPEN = PLOTTABLE | {"plot", "step", "branch", "task"}
ANNOTATED = {"spectrum", "processing", "peak", "step", "task", "branch", "experiment", "acquisition"}
META = {"available": "完整", "conflicts": "存在冲突", "incomplete": "部分缺失"}
COLUMNS = {"controller_text":"联动设备",
    "title": "名称", "kind_text": "类别", "experiment": "实验类型", "time": "时间", "acquired": "采集时间", "generated": "生成时间",
    "state": "状态", "metadata": "元数据", "stage_text": "阶段 / 类型",
    "context": "任务 / 分支", "entries": "条目", "source": "来源位置",
}


def explorer_snapshot(data):
    # One WAL snapshot for all component maps; a capture may commit between SELECTs.
    sql=data._repository.connection
    if sql.in_transaction: return _snapshot_rows(data)
    with data._repository.transaction(write=False):
        return _snapshot_rows(data)

def _snapshot_rows(data):
    spectra={row["spectrum_id"]: row for row in data.spectra.rows()}
    return (
        spectra,
        {row["workbook_id"]: row for row in data.spectra.workbooks()},
        {row["spectrum_id"] for row in data.spectra.recycle_rows()},
        [r for r in data.catalog.browse_rows() if r["kind"]!="spectrum" or r["id"] in spectra],
    )


class ExplorerModel(QAbstractTableModel):
    def __init__(self, explorer):
        super().__init__(explorer)
        self.explorer = explorer
        self.rows = []
        self.columns = ("title",)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns) + 1

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return "选择" if section == 0 else COLUMNS[self.columns[section - 1]]

    def flags(self, index):
        if index.isValid() and self.rows[index.row()].get("heading"):
            return Qt.ItemFlag.ItemIsEnabled
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsUserCheckable if index.isValid() and index.column() == 0 else flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if row.get("heading"):
            if index.column() == 1 and role == Qt.ItemDataRole.DisplayRole:
                return row["title"]
            if role == Qt.ItemDataRole.FontRole:
                from PySide6.QtGui import QFont
                font = QFont()
                font.setBold(True)
                return font
            if role == Qt.ItemDataRole.BackgroundRole:
                from PySide6.QtGui import QColor
                return QColor(theme.color("table_header_bg"))
            return None
        if index.column() == 0:
            if role == Qt.ItemDataRole.CheckStateRole:
                return Qt.CheckState.Checked if row["id"] in self.explorer.selected else Qt.CheckState.Unchecked
            return None
        field = self.columns[index.column() - 1]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            if field == "generated":
                return row.get("time") or "未知"
            if field == "acquired":
                return row.get(field) or "未知"
            if field == "title":
                title = row.get("listed_name", row["title"])
                return "　　" + title if row.get("indented") else title
            return row.get(field) or "—"
        if role == Qt.ItemDataRole.DecorationRole and field == "title":
            file_icon = {"experiment": "experiment_folder", "spectrum": "file_spe", "workbook": "file_excel",
                         "processing": "processing_result", "peak": "processing_result",
                         "ellipse": "analysis_result", "qwp": "analysis_result",
                         "chi2": "analysis_result", "fit": "analysis_result", "plot": "plot_scheme"}.get(row["kind"])
            return icon(file_icon) if file_icon else None
        if role == Qt.ItemDataRole.DecorationRole and field in {"state", "metadata"} and row.get(field):
            state = row["status"] if field == "state" else row["spe"]["metadata_status"]
            return theme.status_icon(state)

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if (index.isValid() and index.column() == 0 and role == Qt.ItemDataRole.CheckStateRole
                and not self.rows[index.row()].get("heading")):
            checked = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
            identifier = self.rows[index.row()]["id"]
            if checked != (identifier in self.explorer.selected):
                self.explorer.toggle_row(index.row())
            return True
        return False

    def replace(self, rows, columns):
        self.beginResetModel()
        self.rows, self.columns = rows, columns
        self.endResetModel()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if 0 < column <= len(self.columns):
            self.explorer.header_sort = (self.columns[column - 1], order)
            self.explorer.filter_rows()


class ExplorerDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        # The model has a row selection and a check indicator. A cell-level
        # focus border beside the indicator is a second, misleading marker.
        item = QStyleOptionViewItem(option)
        item.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, item, index)


class ExplorerTable(QTableView):
    keyboard_focus = False

    def focusInEvent(self, event):
        self.keyboard_focus = event.reason() != Qt.FocusReason.MouseFocusReason
        super().focusInEvent(event)

    def keyPressEvent(self, event):
        self.keyboard_focus = True
        super().keyPressEvent(event)
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        index = self.currentIndex()
        if not (self.keyboard_focus and self.hasFocus() and index.isValid()
                and index.flags() & Qt.ItemFlag.ItemIsSelectable):
            return
        row = self.visualRect(index)
        if row.intersects(self.viewport().rect()):
            painter = QPainter(self.viewport())
            painter.setPen(QPen(QColor(theme.color("focus")), 1, Qt.PenStyle.DashLine))
            painter.drawRect(QRect(1, row.top(), self.viewport().width()-3, row.height()-1))

    def selectAll(self):
        self.model().explorer.batch("all")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        self.keyboard_focus = False
        self.viewport().update()
        index = self.indexAt(event.position().toPoint())
        self._checkbox_click = (event.button() == Qt.MouseButton.LeftButton and index.isValid()
                                and index.column() == 0 and not self.model().rows[index.row()].get("heading")
                                and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._checkbox_click:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.model().explorer.toggle_row(index.row())
            event.accept()
            return
        explorer = self.model().explorer
        hidden = explorer.selected - explorer.visible_ids
        plain_selection = (event.button() == Qt.MouseButton.LeftButton
                           and not event.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                                                       Qt.KeyboardModifier.ShiftModifier)
                           and (not index.isValid() or not self.model().rows[index.row()].get("heading")))
        if hidden and plain_selection and not explorer.selection_mode:
            explorer.selected.difference_update(hidden)
        super().mousePressEvent(event)
        if hidden and plain_selection and not explorer.selection_mode:
            explorer._update_actions()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        if getattr(self, "_checkbox_click", False):
            self._checkbox_click = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


class DataExplorer(QWidget):
    selection_updated = Signal()

    def __init__(self, owner, *, selection_mode=False):
        super().__init__(owner)
        from .data_workspace import button

        self.owner = owner
        self.selection_mode = selection_mode
        self.quick_filter = None
        self.selected = set()
        self.visible_ids = set()
        self.objects = {}
        self.order = {}
        self.nodes = {}
        self.header_sort = None
        self._syncing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)
        self.splitter = QSplitter()
        layout.addWidget(self.splitter, 1)
        left = QWidget()
        left_column = QVBoxLayout(left)
        left_column.setContentsMargins(0, 0, 0, 0)
        left_column.setSpacing(4)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        theme.mark(self.tree, "caipuLocalWheel")
        self.tree.setMinimumWidth(115)
        self.tree.setIndentation(12)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        left_column.addWidget(self.tree, 1)
        self.splitter.addWidget(left)

        center = QWidget()
        middle = QVBoxLayout(center)
        middle.setContentsMargins(5, 0, 5, 0)
        middle.setSpacing(5)
        self.path = QLabel()
        self.path.setWordWrap(True)
        middle.addWidget(self.path)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索当前分类")
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.search, 1)
        self.status = QComboBox()
        self.status.setAccessibleName("文件或结果状态")
        self.status.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.status.setMinimumContentsLength(7)
        self.status.view().setMinimumWidth(160)
        filters.addWidget(self.status)
        from processing.controller_identity import LABELS
        self.controller_filter=QComboBox()
        self.controller_filter.setAccessibleName("联动设备")
        self.controller_filter.addItem("全部联动设备",None)
        for key in ("none","PRM1Z8","ELL14K","ESP301","unknown","mixed"):
            self.controller_filter.addItem(LABELS[key],key)
        self.controller_filter.currentIndexChanged.connect(self.filter_rows)
        filters.addWidget(self.controller_filter)
        self.stage_filter = QComboBox()
        self.stage_filter.setAccessibleName("处理阶段")
        filters.addWidget(self.stage_filter)
        self.stage_filter.currentIndexChanged.connect(self.filter_rows)
        self.sort = QComboBox()
        self.sort.setAccessibleName("排序")
        if not selection_mode:
            self.sort.addItem("类别优先，名称升序", "category")
            self.sort.addItem("类别优先，名称降序", "category_desc")
        for value, caption in ORDER_OPTIONS:
            self.sort.addItem(caption, value)
        filters.addWidget(self.sort)
        self.toggle_details = QToolButton()
        self.toggle_details.setIcon(QIcon(str(resource_path("theme", "indicators", "panel_right.svg"))))
        self.toggle_details.setIconSize(QSize(18, 18))
        self.toggle_details.setCheckable(True)
        self.toggle_details.setChecked(True)
        theme.mark(self.toggle_details, "caipuPanelButton")
        self._detail_sizes = None
        self.toggle_details.toggled.connect(self._toggle_details)
        self._set_detail_hint(True)
        filters.addWidget(self.toggle_details)
        middle.addLayout(filters)
        self.category_tabs = QTabBar()
        self.category_tabs.setExpanding(False)
        self.category_tabs.setUsesScrollButtons(True)
        self.category_tabs.currentChanged.connect(self.filter_rows)
        self.category_tabs.hide()
        middle.addWidget(self.category_tabs)

        self.spe_tools = QWidget()
        spe = QHBoxLayout(self.spe_tools)
        spe.setContentsMargins(0, 0, 0, 0)
        import_files = button("导入 SPE 文件…", owner._import_files, auxiliary=True)
        decorate(import_files, "import_file")
        spe.addWidget(import_files)
        spe.addWidget(create_or_separator())
        import_folders = button("导入文件夹…", owner._import_folders, auxiliary=True)
        decorate(import_folders, "import_folder")
        spe.addWidget(import_folders)
        spe.addStretch(1)
        middle.addWidget(self.spe_tools)

        toolbar = QHBoxLayout()
        tree_actions = QHBoxLayout()
        tree_actions.setSpacing(4)
        tree_actions.addWidget(button("刷新", self.refresh))
        self.context_tools = QToolButton()
        self.context_tools.setText("分类操作")
        self.context_tools.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.context_menu = QMenu(self.context_tools)
        self.context_tools.setMenu(self.context_menu)
        tree_actions.addWidget(self.context_tools)
        tree_actions.addStretch(1)
        left_column.addLayout(tree_actions)
        toolbar.addWidget(button("批量导入多个实验类型…", lambda: owner._import_batch_folders(), auxiliary=True))
        self.excel_import = button("导入 Excel…", owner._import_excel, auxiliary=True)
        toolbar.addWidget(self.excel_import)
        self.excel_use = button("使用所选工作簿", owner._send_workbook)
        toolbar.addWidget(self.excel_use)
        toolbar.addStretch(1)
        self.excel_tools = QWidget()
        self.excel_tools.setLayout(toolbar)
        toolbar.setContentsMargins(0, 0, 0, 0)
        middle.addWidget(self.excel_tools)
        self.include_subfolders = True
        self.model = ExplorerModel(self)
        self.table = ExplorerTable()
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.setWordWrap(False)
        self.table.setModel(self.model)
        self.table.setItemDelegate(ExplorerDelegate(self.table))
        theme.mark(self.table, "caipuLocalWheel")
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        configure_table_scrollbars(self.table)
        middle.addWidget(self.table, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.hide()
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        middle.addWidget(self.message)
        self.splitter.addWidget(center)

        self.right = QWidget()
        self.right.setMinimumWidth(154)
        panel = QVBoxLayout(self.right)
        panel.setContentsMargins(4, 0, 0, 0)
        title = QLabel("详情")
        theme.heading(title, "section")
        panel.addWidget(title)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        theme.mark(self.detail, "caipuLocalWheel")
        panel.addWidget(self.detail, 1)
        self.full_detail = button("添加备注…", self._add_note)
        detail_actions = QHBoxLayout()
        detail_actions.addWidget(self.full_detail, 1)
        self.detail_menu = QToolButton()
        self.detail_menu.setText("⋯")
        self.detail_menu.setAccessibleName("数据关系及操作记录")
        self.detail_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        detail_menu = QMenu(self.detail_menu)
        for tab, caption in ((1, "关系追溯"), (2, "操作记录")):
            detail_menu.addAction(caption, lambda checked=False, index=tab: self._show_detail_tab(index))
        self.detail_menu.setMenu(detail_menu)
        detail_actions.addWidget(self.detail_menu)
        panel.addLayout(detail_actions)
        self.splitter.addWidget(self.right)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([185, 520, 225])

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        tools = QHBoxLayout()
        tools.addWidget(button("全选当前结果", lambda: self.batch("all")))
        tools.addWidget(button("反选", lambda: self.batch("invert")))
        tools.addWidget(button("清空选择篮" if selection_mode else "清空选择", lambda: self.batch("clear")))
        self.quick = QToolButton()
        self.quick.setText("快捷选择")
        self.quick.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        quick_menu = QMenu(self.quick)
        quick_menu.addAction("仅选可用 SPE", lambda: self.batch("usable"))
        quick_menu.addAction("仅选无冲突 SPE", lambda: self.batch("clean"))
        self.quick_experiment = quick_menu.addAction("选择当前实验类型", lambda: self.batch("experiment"))
        self.quick.setMenu(quick_menu)
        tools.addWidget(self.quick)
        tools.addStretch(1)
        layout.addLayout(tools)
        actions = QHBoxLayout()
        self.process = button("处理所选", owner._send_spe, primary=True)
        self.plot = button("加入绘图", lambda: self.dispatch("plot"))
        self.remove = button("移入项目回收站", owner._remove)
        theme.style_button(self.plot, "auxiliary")
        theme.style_button(self.remove, "caution")
        for item in (self.process, self.plot, self.remove):
            actions.addWidget(item)
        self.more = QToolButton()
        self.more.setText("更多操作")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu = QMenu(self.more)
        self.more.setMenu(self.more_menu)
        actions.addWidget(self.more)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.search_timer = QTimer(self)
        self.search_timer.setInterval(120)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.filter_rows)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        self.sort.currentIndexChanged.connect(self._sort_changed)
        self.status.currentIndexChanged.connect(self.filter_rows)
        self.tree.currentItemChanged.connect(self._category_changed)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        self.table.doubleClicked.connect(self._open_index)
        self.table.customContextMenuRequested.connect(self._right_click)
        self.more_menu.aboutToShow.connect(lambda: self._populate_actions(self.more_menu))
        for key, widget, callback in (
            ("Ctrl+A", self, lambda: self.batch("all")),
            ("F5", self, self.refresh), ("Ctrl+F", self, self.search.setFocus),
            ("Return", self.table, self.open_current), ("Enter", self.table, self.open_current),
        ):
            shortcut = QShortcut(QKeySequence(key), widget)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)
        if selection_mode:
            for widget in (self.process, self.plot, self.remove, self.more, self.full_detail, self.detail_menu):
                widget.hide()
        self._category_changed()

    def _set_detail_hint(self, shown):
        caption = "隐藏详情" if shown else "显示详情"
        self.toggle_details.setToolTip(caption)
        self.toggle_details.setAccessibleName(caption)

    def _toggle_details(self, shown):
        bar = self.table.verticalScrollBar()
        offset = bar.value()
        if not shown:
            self._detail_sizes = self.splitter.sizes()
        self.right.setVisible(shown)
        if shown:
            if self._detail_sizes:
                self.splitter.setSizes(self._detail_sizes)
            self._update_actions()
        self._set_detail_hint(shown)
        bar.setValue(offset)

    def refresh(self):
        if self.selection_mode:
            self.owner.reload()
        else:
            self.owner._refresh()

    def reload(self, experiments, snapshot=None):
        from .catalog_workspace import STATUS
        from .data_workspace import WORKBOOK_KINDS

        spectra, books, retained, catalog_rows = snapshot if snapshot is not None else explorer_snapshot(self.owner.data)
        self.objects = {}
        self.order = {}
        for order, row in enumerate(catalog_rows):
            identifier, kind = row["id"], row["kind"]
            if identifier in retained or (kind == "spectrum" and row["status"] == "user_removed"):
                continue
            row.update(kind_text=category_label(row), state=STATUS.get(row["status"], row["status"]),
                       time=local_time(row["business_time"]) if row.get("business_time") else "未知", context=" / ".join(filter(None, (row["task"], row["branch"]))),
                       stage_text=CATALOG_KINDS[kind])
            row["state"] = {"new": "新建", "active": "进行中", "interrupted": "中断",
                            "ready": "就绪"}.get(row["state"], row["state"])
            if kind in {"processing", "peak", "step"}:
                row["stage_text"] = stage_label(row["stage"])
            if kind == "spectrum":
                raw = spectra[identifier]
                state = raw["metadata_status"]
                row["spe"] = raw
                row["acquired"] = local_time(row["acquired_at"]) if row.get("acquired_at") else "未知"
                row["listed_name"] = row["title"] + Path(row["original"]).suffix
                row["metadata"] = META.get(state, "待核查")
                if raw["conflict_count"]:
                    row["metadata"] += f"（{raw['conflict_count']}）"
            elif kind == "workbook":
                book = books[identifier]
                row["historical"] = bool(json.loads(book["parameters_json"]).get("historical"))
                row["workbook_profile"]=json.loads(book["parameters_json"]).get("workbook_profile",{})
                summary = json.loads(book["summary_json"])
                book_stage = {entry.get("processing_stage") for entry in summary if entry.get("processing_stage")}
                row["history_stage"] = next(iter(book_stage)) if len(book_stage) == 1 else "unknown"
                row.update(stage_text=WORKBOOK_KINDS.get(book["import_kind"], "绘图 Excel" if book["import_kind"] == "plot" else "参考样品 χ²"),
                           entries=str(len(summary)), source=book["source_path"])
                row["kind_text"] = category_label(row)
                if row["historical"] and row["history_stage"] != "unknown":
                    row["stage_text"] = stage_label(row["history_stage"])
            row["search_text"] = " ".join(str(row.get(key) or "") for key in
                                         ("title", "original", "kind_text", "experiment", "context", "path",
                                          "stage_text", "source", "time")).casefold()
            if self.selection_mode:
                if row["status"] not in {"available", "succeeded"} or kind not in {"spectrum", "processing", "peak", "workbook"}:
                    continue
                if kind == "spectrum" and not self._usable(row):
                    continue
                if kind == "workbook":
                    if row["stage"] != "spectra":
                        continue
                    for i, entry in enumerate(json.loads(book["summary_json"])):
                        locator = (identifier, i)
                        sheet = entry.get("sheet") or entry.get("name") or f"光谱 {i + 1}"
                        title = f"{row['title']} / {sheet}"
                        stage = entry.get("processing_stage") or "unknown"
                        stage_text = stage_label(stage) if stage != "unknown" else "处理阶段未知"
                        self.objects[locator] = {**row, "id": locator, "title": title, "kind_text": category_label({**row, "locator_stage": stage}),
                                                 "stage_text": stage_text, "locator_stage": stage,
                                                 "search_text": f"{row['search_text']} {sheet} {stage_text}".casefold(),
                                                 "workbook_id": identifier, "locator": i}
                        self.order[locator] = (order, i)
                    continue
            self.objects[identifier] = row
            self.order[identifier] = (order, 0)
        self.selected.intersection_update(self.objects)
        self._build_tree(experiments)

    def _build_tree(self, experiments):
        current = self.tree.currentItem()
        key = current.data(0, ROLE)[0] if current is not None else "experiment"
        expanded = {name for name, node in self.nodes.items() if node.isExpanded()}
        initial = not self.nodes
        self.tree.blockSignals(True)
        self.tree.clear()
        self.nodes = {}

        def add(name, caption, kinds=(), parent=None, experiment=None):
            node = QTreeWidgetItem(parent or self.tree, [caption])
            node.setToolTip(0, caption)
            node.setData(0, ROLE, (name, tuple(kinds), experiment, caption))
            category = name[1] if isinstance(name, tuple) else name
            image = {"experiment": "experiment_folder", "raw": "raw_data", "spe": "file_spe",
                     "excel": "file_excel", "results": "processing_result", "processing-group": "processing_result",
                     "all-spe": "raw_data", "analysis-group": "analysis_result", "all-analysis": "analysis_result",
                     "plot": "plot_scheme"}.get(category)
            if image or (experiment and experiment == name):
                node.setIcon(0, icon(image or "experiment_folder"))
            self.nodes[name] = node
            return node

        usable_kinds = ("spectrum", "workbook", "processing", "peak")
        root = add("experiment", "实验类型", usable_kinds if self.selection_mode else ("experiment",))
        excel_members = {key for row in self.objects.values() if row["kind"] == "workbook"
                         and not row.get("historical") for key in row["experiment_ids"]}
        for experiment in experiments:
            eid = experiment["experiment_type_id"]
            suffix = "（已归档）" if experiment["archived_at"] else ""
            if not experiment["folder_available"]:
                suffix += "（目录待核查）"
            number = experiment["number"]
            label = f"{number:02d} · {experiment['name']}" if number is not None else experiment["name"]
            parent = add(eid, label + suffix, ("spectrum", "workbook", "processing", "peak","ellipse","qwp","chi2","fit"), root, eid)
            raw = add((eid, "raw"), "原始数据", ("spectrum", "workbook"), parent, eid)
            add((eid, "spe"), "SPE 光谱", ("spectrum",), raw, eid)
            if eid in excel_members:
                add((eid, "excel"), "Excel 导入光谱", ("workbook",), raw, eid)
            add((eid, "results"), "光谱处理结果", ("processing", "peak", "workbook"), parent, eid)
            if not self.selection_mode:
                professional=add((eid,"analysis-group"),"专业分析结果",("workbook","ellipse","qwp","chi2","fit"),parent,eid)
                from application.catalog_order import ANALYSIS_CATEGORIES
                for code,label in ANALYSIS_CATEGORIES:add((eid,code),label,(code,"workbook"),professional,eid)
        project = add("project", "项目级数据", ("ellipse", "qwp", "chi2", "fit", "plot", "workbook"))
        if not self.selection_mode:
            add("analysis-group", "专业分析结果", ("ellipse", "qwp", "chi2", "fit", "workbook"), project)
            add("plot", "绘图方案", ("plot",), project)
        add("workbook", "未归属的导入数据 / 其他工作簿", ("workbook",), project)
        add("unassigned", "未归属处理结果", ("processing", "peak", "workbook"), project)
        all_data = add("all", "全部项目数据")
        add("all-spe", "全部 SPE（按实验类型分组）", ("spectrum",), all_data)
        add("processing-group", "全部光谱处理结果", ("processing", "peak", "workbook"), all_data)
        if not self.selection_mode:
            add("all-analysis", "全部专业分析结果", ("ellipse", "qwp", "chi2", "fit", "workbook"), all_data)
            add("other", "其他全部登记对象", ("workbook", "step", "task", "branch", "plot", "acquisition"), all_data)
        for name in expanded if not initial else {"experiment", "project"}:
            if name in self.nodes:
                self.nodes[name].setExpanded(True)
        self.tree.setCurrentItem(self.nodes.get(key, root))
        self.tree.blockSignals(False)
        self._category_changed()

    @staticmethod
    def _analysis_facets(row):
        if row["kind"] in ("ellipse","qwp","chi2","fit"):return [row["kind"]]
        if row["kind"]=="workbook":
            stage=row["stage"]
            if stage=="historical_polarization":return row.get("workbook_profile",{}).get("facets") or ["analysis-group"]
            if stage in ("chi2","historical_fit"):return ["fit" if stage=="historical_fit" else stage]
        return []

    def locations(self, row):
        kind, ids = row["kind"], row["experiment_ids"]
        facets=self._analysis_facets(row)
        if facets:
            return [key for key in self.nodes if isinstance(key,tuple) and key[0] in ids and key[1] in facets] or ["analysis-group"]
        suffix = {"spectrum": "spe", "processing": "results", "peak": "results", "workbook": "excel"}.get(kind)
        if kind == "workbook" and row.get("historical"):
            suffix = "results"
        if suffix:
            positions = [key for key in self.nodes if isinstance(key, tuple) and key[1] == suffix and key[0] in ids]
            if positions:
                return positions
        fallback = {"spectrum": "all-spe", "processing": "unassigned", "peak": "unassigned",
                    "workbook": "workbook", "ellipse": "analysis-group", "qwp": "analysis-group",
                    "chi2": "analysis-group", "fit": "analysis-group", "plot": "plot", "experiment": "experiment"}
        return ["unassigned" if kind == "workbook" and row.get("historical") else fallback.get(kind, "other")]

    def location_title(self, key):
        node = self.nodes[key]
        labels = []
        while node is not None:
            labels.append(node.text(0))
            node = node.parent()
        return " / ".join(reversed(labels))

    def locate(self, identifier, key, *, preserve_selection=False):
        node = self.nodes.get(key)
        if node is None:
            return False
        if self.selection_mode and identifier not in self.objects:
            return False
        self.search.clear()
        self.search_timer.stop()
        self.status.setCurrentIndex(0)
        self.stage_filter.setCurrentIndex(0)
        self.controller_filter.setCurrentIndex(0)
        self.category_tabs.setCurrentIndex(0)
        parent = node.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.setCurrentItem(node)
        self.tree.scrollToItem(node)
        self.filter_rows()
        for i, row in enumerate(self.model.rows):
            if row["id"] == identifier:
                if not preserve_selection:
                    self.select_ids({identifier})
                index = self.model.index(i, 1)
                self.table.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
                self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
                self._show_detail(row)
                return True
        return False

    def category(self):
        current = self.tree.currentItem()
        return current.data(0, ROLE) if current is not None else ("all", (), None, "全部项目数据")

    def experiment_key(self):
        category, _, experiment, _ = self.category()
        rows = self.selection()
        return experiment or (rows[0]["id"] if category == "experiment" and len(rows) == 1
                              and rows[0]["kind"] == "experiment" else None)

    def _category_changed(self, *_):
        key, kinds, experiment, _ = self.category()
        self.base = [row for row in self.objects.values() if (not kinds or row["kind"] in kinds)
                     and (experiment is None or experiment in row["experiment_ids"])
                     and (key not in {"workbook", "unassigned"} or not row["experiment_ids"])
                     and (key not in {"project", "analysis-group", "all-analysis"} or row["kind"] != "workbook"
                          or row["stage"] in {"historical_fit", "historical_polarization", "chi2"} or (key == "project" and not row["experiment_ids"]))
                     and (key not in {"workbook", (experiment, "excel"), (experiment, "raw")}
                          or not row.get("historical"))
                     and (key not in {"unassigned", "processing-group", (experiment, "results")}
                          or row["kind"] != "workbook" or (row.get("historical") and row["stage"] in {"spectra", "peak"}))]
        if isinstance(key,tuple) and key[1] in ("analysis-group","ellipse","qwp","chi2","fit"):
            self.base=[row for row in self.base if self._analysis_facets(row) and (key[1]=="analysis-group" or key[1] in self._analysis_facets(row))]
        previous = self.status.currentData()
        self.status.blockSignals(True)
        self.status.clear()
        self.status.addItem("全部状态", None)
        for state, title in sorted({(row["status"], row["state"]) for row in self.base if row["state"]}):
            self.status.addItem(title, "status:" + state)
        if kinds == ("spectrum",):
            for state, text in META.items():
                self.status.addItem("元数据 · " + text, "metadata_status:" + state)
        self.status.setCurrentIndex(max(0, self.status.findData(previous)))
        self.status.blockSignals(False)
        is_spe = kinds == ("spectrum",)
        self.path.setToolTip("双击分类可展开。已有选项保留，普通单击可重新选择。")
        self.spe_tools.setVisible(not self.selection_mode and (is_spe or key == "experiment" or experiment is not None))
        self.quick.setVisible(is_spe)
        self.quick_experiment.setEnabled(experiment is not None)
        self.excel_tools.setVisible(not self.selection_mode and kinds == ("workbook",))
        self.context_tools.setVisible(not self.selection_mode and (is_spe or kinds == ("experiment",) or experiment is not None))
        stages = {row.get("locator_stage", row["stage"]): row["stage_text"] for row in self.base
                  if row["kind"] in {"processing", "peak"} or self.selection_mode and row["kind"] == "workbook"}
        self.stage_filter.blockSignals(True)
        previous_stage = self.stage_filter.currentData()
        self.stage_filter.clear()
        self.stage_filter.addItem("全部处理阶段", None)
        for value, caption in sorted(stages.items()):
            self.stage_filter.addItem(caption, value)
        self.stage_filter.setCurrentIndex(max(0, self.stage_filter.findData(previous_stage)))
        self.stage_filter.blockSignals(False)
        grouped = not self.selection_mode and (key in {"unassigned", "processing-group", (experiment, "results"), "analysis-group", "all-analysis"})
        self.category_tabs.blockSignals(True)
        while self.category_tabs.count():
            self.category_tabs.removeTab(0)
        self.category_tabs.setVisible(grouped)
        if grouped:
            counts=Counter(code for row in self.base for code in (self._analysis_facets(row) or [category_key(row)]))
            families = ANALYSIS_CATEGORIES if key in {"analysis-group", "all-analysis"} else PROCESSING_CATEGORIES
            self.category_tabs.addTab(f"全部（{len(self.base)}）")
            self.category_tabs.setTabData(0, None)
            for value, label in families:
                if value == "unknown" and not counts.get(value):
                    continue
                index = self.category_tabs.addTab(f"{label}（{counts.get(value, 0)}）")
                self.category_tabs.setTabData(index, value)
            self.category_tabs.setCurrentIndex(0)
            self.stage_filter.setCurrentIndex(0)
        self.category_tabs.blockSignals(False)
        self.stage_filter.setVisible(bool(stages) and not grouped)
        self.header_sort = None
        self.filter_rows()

    def _sort_changed(self):
        self.header_sort = None
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.filter_rows()

    def filter_rows(self, *_):
        category, kinds, _, caption = self.category()
        tokens = self.search.text().casefold().split()
        status = self.status.currentData()
        stage = self.stage_filter.currentData() if not self.stage_filter.isHidden() else None
        category_filter = self.category_tabs.tabData(self.category_tabs.currentIndex()) if self.category_tabs.count() else None
        def matches(row):
            if self.controller_filter.currentData() and row.get("controller_model","unknown")!=self.controller_filter.currentData():return False
            if category_filter is not None and category_key(row) != category_filter and category_filter not in self._analysis_facets(row):
                return False
            if self.quick_filter is not None and not self.quick_filter(row):
                return False
            if stage is not None and row.get("locator_stage", row["stage"]) != stage:
                return False
            if status is not None:
                key, expected = status.split(":", 1)
                actual = row["status"] if key == "status" else row["spe"]["metadata_status"]
                if actual != expected:
                    return False
            return all(token in row["search_text"] for token in tokens)

        rows = [row for row in self.base if matches(row)]
        if self.header_sort:
            field, order = self.header_sort
            descending = order == Qt.SortOrder.DescendingOrder
            if field in {"title", "time", "acquired", "generated"}:
                mode = {"title": ("title", "title_desc"), "time": ("earliest", "recent"),
                        "acquired": ("earliest", "recent"), "generated": ("earliest", "recent")}[field][descending]
                order_rows(rows, mode)
            else:
                rows.sort(key=lambda row: int(row.get("entries") or 0) if field == "entries" else
                          natural(row.get(field) or ""), reverse=descending)
        else:
            order_rows(rows, self.sort.currentData() or "title")
        columns = {
            ("spectrum",): ("title", "experiment", "controller_text","acquired", "state", "metadata"),
            ("workbook",): ("title", "stage_text", "entries", "source", "generated"),
        }.get(kinds)
        if columns is None:
            if kinds and all(kind in {"processing", "peak", "step", "task", "branch"} for kind in kinds):
                columns = ("title", "stage_text", "experiment", "context", "state", "generated")
            else:
                columns = ("title", "stage_text", "experiment", "state", "time") if self.selection_mode else ("title", "kind_text", "experiment", "state", "time")
        if "controller_text" not in columns:
            columns = (*columns,"controller_text")
        if kinds and "spectrum" not in kinds:
            columns = tuple("generated" if field == "time" else field for field in columns)
        current = self.tree.currentItem()
        path = []
        while current is not None:
            path.append(current.text(0))
            current = current.parent()
        breadcrumb = " › ".join(["项目数据", *reversed(path or [caption])])
        if category == "experiment" and not self.base:
            breadcrumb += "  ·  可新建实验类型或导入 SPE"
        self.path.setText(f"{breadcrumb}  ·  {len(rows)} 项" if rows else f"{breadcrumb}  ·  无匹配记录")
        self.visible_ids = {row["id"] for row in rows}
        if category == "all-spe":
            grouped = {}
            for row in rows:
                grouped.setdefault(row["spe"]["experiment_type_id"], []).append(row)
            groups = list(grouped.values())
            if self.sort.currentData() in {"title", "title_desc", "category", "category_desc"}:
                groups.sort(key=lambda group: natural(group[0]["experiment"]), reverse=self.sort.currentData() == "title_desc")
            rows = [row for group in groups for row in [
                {"id": None, "heading": True, "title": f"{group[0]['experiment']} · {len(group)} 条"},
                *({**record, "indented": True} for record in group),
            ]]
        self._syncing = True
        try:
            changed_columns = self.model.columns != columns
            self.model.replace(rows, columns)
            if changed_columns:
                for column, width in enumerate((47, 240, 125, 125, 120, 130, 130)):
                    if column < self.model.columnCount():
                        self.table.setColumnWidth(column, max(width, 325) if column == 1 else max(width, 175) if column == 2 else width)
            self._sync_rows()
        finally:
            self._syncing = False
        self._update_actions()

    def _sync_rows(self):
        model = self.table.selectionModel()
        ranges = QItemSelection()
        start = None
        for i in range(len(self.model.rows) + 1):
            if i < len(self.model.rows) and self.model.rows[i]["id"] in self.selected:
                if start is None:
                    start = i
            elif start is not None:
                ranges.select(self.model.index(start, 0), self.model.index(i - 1, self.model.columnCount() - 1))
                start = None
        model.select(ranges, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if self.model.rows:
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(len(self.model.rows)-1, 0),
                                        [Qt.ItemDataRole.CheckStateRole])

    def _selection_changed(self, added, removed):
        if self._syncing:
            return
        # Qt owns the visible selection. Keep remembered IDs only outside
        # this view, then replace the current view's IDs from selected rows.
        visible_selection = {self.model.rows[index.row()]["id"]
                             for index in self.table.selectionModel().selectedRows()
                             if not self.model.rows[index.row()].get("heading")}
        self.selected.difference_update(self.visible_ids)
        self.selected.update(visible_selection)
        if self.model.rows:
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(len(self.model.rows)-1, 0),
                                        [Qt.ItemDataRole.CheckStateRole])
        self._update_actions()

    def select_ids(self, ids):
        self.selected = set(ids) & self.objects.keys()
        self._syncing = True
        try:
            self._sync_rows()
        finally:
            self._syncing = False
        self._update_actions()

    def toggle_row(self, i):
        if not self.model.rows[i].get("heading"):
            self.select_ids(self.selected ^ {self.model.rows[i]["id"]})

    def batch(self, mode):
        if self.search_timer.isActive():
            self.search_timer.stop()
            self.filter_rows()
        if mode == "clear":
            self.select_ids(())
            return
        visible = self.visible_ids
        if mode == "all":
            result = self.selected | visible
        elif mode == "invert":
            result = self.selected ^ visible
        elif mode == "experiment":
            experiment = self.category()[2]
            result = self.selected | {row["id"] for row in self.base
                                      if experiment and row["kind"] == "spectrum" and row["spe"]["experiment_type_id"] == experiment}
        else:
            matches = {row["id"] for row in self.model.rows if row.get("kind") == "spectrum" and
                       (self._usable(row) if mode == "usable" else row["spe"]["conflict_count"] == 0)}
            result = self.selected - visible | matches
        self.select_ids(result)

    def selection(self):
        return [self.objects[key] for key in sorted(self.selected, key=self.order.__getitem__)]

    @staticmethod
    def _usable(row):
        return row["kind"] == "spectrum" and row["status"] == "available" and row["spe"]["raw_status"] == "available"

    def compatibility(self, rows=None):
        rows = self.selection() if rows is None else rows
        kinds = {row["kind"] for row in rows}
        single = len(rows) == 1
        first = rows[0] if single else {}
        usable = bool(rows) and all(self._usable(row) for row in rows)
        next_action = ((kinds == {"spectrum"} and usable) or
                       (len(kinds) == 1 and kinds <= {"peak", "chi2"}) or
                       (single and first["kind"] in NEXT - {"spectrum", "peak", "chi2"}))
        return {
            "process": (usable, "请选择一项或多项可用原始 SPE。"),
            "remove": (bool(rows) and all(self._usable(r) if r["kind"]=="spectrum" else r["kind"] in {"workbook","processing","peak","ellipse","qwp","chi2","fit","plot"} and r["status"] not in {"missing","modified","user_removed","pending_removal","running"} for r in rows), "容器不能整体回收；数据须可用且未在运行任务中。"),
            "windows": (usable,"仅可将可用原始 SPE 移入 Windows 回收站；非 SPE 只支持项目逻辑回收。"),
            "plot": (bool(rows) and kinds <= PLOTTABLE and
                     all(row["status"] not in {"missing", "modified", "user_removed", "pending_removal"} for row in rows),
                     "选择中包含无法绘图或文件不可用的数据。"),
            "next": (next_action, "请选同类可用数据；任务分支或拟合初值需单选。"),
            "open": (single and first["kind"] in OPEN, "请单选可打开的数据。"),
            "folder": (single and bool(first["path"]), "请选择一个具有文件位置的对象。"),
            "restore": (single and kinds == {"spectrum"} and first["status"] in
                        {"user_removed", "missing", "modified", "pending_removal"}, "请选择可恢复的原始 SPE。"),
            "missing": (single and kinds == {"spectrum"} and first["status"] == "pending_removal", "请选择待确认的原始 SPE。"),
            "workbook": (single and kinds == {"workbook"} and first["status"] == "available", "请选择一个可用工作簿。"),
            "tag": (single and first["kind"] in ANNOTATED, "此操作需要单选支持标记的数据。"),
        }

    def _update_actions(self):
        rows = self.selection()
        kinds = Counter(row["kind_text"] for row in rows)
        composition = " · ".join(f"{kind} {n}" for kind, n in sorted(kinds.items()))
        hidden_count = len(self.selected - self.visible_ids)
        experiments = {identifier for row in rows for identifier in row["experiment_ids"]}
        count = (f"已勾选 {len(rows)} 条光谱" if kinds and all(row["kind"] == "spectrum" for row in rows)
                 else f"已勾选 {len(rows)} 项")
        self.summary.setText(count + (f" · 来自 {len(experiments)} 个实验类型" if experiments else "")
                             + (f" · {composition}" if composition else "")
                             + (f" · {hidden_count} 项不在当前视图" if hidden_count else ""))
        allowed = self.compatibility(rows)
        for widget, key in ((self.process, "process"), (self.plot, "plot"), (self.remove, "remove"),
                            (self.excel_use, "workbook")):
            enabled, reason = allowed[key]
            widget.setEnabled(enabled)
            widget.setToolTip("" if enabled else reason)
        self.full_detail.setEnabled(len(rows) == 1 and rows[0]["kind"] == "spectrum")
        self.detail_menu.setEnabled(len(rows) == 1)
        self.context_menu.clear()
        if self.category()[1] in (("spectrum",), ("experiment",)) or self.category()[2]:
            self.context_menu.addAction("新建实验类型…", self.owner._add_experiment)
            if self.category()[1] == ("spectrum",):
                recurse = self.context_menu.addAction("导入文件夹时包含子文件夹")
                recurse.setCheckable(True)
                recurse.setChecked(self.include_subfolders)
                recurse.toggled.connect(lambda checked: setattr(self, "include_subfolders", checked))
                self.context_menu.addAction("完整文件校验", self.owner._full_check)
            if self.experiment_key():
                self.context_menu.addAction("归档 / 恢复实验类型…", self.owner._archive)
                self.context_menu.addAction("重新关联实验目录…", self.owner._rebind)
        self.selection_updated.emit()
        if self.right.isHidden():
            return
        if len(rows) == 1:
            self._show_detail(rows[0])
        elif rows:
            states = Counter(row["state"] or "未标注" for row in rows)
            lines = [self.summary.text(), "", "状态分布", *(f"{state}  {n}" for state, n in sorted(states.items())), ""]
            for action, caption in (("plot", "加入绘图"), ("next", "用于后续分析"), ("process", "处理所选")):
                enabled, reason = allowed[action]
                lines.append(f"{caption} · " + ("可用" if enabled else reason))
            self.detail.setPlainText("\n".join(lines))
        else:
            self.detail.setPlainText("选择一项查看详情，或选择多项查看汇总。")

    def _show_detail(self, row):
        if "workbook_id" in row:
            self.detail.setPlainText(f"{row['title']}\nExcel 导入光谱 · {row['stage_text']}\n关联实验类型：{row['experiment']}\n{row['source']}")
            return
        try:
            details, meta = self.owner.data.catalog.details(row["id"])
        except (OSError, ValueError, ProjectError) as exc:
            self.detail.setPlainText(str(exc))
            return
        fields = [("名称", row.get("listed_name", row["title"])), ("类别", row["kind_text"]), ("关联实验类型", row["experiment"]),
                  ("时间", row["time"]), ("状态", row["state"]), ("位置", details.get("path")),
                  ("来源", details.get("source_path")), ("任务 / 分支", row["context"])]
        if row["kind"] == "spectrum":
            resolved = meta["metadata"]["resolved"]
            fields.extend([("元数据", row["metadata"])])
            fields.extend((caption, resolved.get(key)) for caption, key in (
                ("曝光时间（秒）", "exposure_seconds"), ("保存帧数", "frame_count"),
                ("每帧曝光次数", "exposures_per_frame"), ("有效组合方式", "frame_combination"),
                ("NIR Laser Line（nm）", "nir_wavelength_nm"), ("偏振", "polarization"),
                ("目标角度（°）", "target_angle_deg"), ("实际角度（°）", "actual_angle_deg"),
            ))
            for issue in meta["conflicts"]:
                values = " · ".join(f"{label} {issue[key]}" for label, key in (
                    ("SPE", "spe_value"), ("JSON", "json_value"),
                    ("manifest", "manifest_value"), ("文件名", "filename_value"),
                ) if issue.get(key) not in (None, ""))
                fields.append(("冲突", f"{issue['field']}  {values}".strip()))
        if row["kind"] == "workbook":
            fields.extend([("工作簿类型", row["stage_text"]), ("条目数", row["entries"])])
        if row["kind"] in {"ellipse", "qwp", "chi2", "fit"}:
            fields.append(("关联输入", len(meta.get("inputs", ()))))
        if row["kind"] in {"processing", "peak", "ellipse", "qwp", "chi2", "fit", "plot"}:
            sources, _ = self.owner.data.catalog.relations(row["id"], "up")
            fields.extend(("输入来源", f"{RELATIONS.get(item['role'], item['role'])} · {item['title']}")
                          for item in sources if item["role"] not in {"output", "raw"})
        fields.append(("标签", "、".join(meta.get("标签") or [])))
        lines = [f"{caption}  {value}" for caption, value in fields if value not in (None, "")]
        notes = note_lines(meta)
        if notes:
            lines.extend(("", "备注", *notes))
        self.detail.setPlainText("\n".join(lines))

    def _add_note(self):
        from PySide6.QtWidgets import QInputDialog

        rows = self.selection()
        if len(rows) != 1 or rows[0]["kind"] != "spectrum":
            return
        identifier = rows[0]["id"]
        text, accepted = QInputDialog.getMultiLineText(self, "添加备注", "备注内容")
        if accepted and text.strip():
            catalog = self.owner.data.catalog
            tags, _ = catalog.annotations(identifier)
            catalog.annotate(identifier, tags, text.strip())
            self._update_actions()

    def _focus_detail(self, row):
        self.select_ids({row["id"]})
        self.toggle_details.setChecked(True)

    def _show_detail_tab(self, index):
        rows = self.selection()
        if len(rows) == 1:
            self._related(rows[0], tab=index)

    def _related(self, row, *, tab=0):
        catalog = self.owner.catalog_workspace
        self.owner.restore_view("search")
        catalog.tabs.setCurrentIndex(tab)
        catalog.show_item(row)

    def dispatch(self, action):
        rows = self.selection()
        if self.compatibility(rows)[action][0]:
            self.owner.catalog_action(action, rows)

    def _open_index(self, index):
        if not index.isValid() or index.column() == 0:
            return
        row = self.model.rows[index.row()]
        if row.get("heading"):
            return
        if self.selection_mode:
            self._show_detail(row)
            return
        if row["kind"] != "spectrum" and self.compatibility([row])["open"][0]:
            self.owner.catalog_action("open", [row])
        elif row["kind"] == "spectrum":
            self._focus_detail(row)
        else:
            self._related(row)

    def open_current(self):
        index = self.table.currentIndex()
        if index.isValid():
            self._open_index(index.siblingAtColumn(1))

    def _right_click(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        row = self.model.rows[index.row()]
        if row.get("heading"):
            return
        if self.selection_mode:
            menu = QMenu(self)
            caption = "从选择篮移除" if row["id"] in self.selected else "加入选择篮"
            menu.addAction(caption, lambda: self.toggle_row(index.row()))
            menu.addAction("查看详情", lambda: self._show_detail(row))
            menu.exec(self.table.viewport().mapToGlobal(position))
            menu.deleteLater()
            return
        if row["id"] not in self.selected:
            self.select_ids({row["id"]})
        self.table.selectionModel().setCurrentIndex(index.siblingAtColumn(1), QItemSelectionModel.SelectionFlag.NoUpdate)
        menu = QMenu(self)
        self._populate_actions(menu, row)
        menu.exec(self.table.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _populate_actions(self, menu, clicked=None):
        menu.clear()
        rows = self.selection()
        row = clicked or (rows[0] if len(rows) == 1 else None)
        allowed = self.compatibility(rows)
        if row:
            if row["kind"] == "workbook":
                menu.addAction("重新识别数据类型…",lambda:self.owner.reidentify(row))
                menu.addAction("设置 Excel 光谱所属实验类型…", lambda: self.owner.assign_workbook(row))
            menu.addAction("查看详情 / 打开", lambda: self._open_object(row))
            menu.addAction("查看关联数据及操作历史", lambda: self._related(row, tab=1))
            if row["path"]:
                menu.addAction("打开所在目录", lambda: self.owner.catalog_action("folder", [row]))
            if row["kind"] == "spectrum" and len(rows) == 1:
                menu.addAction("添加备注…", self._add_note)
            if row["kind"] in ANNOTATED:
                def annotate():
                    catalog = self.owner.catalog_workspace
                    catalog.show_item(row)
                    catalog.annotate()
                    self.owner.reload()
                menu.addAction("标签与备注…", annotate)
        for key, caption, callback in (
            ("process", "处理所选", self.owner._send_spe), ("plot", "加入绘图", lambda: self.dispatch("plot")),
            ("process", "批量导出所选 SPE…", self.owner.export_selected_spe),
            ("next", "用于后续分析", lambda: self.dispatch("next")),
            ("workbook", "使用所选工作簿", self.owner._send_workbook),
            ("remove", "移入项目回收站", self.owner._remove),
            ("windows", "移入 Windows 回收站", lambda: self.owner._remove(windows=True)),
            ("restore", "恢复 SPE…", self.owner._restore),
            ("missing", "确认移除原因…", self.owner._resolve_missing),
        ):
            action = menu.addAction(caption, callback)
            action.setEnabled(allowed[key][0])
            action.setToolTip("" if allowed[key][0] else allowed[key][1])
        menu.setToolTipsVisible(True)

    def _open_object(self, row):
        if row["kind"] == "spectrum":
            self._focus_detail(row)
        elif row["kind"] != "spectrum" and self.compatibility([row])["open"][0]:
            self.owner.catalog_action("open", [row])
        else:
            self._related(row)
