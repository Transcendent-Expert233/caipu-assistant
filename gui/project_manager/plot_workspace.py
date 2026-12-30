"""Project plot workspace with pinned data, layer editing and independent exports."""

from copy import deepcopy
from weakref import WeakKeyDictionary
from pathlib import Path

from gui.widgets.plot_canvas import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QEvent, QSize, QUrl, Qt, QTimer
from PySide6.QtGui import QDesktopServices, QColor, QIcon, QPainter, QPen, QPixmap, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QProgressBar, QSizePolicy, QSplitter, QScrollArea, QDialog, QColorDialog, QLineEdit, QDoubleSpinBox, QFormLayout,
    QTableWidgetItem, QVBoxLayout, QWidget, QTabWidget, QBoxLayout, QHeaderView,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.project_exports import export_parent
from application.project_plot_exports import export_plot, export_selection
from application.project_plots import default_spec, layer_for, paint_series, normalize_plot_spec, offset_allowed
from application.project_service import ProjectService
from gui.spectrum_analysis.common_widgets import create_or_separator
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks, start_analysis_task
from gui.widgets.action_icons import decorate
from gui.widgets.button_styles import style_workflow_export_button
from gui.widgets.file_dialogs import get_existing_directory, get_open_file_names
from gui.widgets.matplotlib_toolbar import SvgPreferredNavigationToolbar
from gui.widgets.message_boxes import ask_yes_no
from infrastructure.project.files import ProjectError
from processing.plot_render import IMAGE_FORMATS, auto_bounds, render_figure
from .catalog_workspace import PLOT_KINDS, pick_named, select_catalog_sources
from .data_workspace import button, set_row, table
from .plot_dialogs import LayerDialog, PlotSettingsDialog, select_series
from .plot_batch_controls import BatchPlotControls
from .widgets import heading
from .plot_plan_caption import PlotPlanCaption


def _load_groups(root, references, progress=None):
    groups, failures = [], []
    with ProjectService.open_active(root) as data:
        for index, ref in enumerate(references, 1):
            name = ref.get("title") or Path(ref.get("path", "")).name
            if progress:
                progress(index-1, len(references), name)
            try:
                if ref["kind"] == "external":
                    group = data.plots.external(ref["path"])
                else:
                    group = data.plots.datasets({key: value for key, value in ref.items() if key != "title"})
                if not group:
                    raise ProjectError("该结果没有可绘制的有效字段。")
                groups.append(group)
            except (ValueError, ProjectError, OSError, ImportError) as exc:
                failures.append(f"{name or ref.get('id')} · {exc}")
    return groups, failures


def _preview_scan_books(root, paths, progress):
    from processing.polarization_analysis import load_peak_results_excel
    from infrastructure.project.files import sha256_file
    previews = []
    for i, value in enumerate(paths):
        path = Path(value)
        def tick():
            progress(i, len(paths), f"核对寻峰 Excel：{path.name}")
        tick()
        digest = sha256_file(path)
        records = load_peak_results_excel(path, checkpoint=tick)
        if not records:
            raise ProjectError(f"{path.name} 没有可用寻峰数据。")
        tick()
        if sha256_file(path) != digest:
            raise ProjectError(f"{path.name} 在预检时已变化，请重新选择。")
        previews.append((value, digest, len(records)))
    progress(len(paths), len(paths), "Excel 预检完成")
    return previews


def _register_scan_books(root, approvals, progress):
    records, seen, errors = [], set(), []
    with ProjectService.open_active(root) as data:
        for i, (path, approval) in enumerate(approvals):
            def tick():
                progress(i, len(approvals), f"载入寻峰 Excel：{Path(path).name}")
            tick()
            try:
                identifier = data.analysis.register_workbook(path, "peak", expected_sha256=approval["sha256"],
                                                             checkpoint=tick)
                if identifier in seen:
                    continue
                # Approval explicitly commits project intake. A subsequent cancel
                # discards only the pending plot, never the registered workbook.
                data.analysis.apply_workbook_affiliations(identifier, approval)
                tick()
                records.extend(data.analysis.workbook_records(identifier, "peak", checkpoint=tick))
                seen.add(identifier)
            except (ValueError, OSError, ProjectError, ImportError) as exc:
                errors.append(f"{Path(path).name}：{exc}")
    progress(len(approvals), len(approvals), "寻峰 Excel 载入完成")
    return records, errors


def _read_plan(root, identifier, progress=None):
    with ProjectService.open_active(root) as data:
        name, spec = data.plots.plans.load(identifier)
        datasets, errors = data.plots.resolve(spec)
        return name, spec, datasets, errors


def _save_plan(root, identifier, name, spec, progress=None):
    with ProjectService.open_active(root) as data:
        cache = {}
        for layer in spec["layers"]:
            reference = layer["source"]
            if reference["kind"] == "external":
                path = reference["path"]
                if path not in cache:
                    cache[path] = data.plots.register_external(reference)
                layer["source"] = {**cache[path], "series": reference["series"]}
        return data.plots.save(name, spec, identifier), spec


def _export(root, spec, datasets, kind, mode, parent, image_format, plan, data_scope, progress=None):
    with ProjectService.open_active(root) as data:
        if progress:
            progress(0, 1, "写入绘图文件…")
        return export_plot(data, spec, datasets, kind, mode, parent, image_format=image_format, plan_id=plan, data_scope=data_scope)


class PlotAlternativeActions(QWidget):
    """Keep the shared OR separator between both alternatives at any width."""

    def __init__(self, first, second):
        super().__init__()
        self.first, self.second = first, second
        self.separator = create_or_separator()
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.addWidget(first)
        self.row.addWidget(self.separator, 0, Qt.AlignmentFlag.AlignCenter)
        self.row.addWidget(second)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        required = self.first.sizeHint().width() + self.second.sizeHint().width() + self.separator.width() + self.row.spacing()*2
        direction = QBoxLayout.Direction.LeftToRight if event.size().width() >= required else QBoxLayout.Direction.TopToBottom
        if direction != self.row.direction():
            self.row.setDirection(direction)
            alignment = Qt.AlignmentFlag.AlignHCenter if direction == QBoxLayout.Direction.TopToBottom else Qt.AlignmentFlag.AlignVCenter
            self.row.setAlignment(self.first, alignment)
            self.row.setAlignment(self.second, alignment)
            self.updateGeometry()
        super().resizeEvent(event)


class _RangeToolbar(SvgPreferredNavigationToolbar):
    """Only a horizontal navigation gesture follows automatic Y; never change a saved plan."""
    def __init__(self, canvas, workspace, **kwargs):
        self.workspace = workspace
        super().__init__(canvas, workspace, **kwargs)

    def press_zoom(self, event):
        super().press_zoom(event)
        self._gesture_view = self.workspace._view()

    def press_pan(self, event):
        super().press_pan(event)
        self._gesture_view = self.workspace._view()

    def push_current(self):
        before = getattr(self, "_gesture_view", ())
        self._gesture_view = ()
        ws = self.workspace
        if before and ws.kind != "polar" and len(before) == len(ws.figure.axes):
            after = ws._view()
            if before[0][0] != after[0][0] and all(a[1] == b[1] for a,b in zip(before, after)):
                settings = deepcopy(ws.spec["settings"])
                settings["axes"]["x"]["limits"] = sorted(after[0][0])
                bounds, empty = auto_bounds(settings, ws._range_series)
                for ax, side in zip(ws.figure.axes, ("left","right")):
                    opt = settings["axes"][side]
                    if opt["limits"] is None and side not in empty and not _dense_range(opt, bounds[side], settings):
                        ax.set_ylim(bounds[side][::-1] if opt["reverse"] else bounds[side])
                ws.canvas.draw_idle()
        super().push_current()


def _dense_range(opt, bounds, settings):
    steps = (opt.get("major"), opt.get("minor") if settings["minor_ticks"] else None)
    return opt.get("scale") == "linear" and any(d and abs(bounds[1]-bounds[0])/d > 750 for d in steps)


def editor_for_spec(spec):
    kind = normalize_plot_spec(deepcopy(spec))["settings"]["kind"]
    return "position" if kind == "cartesian" and spec.get("workspace") == "position" else kind


class ProjectPlotWorkspace(BatchPlotControls, QWidget):
    def _new_spec(self):
        spec=default_spec(kind=self.kind)
        if self.workspace_kind=="position":spec["workspace"]="position"
        return spec

    def __init__(self, data, other_busy, kind="cartesian"):
        super().__init__()
        self.data = data
        self.root_path = data.context.root
        self.other_busy = other_busy
        self.workspace_kind = kind
        self.kind = kind = "cartesian" if kind=="position" else kind
        self.spec = self._new_spec()
        self.datasets = []
        self.plan = None
        self.name = ""
        self.dirty = False
        self._painting = False
        self._undo = []
        self._redo = []
        self._saved_spec = deepcopy(self.spec)
        self._last_state = (deepcopy(self.spec), (), ())
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.name_label = PlotPlanCaption()
        outer = QVBoxLayout(self)
        self.page_heading = heading({"cartesian":"直角坐标绘图","polar":"极坐标绘图","position":"位移扫描绘图"}[self.workspace_kind])
        outer.addWidget(self.page_heading)

        self.commands = QWidget()
        tools = QVBoxLayout(self.commands)
        tools.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        for name, action in (("新建绘图方案", self.new_plan), ("打开绘图方案", self.choose_plan), ("删除绘图方案", self.delete_plan)):
            widget = button(name, action)
            row.addWidget(widget)
        row.addWidget(self.name_label, 1)
        tools.addLayout(row)
        outer.addWidget(self.commands)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(self.splitter, 1)
        controls = QWidget()
        column = QVBoxLayout(controls)
        column.setContentsMargins(8, 8, 8, 8)
        column.addWidget(heading("绘图设置"))
        self.coordinate = QComboBox()
        self.coordinate.addItem("二维直角坐标", "cartesian")
        self.coordinate.addItem("极坐标", "polar")
        self.coordinate.currentIndexChanged.connect(self.change_coordinate)
        self.coordinate.hide()
        from gui.widgets.ui_layouts import add_left_aligned_action_row, wrap_action_row
        row = add_left_aligned_action_row(column, [button("绘图样式", self.template_actions), button("图形设置", self.settings), button("图例", self.legend_settings)])
        if row is not None:
            wrap_action_row(column,row)
        self._global_field_control(column)
        self.normalization = QComboBox()
        for key, title in (("none", "不归一化"), ("global", "全局归一化"), ("individual", "各曲线独立归一化")):
            self.normalization.addItem(title, key)
        self.normalization.setToolTip("按参与显示的曲线最大值归一化，只改变绘图显示数值。")
        if kind == "polar":
            column.addWidget(self.normalization)
            self.normalization.currentIndexChanged.connect(self.change_normalization)
        else:
            self.normalization.hide()
        column.addWidget(heading("图层管理"))
        # Keep rows in view before the longer import/edit controls in both editors.
        self._layers_position = column.count()
        if self.workspace_kind in {"polar", "position"}:
            self._build_scan_actions(column)
        else:
            self.add_button = button("添加项目数据", self.choose_sources, primary=True)
            self.external_button = button("添加外部 Excel 数据", self.add_excel, primary=True)
            self.external_button.setAccessibleName("添加外部 Excel 数据")
            self.external_button.setToolTip("添加外部 Excel 数据")
            column.addWidget(PlotAlternativeActions(self.add_button, self.external_button))
        if self.workspace_kind != "position":
            decorate(self.add_button, "add_layer")
        from gui.widgets.ui_layouts import wrap_action_row
        self.layers = table(["显示", "样式", "图层名称", "坐标字段", "轴"])
        self.layers.setWordWrap(False)
        self.layers.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.layers.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.layers.setIconSize(QSize(74,20))
        self.layers.setMinimumHeight(115)
        self.layers.setMaximumHeight(176)
        for index, width in enumerate((52, 86, 180, 168, 50)):
            self.layers.setColumnWidth(index, width)
        self.layers.itemChanged.connect(self.visibility_changed)
        self.layers.cellDoubleClicked.connect(lambda *_: self.edit_layer())
        row = QHBoxLayout()
        self.layer_actions = []
        for name, action in (("编辑", self.edit_layer), ("更换来源", self.replace_source), ("复制", self.copy_layer),
                             ("上移", lambda: self.move(-1)), ("下移", lambda: self.move(1)), ("移除图层", self.remove)):
            widget = button(name, action)
            self.layer_actions.append(widget)
            row.addWidget(widget)
        row.addStretch(1)
        column.addLayout(row)
        wrap_action_row(column, row)
        self._controls_column = column
        column.insertWidget(self._layers_position, self.layers, 1)
        self.selection_controls = [
            button("全选图层", self.layers.selectAll),
            button("取消选择", self.layers.clearSelection),
            button("显示所选", lambda: self.change_layer_property("visible", True)),
            button("隐藏所选", lambda: self.change_layer_property("visible", False)),
        ]
        row = add_left_aligned_action_row(column, self.selection_controls)
        if row is not None:
            wrap_action_row(column, row)
        self.layers.itemSelectionChanged.connect(self._update_layer_actions)
        self.view_data = button("查看图层数据", self.show_layer_data)
        column.addWidget(self.view_data)
        column.addWidget(heading("所选图层属性"))
        self.quick = QWidget()
        quick = QFormLayout(self.quick)
        quick.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        quick.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._selected_field_controls(quick)
        self.quick_label = QLineEdit()
        self.quick_color = button("选择颜色", self.choose_layer_color)
        self.quick_line = QComboBox()
        for key, title in (("-", "实线"), ("--", "虚线"), ("-.", "点划线"), (":", "点线")):
            self.quick_line.addItem(title, key)
        self.quick_width = QDoubleSpinBox()
        self.quick_width.setRange(0, 40)
        self.quick_width.setSpecialValueText("多个值")
        self.quick_width.setSingleStep(.1)
        self.quick_marker = QComboBox()
        from gui.project_manager.plot_dialogs import MARKER_OPTIONS, MODE_OPTIONS
        for marker, caption in MARKER_OPTIONS:
            self.quick_marker.addItem(caption, marker)
        self.quick_mode = QComboBox()
        for key, caption in MODE_OPTIONS:
            if kind != "polar" or key in {"line", "points", "both"}:
                self.quick_mode.addItem(caption, key)
        self.quick_marker_size = QDoubleSpinBox()
        self.quick_marker_size.setRange(0, 60)
        self.quick_marker_size.setSpecialValueText("多个值")
        self.quick_side = QComboBox()
        self.quick_side.addItem("左 Y 轴", "left")
        self.quick_side.addItem("右 Y 轴", "right")
        for title, widget in (("图例名称", self.quick_label), ("绘制方式", self.quick_mode), ("颜色", self.quick_color), ("线型", self.quick_line), ("线宽", self.quick_width), ("数据点形状", self.quick_marker), ("数据点大小（pt）", self.quick_marker_size), ("坐标轴", self.quick_side)):
            quick.addRow(title, widget)
        self.quick_mode.currentIndexChanged.connect(lambda: self.change_layer_property("mode", self.quick_mode.currentData()))
        self.quick_label.editingFinished.connect(lambda: self.change_layer_property("label", self.quick_label.text()))
        self.quick_line.currentIndexChanged.connect(lambda: self.change_layer_property("line", self.quick_line.currentData()))
        self.quick_width.editingFinished.connect(lambda: self.change_layer_property("width", self.quick_width.value()) if self.quick_width.value() > 0 else None)
        self.quick_marker.currentIndexChanged.connect(lambda: self.change_layer_property("marker", self.quick_marker.currentData()))
        self.quick_marker_size.editingFinished.connect(lambda: self.change_layer_property("marker_size", self.quick_marker_size.value()) if self.quick_marker_size.value() > 0 else None)
        self.quick_side.currentIndexChanged.connect(lambda: self.change_layer_property("side", self.quick_side.currentData()))
        self.offset_label = QLabel()
        self.offset_label.setWordWrap(True)
        quick.addRow("垂直偏移", self.offset_label)
        column.addWidget(self.quick)
        if kind == "polar":
            quick.setRowVisible(self.quick_side, False)
            quick.setRowVisible(self.offset_label, False)
        self.offset_buttons = [button("设置偏移", self.set_offset), button("等距堆叠", self.stack_offsets), button("重置偏移", self.reset_offsets)]
        row = add_left_aligned_action_row(column, self.offset_buttons)
        if row is not None:
            wrap_action_row(column,row)
        if kind == "polar":
            for control in self.offset_buttons:
                control.hide()
            self.layers.setColumnHidden(4, True)
        column.addWidget(heading("辅助线与标注"))
        column.addWidget(button("管理辅助线与标注", self.edit_annotations))
        column.addWidget(button("在图中定位标注", self.pick_annotation))
        self._annotation_pick = None
        self.left_panel = QScrollArea()
        self.left_panel.setWidgetResizable(True)
        # Long field names remain available in the combo popup and tooltip;
        # they must not expand the whole scroll area horizontally.
        for combo in controls.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.left_panel.setWidget(controls)
        self._left_viewport = self.left_panel.viewport()
        self._left_viewport.installEventFilter(self)
        self._adapt_panel_buttons(self._left_viewport.width())
        self._layer_viewport = self.layers.viewport()
        self._layer_viewport.installEventFilter(self)
        self.splitter.addWidget(self.left_panel)
        self.panel_width = 360
        preview = QWidget()
        right = QVBoxLayout(preview)
        self.figure = Figure(figsize=(8.2, 5.2), dpi=120)
        self.canvas = FigureCanvasQTAgg(self.figure, fit_plot_legend=True)
        self.canvas.mpl_connect("button_press_event", self.annotation_clicked)
        self.canvas.mpl_connect("key_press_event", self.annotation_key)
        self.canvas.setMinimumSize(390, 275)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.toolbar = _RangeToolbar(self.canvas, self, coordinates=True)
        self.toolbar.setIconSize(QSize(24, 24))
        self.toolbar.setMinimumHeight(44)
        action = self.toolbar._actions["edit_parameters"]
        action.triggered.disconnect()
        action.setText("图表编辑")
        action.triggered.connect(self.settings)
        chart_tools = QHBoxLayout()
        self.panel_toggle = button("← 收起图层面板", self.toggle_panel)
        self.panel_toggle.setToolTip("展开或收起图层与常用属性面板，保留当前选择。")
        chart_tools.addWidget(self.panel_toggle)
        chart_tools.addWidget(self.toolbar, 1)
        self.undo_button = button("撤销", self.undo)
        self.redo_button = button("重做", self.redo)
        self.undo_button.setToolTip("撤销当前绘图工作区的上一次修改（Ctrl+Z）")
        self.redo_button.setToolTip("重做当前绘图工作区已撤销的修改（Ctrl+Y）")
        chart_tools.addWidget(self.undo_button)
        chart_tools.addWidget(self.redo_button)
        for sequence, action in (("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+Shift+Z", self.redo)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
        right.addLayout(chart_tools)
        ranges = QHBoxLayout()
        self.fit_buttons = {}
        for mode, label in ((("r", "自动适应径向范围"),) if self.kind == "polar" else
                            (("y", "自动适应纵坐标"), ("all", "自动适应全部坐标"))):
            action = button(label, lambda checked=False, k=mode: self.fit_ranges(k))
            self.fit_buttons[mode] = action
            ranges.addWidget(action)
        ranges.addStretch(1)
        right.addLayout(ranges)
        right.addWidget(self.canvas, 1)
        self.splitter.addWidget(preview)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([360, 720])

        from gui.widgets.button_styles import style_primary_action_button
        save = button("保存绘图方案", self.save_plan, primary=True)
        style_primary_action_button(save)
        decorate(save, "save_result_light")
        self.export_toggle = button("导出设置…", self._toggle_export_panel)
        self.export_toggle.setCheckable(True)
        self.export_toggle.setAccessibleDescription("展开格式、图层范围和导出位置")
        self.export_toggle.hide()
        add_left_aligned_action_row(outer, [save, button("另存为新绘图方案", lambda: self.save_plan(as_new=True)), self.export_toggle])
        self.export_panel = QWidget()
        export_layout = QVBoxLayout(self.export_panel)
        export_layout.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.export_panel)
        formats = QHBoxLayout()
        self.export_options = {}
        for key, caption in (("image", "图片"), ("excel", "Excel 数据"),
                             ("python", "导出 Python 绘图代码（Matplotlib）")):
            option = QCheckBox(caption)
            self.export_options[key] = option
            formats.addWidget(option)
        self.export_options["image"].setChecked(True)
        self.image_format = QComboBox()
        for key in IMAGE_FORMATS:
            self.image_format.addItem(key.upper(), key)
        self.export_options["image"].toggled.connect(self.image_format.setEnabled)
        formats.insertWidget(1, self.image_format)
        formats.addStretch()
        export_layout.addLayout(formats)
        scope_row = QHBoxLayout()
        self.scope_summary = QLabel()
        self.scope_summary.setWordWrap(True)
        self.data_scope = QComboBox()
        self.data_scope.setAccessibleName("Excel / Python 导出图层范围")
        self.data_scope.addItem("仅可见图层", "visible")
        self.data_scope.addItem("全部图层（可还原方案）", "all")
        scope_row.addWidget(self.scope_summary, 1)
        scope_row.addWidget(self.data_scope)
        export_layout.addLayout(scope_row)
        self.data_scope.currentIndexChanged.connect(self._update_export_scope)
        for option in self.export_options.values():
            option.toggled.connect(self._update_export_scope)
        export = QHBoxLayout()
        for mode, caption in (("default", "保存并导出至默认文件夹"), ("custom", "保存并导出至指定位置")):
            export_button = button(caption, lambda checked=False, selected=mode: self.export(selected))
            style_workflow_export_button(export_button)
            decorate(export_button, "export_result_light")
            export.addWidget(export_button)
            if mode == "default":
                folder_button = button("打开默认导出目录", self.open_export_folder)
                decorate(folder_button, "open_folder")
                export.addWidget(folder_button)
        export.addStretch()
        export_layout.addLayout(export)
        outer.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)
        self.refresh()

    def _build_scan_actions(self, column):
        from gui.widgets import theme
        from gui.widgets.ui_layouts import ActionFlowLayout
        position = self.workspace_kind == "position"
        coordinate = "位移" if position else "角度"
        self.scan_groups = {}

        def actions(title, controls):
            panel = QWidget()
            theme.mark(panel, "caipuAccent", "teal")
            vbox = QVBoxLayout(panel)
            vbox.setContentsMargins(0, 0, 0, 0)
            vbox.setSpacing(4)
            header = heading(title, "section")
            vbox.addWidget(header)
            flow = ActionFlowLayout(spacing=6)
            for control in controls:
                flow.addWidget(control)
            vbox.addLayout(flow)
            column.addWidget(panel)
            self.scan_groups[title] = (header, tuple(controls))

        self.scan_import_button = button("导入项目寻峰结果",
            self.import_position_scan if position else self.import_scan, primary=True)
        self.scan_excel_button = button("导入寻峰 Excel",
            (lambda: self.import_scan_excel(on_records=self._apply_position_scan)) if position else self.import_scan_excel,
            primary=True)
        actions("导入" + coordinate + "扫描数据", (self.scan_import_button, self.scan_excel_button))
        if position:
            self.add_button, self.external_button = self.scan_import_button, self.scan_excel_button
        else:
            self.add_button = button("添加项目数据", self.choose_sources, auxiliary=True)
            self.external_button = button("添加外部 Excel 数据", self.add_excel, auxiliary=True)
            actions("添加其他绘图数据", (self.add_button, self.external_button))
        self.scan_edit_buttons = [
            button("编辑所选" + coordinate + "扫描", self.edit_scan, auxiliary=True),
            button("向所选扫描曲线添加数据", self.append_scan, auxiliary=True),
            button("合并所选扫描曲线", self.merge_scans, auxiliary=True),
        ]
        actions("扫描曲线编辑", self.scan_edit_buttons)
        # Some locks originate on another page. Re-check only while this
        # workspace is visible; action handlers still recheck synchronously.
        self.scan_action_timer = QTimer(self)
        self.scan_action_timer.setInterval(400)
        self.scan_action_timer.timeout.connect(self._refresh_scan_actions)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "scan_action_timer"):
            self._refresh_scan_actions()
            self.scan_action_timer.start()

    def hideEvent(self, event):
        if hasattr(self, "scan_action_timer"):
            self.scan_action_timer.stop()
        super().hideEvent(event)

    def _valid_scan_selection(self, rows):
        expected = "position" if self.workspace_kind == "position" else "angle"
        for i in rows:
            if i >= len(self.datasets) or self.datasets[i] is None:
                return False
            scan = self.spec["layers"][i]["source"].get("scan")
            if not scan or scan.get("kind", "angle") != expected:
                return False
        return bool(rows)

    def _refresh_scan_actions(self):
        if not hasattr(self, "scan_edit_buttons"):
            return
        if hasattr(self, "left_panel"):
            # Font fallback/DPI can change widths after the first polish.
            minimum = max(b.minimumSizeHint().width() for _, controls in self.scan_groups.values() for b in controls)
            panel = self.left_panel
            margins = panel.widget().layout().contentsMargins()
            panel.setMinimumWidth(minimum + margins.left() + margins.right()
                + panel.verticalScrollBar().sizeHint().width() + 2*panel.frameWidth())
        idle = not (self.other_busy() or has_running_analysis_tasks())
        rows = self.selected_rows()
        valid = idle and self._valid_scan_selection(rows)
        for control in {self.scan_import_button, self.scan_excel_button, self.add_button, self.external_button}:
            control.setEnabled(idle)
        for control, allowed in zip(self.scan_edit_buttons, (len(rows)==1, len(rows)==1, len(rows)>=2)):
            control.setEnabled(valid and allowed)

    def _update_export_scope(self):
        total = len(self.spec["layers"])
        visible = sum(bool(layer["visible"]) for layer in self.spec["layers"])
        hidden = total - visible
        data_enabled = any(self.export_options[key].isChecked() for key in ("excel", "python"))
        self.data_scope.setEnabled(data_enabled)
        image = f"图片：{visible} 个可见图层" if self.export_options["image"].isChecked() else "图片：未选"
        if not data_enabled:
            scope = "未选"
        elif self.data_scope.currentData() == "all":
            scope = f"全部 {total} 个（含 {hidden} 个隐藏）"
        else:
            scope = f"仅可见 {visible} 个（不含 {hidden} 个隐藏）"
        self.scope_summary.setText(f"{image}；Excel / Python：{scope}")

    def _toggle_export_panel(self, checked):
        self.export_panel.setVisible(checked)
        self.export_toggle.setText("收起导出设置" if checked else "导出设置…")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "export_panel"):
            return
        # Judge the editor's usable width, not physical screen pixels or DPI.
        compact = event.size().width() < 820
        if getattr(self, "_compact", None) == compact:
            return
        self._compact = compact
        self._controls_column.removeWidget(self.layers)
        self._controls_column.insertWidget(0 if compact else self._layers_position, self.layers, 1)
        self.page_heading.setVisible(True)
        self.canvas.setMinimumSize(QSize(240, 128) if compact else QSize(390, 275))
        self.export_toggle.setChecked(False)
        self.export_toggle.setText("导出设置…")
        self.export_toggle.setVisible(compact)
        self.export_panel.setVisible(not compact)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            if watched is getattr(self, "_left_viewport", None):
                self._adapt_panel_buttons(event.size().width())
            elif watched is getattr(self, "_layer_viewport", None):
                self._adapt_layer_columns(event.size().width())
        return super().eventFilter(watched, event)

    def _adapt_panel_buttons(self, width):
        # Long Chinese/English button captions can have different minimum
        # widths across native and offscreen Qt fonts. Keep the full action
        # name in accessibility and the tooltip when using shorter captions.
        compact = width < 280
        if getattr(self, "_compact_panel_buttons", None) == compact:
            return
        self._compact_panel_buttons = compact
        if self.workspace_kind=="cartesian":
            self.external_button.setText("添加外部 Excel" if compact else "添加外部 Excel 数据")

    def _adapt_layer_columns(self, width):
        # The full table stays available by widening the splitter. Narrow panes
        # prioritize the name and visibility; remaining fields are in its tooltip
        # and in the selected-layer properties immediately below.
        narrow = width < 280
        wrap = QFormLayout.RowWrapPolicy.WrapAllRows if width < 335 else QFormLayout.RowWrapPolicy.WrapLongRows
        if self.quick.layout().rowWrapPolicy() != wrap:
            self.quick.layout().setRowWrapPolicy(wrap)
        if getattr(self, "_narrow_layer_table", None) == narrow:
            return
        self._narrow_layer_table = narrow
        header = self.layers.horizontalHeader()
        if narrow:
            self._wide_layer_widths = [self.layers.columnWidth(i) for i in range(5)]
            self.layers.setColumnHidden(3, True)
            self.layers.setColumnHidden(4, True)
            self.layers.setColumnWidth(0, 48)
            self.layers.setColumnWidth(1, 60)
            self.layers.setIconSize(QSize(48,20))
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self.layers.setIconSize(QSize(74,20))
            self.layers.setColumnHidden(3, False)
            self.layers.setColumnHidden(4, self.kind == "polar")
            for index, size in enumerate(getattr(self, "_wide_layer_widths", (52, 86, 180, 168, 50))):
                if size:
                    self.layers.setColumnWidth(index, size)

    def selected_rows(self):
        return sorted({item.row() for item in self.layers.selectedIndexes()})

    def _update_layer_actions(self):
        self._refresh_scan_actions()
        rows = self.selected_rows()
        row = rows[0] if rows else None
        self.view_data.setEnabled(len(rows) == 1 and self.datasets[row] is not None)
        self.quick.setEnabled(bool(rows))
        self.selection_controls[0].setEnabled(bool(self.datasets))
        for control in self.selection_controls[1:]:
            control.setEnabled(bool(rows))
        self._field_combo(self.layer_x_box, "x_key", rows)
        self._field_combo(self.layer_y_box, "y_key", rows)
        for control in self.offset_buttons:
            control.setEnabled(bool(rows))
        if rows:
            from PySide6.QtCore import QSignalBlocker
            layers = [self.spec["layers"][index] for index in rows]
            def common(key, default=None):
                values = [layer.get(key, default) for layer in layers]
                return values[0] if all(value == values[0] for value in values) else None
            widgets = [self.quick_label, self.quick_mode, self.quick_line, self.quick_width,
                       self.quick_marker, self.quick_marker_size, self.quick_side]
            blockers = [QSignalBlocker(widget) for widget in widgets]
            self.quick_label.setText(common("label") or "")
            self.quick_label.setEnabled(len(rows) == 1)
            for widget, key in ((self.quick_mode, "mode"), (self.quick_line, "line"), (self.quick_marker, "marker"), (self.quick_side, "side")):
                widget.setCurrentIndex(widget.findData(common(key)))
                widget.setPlaceholderText("多个值")
            self.quick_width.setValue(common("width") or 0)
            self.quick_marker_size.setValue(common("marker_size") or 0)
            self.quick_color.setText(common("color") or "多个值 · 选择颜色")
            self.quick_color.setStyleSheet(f"color:{common('color')}" if common("color") else "")
            mode = common("mode")
            for widget in (self.quick_line, self.quick_width):
                widget.setEnabled(mode in {None, "line", "both", "arrow"})
            for widget in (self.quick_marker, self.quick_marker_size):
                widget.setEnabled(mode in {None, "points", "both"})
            self.quick_side.setEnabled(self.spec["settings"]["kind"] != "polar")
            offset = common("y_offset", 0)
            units = {self.datasets[index].fields[self.spec["layers"][index]["y_key"]].unit for index in rows if self.datasets[index] is not None and self.spec["layers"][index]["y_key"] in self.datasets[index].fields}
            unit = next(iter(units)) if len(units)==1 else ""
            self.offset_label.setText(f"{offset:g} {unit}".strip() if offset is not None else "多个值")
            allowed = all(offset_allowed(self.spec["settings"], layer) for layer in layers)
            self.offset_buttons[0].setEnabled(allowed)
            self.offset_buttons[1].setEnabled(allowed and len(rows)>1)
            del blockers
        for index, control in enumerate(self.layer_actions):
            control.setEnabled(bool(rows) and (index in (2, 5) or len(rows) == 1) and
                               (index != 3 or row > 0) and (index != 4 or row + 1 < len(self.spec["layers"])))

    def apply_plot_change(self, candidate):
        return self.commit_candidate(candidate)

    def commit_candidate(self, candidate, datasets=None, selection=None):
        """Publish a whole valid change to the current editor with one history entry.

        The existing canvas/toolbar stays attached. Only if rendering fails do
        we redraw the original valid plot. No scientific arrays are copied.
        """
        data = self.datasets if datasets is None else list(datasets)
        if candidate == self.spec and len(data) == len(self.datasets) and all(a is b for a, b in zip(data, self.datasets)):
            return True
        rendered = False
        try:
            if self.workspace_kind=="position":
                candidate["workspace"]="position"
                if any(l["source"].get("scan",{}).get("kind")!="position" or
                       l["x_key"]!="position" or l["y_key"]!="value" for l in candidate["layers"]):
                    raise ProjectError("位移扫描仅可绘制可追溯的寻峰结果与控制器位置。")
            if candidate["settings"]["kind"] != self.kind:
                raise ProjectError("请选择适用于当前坐标类型的绘图设置。")
            if not self._guard_fields(candidate, data):
                return False
            series, mixed = paint_series(candidate, data)
            if mixed and not candidate["settings"].get("mixed_units"):
                raise ProjectError("同一轴存在不同的物理量或单位，请调整坐标轴。")
            # Normalization changes may change the meaning of radial data
            # coordinates even without a field edit. Relative text is immune.
            if (candidate["settings"].get("polar_normalization", "none") != self.spec["settings"].get("polar_normalization", "none")
                    and candidate.get("annotations") == self.spec.get("annotations")):
                affected = [a for a in candidate.get("annotations", []) if a.get("visible", True)
                            and a.get("kind") not in {"radial", "vertical"}
                            and not (a.get("kind") == "text" and a.get("coordinate_mode") == "axes_fraction")]
                if affected:
                    if not ask_yes_no(self, "径向标注", "归一化改变径向数据的含义。暂时隐藏受影响的标注并继续？"):
                        return False
                    for annotation in affected:
                        annotation["visible"] = False
            rendered = True
            self._render_candidate(candidate, data, series)
        except (ProjectError, ValueError, RuntimeError, TypeError, KeyError, OverflowError) as exc:
            if rendered:
                self.redraw()
            QMessageBox.warning(self, "绘图设置", str(exc))
            self._update_layer_actions()
            return False
        self._undo.append(self._snapshot())
        self._undo = self._undo[-50:]
        self._redo.clear()
        self.spec = candidate
        self.datasets = list(data)
        self.dirty = self.spec != self._saved_spec
        self.refresh(selection=selection, redraw_plot=False)
        self._last_state = self._snapshot()
        return True

    def _annotation_unit(self):
        for layer, data in zip(self.spec["layers"], self.datasets):
            if layer["visible"] and data:
                return data.fields[layer["x_key"]].unit
        return "deg"

    def edit_annotations(self, coordinate=None):
        from .plot_annotation_dialog import AnnotationDialog
        # QPushButton may pass a checked flag.
        try:
            series, mixed = paint_series(self.spec, self.datasets)
            if mixed and not self.spec["settings"].get("mixed_units"):
                raise ProjectError("请先处理当前图形中的不相容坐标。")
        except (ValueError, ProjectError, TypeError, RuntimeError) as exc:
            QMessageBox.warning(self, "标注预览", str(exc))
            return
        dialog = AnnotationDialog(self, self.spec, unit=self._annotation_unit(), series=series,
                                  ranges=[(ax.get_xlim(), ax.get_ylim()) for ax in self.figure.axes],
                                  coordinate=coordinate if isinstance(coordinate, tuple) else None)
        if coordinate and isinstance(coordinate, tuple):
            dialog.add()
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.annotations != self.spec.get("annotations", []):
            candidate = deepcopy(self.spec)
            candidate["annotations"] = dialog.annotations
            self.apply_plot_change(candidate)

    def pick_annotation(self):
        if self.toolbar.mode:
            self.status.setText("请先退出缩放或平移工具。")
            return
        side = "left"
        if len(self.figure.axes) > 1 and self.kind != "polar":
            selected, ok = QInputDialog.getItem(self, "标注定位", "使用哪个数据参考轴？", ["左 Y 轴", "右 Y 轴"], 0, False)
            if not ok:
                return
            side = "right" if selected == "右 Y 轴" else "left"
        self._annotation_pick = side
        self.canvas.setFocus()
        self.status.setText("点击绘图区中的标注位置，按 Esc 取消。")

    def annotation_key(self, event):
        if event.key == "escape" and self._annotation_pick:
            self._annotation_pick = None
            self.status.setText("已取消标注定位。")

    def annotation_clicked(self, event):
        if not self._annotation_pick or event.inaxes is None or event.xdata is None or event.ydata is None:
            return
        if self.toolbar.mode or event.button != 1:
            return
        from .plot_annotation_editor import position_at
        side = "right" if self._annotation_pick == "right" and len(self.figure.axes) > 1 else "left"
        axis = self.figure.axes[1 if side == "right" else 0]
        try:
            x, y = position_at(axis, (event.x, event.y), polar=self.kind == "polar", unit=self._annotation_unit())
        except ValueError:
            return
        self._annotation_pick = None
        self.edit_annotations((x, y, side))

    def change_normalization(self):
        candidate = deepcopy(self.spec)
        candidate["settings"]["polar_normalization"] = self.normalization.currentData()
        if candidate["settings"]["polar_normalization"] == self.spec["settings"].get("polar_normalization", "none"):
            return
        if not self.apply_plot_change(candidate):
            self._sync_normalization()

    def _sync_normalization(self):
        self.normalization.blockSignals(True)
        self.normalization.setCurrentIndex(self.normalization.findData(self.spec["settings"].get("polar_normalization", "none")))
        self.normalization.blockSignals(False)

    def change_coordinate(self):
        value = self.coordinate.currentData()
        if value and value != self.spec["settings"]["kind"]:
            candidate = deepcopy(self.spec)
            candidate["settings"]["kind"] = value
            if not self.apply_plot_change(candidate):
                self.coordinate.blockSignals(True)
                self.coordinate.setCurrentIndex(self.coordinate.findData(self.spec["settings"]["kind"]))
                self.coordinate.blockSignals(False)

    def legend_settings(self):
        from gui.project_manager.plot_dialogs import LegendDialog
        dialog = LegendDialog(self, self.spec["settings"])
        if dialog.exec() == dialog.DialogCode.Accepted:
            self.spec["settings"].update(dialog.value())
            self.changed()

    def set_offset(self):
        rows = self.selected_rows()
        if not rows:
            return
        if not self._compatible_offsets(rows):
            return
        value, ok = QInputDialog.getDouble(self, "垂直偏移", "偏移量（源 Y 单位）", 0, -1e100, 1e100, 6)
        if ok:
            self.change_layer_property("y_offset", value)

    def _compatible_offsets(self, rows):
        groups = set()
        for row in rows:
            layer, dataset = self.spec["layers"][row], self.datasets[row]
            if dataset is None or not offset_allowed(self.spec["settings"], layer):
                return False
            field = dataset.fields[layer["y_key"]]
            if len(rows)>1 and (not field.unit or str(field.dimension).startswith("excel:")):
                QMessageBox.warning(self, "垂直偏移", "批量偏移需要可核实的物理量和单位。")
                return False
            groups.add((layer["side"], field.dimension, field.unit))
        if len(groups) != 1:
            QMessageBox.warning(self, "垂直偏移", "请选择同一 Y 轴、相同物理量及单位的图层。")
            return False
        return True

    def stack_offsets(self):
        rows = self.selected_rows()
        if len(rows) < 2 or not self._compatible_offsets(rows):
            return
        if any(self.spec["layers"][row].get("y_offset", 0) for row in rows) and not ask_yes_no(self, "覆盖垂直偏移", "覆盖所选图层现有偏移，按列表顺序重新等距设置？"):
            return
        step, ok = QInputDialog.getDouble(self, "等距堆叠", "按选中图层列表顺序，以 0 为起点，输入间距", 1, -1e100, 1e100, 6)
        if ok:
            start, confirmed = QInputDialog.getDouble(self, "等距堆叠", "第一个所选图层的偏移起点", 0, -1e100, 1e100, 6)
            if not confirmed:
                return
            candidate = deepcopy(self.spec)
            for index, row in enumerate(rows):
                candidate["layers"][row]["y_offset"] = start + step * index
            self.apply_plot_change(candidate)

    def reset_offsets(self):
        self.change_layer_property("y_offset", 0)

    def show_result_plan(self, spec, datasets):
        self.plan = None
        self.name = spec["settings"]["title"]
        self.spec, self.datasets = normalize_plot_spec(spec), datasets
        self._reset_history(saved=False)
        self.refresh()

    def toggle_panel(self):
        if self.left_panel.isHidden():
            self.left_panel.show()
            self.splitter.setSizes([self.panel_width, max(200, self.splitter.width() - self.panel_width)])
            self.panel_toggle.setText("← 收起图层面板")
        else:
            self.panel_width = self.splitter.sizes()[0]
            self.left_panel.hide()
            self.panel_toggle.setText("→ 展开图层面板")

    def change_layer_property(self, key, value):
        rows = self.selected_rows()
        if self._painting or not rows or value is None or (key == "label" and len(rows) != 1):
            return
        candidate = deepcopy(self.spec)
        for row in rows:
            layer = candidate["layers"][row]
            layer[key] = value
            if key == "mode" and value in {"points", "both"} and layer.get("marker") in {"None", "none", "", None}:
                layer["marker"] = "o"
        if candidate != self.spec:
            self.apply_plot_change(candidate)

    def choose_layer_color(self):
        rows = self.selected_rows()
        if rows:
            row = rows[0]
            color = QColorDialog.getColor(QColor(self.spec["layers"][row]["color"]), self)
            if color.isValid():
                self.change_layer_property("color", color.name())

    def show_layer_data(self):
        row = self.current_index()
        if row is None or self.datasets[row] is None:
            return
        layer, data = self.spec["layers"][row], self.datasets[row]
        x, y = layer["x_key"], layer["y_key"]
        dialog = QDialog(self)
        dialog.setWindowTitle("查看图层数据")
        dialog.resize(760, 540)
        layout = QVBoxLayout(dialog)
        source = data.source
        details = []
        if source["kind"] != "external":
            from application.project_catalog import category_label, stage_label
            metadata = self.data.catalog.object(source["id"])
            details.extend([f"类别：{category_label(metadata)}",
                            f"实验：{metadata.get('experiment') or '未知'}",
                            f"阶段：{stage_label(metadata.get('stage')) or '不适用'}",
                            f"文件：{metadata.get('path') or '项目结果'}"])
        if source.get("scan"):
            scan = source["scan"]
            if scan.get("kind")=="position":
                c=scan["settings"];details.append(f"位移扫描共 {len(scan['sources'])} 点；{'实际' if c['basis']=='actual' else '目标'}位置，"+(f"绘图零点 {c['zero_mm']:g} mm" if c['zero_mode']=='relative' else "控制器坐标"))
            else:details.append(f"角度扫描共 {len(scan['sources'])} 个峰记录，机械角及原来源保存在绘图方案中。")
        if source["kind"] == "spectrum" and source.get("series") == "mean":
            details.append("未处理帧平均谱：直接对原始帧取平均，未经宇宙射线去除及时间归一化，仅用于自由绘图。")
        text = QLabel(f"{data.name}\n来源：{source.get('id') or source.get('path')} · {source.get('series')}\n"
                      + "\n".join(details) + "\n"
                      + f"{data.fields[x].label} ({data.fields[x].unit}) / {data.fields[y].label} ({data.fields[y].unit}) · {len(data.values[x])} 点 · {'左' if layer['side']=='left' else '右'} Y 轴")
        text.setWordWrap(True)
        layout.addWidget(text)
        y_offset = layer.get("y_offset", 0)
        series, _ = paint_series(self.spec, self.datasets)
        displayed = next((item for item in series if item["source"] == layer["source"] and item["label"] == layer["label"]), None)
        factor = displayed.get("normalization_factor") if displayed else None
        column_names = [data.fields[x].label, data.fields[y].label]
        if y_offset or factor:
            column_names = [data.fields[x].label, "源数据 Y", f"显示 Y（归一化因子 {factor:g}）" if factor else f"显示 Y（偏移 {y_offset:g} {data.fields[y].unit}）"]
        scan = source.get("scan")
        if scan:
            column_names = (["来源","控制器实际（mm）","控制器目标（mm）"] if scan.get("kind")=="position" else ["来源文件", "自动角度（°）", "使用机械角（°）"]) + column_names
        values = table(column_names)
        layout.addWidget(values, 1)
        footer = QHBoxLayout()
        page = 0
        total = len(data.values[x])
        caption = QLabel()
        def populate(offset=0):
            nonlocal page
            page = max(0, min(page + offset, max(0, (total-1)//1000)))
            start = page*1000
            end = min(total, start+1000)
            values.setRowCount(end-start)
            for index, (a, b) in enumerate(zip(data.values[x][start:end], data.values[y][start:end])):
                columns = (a, b, b/factor if factor else b+y_offset) if y_offset or factor else (a, b)
                if scan:
                    point = start + index
                    info = scan.get("metadata", [{}]*total)[point]
                    if scan.get("kind")=="position":
                        columns=(scan["sources"][point].get("processing") or scan["sources"][point].get("workbook"),info.get("position_actual_mm"),info.get("position_target_mm"),*columns)
                    else:
                        automatic = scan["automatic"][point]
                        columns = (info.get("name") or f"记录 {point+1}", automatic if automatic is not None else "缺失",
                                   scan["mechanical"][point], *columns)
                set_row(values, index, columns)
            caption.setText(f"{start+1}–{end} / {total} 点")
        footer.addWidget(button("上一页", lambda: populate(-1)))
        footer.addWidget(button("下一页", lambda: populate(1)))
        footer.addWidget(caption)
        footer.addStretch()
        layout.addLayout(footer)
        populate()
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()

    def _idle(self):
        if self.other_busy() or has_running_analysis_tasks():
            self.status.setText("请等待当前分析、项目操作或设备任务完成。")
            return False
        return True

    def _worker(self, method, *args, on_result, on_finished=None, title="自由绘图"):
        return start_analysis_task(self, method, self.root_path, *args,
                                   on_result=on_result, on_finished=on_finished, progress_bar=self.progress,
                                   task_title=title,
                                   on_error=lambda message: self.status.setText(message),
                                   busy_widgets=(self,))

    def current_index(self):
        row = self.layers.currentRow()
        return row if 0 <= row < len(self.spec["layers"]) else None

    def refresh(self, focus=None, *, selection=None, redraw_plot=True):
        selected = list(selection) if selection is not None else self.selected_rows() if focus is None else [focus]
        if selection is not None:
            focus = selected[0] if selected else None
        if focus is None:
            focus = self.current_index()
        self._painting = True
        self.layers.blockSignals(True)
        try:
            self.layers.setRowCount(len(self.spec["layers"]))
            for index, (layer, dataset) in enumerate(zip(self.spec["layers"], self.datasets, strict=True)):
                ref = layer["source"]
                fields = (f"{dataset.fields[layer['x_key']].label} → {dataset.fields[layer['y_key']].label}"
                          if dataset and {layer["x_key"], layer["y_key"]} <= dataset.fields.keys() else "来源待核查")
                set_row(self.layers, index, ["", "", layer["label"], fields,
                                             "左" if layer["side"] == "left" else "右"])
                cell = self.layers.item(index, 0)
                cell.setFlags(cell.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                cell.setCheckState(Qt.CheckState.Checked if layer["visible"] else Qt.CheckState.Unchecked)
                pixmap = QPixmap(74, 20)
                pixmap.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pixmap)
                pen = QPen(QColor(layer["color"]), max(1, min(4, layer["width"])))
                pen.setStyle({"--": Qt.PenStyle.DashLine, "-.": Qt.PenStyle.DashDotLine, ":": Qt.PenStyle.DotLine}.get(layer["line"], Qt.PenStyle.SolidLine))
                painter.setPen(pen)
                mode = layer["mode"]
                if mode in {"line","both","arrow"}:
                    painter.drawLine(2,10,72,10)
                    if mode == "arrow":
                        painter.drawLine(64,4,72,10)
                        painter.drawLine(64,16,72,10)
                elif mode == "bars":
                    painter.fillRect(20,8,12,11,QColor(layer["color"]))
                    painter.fillRect(40,2,12,17,QColor(layer["color"]))
                if mode in {"points","both"}:
                    from matplotlib.markers import MarkerStyle
                    from matplotlib.path import Path as MplPath
                    from PySide6.QtGui import QPainterPath
                    marker = MarkerStyle(layer.get("marker") or "o")
                    shape = marker.get_path().transformed(marker.get_transform())
                    path = QPainterPath()
                    def xy(x,y):
                        return 37+x*13,10-y*13
                    for vertices, code in shape.iter_segments():
                        points = [xy(*vertices[i:i+2]) for i in range(0,len(vertices),2)]
                        if code == MplPath.MOVETO:
                            path.moveTo(*points[0])
                        elif code == MplPath.LINETO:
                            path.lineTo(*points[0])
                        elif code == MplPath.CURVE3:
                            path.quadTo(*points[0],*points[1])
                        elif code == MplPath.CURVE4:
                            path.cubicTo(*points[0],*points[1],*points[2])
                        elif code == MplPath.CLOSEPOLY:
                            path.closeSubpath()
                    if marker.is_filled():
                        painter.fillPath(path,QColor(layer["color"]))
                    painter.drawPath(path)
                painter.end()
                self.layers.item(index, 1).setIcon(QIcon(pixmap))
                detail = ref.get("id") or ref.get("path", "")
                self.layers.item(index, 2).setToolTip(f"{layer['label']}\n{fields}\n"
                                                           f"{'左 Y 轴' if layer['side'] == 'left' else '右 Y 轴'}\n{detail}\n{ref.get('series', '')}" if self.kind != "polar"
                                                           else f"{layer['label']}\n{fields}\n{detail}\n{ref.get('series', '')}")
            self.layers.clearSelection()
            from PySide6.QtCore import QItemSelectionModel
            for index in selected:
                if 0 <= index < self.layers.rowCount():
                    self.layers.selectionModel().select(self.layers.model().index(index,0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            if focus is not None and self.spec["layers"]:
                self.layers.selectionModel().setCurrentIndex(self.layers.model().index(min(focus,len(self.spec["layers"])-1),0), QItemSelectionModel.SelectionFlag.NoUpdate)
            self.coordinate.blockSignals(True)
            self.coordinate.setCurrentIndex(self.coordinate.findData(self.spec["settings"]["kind"]))
            self.coordinate.blockSignals(False)
            self._sync_normalization()
        finally:
            self.layers.blockSignals(False)
            self._painting = False
        self.undo_button.setEnabled(bool(self._undo))
        self.redo_button.setEnabled(bool(self._redo))
        self.name_label.set_caption(self.name, self.dirty)
        self._update_export_scope()
        if self.kind == "cartesian":
            self._field_combo(self.global_x_box, "x_key", list(range(len(self.datasets))))
        self._update_layer_actions()
        if redraw_plot:
            self.redraw()

    def redraw(self):
        try:
            series, mixed = paint_series(self.spec, self.datasets)
            if mixed and not self.spec["settings"]["mixed_units"]:
                labels = {"x": "X", "left": "左 Y", "right": "右 Y"}
                details = "、".join(labels[key] for key in mixed)
                self.status.setText(f"{details} 轴包含不同物理量或单位。请改用其他轴或在图形设置中明确确认。")
                self.figure.clear()
            else:
                self._render_candidate(self.spec, self.datasets, series)
                return
        except (ProjectError, ValueError, RuntimeError, TypeError) as exc:
            self.figure.clear()
            self.status.setText(str(exc))
        self.canvas.draw_idle()

    def _view(self):
        return tuple((tuple(ax.get_xlim()), tuple(ax.get_ylim())) for ax in self.figure.axes)

    @staticmethod
    def _range_signature(spec, datasets):
        # A fresh figure is rendered even for color/title changes. Transfer the
        # temporary view only when its scientific coordinate system is unchanged.
        s = spec["settings"]
        axis = tuple((k, v.get("limits"), v.get("reverse"), v.get("scale"), v.get("auto_scope"))
                     for k, v in sorted(s["axes"].items()))
        layer = tuple((id(ds), *[l.get(k) for k in ("x_key","y_key","side","visible","mode","y_offset")])
                      for ds,l in zip(datasets,spec["layers"]))
        return axis, layer, s.get("kind"), s.get("polar_normalization"), s.get("theta_zero")

    def fit_ranges(self, mode):
        if not self._idle():
            return
        candidate = deepcopy(self.spec)
        axes = candidate["settings"]["axes"]
        if mode == "y" and self.figure.axes and getattr(self, "_formal_view", ()):
            current = self._view()[0][0]
            if current != self._formal_view[0][0]:
                axes["x"]["limits"] = list(sorted(map(float, current)))
                axes["x"]["reverse"] = bool(current[0] > current[1])
        targets = ("left",) if self.kind == "polar" else (("x",) if mode=="all" else ()) + (
            ("left","right") if len(self.figure.axes)>1 else ("left",))
        for side in targets:
            axes[side]["limits"] = None
            if side != "x":
                axes[side].pop("auto_scope", None)
        bounds, _ = auto_bounds(candidate["settings"], getattr(self, "_range_series", ()))
        dense = [k for k in targets if _dense_range(axes[k], bounds[k], candidate["settings"])]
        if dense:
            if not ask_yes_no(self, "自动适应坐标", "当前刻度间距会产生过多刻度。将受影响的刻度间距恢复为自动并继续？"):
                return
            for k in dense:
                for key in ("major", "minor"):
                    step = axes[k].get(key)
                    if step and abs(bounds[k][1]-bounds[k][0])/step > 750:
                        axes[k][key] = None
        # A wholly automatic plan may still have a zoomed toolbar view.
        # For that case reset browsing, without generating an empty undo record.
        self._force_formal_view = True
        try:
            if candidate == self.spec:
                self.redraw()
            else:
                self.commit_candidate(candidate)
        finally:
            self._force_formal_view = False

    def _render_candidate(self, spec, datasets, series):
        signature = self._range_signature(spec, datasets)
        previous = self._view()
        stack = self.toolbar._nav_stack
        preserve = (signature == getattr(self, "_render_signature", None)
                    and not getattr(self, "_force_formal_view", False))
        history = [[entry.get(ax) for ax in self.figure.axes] for entry in stack._elements] if preserve else []
        pos = stack._pos
        render_figure(spec, series, self.figure, display_dpi=100 * self.canvas.device_pixel_ratio)
        self._range_series = series
        self._render_signature = signature
        self._formal_view = self._view()
        self.toolbar.update()
        if preserve and len(previous) == len(self.figure.axes):
            for ax, (x, y) in zip(self.figure.axes, previous):
                if x != tuple(ax.get_xlim()):
                    ax.set_xlim(x)
                if y != tuple(ax.get_ylim()):
                    ax.set_ylim(y)
            for row in history:
                if len(row) == len(self.figure.axes) and all(item is not None for item in row):
                    stack.push(WeakKeyDictionary(zip(self.figure.axes, row)))
            if stack._elements:
                stack._pos = min(pos, len(stack._elements)-1)
                self.toolbar.set_history_buttons()
        if not stack._elements:
            self.toolbar.push_current()
        self.figure.set_size_inches(max(2, self.canvas.width()) / 100,
                                    max(2, self.canvas.height()) / 100, forward=False)
        nm_only = any(data and data.source["kind"] == "spectrum" and "ir" not in data.fields
                      for layer, data in zip(spec["layers"], datasets)
                      if layer["visible"])
        info = (f"{sum(layer['visible'] for layer in series)} 个可见图层" if series
                else {"position":"从项目寻峰结果或寻峰 Excel 导入位移扫描数据。",
                             "polar":"可导入角度扫描，也可添加其他极坐标绘图数据。"
                            }.get(self.workspace_kind,"从项目或 Excel 添加数据，然后选择 X/Y 字段。"))
        if self.kind == "polar" and spec["settings"]["axes"]["left"]["scale"] == "log":
            from processing.plot_render import log_radius_mask
            omitted = sum(int((~log_radius_mask(s["x"], s["y"])).sum()) for s in series if s["visible"])
            if omitted:
                info += f"。对数径向轴略过 {omitted} 个非正半径或非有限坐标点，原始数据未修改。"
        elif self.kind == "polar" and any(item["visible"] and (item["y"] < 0).any() for item in series):
            info += "。含负径向值，按当前径向坐标范围显示；请核对物理含义。"
        if series and getattr(self.figure, "_caipu_empty_auto_axes", ()):
            info += "。当前窗口有坐标轴没有有效数据，已显示安全范围。"
        self.status.setText(info + ("。缺少 NIR 的原始谱仅提供波长坐标。" if nm_only else ""))
        self.canvas.draw_idle()

    def _snapshot(self):
        return deepcopy(self.spec), tuple(self.datasets), tuple(self.selected_rows())

    def _reset_history(self, *, saved=True):
        self._undo.clear()
        self._redo.clear()
        self._last_state = self._snapshot()
        self._saved_spec = deepcopy(self.spec) if saved else None
        self.dirty = not saved

    def _restore_state(self, state):
        self.spec, datasets, selected = state
        self.spec = deepcopy(self.spec)
        self.datasets = list(datasets)
        self.dirty = self.spec != self._saved_spec
        self.refresh(selection=selected)
        self._last_state = self._snapshot()

    def _validate_snapshot_scans(self, state):
        from application.angle_scan import scan_dataset
        try:
            traced_workbooks={}
            for layer in state[0]["layers"]:
                source=layer["source"]
                if source.get("scan"):
                    scan_dataset(self.data,source)
                elif source.get("kind") in {"workbook","external"} and self.data is not None:
                    self.data.plots.check_workbook_point_source(source,traced_workbooks)
        except (ValueError, OSError, KeyError, IndexError, ProjectError) as exc:
            QMessageBox.warning(self,"扫描来源无法核对",str(exc))
            return False
        return True

    def undo(self):
        if self._undo and self._idle() and self._validate_snapshot_scans(self._undo[-1]):
            self._redo.append(self._snapshot())
            self._restore_state(self._undo.pop())

    def redo(self):
        if self._redo and self._idle() and self._validate_snapshot_scans(self._redo[-1]):
            self._undo.append(self._snapshot())
            self._restore_state(self._redo.pop())

    def changed(self, focus=None):
        if self.spec != self._last_state[0]:
            try:
                series, mixed = paint_series(self.spec, self.datasets)
                if mixed and not self.spec["settings"].get("mixed_units"):
                    raise ProjectError("同一轴包含不同物理量或单位。请分别绘图、调整坐标轴或在图形设置中确认混合量纲。")
                render_figure(self.spec, series, display_dpi=90)
            except (ValueError, ProjectError, RuntimeError, TypeError) as exc:
                self._restore_state(self._last_state)
                QMessageBox.warning(self, "绘图设置", str(exc))
                return
            self._undo.append(self._last_state)
            self._undo = self._undo[-50:]
            self._redo.clear()
        self.dirty = self.spec != self._saved_spec
        self.refresh(focus)
        self._last_state = self._snapshot()

    def visibility_changed(self, item):
        if self._painting or item.column() != 0:
            return
        candidate = deepcopy(self.spec)
        candidate["layers"][item.row()]["visible"] = item.checkState() == Qt.CheckState.Checked
        if not self.commit_candidate(candidate):
            self.refresh(redraw_plot=False)

    def _reset_import_guard(self):
        from .plot_import_controls import PlotImportGuard
        self._plot_import_budget = PlotImportGuard(self, len(self.spec["layers"]))
        return self._plot_import_budget

    def _import_guard(self):
        return getattr(self, "_plot_import_budget", None) or self._reset_import_guard()

    def _allow_rows(self, rows):
        scan = self.kind == "polar" and any(r["kind"] == "peak" or
                (r["kind"] == "workbook" and r.get("stage") == "peak") for r in rows)
        return self._import_guard().allow(sources=len(rows), layers=None if scan else len(rows), scan=scan)

    def _read_plot_data(self, method, *args, on_result, immediate=False):
        from .plot_import_controls import start_plot_read
        return start_plot_read(self, method, args, on_result, immediate=immediate)

    def choose_sources(self):
        if self._idle():
            self._reset_import_guard()
            rows = select_catalog_sources(self, self.data.catalog, accept_rows=self._allow_rows)
            self.add_project_rows(rows, check_idle=False)

    def _references(self, rows):
        refs = []
        missing = []
        facts = self.data.catalog.plot_input_facts((row["id"] for row in rows if row["kind"]=="spectrum"), nir=True)
        for row in rows:
            kind = row["kind"]
            if kind not in PLOT_KINDS:
                continue
            reference = {"kind": kind, "id": row["id"], "title": row["title"]}
            if row.get("plot_average"):
                reference["series"] = "mean"
            refs.append(reference)
            if kind == "spectrum":
                if row["id"] not in facts:
                    raise ProjectError("项目中找不到所选 SPE；请刷新数据选择。")
                if not facts[row["id"]]:
                    missing.append(reference)
        if missing:
            value = float(self.data.settings()["nir_wavelength_nm"])
            if ask_yes_no(self, "缺少 NIR 波长",
                          f"{len(missing)} 个 SPE 缺少 NIR 元数据，是否按项目默认值 {value:g} nm 换算 IR 波数？"
                          "选择否时仍可按 SFG 波长绘图。"):
                for reference in missing:
                    reference["nir"] = value
        return refs

    def _route_scan_rows(self, rows):
        """Return True only when the selection was handled (or explicitly cancelled)."""
        if self.kind != "polar":
            return False
        peak = [r for r in rows if r["kind"] == "peak" or
                (r["kind"] == "workbook" and r.get("stage") == "peak")]
        if not peak:
            return False
        mixed = len(peak) != len(rows)
        box = QMessageBox(self)
        box.setWindowTitle("按角度扫描绘图")
        box.setText("所选数据为区间寻峰结果，是否按角度扫描数据绘制？")
        box.setInformativeText(f"区间寻峰来源 {len(peak)} 个；其他来源 {len(rows)-len(peak)} 个。"
                              "扫描仅使用寻峰记录；直接绘图仅列出具有明确角度字段的系列。")
        scan = box.addButton("按角度扫描（仅寻峰记录）" if mixed else "按角度扫描", QMessageBox.ButtonRole.AcceptRole)
        direct = box.addButton("仅选择已有角度字段的系列", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(scan)
        box.exec()
        if box.clickedButton() is direct:
            return False
        if box.clickedButton() is scan:
            guard = getattr(self, "_import_guard", None)
            if guard and not guard().allow(sources=len(peak), scan=True):
                return True
            selections = {("workbook:" if r["kind"]=="workbook" else "")+r["id"]:None for r in peak}
            from .analysis_binding import _processing_inputs
            reader = getattr(self, "_read_plot_data", self._worker)
            reader(_processing_inputs, "peak", selections, on_result=self._apply_scan)
        return True

    def add_project_rows(self, rows, *, check_idle=True):
        if check_idle and not self._idle():
            return
        if check_idle:
            self._reset_import_guard()
        if not rows or not self._allow_rows(rows):
            return
        if self.workspace_kind=="position":
            peak=[r for r in rows if r["kind"]=="peak" or (r["kind"]=="workbook" and r.get("stage")=="peak")]
            if len(peak)!=len(rows):
                self.status.setText("位移扫描只接受具有可信位置的寻峰结果。");return
            from .analysis_binding import _processing_inputs
            ids={("workbook:" if r["kind"]=="workbook" else "")+r["id"]:None for r in peak}
            self._read_plot_data(_processing_inputs,"peak",ids,on_result=self._apply_position_scan)
            return
        if self._route_scan_rows(rows):
            return
        try:
            refs = self._references(rows)
        except (ProjectError, ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        if refs:
            self._read_plot_data(_load_groups, refs, on_result=self._add_loaded)

    def import_position_scan(self):
        if not self._idle():return
        self._reset_import_guard()
        from .analysis_binding import AnalysisBinding
        binding=AnalysisBinding(self,self.data,("ellipse",),self.other_busy)
        binding.actions=[self];binding.select_sources("peak",self._apply_position_scan)

    def _apply_position_scan(self,records):
        if not records:return
        from .position_scan_dialog import PositionScanDialog
        cfg=next((l['source']['scan']['settings'] for l in self.spec['layers'] if l['source'].get('scan')), {})
        dlg=PositionScanDialog(self,self.data,records,previous={'settings':cfg})
        if dlg.exec():self._commit_scan_datasets(dlg.datasets)

    def import_scan(self):
        if not self._idle():
            return
        if hasattr(self, "_reset_import_guard"):
            self._reset_import_guard()
        from .analysis_binding import AnalysisBinding
        binding = AnalysisBinding(self, self.data, ("ellipse",), self.other_busy)
        binding.actions = [self]
        binding.select_sources("peak", self._apply_scan)

    def import_scan_excel(self, *_args, on_records=None):
        if not self._idle():
            return
        if hasattr(self, "_reset_import_guard"):
            self._reset_import_guard()
        paths, _ = get_open_file_names(self, "选择区间寻峰 Excel", "", "Excel (*.xlsx *.xlsm *.xls)")
        if not paths:
            return
        guard = getattr(self,"_import_guard",None)
        if guard and not guard().allow(sources=len(paths),scan=True):
            return
        from .excel_intake import confirm_workbook
        def confirm(previews):
            approvals = []
            for path, digest, count in previews:
                approval = confirm_workbook(self, self.data, path, "peak", f"已识别 {count} 条数据。", digest=digest)
                if approval is None:
                    return
                approvals.append((path, approval))
            self._read_plot_data(_register_scan_books, approvals, on_result=complete, immediate=True)

        def complete(packet):
            records, errors = packet
            if errors:
                if not ask_yes_no(self, "部分 Excel 无法读取", "\n".join(errors[:12]) + "\n仍使用其余已读取的记录？"):
                    return
            (on_records or self._apply_scan)(records)
        self._read_plot_data(_preview_scan_books, list(paths), on_result=confirm, immediate=True)

    def _apply_scan(self, records):
        from .angle_scan_dialog import AngleScanDialog
        if not records:
            return
        dialog = AngleScanDialog(self, self.data, records)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._commit_scan_datasets(dialog.datasets)

    def _scan_indices(self,single):
        rows=sorted(self.selected_rows())
        if not self._idle():return []
        if not self._valid_scan_selection(rows) or (single and len(rows)!=1) or (not single and len(rows)<2):
            self.status.setText("请先选择一个扫描图层。" if single else "请选择至少两个扫描图层，不能包含普通曲线。");return []
        return rows

    def edit_scan(self):
        rows=self._scan_indices(True)
        if rows:self._scan_revision(rows)

    def append_scan(self):
        rows=self._scan_indices(True)
        if not rows:return
        source=self.spec["layers"][rows[0]]["source"]["series"]
        choice,ok=QInputDialog.getItem(self,"向所选扫描曲线添加数据","新峰点来源",["已有项目寻峰结果","导入寻峰 Excel"],0,False)
        if not ok:return
        def consume(records):
            idx=next((i for i,l in enumerate(self.spec["layers"]) if l["source"]["series"]==source),None)
            if idx is not None:self._scan_revision([idx],records)
        if choice=="导入寻峰 Excel":self.import_scan_excel(on_records=consume)
        else:
            from .analysis_binding import AnalysisBinding
            binding=AnalysisBinding(self,self.data,("ellipse",),self.other_busy);binding.actions=[self];binding.select_sources("peak",consume)

    def merge_scans(self):
        rows=self._scan_indices(False)
        if rows:self._scan_revision(rows)

    def _scan_revision(self,indices,new=()):
        import json
        from .angle_scan_dialog import AngleScanDialog
        scans=[self.spec["layers"][i]["source"]["scan"] for i in indices]
        kinds={s.get("kind","angle") for s in scans}
        if len(kinds)>1:
            self.status.setText("角度和位移扫描不能合成一条曲线。");return
        if kinds=={"position"}:
            from .position_scan_dialog import PositionScanDialog
            from application.position_scan import dataset
            from processing.position_identity import geometry
            try:
                if len(scans)>1 and any(s['metric']!=scans[0]['metric'] or s['value_basis']!=scans[0]['value_basis']
                                        or s['intensity_basis']!=scans[0]['intensity_basis'] for s in scans[1:]):
                    raise ProjectError("绘图量、物理基准或强度基准不同，不能将这些图层合并成同一条位移曲线。")
                records=[];seen=set()
                for s in scans:
                    old=self.data.analysis.resolve_sources(s["sources"],"peak")
                    dataset(self.data,{"scan":s},old)
                    for r in old:
                        key=json.dumps(r.metadata["analysis_source"],sort_keys=True)
                        if key not in seen:seen.add(key);records.append(r)
                for r in new:
                    if not geometry(r.metadata):raise ProjectError("追加记录不具备可信位移来源。")
                    key=json.dumps(r.metadata["analysis_source"],sort_keys=True)
                    if key not in seen:seen.add(key);records.append(r)
                if new and len(seen)==len(scans[0]["sources"]):self.status.setText("没有新增位置记录。");return
                draft=deepcopy(scans[0]);draft["settings"]["merge"]=len(indices)>1 or draft["settings"]["merge"]
                dlg=PositionScanDialog(self,self.data,records,previous=draft)
                if dlg.exec():self._commit_scan_datasets(dlg.datasets,replacing=indices[0],remove=indices[1:])
            except (ValueError,ProjectError) as exc:QMessageBox.warning(self,"位移扫描",str(exc))
            return
        options=[(s["metric"],s["settings"]) for s in scans]
        base=0
        if any(x!=options[0] for x in options):
            labels=[f'{i+1}. {s["name"]} · {s["metric"]} · {s["settings"]}' for i,s in enumerate(scans)]
            choice,ok=QInputDialog.getItem(self,"扫描设置不同","请选择结果曲线所用的绘图量、参考角、方向及波片解释。",labels,0,False)
            if not ok:return
            base=labels.index(choice)
        draft=deepcopy(scans[base]);draft["preserve_reference"]=len(indices)>1 or bool(new)
        draft["name"]=scans[0]["name"]
        records=[];angles=[];names=[];mapping=[];seen=set()
        def add(record,angle,group):
            ref=record.metadata["analysis_source"]
            key=json.dumps(ref,ensure_ascii=False,sort_keys=True)
            if key in seen:return
            seen.add(key);records.append(record);angles.append(angle);names.append(group)
        try:
            for s in scans:
                # Validate the saved projection BEFORE combining; a changed source cannot be silently substituted.
                old_records=self.data.analysis.resolve_sources(s["sources"],"peak")
                from application.angle_scan import scan_dataset
                scan_dataset(self.data,{"kind":"workbook","scan":s},old_records)
                for j,r in enumerate(old_records):
                    custom=s.get("custom_groups") or []
                    add(r,s["mechanical"][j],custom[j] if j<len(custom) else s.get("group",""))
                mapping.extend(s.get("group_map",[]))
            before=len(records)
            for r in new:add(r,r.mechanical_angle_deg if r.mechanical_angle_deg is not None else "","")
            if new and before==len(records):self.status.setText("所选记录已在曲线中；没有添加重复点。");return
            from processing.controller_identity import guard_curve
            guard_curve(records)
            draft.update(mechanical=angles,custom_groups=names,group_map=mapping)
            dlg=AngleScanDialog(self,self.data,records,previous=draft)
            if dlg.exec()==QDialog.DialogCode.Accepted:
                self._commit_scan_datasets(dlg.datasets,replacing=indices[0],remove=indices[1:])
        except (IndexError,ValueError,OSError,ProjectError) as exc:
            QMessageBox.warning(self,"扫描来源无法核对",str(exc))

    def _commit_scan_datasets(self, scans, *, replacing=None, remove=()):
        if not scans:
            return False
        candidate = deepcopy(self.spec)
        pending = list(self.datasets)
        focus = replacing if replacing is not None else len(pending)
        if replacing is not None:
            original = candidate["layers"][replacing]
            dataset = scans[0]
            old = original["source"]
            previous_name = old["scan"]["name"]
            # Same underlying curve after editing: don't replace its identity, style or hand-edited legend.
            from dataclasses import replace
            dataset = replace(dataset, source={**dataset.source, "series":old["series"]})
            original["source"] = deepcopy(dataset.source)
            if dataset.name != previous_name and original.get("label")==previous_name:
                original["label"] = dataset.name
            pending[replacing] = dataset
            for j in sorted(remove,reverse=True):
                del candidate["layers"][j];del pending[j]
            for extra in scans[1:]:
                l=deepcopy(original);l.update(source=deepcopy(extra.source),label=extra.figure_name)
                candidate["layers"].append(l);pending.append(extra)
        else:
            from application.plot_styles import style_layer
            for dataset in scans:
                index = len(pending)
                layer = layer_for(dataset,index)
                layer["mode"],layer["marker"] = "both","o"
                style = candidate["settings"].get("builtin_style")
                if style:
                    style_layer(layer,style,index)
                candidate["layers"].append(layer)
                pending.append(dataset)
        if replacing is not None:
            before, after = self.datasets[replacing], pending[replacing]
            old_scan, new_scan = before.source["scan"], after.source["scan"]
            units_changed = (old_scan["metric"] != new_scan["metric"] or
                             before.fields["value"] != after.fields["value"])
            direction_changed = old_scan["settings"] != new_scan["settings"]
            if units_changed or direction_changed:
                axes = candidate["settings"]["axes"]
                impacted = [a for a in candidate.get("annotations",[]) if a.get("visible",True)
                            and a.get("coordinate_mode","data") != "axes_fraction"]
                coords = (["left"] if units_changed else []) + (["x"] if direction_changed else [])
                manual = [axes[key] for key in coords if any(axes[key].get(k) is not None for k in ("limits","major","minor"))]
                if self.workspace_kind=="position" and not units_changed:
                    # Preserve explicitly authored annotations and labels. Only
                    # the numeric horizontal range/ticks are reset below.
                    impacted=[];manual=[]
                if impacted or manual:
                    if not ask_yes_no(self,"扫描坐标变化","新绘图量或扫描坐标基准会影响已有标注和刻度。隐藏数据坐标标注并恢复受影响轴的自动范围/刻度？"):
                        return False
                    for item in impacted:
                        item["visible"] = False
                    for axis in manual:
                        axis.update(limits=None,major=None,minor=None)
        if self.workspace_kind=="position":
            # All traces share a physical x-axis. Apply an explicitly selected
            # display basis/unit/zero atomically, without merging distinct series.
            from application.position_scan import dataset as position_dataset
            settings=scans[0].source["scan"]["settings"]
            keys=("unit","basis","zero_mode","zero_mm")
            try:
                for i,(layer,old) in enumerate(zip(candidate["layers"],pending,strict=True)):
                    source=deepcopy(layer["source"]);cfg=source["scan"]["settings"]
                    if any(cfg[k]!=settings[k] for k in keys):
                        cfg.update({k:settings[k] for k in keys})
                        pending[i]=position_dataset(self.data,source)
                        layer["source"]=deepcopy(pending[i].source)
            except (KeyError,ValueError,ProjectError) as exc:
                self.status.setText(f"其他图层缺少同一横坐标基准，未作更改：{exc}");return False
            old_cfg=next((x.source["scan"]["settings"] for x in self.datasets if x),{})
            if old_cfg and any(old_cfg.get(k)!=settings[k] for k in keys):
                candidate["settings"]["axes"]["x"].update(limits=None,major=None,minor=None)
        return self.commit_candidate(candidate,pending,selection=[focus])

    def add_excel(self):
        if not self._idle():
            return
        paths, _ = get_open_file_names(self, "选择用于绘图的 Excel", "", "Excel (*.xlsx *.xlsm *.xls)")
        if paths and self._reset_import_guard().allow(sources=len(paths), layers=len(paths)):
            self._read_plot_data(_load_groups, [{"kind": "external", "path": path} for path in paths], on_result=self._add_loaded)

    def _add_loaded(self, packet):
        groups, errors = packet
        if errors:
            detail = "\n".join(errors[:12])
            if not groups:
                QMessageBox.warning(self, "来源无法读取", detail)
                return
            if not ask_yes_no(self, "部分来源无法读取", detail+"\n是否只继续选择已成功读取的来源？"):
                return
        if groups:
            selected, x, y, label = select_series(self, groups, polar=self.kind == "polar", guard=self._import_guard())
            self.add_datasets(selected, x, y, label)

    def add_datasets(self, datasets, x=None, y=None, labels="{name}", *, preview_route=None):
        if not datasets or not self._import_guard().allow(layers=len(datasets)):
            return
        candidate = deepcopy(self.spec)
        before = len(candidate["layers"])
        for data in datasets:
            index = len(candidate["layers"])
            name = data.legend_from_template(labels, index + 1)
            layer = layer_for(data, index, x=x, y=y, label=name)
            key = self.spec["settings"].get("builtin_style")
            if key:
                from application.plot_styles import style_layer
                style_layer(layer, key, index)
            if preview_route is not None:
                mode = preview_route.styles.get(data.source.get("series"))
                if mode:
                    layer.update(mode=mode, line="-", marker="o")
            candidate["layers"].append(layer)
        if (not before or (preview_route is not None and preview_route.ellipse)) and all(
            d.fields[layer["x_key"]].dimension == d.fields[layer["y_key"]].dimension == "ellipse_xy"
            for d, layer in zip(datasets, candidate["layers"][before:])
        ):
            candidate["settings"]["equal_axes"]=True
        merged = [*self.datasets,*datasets]
        if hasattr(self,"commit_candidate"):
            self.commit_candidate(candidate, merged, [before])
        else:
            self.spec, self.datasets = candidate, merged
            self.changed(before)
        self._plot_import_budget = None

    def edit_layer(self):
        index = self.current_index()
        if index is None or self.datasets[index] is None:
            self.status.setText("请选择可读取的图层。")
            return
        dialog = LayerDialog(self, self.spec["layers"][index], self.datasets[index],
                             polar=self.spec["settings"]["kind"] == "polar")
        if dialog.exec() == dialog.DialogCode.Accepted:
            candidate = deepcopy(self.spec)
            candidate["layers"][index] = dialog.value()
            self.apply_plot_change(candidate)

    def replace_source(self):
        index = self.current_index()
        if index is None or not self._idle():
            return
        rows = select_catalog_sources(self, self.data.catalog)
        if len(rows) != 1:
            self.status.setText("请选择一个数据来源及其版本。")
            return

        def apply(packet):
            groups, errors = packet
            if not groups:
                self.status.setText("；".join(errors))
                return
            selected, x, y, _ = select_series(self, groups, polar=self.kind == "polar")
            if len(selected) != 1:
                self.status.setText("请选择一个系列作为图层的新来源。")
                return
            new = selected[0]
            previous = self.spec["layers"][index]
            candidate = deepcopy(self.spec)
            candidate["layers"][index] = {**previous, "source": dict(new.source),
                                          "x_key": x or new.preferred[0], "y_key": y or new.preferred[1]}
            original = self.datasets[index]
            if previous.get("y_offset",0) and original is not None:
                old_field=original.fields[previous["y_key"]]
                new_field=new.fields[candidate["layers"][index]["y_key"]]
                if (old_field.dimension,old_field.unit)!=(new_field.dimension,new_field.unit):
                    if not ask_yes_no(self,"更换来源","新来源的 Y 物理量或单位不同，需重置原垂直偏移。是否继续？"):
                        return
                    candidate["layers"][index]["y_offset"]=0
            pending = list(self.datasets)
            pending[index] = new
            self.commit_candidate(candidate, pending, selection=[index])

        if ask_yes_no(self, "更换图层来源", "改变版本或数据对象会改变该图层的数值。是否继续？"):
            self._read_plot_data(_load_groups, self._references(rows), on_result=apply)

    def move(self, offset):
        index = self.current_index()
        if index is None or not 0 <= index+offset < len(self.datasets):
            return
        target = index + offset
        for values in (self.datasets, self.spec["layers"]):
            values[target], values[index] = values[index], values[target]
        self.changed(target)

    def remove(self):
        rows = set(self.selected_rows())
        if not rows:
            return
        candidate = deepcopy(self.spec)
        candidate["layers"] = [layer for i, layer in enumerate(candidate["layers"]) if i not in rows]
        datasets = [ds for i, ds in enumerate(self.datasets) if i not in rows]
        selected = [min(min(rows), len(datasets)-1)] if datasets else []
        self.commit_candidate(candidate, datasets, selection=selected)

    def settings(self):
        dialog = PlotSettingsDialog(self, self.spec["settings"], fixed_kind=True)
        if dialog.exec() == dialog.DialogCode.Accepted:
            candidate = deepcopy(self.spec)
            candidate["settings"] = dialog.value()
            self.apply_plot_change(candidate)

    def _confirm_discard(self):
        return not self.dirty or ask_yes_no(self, "绘图有未保存的修改", "放弃当前未保存的绘图修改？")

    def new_plan(self):
        if not self._idle():
            return
        def use():
            self.spec, self.datasets = self._new_spec(), []
            self.plan, self.name, self.dirty = None, "", False
            self._reset_history()
            self.refresh()
        if self.confirm_close(use):
            use()

    def _pick_plan(self, title):
        plans = self.data.plots.plans
        rows = []
        for row in plans.list():
            try:
                _, spec = plans.load(row["id"])
                if editor_for_spec(spec) == self.workspace_kind:
                    rows.append(row)
            except (KeyError, ValueError, ProjectError):
                self.status.setText(f"绘图方案「{row['name']}」格式不完整，无法打开。")
        return pick_named(self, plans, title, rows=rows)

    def choose_plan(self):
        saved = self._pick_plan("打开绘图方案")
        if saved:
            self.open_plan(saved["id"])

    def open_plan(self, identifier):
        if not self._idle():
            return
        loaded = None

        def use(packet):
            nonlocal loaded
            name, spec, datasets, errors = packet
            if errors:
                self.status.setText("；".join(errors[:5]))
                return
            if editor_for_spec(spec)!=self.workspace_kind:
                self.status.setText("该绘图方案不属于当前工作区。");return
            loaded = name, normalize_plot_spec(spec), datasets

        def finish():
            if loaded is None:
                return
            def apply():
                self.name, self.spec, self.datasets = loaded
                self.plan = identifier
                self._reset_history()
                self.refresh()
            if self.confirm_close(apply):
                apply()

        self._worker(_read_plan, identifier, on_result=use, on_finished=finish, title="打开绘图方案")

    def save_plan(self, *, as_new=False, on_saved=None):
        if not self._idle():
            return
        identifier = None if as_new else self.plan
        name = self.name
        if not identifier:
            name, ok = QInputDialog.getText(self, "保存绘图方案", "名称", text=self.name)
            if not ok:
                return
        previous = deepcopy(self.spec)
        if any(layer["source"]["kind"] == "external" for layer in previous["layers"]):
            if not ask_yes_no(self, "保存外部 Excel 来源",
                              "保存方案时将 Excel 副本登记到当前项目，便于重开或跨机使用。是否继续？"):
                return

        saved = False

        def done(packet):
            nonlocal saved
            self.plan, self.spec = packet
            self.name, self.dirty = name.strip(), False
            self._saved_spec = deepcopy(self.spec)
            self._last_state = self._snapshot()
            self.refresh()
            self.status.setText(f"已保存绘图方案 · {self.name}")
            saved = True

        def finished():
            if saved and on_saved:
                on_saved()

        self._worker(_save_plan, identifier, name, previous, on_result=done, on_finished=finished,
                     title="保存绘图方案")

    def delete_plan(self):
        if not self._idle():
            return
        saved = self._pick_plan("删除绘图方案")
        if saved and ask_yes_no(self, "删除绘图方案", f"删除「{saved['name']}」？"):
            try:
                self.data.plots.plans.delete(saved["id"])
            except (OSError, ValueError, ProjectError) as exc:
                QMessageBox.warning(self, "删除绘图方案", str(exc))
                return
            if saved["id"] == self.plan:
                self.plan, self.name = None, ""
                self._saved_spec = None
                self.dirty = bool(self.spec["layers"])
                self.refresh()

    def template_actions(self):
        from .template_dialog import TemplateDialog
        dialog = TemplateDialog(self)
        if dialog.exec():
            self.apply_plot_change(normalize_plot_spec(dialog.value()))

    def open_export_folder(self):
        try:
            path = export_parent(self.root_path, self.root_path, mode="default")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise ProjectError(f"无法打开文件夹：{path}")
        except (ProjectError, OSError) as exc:
            self.status.setText(str(exc))

    def export(self, mode):
        if not self._idle():
            return
        kinds = tuple(key for key, option in self.export_options.items() if option.isChecked())
        image_format, scope = self.image_format.currentData(), self.data_scope.currentData()
        try:
            export_selection(self.spec, self.datasets, kinds, image_format, scope)
        except ProjectError as exc:
            self.status.setText(str(exc))
            return
        folder = self.root_path
        if mode == "custom":
            value = get_existing_directory(self, "选择导出位置", str(self.root_path / "导出"))
            if not value:
                return
            folder = Path(value)

        if self.dirty or not self.plan:
            self.save_plan(on_saved=lambda: self._export_saved(kinds, mode, folder, image_format, scope))
            return
        self._export_saved(kinds, mode, folder, image_format, scope)

    def _export_saved(self, kinds, mode, folder, image_format, scope):
        def exported(output):
            self.status.setText(f"已导出 · {output}")
            QMessageBox.information(self, "绘图导出完成", str(output))

        self._worker(_export, deepcopy(self.spec), list(self.datasets), kinds, mode, folder,
                     image_format, self.plan, scope, on_result=exported,
                     title="导出绘图")

    def confirm_close(self, retry):
        if not self.dirty:
            return True
        buttons = QMessageBox.StandardButton
        decision = QMessageBox.question(self, "保存绘图方案", "当前绘图有未保存的修改。",
                                        buttons.Save | buttons.Discard | buttons.Cancel)
        if decision == buttons.Save:
            self.save_plan(on_saved=retry)
        return decision == buttons.Discard


class ProjectPlotTabs(QTabWidget):
    """Independent editors sharing only the project service."""

    def __init__(self, data, other_busy):
        super().__init__()
        self.data = data
        self.editors = {}
        self._close_approved = False
        for kind, title in (("cartesian", "直角坐标绘图"), ("polar", "极坐标绘图"), ("position", "位移扫描绘图")):
            page = ProjectPlotWorkspace(data, other_busy, kind)
            self.editors[kind] = page
            self.addTab(page, title)

    @property
    def dirty(self):
        return any(page.dirty for page in self.editors.values())

    @property
    def plan(self):
        return self.currentWidget().plan

    def view_state(self):
        return {"active": self.currentIndex(), "plans": {kind: page.plan for kind, page in self.editors.items()}}

    def restore_view(self, state):
        # Use a queue so the existing project task dispatcher is never re-entered.
        from PySide6.QtCore import QTimer
        queue = [(kind, identifier) for kind, identifier in state.get("plans", {}).items()
                 if identifier and kind in self.editors]
        def restore_next():
            if has_running_analysis_tasks():
                QTimer.singleShot(80, self, restore_next)
                return
            if queue:
                kind, identifier = queue.pop(0)
                try:
                    target = self.editors[kind]
                    if not target.dirty and target.plan is None and not target.spec["layers"]:
                        target.open_plan(identifier)
                except (ProjectError, ValueError, OSError):
                    pass
                QTimer.singleShot(80, self, restore_next)
            else:
                self.setCurrentIndex(max(0, min(self.count()-1, int(state.get("active", 0)))))
        restore_next()

    def target(self, spec):
        return self.editors[editor_for_spec(spec)]

    def add_project_rows(self, rows, **kwargs):
        # The project browser's generic plotting command targets ordinary two-dimensional data.
        target = self.editors["cartesian"]
        self.setCurrentWidget(target)
        target.add_project_rows(rows, **kwargs)

    def open_plan(self, identifier):
        _, spec = self.data.plots.plans.load(identifier)
        target = self.target(spec)
        self.setCurrentWidget(target)
        target.open_plan(identifier)

    def confirm_close(self, retry):
        if self._close_approved:
            self._close_approved = False
            return True
        pending = []
        buttons = QMessageBox.StandardButton
        for kind, page in self.editors.items():
            if not page.dirty:
                continue
            title = self.tabText(self.indexOf(page))
            decision = QMessageBox.question(self, "保存绘图方案",
                                            f"「{title}」有未保存的修改。",
                                            buttons.Save | buttons.Discard | buttons.Cancel)
            if decision == buttons.Cancel:
                return False
            if decision == buttons.Save:
                pending.append(page)
        if not pending:
            return True
        def save_next():
            if pending:
                pending.pop(0).save_plan(on_saved=save_next)
            else:
                self._close_approved = True
                try:
                    retry()
                finally:
                    self._close_approved = False
        save_next()
        return False
