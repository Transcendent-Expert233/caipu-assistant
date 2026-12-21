# -*- coding: utf-8 -*-

from __future__ import annotations

import os
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from threading import Event
from dataclasses import replace
from PySide6.QtWidgets import QTabBar
from application.analysis_display import describe, asset_id, source_fields

import numpy as np
import matplotlib
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTabWidget,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from gui.project_manager.sections import SECTIONS
from infrastructure.project.files import ProjectError
from gui.widgets import theme
from gui.widgets.button_styles import style_auxiliary_action_button, style_primary_action_button

from gui.widgets.scroll_layout import (
    configure_page_scroll_area,
    configure_table_scrollbars,
)

from gui.widgets.file_dialogs import get_open_file_names, get_existing_directory

from gui.widgets.plot_canvas import FigureCanvasQTAgg as FigureCanvas
from gui.widgets.table_layout import (
    configure_scrollable_table,
    configure_table_height_policy,
)
from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    create_export_settings_layout,
)
from gui.widgets.matplotlib_toolbar import COLOR_EXPORT_HINT, SvgPreferredNavigationToolbar as NavigationToolbar
from matplotlib.figure import Figure
from matplotlib.colors import to_hex

from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    ImageExportSizeWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    distinct_parent_directories,
    filter_new_import_paths,
    set_uniform_button_width,
    style_export_button,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.no_wheel_spinbox import NoWheelComboBox, NoWheelDoubleSpinBox
from utils.output_paths import unique_timestamped_output_dir
from processing.experiment_type import record_experiment_type_number
from processing.polarization_tasks import (
    calculate_handedness,
    draw_ellipse,
    draw_fit_curve,
    draw_overlay_ellipse,
    draw_overlay_fit,
    draw_overlay_polar,
    draw_polar,
    export_polarization_package,
    fit_selected_peak_data,
    load_peak_workbooks,
)
from processing.polarization_analysis import (
    ANALYSIS_METRIC_HALF_AREA,
    ANALYSIS_METRIC_PEAK_HEIGHT,
    PeakDatum,
    analysis_metric_label,
    analysis_metric_short_label,
    analysis_value_for_datum,
    analyzer_angle_from_hwp_scan,
    analyzer_angle_from_polarizer_scan,
    set_imin_data_min_override,
    normalized_ellipse_xy,
)



def _imin_override_help(symbol):
    minimum = f"{symbol}min"
    return (f"仅当当前峰区间按拟合 {minimum} 无法正常绘制理论椭圆时，再勾选此项；"
            "可以正常绘制时请保持不勾选。"
            f"勾选后仅替换理论椭圆使用的 {minimum}，并据此更新轴比；拟合结果、长轴角和 R² 保持不变。")


class ColorOnlyExportToolbar(NavigationToolbar):
    """说明预览图样式与正式导出图片的关系。"""

    def __init__(self, canvas, parent=None):
        super().__init__(canvas, parent)
        self.setToolTip(COLOR_EXPORT_HINT)
        self.set_action_hint("edit_parameters", COLOR_EXPORT_HINT)


class EllipticalPolarizationTab(QWidget):
    """椭圆偏振光分析页面。"""

    def __init__(self, config_manager, parent=None, *, project_data=None, project_busy=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.project_analysis = None
        self._project_imin_defaults = []
        if project_data is not None:
            from gui.project_manager.analysis_binding import AnalysisBinding
            self.project_analysis = AnalysisBinding(self, project_data, ("ellipse", "qwp"), project_busy or (lambda: False))

        self.peak_data: list[PeakDatum] = []
        self.peak_excel_paths: list[Path] = []
        self.manual_angles: dict[tuple[str, str], float] = {}
        self.selected_data: list[PeakDatum] = []
        self.fit_results = []
        self.fit_handedness = {}
        self.fit_input_rows = []
        self.batch_outputs = []
        self.group_assignments = {}
        self._group_views = {}
        self._active_analysis_kind=None
        self._active_group_view = None
        self._source_cards = {}
        self._selection_memory = {}
        self._catalog_labels = {}
        self._catalog_members = {}
        self.angle_groups = []
        self.angle_overrides = {}
        self._batch_cancel = Event()
        self._professional_job_token=None

        self.qwp_data: list[PeakDatum] = []
        self.qwp_paths: list[Path] = []
        self.qwp_assignments: dict[tuple, str | None] = {}
        self.handedness_results = []

        self._tree_updating = False
        self._selection_applied = False
        self._angle_table_updating = False
        self._fit_table_updating = False
        self._analysis_workers = []
        # 保存用户在预览图中调整的曲线颜色；其他交互显示设置保留在预览中。
        self._plot_color_overrides = {}
        self._preview_color_context = []
        self._build_ui()
        self._connect_signals()
        if self.project_analysis:
            binding = self.project_analysis
            binding.source_button(self.load_peak_button, "选择项目寻峰结果", "peak", self._add_project_peaks)
            binding.source_button(self.load_qwp_button, "选择项目 QWP 寻峰结果", "peak",
                                  lambda records: self._add_project_peaks(records, qwp=True))
            binding.export_buttons(self.export_button, self._export_results, self.export_origin_check, kind="ellipse")
        self.export_handedness_check.hide()
        self._update_analysis_metric_ui()
        # 数据树中的勾选先形成待应用选择；确认后重建角度表并据此执行拟合。
        self.run_fit_button.setEnabled(False)

    @staticmethod
    def _checked_item(text, checked=True):
        item = QTreeWidgetItem([text])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel("椭圆偏振光分析")
        theme.heading(title)
        description = QLabel(
            "导入“光谱处理 → 区间寻峰”结果，分析峰高或半峰面积随偏振角的变化并拟合椭圆偏振参数；"
            "也可使用 QWP ±45° 数据判断旋性；本页无需连接 LightField 或 Kinesis。"
        )
        description.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(description)
        convention = QLabel(
            "统一角度与旋性约定：从探测器一侧迎着入射光看；s 偏振方向为 x 轴和 0°，"
            "p 偏振方向为 y 轴和 +90°；逆时针为正角度，顺时针为负角度。"
            "旋性采用同一观察方向：顺时针电场旋转为 RCP / 右旋，逆时针为 LCP / 左旋。"
        )
        convention.setWordWrap(True)
        theme.set_status(convention, "info")
        outer.addWidget(convention)

        self.analysis_tabs = QTabWidget()
        outer.addWidget(self.analysis_tabs, 1)
        scroll = QScrollArea()
        configure_page_scroll_area(scroll)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # A
        source_group = QGroupBox("A. 读取区间寻峰结果" if self.project_analysis else "A. 读取区间寻峰结果 Excel")
        source_layout = QVBoxLayout(source_group)
        source_actions = QHBoxLayout()
        self.load_peak_button = QPushButton("导入区间寻峰结果（Excel）")
        self.clear_peak_button = QPushButton("清空已读取数据")
        style_auxiliary_action_button(self.load_peak_button)
        set_uniform_button_width(self.load_peak_button, self.clear_peak_button)
        self.load_peak_button.setToolTip(
            "可一次选择一个或多个由“区间寻峰”导出的 peak_search_results.xlsx。"
        )
        self.clear_peak_button.setToolTip("清空本页已读取的主分析峰值数据和当前拟合结果。")
        self.analysis_metric_combo = NoWheelComboBox()
        self.analysis_metric_combo.addItem("峰高", ANALYSIS_METRIC_PEAK_HEIGHT)
        self.analysis_metric_combo.addItem("半峰面积（FWHM）", ANALYSIS_METRIC_HALF_AREA)
        self.analysis_metric_combo.setCurrentIndex(0)
        self.analysis_metric_combo.setMinimumWidth(190)
        self.analysis_metric_combo.setToolTip(
            "选择椭圆偏振拟合和 QWP 旋性判断使用的分析量。默认使用峰高。"
            "半峰面积使用区间寻峰结果中的 IR 波数域 FWHM 积分面积；"
            "需要在区间寻峰时先勾选‘计算半峰面积（FWHM 区间）’。"
        )
        self.source_status = QLabel("尚未读取峰值结果")
        source_actions.addWidget(self.load_peak_button)
        source_actions.addWidget(self.clear_peak_button)
        source_actions.addSpacing(18)
        source_actions.addWidget(QLabel("分析量："))
        source_actions.addWidget(self.analysis_metric_combo)
        source_actions.addStretch()
        source_actions.addWidget(self.source_status)
        source_layout.addLayout(source_actions)
        layout.addWidget(source_group)

        # B
        select_group = QGroupBox("B. 选择参与分析的文件与峰区间")
        select_layout = QVBoxLayout(select_group)
        select_actions = QHBoxLayout()
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.apply_selection_button = QPushButton("确认所选数据并生成角度表")
        style_primary_action_button(self.apply_selection_button)
        self.apply_selection_button.setEnabled(False)
        self.select_all_button.setToolTip("勾选所有实验类型中的光谱和峰区间。")
        self.select_none_button.setToolTip("取消全部峰数据选择。")
        self.apply_selection_button.setToolTip(
            "确认当前勾选的数据，并为这些来源文件生成机械角度表。"
        )
        select_actions.addWidget(self.select_all_button)
        select_actions.addWidget(self.select_none_button)
        self.expand_sources = QPushButton("展开全部"); self.collapse_sources = QPushButton("折叠全部")
        select_actions.addWidget(self.expand_sources); select_actions.addWidget(self.collapse_sources)
        select_actions.addStretch(1)
        select_layout.addLayout(select_actions)
        add_output_action_row(select_layout, [self.apply_selection_button])

        self.peak_scope = NoWheelComboBox(); self.peak_scope.addItem("全部实验类型",None)
        self.bulk_peak = NoWheelComboBox()
        self.bulk_pick = QPushButton("勾选此峰"); self.bulk_clear = QPushButton("取消此峰")
        bulk = QHBoxLayout()
        for control in (self.peak_scope,self.bulk_peak,self.bulk_pick,self.bulk_clear): bulk.addWidget(control)
        select_layout.addLayout(bulk)

        self.selection_tree = QTreeWidget()
        configure_table_scrollbars(self.selection_tree)
        self.selection_tree.setHeaderLabels(["实验类型 / 光谱名称","峰区间及范围","峰高","已知机械角度"])
        self.selection_tree.setAlternatingRowColors(True)
        self.selection_tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.selection_tree.header().setStretchLastSection(False)
        for col,width in enumerate((300,255,120,120)): self.selection_tree.setColumnWidth(col,width)
        self.selection_tree.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.selection_tree.setMinimumHeight(260)
        self.selection_tree.setToolTip(
            "按实验类型、光谱及峰区间勾选；拖动列边界调宽，悬停查看完整来源。"
        )
        select_layout.addWidget(self.selection_tree)
        layout.addWidget(select_group)

        # C
        angle_group = QGroupBox("C. 设置测量方式、机械角度与角度换算")
        angle_layout = QVBoxLayout(angle_group)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("测量方式："))
        self.polarizer_mode_radio = QRadioButton("旋转偏振片")
        self.hwp_mode_radio = QRadioButton("固定偏振片，旋转半波片")
        self.polarizer_mode_radio.setChecked(True)
        self.polarizer_mode_radio.setToolTip(
            "待测椭圆偏振光直接通过旋转的线偏振片；来源记录的机械角度按偏振片实际旋转方向换算。"
        )
        self.hwp_mode_radio.setToolTip(
            "待测光先通过旋转 HWP，再通过固定偏振片；HWP 机械角会自动换算成输入侧的等效检偏角。"
        )
        mode_row.addWidget(self.polarizer_mode_radio)
        mode_row.addWidget(self.hwp_mode_radio)
        mode_row.addStretch()
        angle_layout.addLayout(mode_row)

        self.mode_stack = QStackedWidget()
        self.mode_stack.addWidget(self._build_polarizer_settings())
        self.mode_stack.addWidget(self._build_hwp_settings())
        angle_layout.addWidget(self.mode_stack)
        self.initial_mechanical_label = QLabel("当前扫描第一点机械角：尚未载入角度表")
        self.initial_mechanical_label.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:5px;}"
        )
        self.initial_mechanical_label.setToolTip(
            "这个角度自动取下方角度表第一行，不需要单独输入；它只作为计算连续机械角差的起点。"
        )
        angle_layout.addWidget(self.initial_mechanical_label)

        quick_group = QGroupBox("机械角度手动修正与快速填写")
        quick_layout = QVBoxLayout(quick_group)
        quick_layout.setSpacing(6)
        self.quick_start_spin = NoWheelDoubleSpinBox()
        self.quick_step_spin = NoWheelDoubleSpinBox()
        for spin in (self.quick_start_spin, self.quick_step_spin):
            spin.setRange(-3600.0, 3600.0)
            spin.setDecimals(1)
            spin.setSuffix("°")
            spin.setFixedWidth(125)
        self.quick_start_spin.setValue(0.0)
        self.quick_step_spin.setValue(5.0)
        self.quick_start_spin.setToolTip("快速填写时，角度表第一行使用的机械角度。")
        self.quick_step_spin.setToolTip(
            "快速填写时相邻两行机械角度的增量；可为负数，例如顺序为 30、25、20 时填写 -5。"
        )
        self.quick_fill_button = QPushButton("按当前表格顺序填写起始点与步长")
        self.quick_fill_button.setToolTip(
            "按角度表当前行顺序填写：第 n 行 = 起始点 + n×步长。"
            "适合等间隔测量，或需要按统一起始点和步长重新填写机械角度的情况。"
        )
        self.reparse_angle_button = QPushButton("重新按文件名解析角度")
        self.reparse_angle_button.setToolTip(
            "放弃当前手动角度，重新从来源元数据和文件名中的 xxdeg 解析机械角度。"
        )
        quick_row = QHBoxLayout()
        quick_row.addWidget(QLabel("起始点："))
        quick_row.addWidget(self.quick_start_spin)
        quick_row.addSpacing(12)
        quick_row.addWidget(QLabel("步长："))
        quick_row.addWidget(self.quick_step_spin)
        quick_row.addSpacing(12)
        quick_row.addWidget(self.quick_fill_button)
        quick_row.addWidget(self.reparse_angle_button)
        quick_row.addStretch(1)
        quick_layout.addLayout(quick_row)
        angle_layout.addWidget(quick_group)

        group_tools = QHBoxLayout()
        self.angle_group_combo = NoWheelComboBox()
        self.angle_group_combo.setAccessibleName("查看并编辑实验组角度")
        self.angle_group_combo.addItem("全部已选来源", None)
        self.angle_override_button = QPushButton("设置本组参数…")
        self.angle_override_button.setEnabled(False)
        self.angle_reset_button = QPushButton("恢复公共参数")
        self.angle_reset_button.setEnabled(False)
        self.angle_override_state = QLabel("")
        self.angle_tabs = QTabBar(); self.angle_tabs.setUsesScrollButtons(True); self.angle_tabs.setExpanding(False)
        self.angle_tabs.setAccessibleName("按实验类型切换角度表"); angle_layout.addWidget(self.angle_tabs)
        self.angle_group_combo.hide()
        self.angle_tabs.currentChanged.connect(self.angle_group_combo.setCurrentIndex)
        group_tools.addStretch()
        group_tools.addWidget(self.angle_override_button)
        group_tools.addWidget(self.angle_reset_button)
        group_tools.addWidget(self.angle_override_state)
        if self.project_analysis:
            angle_layout.addLayout(group_tools)
        else:
            for control in (self.angle_group_combo, self.angle_override_button, self.angle_reset_button, self.angle_override_state):
                control.hide()
        self.angle_table = QTableWidget(0, 5)
        self.angle_table.setHorizontalHeaderLabels(
            ["来源详情", "光谱名称", "波片类型", "机械角度 / °", "等效检偏角 / °"]
        )
        configure_table_height_policy(self.angle_table, populated_min_height=250)
        self.angle_table.setToolTip(
            "“机械角度”可直接双击修改；“等效检偏角”由测量方式和上方参数自动计算。"
            "拟合使用等效检偏角，原机械角仍会保存在导出结果中。"
        )
        configure_scrollable_table(
            self.angle_table,
            {0: 100, 1: 320, 2: 130, 3: 150, 4: 160},
            content_columns=(1,),
            no_elide_columns=(1,),
        )
        self.angle_table.setColumnHidden(0,True)
        angle_layout.addWidget(self.angle_table)
        layout.addWidget(angle_group)

        # D
        fit_group = QGroupBox("D. 分析量角分布、拟合曲线与理论椭圆")
        fit_layout = QVBoxLayout(fit_group)

        fit_actions = QHBoxLayout()
        self.run_fit_button = QPushButton("执行椭圆偏振分析")
        style_primary_action_button(self.run_fit_button)
        self.run_fit_button.setToolTip(
            "按峰区间分组拟合 I(α)。旋转偏振片时直接使用实际检偏角；"
            "HWP 模式先换算成等效检偏角。"
        )
        self.normalize_intensity_check = QCheckBox("分析量角分布归一化")
        self.normalize_intensity_check.setChecked(True)
        self.normalize_intensity_check.setToolTip(
            "默认勾选。绘制角分布和拟合曲线时，把当前峰区间的实验数据和拟合曲线"
            "除以共同最大值，便于比较不同峰区间。拟合本身仍使用当前所选分析量的原始数值，不改变 R² 和椭圆参数。"
        )
        self.imin_override_peak_combo = NoWheelComboBox()
        self.imin_override_peak_combo.setMinimumWidth(300)
        self.imin_override_peak_combo.setEnabled(False)
        self.imin_override_peak_combo.setToolTip(
            "选择要应用 Imin 强制设置的峰区间。每个峰区间的设置彼此独立。"
        )
        self.imin_override_check = QCheckBox("强制 Imin=实测最小值")
        self.imin_override_check.setEnabled(False)
        self.imin_override_check.setToolTip(_imin_override_help("I"))

        fit_actions.addWidget(self.normalize_intensity_check)
        fit_actions.addSpacing(18)
        self.imin_setting_label = QLabel("Imin 设置峰区间：")
        fit_actions.addWidget(self.imin_setting_label)
        fit_actions.addWidget(self.imin_override_peak_combo)
        fit_actions.addWidget(self.imin_override_check)
        fit_actions.addStretch()
        fit_layout.addLayout(fit_actions)
        self.batch_fit_check = QCheckBox("按实验类型分别拟合与绘制理论椭圆")
        self.batch_fit_check.setChecked(True)
        self.batch_fit_check.setVisible(self.project_analysis is not None)
        self.batch_fit_check.setToolTip("按项目中的实验归属分别拟合。若同组含重复机械角，请选择一个采集轮次。")
        fit_layout.addWidget(self.batch_fit_check)
        self.cancel_batch_button = QPushButton("停止后续实验组")
        self.cancel_batch_button.hide()
        self.cancel_batch_button.setToolTip("当前实验组会完成保存，其余实验组保持未执行。")
        self.cancel_batch_button.clicked.connect(self._batch_cancel.set)
        add_output_action_row(fit_layout, [self.run_fit_button, self.cancel_batch_button])

        preview_mode_row = QHBoxLayout()
        self.single_preview_radio = QRadioButton("单峰区间预览")
        self.overlay_preview_radio = QRadioButton("多峰区间重合预览")
        self.compare_radio = QRadioButton("多实验类型同峰对比")
        self.single_preview_radio.setChecked(True)
        self.preview_peak_combo = NoWheelComboBox()
        self.preview_peak_combo.setMinimumWidth(300)
        self.preview_peak_combo.setToolTip("单峰预览模式下选择要显示的峰区间。")
        preview_mode_row.addWidget(self.single_preview_radio)
        preview_mode_row.addWidget(self.preview_peak_combo)
        preview_mode_row.addSpacing(20)
        preview_mode_row.addWidget(self.overlay_preview_radio)
        preview_mode_row.addWidget(self.compare_radio)
        preview_mode_row.addStretch()
        fit_layout.addLayout(preview_mode_row)
        self.compare_peak=NoWheelComboBox(); self.compare_groups=QListWidget(); self.compare_groups.setMaximumHeight(100)
        self.compare_hint=QLabel("同峰比较按名称及上下限精确匹配；归一化时各组实测量与拟合曲线共用该组最大值。")
        self.compare_hint.setWordWrap(True)
        for c in (self.compare_peak,self.compare_groups,self.compare_hint): fit_layout.addWidget(c); c.hide()

        self.overlay_peak_list = QListWidget()
        self.overlay_peak_list.setMaximumHeight(110)
        self.overlay_peak_list.setMinimumWidth(520)
        self.overlay_peak_list.setToolTip(
            "勾选两个或更多峰区间后选择“多峰区间重合预览”，即可在三张图中同时比较。"
        )
        self.overlay_select_all_button = QPushButton("全选重合峰")
        self.overlay_select_none_button = QPushButton("清空重合峰")
        add_output_action_row(
            fit_layout, [self.overlay_select_all_button, self.overlay_select_none_button]
        )
        overlay_row = QHBoxLayout()
        overlay_row.addWidget(QLabel("重合显示峰区间："))
        overlay_row.addWidget(self.overlay_peak_list, 1)
        fit_layout.addLayout(overlay_row)

        self.batch_result_combo = NoWheelComboBox()
        self.batch_result_combo.setAccessibleName("选择实验组结果")
        self.batch_result_combo.hide()
        self.fit_result_table = QTableWidget(0, 11)
        self.fit_result_table.setHorizontalHeaderLabels(
            [
                "峰区间",
                "数据点数",
                "Imax",
                "拟合 Imin",
                "实测最小值",
                "强制 Imin=实测最小值",
                "椭圆采用 Imin",
                "b/a",
                "长轴角 / °",
                "R²",
                "说明",
            ]
        )
        configure_table_height_policy(self.fit_result_table, populated_min_height=210)
        configure_scrollable_table(
            self.fit_result_table,
            {0: 150, 1: 100, 2: 110, 3: 110, 4: 110, 5: 180, 6: 150, 7: 100, 8: 150, 9: 100, 10: 360},
            content_columns=(0, 10),
        )
        self.fit_result_table.setToolTip(_imin_override_help("I"))
        result_row = QHBoxLayout(); result_row.addWidget(QLabel("查看实验类型：")); result_row.addWidget(self.batch_result_combo,1)
        fit_layout.insertLayout(3,result_row)
        fit_layout.addWidget(self.fit_result_table)

        preview_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.polar_figure = Figure(figsize=(5.8, 5.0))
        self.polar_canvas = FigureCanvas(self.polar_figure)
        self.fit_curve_figure = Figure(figsize=(5.8, 5.0))
        self.fit_curve_canvas = FigureCanvas(self.fit_curve_figure)
        self.ellipse_figure = Figure(figsize=(5.8, 5.0))
        self.ellipse_canvas = FigureCanvas(self.ellipse_figure)

        self.polar_toolbar = ColorOnlyExportToolbar(self.polar_canvas, self)
        self.fit_curve_toolbar = ColorOnlyExportToolbar(self.fit_curve_canvas, self)
        self.ellipse_toolbar = ColorOnlyExportToolbar(self.ellipse_canvas, self)
        for toolbar in (self.polar_toolbar, self.fit_curve_toolbar, self.ellipse_toolbar):
            toolbar.setToolTip(
                "可使用放大、平移和复位工具查看图像细节。"
                "工具栏中的曲线颜色调整会应用到导出图片，其余绘图样式采用本页的标准导出设置。"
            )

        def _preview_panel(toolbar, canvas):
            panel = QWidget()
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(0, 0, 0, 0)
            panel_layout.setSpacing(2)
            panel_layout.addWidget(toolbar)
            panel_layout.addWidget(canvas, 1)
            return panel

        preview_splitter.addWidget(_preview_panel(self.polar_toolbar, self.polar_canvas))
        preview_splitter.addWidget(_preview_panel(self.fit_curve_toolbar, self.fit_curve_canvas))
        preview_splitter.addWidget(_preview_panel(self.ellipse_toolbar, self.ellipse_canvas))
        preview_splitter.setSizes([560, 560, 560])
        preview_splitter.setMinimumHeight(540)
        preview_splitter.setStretchFactor(0, 1)
        preview_splitter.setStretchFactor(1, 1)
        preview_splitter.setStretchFactor(2, 1)
        fit_layout.addWidget(preview_splitter)
        layout.addWidget(fit_group)

        # E
        qwp_group = QGroupBox("A. 四分之一波片旋性判定")
        qwp_layout = QVBoxLayout(qwp_group)
        self.qwp_note = QLabel(
            "光路：待测椭圆偏振光 → QWP → 固定偏振片 → 探测器。"
            "QWP 快轴相对固定偏振片透光轴设为 ±45°，角度方向按页面顶部约定。定义 "
            "<span style=\"font-family:'Times New Roman','Times',serif;\">"
            "C=[I(-45°)-I(+45°)]/[I(-45°)+I(+45°)]"
            "</span>；"
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&gt;0</span> 判为 RCP / 右旋，"
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&lt;0</span> 判为 LCP / 左旋。"
        )
        self.qwp_note.setTextFormat(Qt.TextFormat.RichText)
        self.qwp_note.setWordWrap(True)
        self.qwp_note.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:7px;}"
        )
        qwp_layout.addWidget(self.qwp_note)

        qwp_actions = QHBoxLayout()
        self.load_qwp_button = QPushButton("导入 QWP 寻峰结果（Excel）")
        style_auxiliary_action_button(self.load_qwp_button)
        self.clear_qwp_button = QPushButton("清空 QWP 数据")
        self.qwp_select_all_button = QPushButton("全选")
        self.qwp_select_none_button = QPushButton("取消全选")
        set_uniform_button_width(
            self.load_qwp_button,
            self.clear_qwp_button,
            width=205,
        )
        self.load_qwp_button.setToolTip(
            "一次读取一个或多个 QWP 区间寻峰 Excel。读取后在下方表格中逐条标记为 +45° 或 -45°；"
            "同一个 Excel 中可以同时包含正向和负向 QWP 数据。"
        )
        self.clear_qwp_button.setToolTip("清空已读取的 QWP 峰值数据、±45° 标记和旋性判断结果。")
        self.qwp_select_all_button.setToolTip("勾选下方 QWP 数据表中的全部数据。")
        self.qwp_select_none_button.setToolTip("取消勾选下方 QWP 数据表中的全部数据。")
        qwp_actions.addWidget(self.load_qwp_button)
        qwp_actions.addWidget(self.clear_qwp_button)
        qwp_actions.addSpacing(18)
        qwp_actions.addWidget(self.qwp_select_all_button)
        qwp_actions.addWidget(self.qwp_select_none_button)
        qwp_actions.addStretch()
        qwp_layout.addLayout(qwp_actions)
        metric_row = QHBoxLayout()
        metric_row.addWidget(QLabel("分析量"))
        self.qwp_metric_combo = NoWheelComboBox()
        self.qwp_metric_combo.addItem("峰高", ANALYSIS_METRIC_PEAK_HEIGHT)
        self.qwp_metric_combo.addItem("半峰面积（FWHM）", ANALYSIS_METRIC_HALF_AREA)
        metric_row.addWidget(self.qwp_metric_combo)
        metric_row.addStretch()
        qwp_layout.addLayout(metric_row)

        self.qwp_experiment_type_selector = ExperimentTypeQuickSelector()
        qwp_layout.addWidget(self.qwp_experiment_type_selector)

        assign_row = QHBoxLayout()
        self.assign_qwp_plus_button = QPushButton("所选行标记为 +45°")
        self.assign_qwp_minus_button = QPushButton("所选行标记为 -45°")
        self.assign_qwp_clear_button = QPushButton("所选行清除 QWP 标记")
        for button in (
            self.assign_qwp_plus_button,
            self.assign_qwp_minus_button,
            self.assign_qwp_clear_button,
        ):
            button.setToolTip(
                "先在下方表格中选择一行或多行，再批量设置 QWP 位置。也可以直接使用每一行的下拉框逐条设置。"
            )
        assign_row.addWidget(QLabel("批量标记："))
        assign_row.addWidget(self.assign_qwp_plus_button)
        assign_row.addWidget(self.assign_qwp_minus_button)
        assign_row.addWidget(self.assign_qwp_clear_button)
        assign_row.addStretch()
        qwp_layout.addLayout(assign_row)

        self.qwp_table = QTableWidget(0, 6)
        self.qwp_table.setHorizontalHeaderLabels(
            ["使用", "QWP 位置", "数据来源", "光谱名称", "峰区间", "峰高"]
        )
        configure_table_height_policy(self.qwp_table, populated_min_height=230)
        self.qwp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.qwp_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.qwp_table.setToolTip(
            "先载入 QWP 寻峰记录，再在“QWP 位置”列把每条峰数据标记为 +45° 或 -45°。"
            "同一来源中的不同光谱可以分别设置成不同方向。"
        )
        configure_scrollable_table(
            self.qwp_table,
            {0: 75, 1: 115, 2: 150, 3: 340, 4: 150, 5: 100},
            content_columns=(2, 3),
            no_elide_columns=(3,),
        )
        qwp_layout.addWidget(self.qwp_table)

        qwp_run_row = QHBoxLayout()
        self.handedness_threshold_check = QCheckBox("启用旋性判断置信阈值")
        self.handedness_threshold_check.setChecked(True)
        self.handedness_threshold_check.setToolTip(
            "勾选后，当归一化旋性指标 |C| 小于阈值时不强行判断左右旋，而标记为“旋性不确定 / 接近线偏振”。"
        )
        self.handedness_threshold_spin = NoWheelDoubleSpinBox()
        self.handedness_threshold_spin.setRange(0.0, 1.0)
        self.handedness_threshold_spin.setDecimals(4)
        self.handedness_threshold_spin.setSingleStep(0.01)
        self.handedness_threshold_spin.setValue(0.02)
        self.handedness_threshold_spin.setFixedWidth(110)
        self.handedness_threshold_spin.setToolTip(
            "旋性指标 C 的绝对值阈值。数值越大，程序越保守，更多弱旋性结果会标记为不确定。"
        )
        self.run_handedness_button = QPushButton("执行旋性判断")
        style_primary_action_button(self.run_handedness_button)
        self.run_handedness_button.setToolTip(
            "按相同峰区间匹配 +45° 与 -45° 数据；每一侧有多条数据时先求平均，再计算旋性指标。"
        )
        qwp_run_row.addWidget(self.handedness_threshold_check)
        qwp_run_row.addWidget(self.handedness_threshold_spin)
        qwp_run_row.addStretch()
        qwp_layout.addLayout(qwp_run_row)
        add_output_action_row(qwp_layout, [self.run_handedness_button])

        self.handedness_table = QTableWidget(0, 7)
        self.handedness_table.setHorizontalHeaderLabels(
            ["峰区间", "+45° 数量", "-45° 数量", "I(+45°)", "I(-45°)", "C", "判断"]
        )
        configure_table_height_policy(self.handedness_table, populated_min_height=180)
        configure_scrollable_table(
            self.handedness_table,
            {0: 150, 1: 100, 2: 100, 3: 130, 4: 130, 5: 110, 6: 190},
            content_columns=(0, 6),
        )
        qwp_layout.addWidget(self.handedness_table)
        self.qwp_figure = Figure(figsize=(7.2, 4.0))
        self.qwp_canvas = FigureCanvas(self.qwp_figure)
        self.qwp_canvas.setMinimumHeight(310)
        self.qwp_chart_panel = QWidget()
        qwp_chart = QVBoxLayout(self.qwp_chart_panel)
        qwp_chart.addWidget(NavigationToolbar(self.qwp_canvas, self))
        qwp_chart.addWidget(self.qwp_canvas)
        self.qwp_chart_panel.hide()
        qwp_layout.addWidget(self.qwp_chart_panel)
        qwp_scroll = QScrollArea()
        configure_page_scroll_area(qwp_scroll)
        qwp_content = QWidget()
        qwp_page_layout = QVBoxLayout(qwp_content)
        qwp_page_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if self.project_analysis:
            self.project_analysis.toolbar(layout, kind="ellipse", insert_at=0)
            self.project_analysis.toolbar(qwp_page_layout, kind="qwp")
        qwp_page_layout.addWidget(qwp_group)
        qwp_scroll.setWidget(qwp_content)
        self.analysis_tabs.addTab(scroll, "拟合曲线与理论椭圆")
        self.analysis_tabs.addTab(qwp_scroll, "四分之一波片（QWP）旋性判定")

        # F
        export_group = QGroupBox("F. 输出设置")
        export_layout = create_export_settings_layout(export_group)
        self.output_scope=NoWheelComboBox(); self.output_scope.addItems(["全部已完成的实验类型","当前实验类型","自定义选择实验类型"])
        self.output_groups=QListWidget(); self.output_groups.setMaximumHeight(110); self.output_groups.hide()
        self.scope_box=QWidget(); scope_layout=QFormLayout(self.scope_box);scope_layout.setContentsMargins(0,0,0,0)
        scope_layout.addRow("输出范围：",self.output_scope);scope_layout.addRow(self.output_groups)
        self.output_scope.currentIndexChanged.connect(lambda i:self.output_groups.setVisible(i==2))
        export_layout.addWidget(self.scope_box)
        self.export_excel_check = QCheckBox("分析结果 Excel")
        self.export_polar_check = QCheckBox("分析量极坐标图")
        self.export_fit_curve_check = QCheckBox("拟合曲线图")
        self.export_ellipse_check = QCheckBox("理论椭圆图")
        self.export_overlay_check = QCheckBox("多峰重合图与绘图数据")
        self.export_handedness_check = QCheckBox("旋性判断结果与比较图")
        self.export_origin_check = QCheckBox("优先使用输入文件所在目录")
        for check in (
            self.export_excel_check,
            self.export_polar_check,
            self.export_fit_curve_check,
            self.export_ellipse_check,
            self.export_handedness_check,
        ):
            check.setChecked(True)
        self.export_overlay_check.setChecked(False)
        self.export_overlay_check.setToolTip(
            "勾选后导出多峰分析量极坐标、拟合曲线和理论椭圆重合图，"
            "并在 Excel 的 OverlayPlotData 中写出绘图数据。"
            "使用 D 区域“重合显示峰区间”中当前勾选的峰区间。"
        )
        self.export_origin_check.setChecked(True)
        self.export_origin_check.setToolTip(
            "勾选后，输入 Excel 只有一个来源文件夹时在该文件夹中新建 polarization_analysis_时间 目录。"
            "若输入 Excel 来自多个文件夹，会提示并让你选择导出位置；未勾选时直接选择导出位置。"
        )
        self.export_button = QPushButton("导出结果")
        style_export_button(self.export_button)
        self.export_button.setToolTip(
            "按勾选内容导出结果。勾选“优先使用输入文件所在目录”时使用输入 Excel 所在文件夹；"
            "若输入 Excel 来自多个文件夹会提示并让你选择位置。未勾选时直接选择导出位置。"
        )
        self.export_image_size = ImageExportSizeWidget(7.6, 5.2)
        self.export_image_size.setToolTip(
            "勾选默认尺寸时，各类图片使用各自的标准宽高；取消后，本次导出的图片统一使用自定义宽度和高度。"
        )
        add_labeled_widget_row(export_layout, "导出图片尺寸 / 长宽比：", self.export_image_size)
        add_export_option_rows(
            export_layout,
            [
                self.export_excel_check, self.export_polar_check,
                self.export_fit_curve_check, self.export_ellipse_check,
            ],
            additional_checkboxes=[
                self.export_overlay_check, self.export_handedness_check,
            ],
            location_checkbox=self.export_origin_check,
        )
        overlay_note = QLabel("多峰重合图的峰区间请在 D 区域“重合显示峰区间”列表中具体勾选。")
        overlay_note.setWordWrap(True)
        overlay_note.setStyleSheet("color:#555555;")
        export_layout.addWidget(overlay_note)
        add_output_action_row(export_layout, [self.export_button])
        self.export_overlay_note = overlay_note
        self.export_group = export_group
        self._export_profiles = {}
        self._output_page = False
        layout.addWidget(export_group)

        self.log_label = QLabel("日志：")
        self.log_panel = LogPanel()
        layout.addWidget(self.log_label)
        layout.addWidget(self.log_panel)
        layout.addStretch()

        scroll.setWidget(content)
        self.analysis_tabs.currentChanged.connect(
            lambda index: self._move_output(qwp_page_layout if index else layout, bool(index)))
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _move_output(self, layout, qwp):
        size = self.export_image_size
        project_options = self.project_analysis.output_settings.get("ellipse") if self.project_analysis else None
        def snapshot():
            return (self.export_excel_check.isChecked(), self.export_origin_check.isChecked(),
                    size.use_default_check.isChecked(), size.width_spin.value(), size.height_spin.value(),
                    project_options[0].isChecked() if project_options else False,
                    project_options[1].currentIndex() if project_options else 0)
        self._export_profiles[self._output_page] = snapshot()
        state = self._export_profiles.get(qwp, (True, True, True, 7.6, 5.2, False, 0))
        self._output_page = qwp
        self.scope_box.setVisible(not qwp and bool(self.project_analysis))
        self.export_excel_check.setChecked(state[0])
        self.export_origin_check.setChecked(state[1])
        size.use_default_check.setChecked(state[2])
        size.width_spin.setValue(state[3])
        size.height_spin.setValue(state[4])
        if project_options:
            project_options[0].setChecked(state[5])
            project_options[1].setCurrentIndex(state[6])
        title = "B. 输出设置" if qwp else "F. 输出设置"
        if self.export_group.property("caipuCustomHeader"):
            header = self.export_group.layout().itemAt(0).widget()
            if isinstance(header, QLabel):
                header.setText(title)
            self.export_group.setAccessibleName(title)
        else:
            self.export_group.setTitle(title)
        for widget in (self.export_group, self.log_label, self.log_panel):
            layout.insertWidget(max(0, layout.count() - int(not qwp)), widget)
            widget.show()
        for checkbox in (self.export_polar_check, self.export_fit_curve_check,
                         self.export_ellipse_check, self.export_overlay_check):
            checkbox.setVisible(not qwp)
        self.export_handedness_check.setVisible(qwp)
        self.export_overlay_note.setVisible(not qwp)
        if self.project_analysis:
            self.project_analysis.output_settings["ellipse"][1].update_image_enabled()
            self.project_analysis.update_result_status()

    def _build_polarizer_settings(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)
        self.polarizer_initial_axis_spin = NoWheelDoubleSpinBox()
        self.polarizer_initial_axis_spin.setRange(-3600.0, 3600.0)
        self.polarizer_initial_axis_spin.setDecimals(1)
        self.polarizer_initial_axis_spin.setSuffix("°")
        self.polarizer_initial_axis_spin.setFixedWidth(125)
        self.polarizer_initial_axis_remember_check = QCheckBox("记住此角度")
        self.polarizer_initial_axis_remember_check.setToolTip(
            "勾选后，重新确认所选数据时保留当前角度。"
        )
        self.polarizer_direction_combo = NoWheelComboBox()
        self.polarizer_direction_combo.addItem("机械角度增加 = 逆时针（正方向）", True)
        self.polarizer_direction_combo.addItem("机械角度增加 = 顺时针（负方向）", False)
        self.polarizer_initial_axis_spin.setToolTip(
            "扫描第一条数据对应的初始偏振片透光轴与 s 轴夹角。"
            "迎着入射光看，逆时针为正。第一条机械角直接从下方角度表读取，不需要再填写额外的机械参考角。"
        )
        self.polarizer_direction_combo.setToolTip(
            "说明机械台读数增大时偏振片实际向哪个方向旋转。"
        )
        initial_row = QHBoxLayout()
        initial_row.addWidget(QLabel("初始偏振片透光轴与 s 轴夹角："))
        initial_row.addWidget(self.polarizer_initial_axis_spin)
        initial_row.addWidget(self.polarizer_initial_axis_remember_check)
        initial_row.addStretch(1)
        layout.addLayout(initial_row)
        add_labeled_widget_row(layout, "机械角度增加方向：", self.polarizer_direction_combo)
        return widget

    def _build_hwp_settings(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)
        self.hwp_fixed_analyzer_spin = NoWheelDoubleSpinBox()
        self.hwp_initial_fast_relative_spin = NoWheelDoubleSpinBox()
        for spin in (
            self.hwp_fixed_analyzer_spin,
            self.hwp_initial_fast_relative_spin,
        ):
            spin.setRange(-3600.0, 3600.0)
            spin.setDecimals(1)
            spin.setSuffix("°")
            spin.setFixedWidth(125)
        self.hwp_fixed_analyzer_remember_check = QCheckBox("记住此角度")
        self.hwp_fixed_analyzer_remember_check.setToolTip(
            "勾选后，重新确认所选数据时保留当前固定偏振片角度。"
        )
        self.hwp_initial_fast_relative_remember_check = QCheckBox("记住此角度")
        self.hwp_initial_fast_relative_remember_check.setToolTip(
            "勾选后，重新确认所选数据时保留当前 HWP 初始夹角。"
        )
        self.hwp_direction_combo = NoWheelComboBox()
        self.hwp_direction_combo.addItem("机械角度增加 = 逆时针（正方向）", True)
        self.hwp_direction_combo.addItem("机械角度增加 = 顺时针（负方向）", False)
        self.hwp_fixed_analyzer_spin.setToolTip(
            "固定偏振片透光轴相对 s 方向的夹角；迎着入射光看逆时针为正。"
        )
        self.hwp_initial_fast_relative_spin.setToolTip(
            "扫描第一条数据时，HWP 快轴相对固定偏振片透光轴的夹角；迎着入射光看逆时针为正。"
            "第一条 HWP 机械角直接从下方角度表读取，不需要再填写额外的机械参考角。"
        )
        self.hwp_direction_combo.setToolTip("HWP 机械台读数增大时快轴的实际旋转方向。")
        analyzer_row = QHBoxLayout()
        analyzer_row.addWidget(QLabel("固定偏振片透光轴与 s 轴夹角："))
        analyzer_row.addWidget(self.hwp_fixed_analyzer_spin)
        analyzer_row.addWidget(self.hwp_fixed_analyzer_remember_check)
        analyzer_row.addStretch(1)
        layout.addLayout(analyzer_row)

        hwp_row = QHBoxLayout()
        hwp_row.addWidget(QLabel("初始 HWP 快轴与偏振片透光轴夹角："))
        hwp_row.addWidget(self.hwp_initial_fast_relative_spin)
        hwp_row.addWidget(self.hwp_initial_fast_relative_remember_check)
        hwp_row.addStretch(1)
        layout.addLayout(hwp_row)
        add_labeled_widget_row(layout, "HWP 机械角度增加方向：", self.hwp_direction_combo)
        return widget

    def _connect_signals(self):
        self.load_peak_button.clicked.connect(self._load_peak_excels)
        self.clear_peak_button.clicked.connect(self._clear_peak_data)
        self.select_all_button.clicked.connect(lambda: self._set_tree_check_state(Qt.CheckState.Checked))
        self.select_none_button.clicked.connect(lambda: self._set_tree_check_state(Qt.CheckState.Unchecked))
        if self.project_analysis:
            self.output_scope.currentIndexChanged.connect(self.project_analysis.update_result_status)
            for signal in (self.output_scope.currentIndexChanged,self.output_groups.itemChanged,self.single_preview_radio.toggled,self.overlay_preview_radio.toggled,self.compare_radio.toggled,self.compare_peak.currentIndexChanged,self.compare_groups.itemChanged):
                signal.connect(self.project_analysis.changed)
            self.output_groups.itemChanged.connect(self.project_analysis.update_result_status)
        self.apply_selection_button.clicked.connect(self._apply_selection)
        self.selection_tree.itemChanged.connect(self._on_tree_item_changed)

        self.polarizer_mode_radio.toggled.connect(self._on_mode_changed)
        self.polarizer_mode_radio.toggled.connect(self._invalidate_common_angles)
        self.hwp_mode_radio.toggled.connect(self._on_mode_changed)
        self.hwp_mode_radio.toggled.connect(self._invalidate_common_angles)
        for spin in (
            self.polarizer_initial_axis_spin,
            self.hwp_fixed_analyzer_spin,
            self.hwp_initial_fast_relative_spin,
        ):
            spin.valueChanged.connect(self._update_angle_conversion_preview)
            spin.valueChanged.connect(self._invalidate_common_angles)
        self.polarizer_direction_combo.currentIndexChanged.connect(self._update_angle_conversion_preview)
        self.polarizer_direction_combo.currentIndexChanged.connect(self._invalidate_common_angles)
        self.hwp_direction_combo.currentIndexChanged.connect(self._update_angle_conversion_preview)
        self.hwp_direction_combo.currentIndexChanged.connect(self._invalidate_common_angles)
        self.quick_fill_button.clicked.connect(self._quick_fill_angles)
        self.reparse_angle_button.clicked.connect(self._reparse_angles)
        self.angle_table.itemChanged.connect(self._on_angle_table_changed)

        self.analysis_metric_combo.currentIndexChanged.connect(self._on_analysis_metric_changed)
        self.qwp_metric_combo.currentIndexChanged.connect(self._on_qwp_metric_changed)
        self.run_fit_button.clicked.connect(self._run_fit)
        self.batch_fit_check.toggled.connect(self._change_group_mode)
        self.angle_group_combo.currentIndexChanged.connect(self._rebuild_angle_table)
        self.angle_override_button.clicked.connect(self._edit_group_settings)
        self.angle_reset_button.clicked.connect(self._reset_group_settings)
        self.batch_result_combo.currentIndexChanged.connect(self._show_batch_group)
        self.expand_sources.clicked.connect(self.selection_tree.expandAll)
        self.collapse_sources.clicked.connect(self.selection_tree.collapseAll)
        self.bulk_pick.clicked.connect(lambda: self._bulk_select(True))
        self.bulk_clear.clicked.connect(lambda: self._bulk_select(False))
        self.preview_peak_combo.currentIndexChanged.connect(self._update_fit_preview)
        self.normalize_intensity_check.toggled.connect(self._update_fit_preview)
        self.compare_radio.toggled.connect(self._comparison_changed)
        self.compare_peak.currentIndexChanged.connect(self._comparison_changed)
        self.compare_groups.itemChanged.connect(self._update_fit_preview)
        self.imin_override_peak_combo.currentIndexChanged.connect(self._sync_imin_override_control)
        self.imin_override_check.toggled.connect(self._on_imin_override_toggled)
        self.single_preview_radio.toggled.connect(self._update_fit_preview)
        self.overlay_preview_radio.toggled.connect(self._update_fit_preview)
        self.overlay_peak_list.itemChanged.connect(self._update_fit_preview)
        self.overlay_select_all_button.clicked.connect(lambda: self._set_overlay_check_state(Qt.CheckState.Checked))
        self.overlay_select_none_button.clicked.connect(lambda: self._set_overlay_check_state(Qt.CheckState.Unchecked))
        self.fit_result_table.itemChanged.connect(self._on_fit_result_item_changed)

        self.load_qwp_button.clicked.connect(self._load_qwp_data)
        self.clear_qwp_button.clicked.connect(self._clear_qwp_data)
        self.assign_qwp_plus_button.clicked.connect(lambda: self._assign_selected_qwp_rows("+45°"))
        self.assign_qwp_minus_button.clicked.connect(lambda: self._assign_selected_qwp_rows("-45°"))
        self.assign_qwp_clear_button.clicked.connect(lambda: self._assign_selected_qwp_rows(None))
        self.qwp_select_all_button.clicked.connect(lambda: self._set_all_qwp_checked(True))
        self.qwp_select_none_button.clicked.connect(lambda: self._set_all_qwp_checked(False))
        self.qwp_select_all_button.clicked.connect(self.qwp_experiment_type_selector.reset_filter)
        self.qwp_select_none_button.clicked.connect(self.qwp_experiment_type_selector.reset_filter)
        self.qwp_experiment_type_selector.selection_requested.connect(
            self._set_qwp_experiment_types
        )
        self.qwp_table.itemChanged.connect(self._invalidate_handedness_for_settings)
        self.handedness_threshold_check.toggled.connect(self.handedness_threshold_spin.setEnabled)
        self.handedness_threshold_check.toggled.connect(self._invalidate_handedness_for_settings)
        self.handedness_threshold_spin.valueChanged.connect(self._invalidate_handedness_for_settings)
        self.run_handedness_button.clicked.connect(self._run_handedness)

        self.export_button.clicked.connect(self._export_results)

    def _analysis_metric(self):
        value = self.analysis_metric_combo.currentData()
        return value if value in {ANALYSIS_METRIC_PEAK_HEIGHT, ANALYSIS_METRIC_HALF_AREA} else ANALYSIS_METRIC_PEAK_HEIGHT

    def _analysis_symbol(self):
        return "A" if self._analysis_metric() == ANALYSIS_METRIC_HALF_AREA else "I"

    def _format_analysis_value(self, datum):
        value = analysis_value_for_datum(datum, self.qwp_metric_combo.currentData())
        return "未计算" if value is None else f"{value:.8g}"

    def _datum_metric_text(self, datum):
        value = analysis_value_for_datum(datum, self._analysis_metric())
        name = analysis_metric_short_label(self._analysis_metric())
        value_text = "未计算" if value is None else f"{value:.6g}"
        return f"{datum.peak_label}    {name}={value_text}"

    def _refresh_selection_metric_texts(self):
        self.selection_tree.headerItem().setText(2,analysis_metric_short_label(self._analysis_metric()))
        with QSignalBlocker(self.selection_tree):
            for i,leaf in getattr(self,"_leaves",{}).items():
                value=analysis_value_for_datum(self.peak_data[i],self._analysis_metric())
                leaf.setText(2,"未计算" if value is None else f"{value:.7g}")

    def _update_analysis_metric_ui(self):
        metric = self._analysis_metric()
        symbol = self._analysis_symbol()
        metric_name = analysis_metric_short_label(metric)
        self.normalize_intensity_check.setText(f"{metric_name}角分布归一化")
        self.imin_override_check.setText(f"强制 {symbol}min=实测最小值")
        self.imin_setting_label.setText(f"{symbol}min 设置峰区间：")
        self.fit_result_table.setHorizontalHeaderLabels(
            [
                "峰区间",
                "数据点数",
                f"{symbol}max",
                f"拟合 {symbol}min",
                "实测最小值",
                f"强制 {symbol}min=实测最小值",
                f"椭圆采用 {symbol}min",
                "b/a",
                "长轴角 / °",
                "R²",
                "说明",
            ]
        )
        self.run_fit_button.setToolTip(
            f"按峰区间分组，使用{metric_name}拟合角分布。旋转偏振片时直接使用实际检偏角；"
            "HWP 模式先换算成等效检偏角。"
        )
        self.imin_override_check.setToolTip(_imin_override_help(symbol))
        self.imin_override_peak_combo.setToolTip(
            f"选择要应用 {symbol}min 强制设置的峰区间。每个峰区间的设置彼此独立。"
        )
        self.fit_result_table.setToolTip(_imin_override_help(symbol))
        self._refresh_selection_metric_texts()
        self._update_qwp_metric_ui()

    def _update_qwp_metric_ui(self):
        metric = self.qwp_metric_combo.currentData()
        symbol = "A" if metric == ANALYSIS_METRIC_HALF_AREA else "I"
        metric_name = analysis_metric_short_label(metric)
        self.qwp_table.setHorizontalHeaderItem(5, QTableWidgetItem(metric_name))
        self.handedness_table.setHorizontalHeaderLabels(
            ["峰区间", "+45° 数量", "-45° 数量", f"{symbol}(+45°)", f"{symbol}(-45°)", "C", "判断"]
        )
        self.qwp_note.setText(
            "光路：待测椭圆偏振光 → QWP → 固定偏振片 → 探测器。"
            "QWP 快轴相对固定偏振片透光轴设为 ±45°，角度方向按页面顶部约定。"
            f"当前使用{metric_name}，定义 "
            "<span style=\"font-family:'Times New Roman','Times',serif;\">"
            f"C=[{symbol}(-45°)-{symbol}(+45°)]/[{symbol}(-45°)+{symbol}(+45°)]"
            "</span>；"
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&gt;0</span> 判为 RCP / 右旋，"
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&lt;0</span> 判为 LCP / 左旋。"
        )
        for row, datum in enumerate(self.qwp_data):
            item = self.qwp_table.item(row, 5)
            if item is None:
                item = QTableWidgetItem()
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.qwp_table.setItem(row, 5, item)
            item.setText(self._format_analysis_value(datum))
            item.setToolTip(analysis_metric_label(metric))

    def _on_analysis_metric_changed(self, *_args):
        self._invalidate_fit_for_settings()
        self._update_analysis_metric_ui()
        self.log_panel.append(f"分析量已切换为：{analysis_metric_label(self._analysis_metric())}。")

    def _on_qwp_metric_changed(self, *_):
        self._invalidate_handedness_for_settings()
        self._update_qwp_metric_ui()

    def _load_peak_excels(self):
        paths, _ = get_open_file_names(
            self,
            "读取区间寻峰结果 Excel",
            "",
            "Excel files (*.xlsx *.xlsm)",
        )
        if not paths:
            return
        self.load_project_peak_paths(paths)

    def load_project_peak_paths(self, paths):
        paths = [str(path) for path in paths]
        new_paths, duplicates = filter_new_import_paths(paths, self.peak_excel_paths)
        if duplicates:
            QMessageBox.information(
                self,
                "已跳过重复 Excel",
                f"有 {len(duplicates)} 个峰值 Excel 已经读取过，本次不会重复追加。",
            )
        if not new_paths:
            return
        paths = [str(path) for path in new_paths]

        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.import_call(paths, "peak")
            if task is None:
                return
        else:
            task = (load_peak_workbooks, list(paths))

        def on_result(result):
            loaded, successful_paths, errors = result
            if self.project_analysis:
                self._add_project_peaks(loaded)
                self.peak_excel_paths.extend(path for path in successful_paths if path not in self.peak_excel_paths)
            elif loaded:
                self.peak_data.extend(loaded)
                for path in successful_paths:
                    if path not in self.peak_excel_paths:
                        self.peak_excel_paths.append(path)
                self._rebuild_selection_tree()
                workbook_count = len({str(item.workbook_path) for item in self.peak_data})
                file_count = len({item.source_key for item in self.peak_data})
                peak_count = len({item.peak_key for item in self.peak_data})
                self.source_status.setText(
                    f"Excel {workbook_count} 个；来源文件 {file_count} 个；峰区间 {peak_count} 个；记录 {len(self.peak_data)} 条"
                )
                self.log_panel.append(f"已读取峰值结果：{len(loaded)} 条新记录。")
            if errors:
                QMessageBox.warning(self, "部分 Excel 读取失败", "\n".join(errors[:10]))

        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "峰值 Excel 读取失败", message),
            on_finished=lambda: self.run_fit_button.setEnabled(
                bool(self._selection_applied and self.selected_data)
            ),
            progress_bar=self.progress,
            busy_widgets=(self.load_peak_button, self.clear_peak_button, self.apply_selection_button, self.run_fit_button, self.export_button),
        )

    def _add_project_peaks(self, records, *, qwp=False):
        if self._professional_job_token is not None:return
        dataset = self.qwp_data if qwp else self.peak_data
        known = {self._qwp_assignment_key(datum) for datum in dataset}
        added = []
        for datum in records:
            key = self._qwp_assignment_key(datum)
            if key not in known:
                known.add(key)
                added.append(datum)
        if not added:
            return
        dataset.extend(added)
        if qwp:
            self._invalidate_handedness_for_settings()
            self._rebuild_qwp_table()
            self.qwp_experiment_type_selector.set_records(dataset)
            self.log_panel.append(f"载入 {len(added)} 条 QWP 峰数据，可标记 +45° 或 -45°。")
        else:
            self._rebuild_selection_tree()
            self.source_status.setText(f"{len(dataset)} 条峰记录 · {len({item.source_key for item in dataset})} 个来源")
            self.log_panel.append(f"载入 {len(added)} 条峰数据。")

    def _clear_peak_data(self):
        if self._professional_job_token is not None:return
        if not confirm_clear_loaded_data(self, bool(self.peak_data or self.fit_results), "已读取的区间寻峰数据、角度设置和椭圆偏振拟合结果"):
            return
        self.peak_data = []
        self.peak_excel_paths = []
        self.manual_angles = {}
        self.selected_data = []
        self._selection_applied = False
        self.run_fit_button.setEnabled(False)
        self.fit_results = []
        self.fit_input_rows = []
        self.selection_tree.clear()
        self._leaves={}; self._selection_memory={}; self.group_assignments={};self.angle_overrides={}
        self._invalidate_fit_for_settings();self._sync_angle_groups();self._mark_selection_pending(message=False)
        self.angle_table.setRowCount(0)
        self.initial_mechanical_label.setText("当前扫描第一点机械角：尚未载入角度表")
        self.fit_result_table.setRowCount(0)
        self.preview_peak_combo.clear()
        self.imin_override_peak_combo.clear()
        self.imin_override_peak_combo.setEnabled(False)
        self.imin_override_check.setEnabled(False)
        self.overlay_peak_list.clear()
        self.polar_figure.clear()
        self.fit_curve_figure.clear()
        self.ellipse_figure.clear()
        self.polar_canvas.draw_idle()
        self.fit_curve_canvas.draw_idle()
        self.ellipse_canvas.draw_idle()
        self.source_status.setText("尚未读取峰值结果")
        self.log_panel.append("已清空椭圆偏振主分析数据。")

    def _source_text(self,datum):
        return describe(datum,self.project_analysis.data.catalog if self.project_analysis else None,self._source_cards)

    def _group_record(self,record, assignments=None):
        key=record.source_key
        aff=self._catalog_members.get(asset_id(record),())
        if len(aff)==1: return next(iter(aff))
        choice=(self.group_assignments if assignments is None else assignments).get(key)
        if choice and (choice=="manual" or choice in self._catalog_labels and (not aff or choice in aff)):
            return choice
        return "ambiguous" if aff else "unassigned"

    def _group_label(self,key):
        return self._catalog_labels.get(key,{"ambiguous":"多归属 · 待指定","unassigned":"未归属","manual":"本次手动实验组"}.get(key,"来源信息不完整"))

    def _rebuild_selection_tree(self, checked=None):
        from gui.widgets.action_icons import icon
        previous=self._selection_memory.copy()
        if self.project_analysis:
            catalog=self.project_analysis.data.catalog
            self._catalog_members=catalog.memberships()
            self._catalog_labels={key:label for key,label,_ in catalog.experiments()}
            from collections import Counter
            counts=Counter(self._catalog_labels.values()); seen=Counter()
            for key,label in self._catalog_labels.copy().items():
                if counts[label]>1:
                    seen[label]+=1;self._catalog_labels[key]=f"{label}（组 {seen[label]}）"
        grouped={}; self._source_cards={}
        for i,record in enumerate(self.peak_data):
            grouped.setdefault(self._group_record(record),{}).setdefault(record.source_key,[]).append(i)
        self._tree_updating=True; self._selection_memory={}; self._leaves={}
        self.selection_tree.clear(); self.peak_scope.clear(); self.peak_scope.addItem("全部实验类型",None);self.bulk_peak.clear()
        peaks={}; order=list(dict.fromkeys([*self._catalog_labels,*grouped]))
        for k in order:
            if k not in grouped: continue
            files=grouped[k]; unique={self.peak_data[i].peak_key for indices in files.values() for i in indices}
            label=self._group_label(k);group=self._checked_item(f"{label}（{len(files)} 条光谱，{len(unique)} 个峰区间）")
            group.setIcon(0,icon("experiment_folder"));group.setData(0,Qt.ItemDataRole.UserRole,("group",k));group.setToolTip(0,label)
            self.selection_tree.addTopLevelItem(group);self.peak_scope.addItem(label,k)
            names={}
            for key,indices in files.items():
                rec=self.peak_data[indices[0]];name=rec.display_name or "来源信息不完整"
                names[name]=names.get(name,0)+1
                file=self._checked_item(name + (f"（来源 {names[name]}）" if names[name]>1 else ""))
                file.setIcon(0,icon("file_spe"));group.addChild(file)
                brief,detail=self._source_text(rec);file.setToolTip(0,name+"\n"+detail)
                for i in indices:
                    d=self.peak_data[i]; identity=self._qwp_assignment_key(d)
                    on=(identity in checked if checked is not None else previous.get(identity,True))
                    leaf=self._checked_item("",on);leaf.setData(0,Qt.ItemDataRole.UserRole,("datum",i));file.addChild(leaf)
                    leaf.setText(1,d.peak_label);leaf.setToolTip(1,d.peak_label+"\n"+detail)
                    a=self.manual_angles.get(key,d.mechanical_angle_deg);leaf.setText(3,f"{a:g}°" if a is not None else "未设置")
                    self._leaves[i]=leaf;peaks[d.peak_key]=d.peak_label;self._selection_memory[identity]=on
        for key,label in peaks.items(): self.bulk_peak.addItem(label,key)
        self._sync_selection_tree_parent_states();self._refresh_selection_metric_texts()
        self.selection_tree.expandToDepth(0); self._tree_updating=False
        self._mark_selection_pending(message=False)

    def _bulk_select(self, checked):
        if self._professional_job_token is not None:return
        scope=self.peak_scope.currentData(); peak=self.bulk_peak.currentData()
        if peak is None: return
        self._tree_updating=True
        for i,leaf in self._leaves.items():
            d=self.peak_data[i]
            if (scope is None or self._group_record(d)==scope) and tuple(peak)==tuple(d.peak_key):
                leaf.setCheckState(0,Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._sync_selection_tree_parent_states();self._tree_updating=False;self._mark_selection_pending()

    def _resolve_groups(self,records):
        pending=self.group_assignments.copy()
        unresolved={r.source_key:r for r in records if self._group_record(r,pending) in {"ambiguous","unassigned"}}
        if not self.project_analysis or not unresolved: return pending
        dialog=QDialog(self);dialog.setWindowTitle("指定本次分析的实验组")
        layout=QVBoxLayout(dialog);layout.addWidget(QLabel("逐个选择多归属或未归属光谱的本次分组；不会更改项目归属。"))
        table=QTableWidget(len(unresolved),2);table.setHorizontalHeaderLabels(["光谱和来源","本次实验组"]);layout.addWidget(table)
        combos={}
        for row,(key,r) in enumerate(unresolved.items()):
            item=QTableWidgetItem(r.display_name);item.setToolTip(self._source_text(r)[1]);table.setItem(row,0,item)
            c=NoWheelComboBox(); c.addItem("请选择…",None);c.addItem("本次手动实验组","manual")
            aff=self._catalog_members.get(asset_id(r),())
            for k,label in self._catalog_labels.items():
                if not aff or k in aff: c.addItem(label,k)
            table.setCellWidget(row,1,c);combos[key]=c
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        allmanual=QPushButton("全部指定为本次手动组");allmanual.clicked.connect(lambda:[c.setCurrentIndex(1) for c in combos.values()]);layout.addWidget(allmanual)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确认分组")
        buttons.accepted.connect(lambda:dialog.accept() if all(c.currentData() for c in combos.values()) else QMessageBox.information(dialog,"仍有待分组数据","请为每条光谱指定本次分组。"));buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons);dialog.resize(650,400)
        if dialog.exec()!=QDialog.DialogCode.Accepted:return None
        pending.update({k:c.currentData() for k,c in combos.items()});return pending

    def _mark_selection_pending(self,message=True):
        checked=self._checked_data_indices()
        keys={self._qwp_assignment_key(self.peak_data[i]) for i in checked}
        checked_set=set(checked);self._selection_memory={self._qwp_assignment_key(d):i in checked_set for i,d in enumerate(self.peak_data)}
        unchanged=bool(keys) and keys=={self._qwp_assignment_key(d) for d in self.selected_data}
        self._selection_applied=unchanged
        if self.project_analysis:self.project_analysis.changed()
        self.apply_selection_button.setEnabled(bool(checked) and not unchanged)
        self.apply_selection_button.setText("已确认所选数据" if unchanged else "确认所选数据并生成角度表")
        self.run_fit_button.setEnabled(unchanged)
        if self.project_analysis: self.project_analysis.update_result_status()
        if message and not unchanged:self.log_panel.append("当前勾选待确认。原角度和已保存的历史版本仍保留。")

    def _on_tree_item_changed(self, item, column):
        if self._tree_updating or column != 0:
            return
        state = item.checkState(0)
        self._tree_updating = True
        stack=[item.child(i) for i in range(item.childCount())]
        while stack:
            child=stack.pop();child.setCheckState(0,state)
            stack.extend(child.child(i) for i in range(child.childCount()))
        parent = item.parent()
        while parent is not None:
            states = [parent.child(i).checkState(0) for i in range(parent.childCount())]
            if states and all(value == Qt.CheckState.Checked for value in states):
                parent.setCheckState(0, Qt.CheckState.Checked)
            elif states and all(value == Qt.CheckState.Unchecked for value in states):
                parent.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                parent.setCheckState(0, Qt.CheckState.PartiallyChecked)
            parent = parent.parent()
        self._tree_updating = False
        self._mark_selection_pending()

    def _set_tree_check_state(self, state):
        if self._professional_job_token is not None:return
        self._tree_updating = True
        root = self.selection_tree.invisibleRootItem()
        stack = [root.child(i) for i in range(root.childCount())]
        while stack:
            item = stack.pop()
            item.setCheckState(0, state)
            stack.extend(item.child(i) for i in range(item.childCount()))
        self._tree_updating = False
        self._mark_selection_pending()

    def _sync_selection_tree_parent_states(self):
        """根据峰数据勾选结果同步来源文件与 Excel 节点。"""

        root = self.selection_tree.invisibleRootItem()
        for i in range(root.childCount()):
            workbook_item = root.child(i)
            for j in range(workbook_item.childCount()):
                file_item = workbook_item.child(j)
                states = [
                    file_item.child(k).checkState(0)
                    for k in range(file_item.childCount())
                ]
                if states and all(state == Qt.CheckState.Checked for state in states):
                    file_item.setCheckState(0, Qt.CheckState.Checked)
                elif states and all(state == Qt.CheckState.Unchecked for state in states):
                    file_item.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    file_item.setCheckState(0, Qt.CheckState.PartiallyChecked)

            states = [
                workbook_item.child(j).checkState(0)
                for j in range(workbook_item.childCount())
            ]
            if states and all(state == Qt.CheckState.Checked for state in states):
                workbook_item.setCheckState(0, Qt.CheckState.Checked)
            elif states and all(state == Qt.CheckState.Unchecked for state in states):
                workbook_item.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                workbook_item.setCheckState(0, Qt.CheckState.PartiallyChecked)

    def _checked_data_indices(self):
        indices = []
        root = self.selection_tree.invisibleRootItem()
        for i in range(root.childCount()):
            wb = root.child(i)
            for j in range(wb.childCount()):
                file_item = wb.child(j)
                for k in range(file_item.childCount()):
                    leaf = file_item.child(k)
                    payload = leaf.data(0, Qt.ItemDataRole.UserRole)
                    if (
                        leaf.checkState(0) == Qt.CheckState.Checked
                        and isinstance(payload, tuple)
                        and payload
                        and payload[0] == "datum"
                    ):
                        indices.append(int(payload[1]))
        return indices

    def _reset_batch_results(self):
        self._active_group_view=None;self._group_views={};self._preview_color_context=[]
        self.batch_outputs = []
        if hasattr(self,"compare_groups"):
            with QSignalBlocker(self.compare_peak):self.compare_peak.clear()
            self.compare_groups.clear();self.output_groups.clear()
        self.fit_handedness = {}
        self.batch_result_combo.hide()
        self.batch_result_combo.clear()

    def _invalidate_fit_for_settings(self, *_args):
        invalidated=bool(self.fit_results or self.batch_outputs)
        binding=self.project_analysis
        if binding:
            invalidated=binding.invalidate_result("ellipse") or invalidated
        self._reset_batch_results()
        self.fit_results=[];self.fit_input_rows=[]
        self.fit_result_table.setRowCount(0)
        self._populate_preview_combo()
        self._update_fit_preview()
        if binding:
            binding.update_result_status()
            binding.changed()
        if invalidated:self.log_panel.append("参与数据、机械角度或角度换算设置已修改，拟合结果已重置，请重新执行分析。")

    def _apply_selection(self):
        if self._professional_job_token is not None:return
        indices=sorted(self._checked_data_indices())
        if not indices:return
        records=[self.peak_data[i] for i in indices]
        assignments=self._resolve_groups(records)
        if assignments is None: return
        changed=[self._qwp_assignment_key(r) for r in records]!=[self._qwp_assignment_key(r) for r in self.selected_data] or assignments!=self.group_assignments
        if changed:self._invalidate_fit_for_settings()
        first=not self.selected_data
        self.group_assignments=assignments;self.selected_data=records
        if first:self._auto_apply_file_settings()
        self._rebuild_selection_tree(checked={self._qwp_assignment_key(r) for r in records})
        self._sync_angle_groups();self._rebuild_angle_table();self._mark_selection_pending(message=False)
        self.log_panel.append(f"已确认 {len(records)} 条峰记录、{len({r.source_key for r in records})} 条光谱。")

    @staticmethod
    def _metadata_float(data, keys):
        for datum in data:
            for key in keys:
                try:
                    value = datum.metadata.get(key)
                    if value not in (None, ""):
                        return float(value)
                except (TypeError, ValueError):
                    continue
        return None

    def _auto_apply_file_settings(self):
        """优先使用 Excel/文件名中的角度和波片类型设置 C 区域，之后允许人工修正。"""
        sources = OrderedDict()
        for datum in self.selected_data:
            sources.setdefault(datum.source_key, datum)
        source_data = list(sources.values())
        types = [str(datum.waveplate_type or datum.metadata.get("waveplate_type") or "").strip().lower() for datum in source_data]
        hwp_count = sum(value in {"hwp", "half-wave plate", "half_wave_plate", "半波片"} for value in types)
        polarizer_count = sum(value in {"polarizer", "analyzer", "偏振片", "检偏器"} for value in types)
        if hwp_count > polarizer_count and hwp_count > 0:
            self.hwp_mode_radio.setChecked(True)
            inferred_mode = "固定偏振片，旋转半波片"
        elif polarizer_count > 0:
            self.polarizer_mode_radio.setChecked(True)
            inferred_mode = "旋转偏振片"
        else:
            inferred_mode = "未从文件识别，保留当前选择"

        angles = [float(datum.mechanical_angle_deg) for datum in source_data if datum.mechanical_angle_deg is not None]
        first = angles[0] if angles else None
        if angles:
            self.quick_start_spin.setValue(first)
            if len(angles) >= 2:
                differences = np.diff(np.asarray(angles, dtype=float))
                finite = differences[np.isfinite(differences)]
                if finite.size:
                    self.quick_step_spin.setValue(float(np.median(finite)))

        fixed_analyzer = self._metadata_float(
            source_data,
            ("fixed_polarizer_angle_deg", "analyzer_axis_deg", "polarizer_axis_deg"),
        )
        polarizer_initial = self._metadata_float(
            source_data,
            ("initial_polarizer_axis_deg", "polarizer_initial_axis_deg"),
        )
        fast_relative = self._metadata_float(
            source_data,
            (
                "initial_hwp_fast_axis_relative_deg",
                "hwp_fast_axis_relative_deg",
                "fast_axis_relative_analyzer_deg",
            ),
        )

        if (
            fixed_analyzer is not None
            and not self.hwp_fixed_analyzer_remember_check.isChecked()
        ):
            self.hwp_fixed_analyzer_spin.setValue(fixed_analyzer)
        if self.polarizer_mode_radio.isChecked():
            if not self.polarizer_initial_axis_remember_check.isChecked():
                if polarizer_initial is not None:
                    self.polarizer_initial_axis_spin.setValue(polarizer_initial)
                elif first is not None:
                    self.polarizer_initial_axis_spin.setValue(first)
        elif not self.hwp_initial_fast_relative_remember_check.isChecked():
            if fast_relative is not None:
                self.hwp_initial_fast_relative_spin.setValue(fast_relative)
            elif first is not None:
                beta = self.hwp_fixed_analyzer_spin.value()
                self.hwp_initial_fast_relative_spin.setValue(first - beta)

        direction_texts = [
            str(datum.metadata.get("rotation_direction") or datum.metadata.get("mechanical_direction") or "").lower()
            for datum in source_data
        ]
        if any("counter" in value or "ccw" in value or "逆时针" in value for value in direction_texts):
            self.polarizer_direction_combo.setCurrentIndex(0)
            self.hwp_direction_combo.setCurrentIndex(0)
        elif any(
            ("clockwise" in value and "counterclockwise" not in value)
            or value in {"cw", "顺时针"}
            for value in direction_texts
        ):
            self.polarizer_direction_combo.setCurrentIndex(1)
            self.hwp_direction_combo.setCurrentIndex(1)

        remembered = []
        if self.polarizer_initial_axis_remember_check.isChecked():
            remembered.append("偏振片初始夹角")
        if self.hwp_fixed_analyzer_remember_check.isChecked():
            remembered.append("固定偏振片夹角")
        if self.hwp_initial_fast_relative_remember_check.isChecked():
            remembered.append("HWP 初始夹角")
        remember_text = (
            f"；已保留：{'、'.join(remembered)}" if remembered else ""
        )
        self.log_panel.append(
            f"已根据所选文件设置测量方式与机械角度：{inferred_mode}{remember_text}。"
            "请核对角度表和旋转方向后再执行分析。"
        )

    def _invalidate_groups(self,keys):
        if self.project_analysis:self.project_analysis.workflow_errors.pop("ellipse",None)
        if not self.batch_outputs:
            self._invalidate_fit_for_settings();return
        changed=False
        for i,(label,(version,old)) in enumerate(self.batch_outputs):
            if i<len(self.angle_groups) and self.angle_groups[i][0] in keys:
                self.batch_outputs[i]=(label,(None,([],[],["输入已修改，未执行该组。"])))
                self.batch_result_combo.setItemText(i,label+" · 待计算");changed=True
        if changed:
            self._active_group_view=None;self._preview_color_context=[];self._build_result_scopes()
            self._show_batch_group(self.batch_result_combo.currentIndex());self.project_analysis.changed()

    def _invalidate_common_angles(self,*_):
        if self.batch_outputs:
            self._invalidate_groups({k for k,_,__ in self.angle_groups if k not in self.angle_overrides})
        else:self._invalidate_fit_for_settings()

    def _change_group_mode(self):
        self._invalidate_fit_for_settings()
        self._sync_angle_groups()
        self._rebuild_angle_table()

    def _sync_angle_groups(self):
        current=self.angle_group_combo.currentData();self.angle_groups=[]
        if self.project_analysis and self.batch_fit_check.isChecked() and self.selected_data:
            try:self.angle_groups=self._batch_groups()
            except ValueError:pass
        with QSignalBlocker(self.angle_group_combo),QSignalBlocker(self.angle_tabs):
            self.angle_group_combo.clear()
            while self.angle_tabs.count():self.angle_tabs.removeTab(0)
            for key,label,_ in self.angle_groups or [(None,"本次所选光谱",[])]:
                self.angle_group_combo.addItem(label,key);self.angle_tabs.addTab(label)
            i=max(0,self.angle_group_combo.findData(current));self.angle_group_combo.setCurrentIndex(i);self.angle_tabs.setCurrentIndex(i)

    def _edit_group_settings(self):
        if self._professional_job_token is not None:return
        key = self.angle_group_combo.currentData()
        if not key:
            return
        settings = {**self._project_ellipse_settings(), **self.angle_overrides.get(key, {})}
        dialog = QDialog(self)
        dialog.setWindowTitle(f"单组参数 · {self.angle_group_combo.currentText()}")
        form = QFormLayout(dialog)
        mode = NoWheelComboBox()
        mode.addItem("旋转偏振片", "rotate_polarizer")
        mode.addItem("固定偏振片，旋转半波片", "rotate_hwp_fixed_polarizer")
        mode.setCurrentIndex(mode.findData(settings["measurement_mode"]))
        form.addRow("测量方式", mode)
        fields = {}
        for name, label in (("polarizer_axis", "偏振片初始透光轴 / °"),
                            ("hwp_fixed_axis", "固定偏振片夹角 / °"),
                            ("hwp_initial_relative", "半波片初始快轴相对夹角 / °")):
            control = NoWheelDoubleSpinBox()
            control.setRange(-3600., 3600.)
            control.setDecimals(6)
            control.setValue(settings[name])
            fields[name] = control
            form.addRow(label, control)
        direction = NoWheelComboBox()
        direction.addItem("逆时针", True)
        direction.addItem("顺时针", False)
        direction.setCurrentIndex(direction.findData(settings["polarizer_ccw" if mode.currentIndex() == 0 else "hwp_ccw"]))
        form.addRow("旋转方向", direction)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted and self._professional_job_token is None:
            self.angle_overrides[key] = {**{name: field.value() for name, field in fields.items()},
                                         "measurement_mode": mode.currentData(), "polarizer_ccw": direction.currentData(),
                                         "hwp_ccw": direction.currentData()}
            self._invalidate_groups({key})
            self._rebuild_angle_table()

    def _reset_group_settings(self):
        if self._professional_job_token is not None:return
        self.angle_overrides.pop(self.angle_group_combo.currentData(), None)
        self._invalidate_groups({self.angle_group_combo.currentData()})
        self._rebuild_angle_table()

    def _group_converted(self, key, records, *, strict):
        sources = {datum.source_key: datum for datum in reversed(records)}
        ordered = list(dict.fromkeys(datum.source_key for datum in records))
        mechanical = {identity: self.manual_angles.get(identity, sources[identity].mechanical_angle_deg)
                      for identity in ordered}
        valid = [identity for identity in ordered if mechanical[identity] is not None and np.isfinite(mechanical[identity])]
        if not valid:
            return {}
        settings = {**self._project_ellipse_settings(), **self.angle_overrides.get(key, {})}
        values = [mechanical[identity] for identity in valid]
        if settings["measurement_mode"] == "rotate_polarizer":
            equivalent = analyzer_angle_from_polarizer_scan(values, values[0], settings["polarizer_axis"],
                                                            settings["polarizer_ccw"])
        else:
            equivalent = analyzer_angle_from_hwp_scan(values, values[0], settings["hwp_fixed_axis"],
                                                     settings["hwp_initial_relative"], settings["hwp_ccw"])
        return dict(zip(valid, zip(values, equivalent, strict=True), strict=True))

    def _rebuild_angle_table(self):
        key = self.angle_group_combo.currentData()
        editable=self._professional_job_token is None
        self.angle_override_button.setEnabled(editable and bool(key))
        self.angle_reset_button.setEnabled(editable and key in self.angle_overrides)
        self.angle_override_state.setText("单组参数" if key in self.angle_overrides else "公共参数")
        data = next((records for eid, _, records in self.angle_groups if eid == key), self.selected_data)
        sources: OrderedDict[tuple[str, str], PeakDatum] = OrderedDict()
        for datum in data:
            sources.setdefault(datum.source_key, datum)
        self._angle_table_updating = True
        self.angle_table.setRowCount(len(sources))
        for row, (key, datum) in enumerate(sources.items()):
            workbook_item = QTableWidgetItem(self._source_text(datum)[0])
            workbook_item.setData(Qt.ItemDataRole.UserRole, key)
            file_item = QTableWidgetItem(datum.display_name);file_item.setToolTip(self._source_text(datum)[1])
            waveplate_item = QTableWidgetItem(datum.waveplate_type or "")
            parsed_angle = self.manual_angles.get(key, datum.mechanical_angle_deg)
            angle_item = QTableWidgetItem("" if parsed_angle is None else f"{float(parsed_angle):.6f}")
            equivalent_item = QTableWidgetItem("")
            equivalent_item.setFlags(equivalent_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            for item in (workbook_item, file_item, waveplate_item):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.angle_table.setItem(row, 0, workbook_item)
            self.angle_table.setItem(row, 1, file_item)
            self.angle_table.setItem(row, 2, waveplate_item)
            self.angle_table.setItem(row, 3, angle_item)
            self.angle_table.setItem(row, 4, equivalent_item)
            if parsed_angle is not None:
                self.manual_angles[key] = float(parsed_angle)
        self._angle_table_updating = False
        self._update_angle_conversion_preview()
        with QSignalBlocker(self.selection_tree):
            for i,leaf in getattr(self,'_leaves',{}).items():
                d=self.peak_data[i];v=self.manual_angles.get(d.source_key,d.mechanical_angle_deg);leaf.setText(3,'未设置' if v is None else f'{v:g}°')

    def _quick_fill_angles(self):
        if self._professional_job_token is not None:return
        if self.angle_table.rowCount() == 0:
            QMessageBox.warning(self, "没有角度表", "请先应用数据选择。")
            return
        if len(self.angle_groups) > 1 and self.angle_group_combo.currentData() is None:
            QMessageBox.information(self, "先选择一个实验组", "各组扫描角度按来源分别记录。请先选择要填写角度的实验组。")
            return
        start = float(self.quick_start_spin.value())
        step = float(self.quick_step_spin.value())
        self._angle_table_updating = True
        for row in range(self.angle_table.rowCount()):
            angle = start + row * step
            self.angle_table.item(row, 3).setText(f"{angle:.6f}")
            key = self.angle_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            self.manual_angles[key] = angle
        self._angle_table_updating = False
        self._update_angle_conversion_preview()
        self._invalidate_groups({self.angle_group_combo.currentData()})
        self.log_panel.append(
            f"已按表格顺序快速填写机械角度：起始 {start:g}°，步长 {step:g}°。"
        )

    def _reparse_angles(self):
        if self._professional_job_token is not None:return
        self._invalidate_groups({self.angle_group_combo.currentData()})
        key = self.angle_group_combo.currentData()
        if key:
            for eid, _, records in self.angle_groups:
                if eid == key:
                    for datum in records:
                        self.manual_angles.pop(datum.source_key, None)
        else:
            self.manual_angles.clear()
        self._rebuild_angle_table()
        self.log_panel.append("已重新按来源元数据和文件名解析机械角度。")

    def _on_angle_table_changed(self, item):
        if self._angle_table_updating or item.column() != 3:
            return
        row = item.row()
        key = self.angle_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        try:
            value = float(item.text())
        except ValueError:
            value = None
        self.manual_angles[key] = value if value is not None and np.isfinite(value) else None
        self._update_angle_conversion_preview()
        self._invalidate_groups({self.angle_group_combo.currentData()})

    def _on_mode_changed(self, *_args):
        self.mode_stack.setCurrentIndex(0 if self.polarizer_mode_radio.isChecked() else 1)
        self._update_angle_conversion_preview()

    def _initial_mechanical_angle(self):
        if self.angle_table.rowCount() == 0:
            return 0.0
        try:
            return float(self.angle_table.item(0, 3).text())
        except Exception:
            return 0.0

    def _convert_angles(self, mechanical):
        initial_mechanical = self._initial_mechanical_angle()
        if self.polarizer_mode_radio.isChecked():
            return analyzer_angle_from_polarizer_scan(
                mechanical,
                initial_mechanical,
                self.polarizer_initial_axis_spin.value(),
                bool(self.polarizer_direction_combo.currentData()),
            )
        return analyzer_angle_from_hwp_scan(
            mechanical,
            initial_mechanical,
            self.hwp_fixed_analyzer_spin.value(),
            self.hwp_initial_fast_relative_spin.value(),
            bool(self.hwp_direction_combo.currentData()),
        )

    def _update_angle_conversion_preview(self, *_args):
        if self.angle_table.rowCount() == 0:
            self.initial_mechanical_label.setText("当前扫描第一点机械角：尚未载入角度表")
            return
        self.initial_mechanical_label.setText(
            f"当前扫描第一点机械角（自动读取）：{self._initial_mechanical_angle():.6f}°"
        )
        grouped = {}
        for key, _, records in self.angle_groups:
            grouped.update(self._group_converted(key, records, strict=False))
        self._angle_table_updating = True
        for row in range(self.angle_table.rowCount()):
            try:
                mechanical = float(self.angle_table.item(row, 3).text())
                identity = self.angle_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
                equivalent = grouped[identity][1] if self.angle_groups else float(np.asarray(self._convert_angles([mechanical]))[0])
                self.angle_table.item(row, 4).setText(f"{equivalent:.6f}")
            except Exception:
                self.angle_table.item(row, 4).setText("")
        self._angle_table_updating = False

    def _angle_mapping(self):
        mapping = {}
        missing = []
        for row in range(self.angle_table.rowCount()):
            key = self.angle_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            try:
                mechanical = float(self.angle_table.item(row, 3).text())
            except Exception:
                missing.append(self.angle_table.item(row, 1).text())
                continue
            equivalent = float(np.asarray(self._convert_angles([mechanical]))[0])
            mapping[key] = (mechanical, equivalent)
        if missing:
            raise ValueError("以下来源文件缺少有效机械角度：\n" + "\n".join(missing[:10]))
        return mapping

    def _batch_groups(self):
        result={}
        for record in self.selected_data:
            key=self._group_record(record)
            if key in {"ambiguous","unassigned"}: raise ValueError("部分光谱尚未确认本次分组，请重新确认 B 区域。")
            result.setdefault(key,[]).append(record)
        return [(k,self._group_label(k),result[k]) for k in dict.fromkeys([*self._catalog_labels,*result]) if k in result]

    def _remember_group_view(self):
        if self._active_group_view is None:return
        from copy import deepcopy
        self._capture_preview_color_overrides()
        v=self._group_views.setdefault(self._active_group_view,{})
        v.update(colors=deepcopy(self._plot_color_overrides),overlays=[r.peak_key for r in self._selected_overlay_results()],
                 peak=self.preview_peak_combo.currentIndex(),normalize=self.normalize_intensity_check.isChecked(),
                 size=self.export_image_size.value() or (8.2,5.2),default_size=self.export_image_size.use_default_check.isChecked(),
                 checks=[c.isChecked() for c in (self.export_excel_check,self.export_polar_check,self.export_fit_curve_check,self.export_ellipse_check,self.export_overlay_check)])

    def _build_result_scopes(self):
        self.output_groups.clear();self.compare_peak.clear()
        keys={}
        for i,(label,(version,(fits,_,errors))) in enumerate(self.batch_outputs):
            it=QListWidgetItem(label);it.setData(Qt.ItemDataRole.UserRole,i);it.setFlags(it.flags()|Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if version else Qt.CheckState.Unchecked)
            if not version:it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.output_groups.addItem(it)
            for fit in fits:keys[tuple(fit.peak_key)]=fit.peak_label
        with QSignalBlocker(self.compare_peak):
            for k,label in keys.items():self.compare_peak.addItem(label,k)
        self._comparison_changed()

    def _comparison_changed(self,*_):
        on=self.compare_radio.isChecked()
        for c in (self.compare_groups,self.compare_peak,self.compare_hint):c.setVisible(on)
        key=self.compare_peak.currentData()
        old={self.compare_groups.item(i).data(Qt.ItemDataRole.UserRole):self.compare_groups.item(i).checkState()==Qt.CheckState.Checked for i in range(self.compare_groups.count()) if self.compare_groups.item(i).flags() & Qt.ItemFlag.ItemIsEnabled}
        with QSignalBlocker(self.compare_groups):
            self.compare_groups.clear()
            for index,(label,(version,(fits,_,__))) in enumerate(self.batch_outputs):
                ok=key is not None and version and any(r.peak_key==tuple(key) for r in fits)
                it=QListWidgetItem(label if ok else label+" · 无此峰或无有效结果");it.setData(Qt.ItemDataRole.UserRole,index)
                it.setFlags(it.flags()|Qt.ItemFlag.ItemIsUserCheckable);it.setCheckState(Qt.CheckState.Checked if ok and old.get(index,True) else Qt.CheckState.Unchecked)
                if not ok:it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self.compare_groups.addItem(it)
        self._update_fit_preview()

    def _compare_rows(self):
        key=self.compare_peak.currentData()
        if key is None:return []
        rows=[]
        for i in range(self.compare_groups.count()):
            item=self.compare_groups.item(i)
            if item.checkState()!=Qt.CheckState.Checked:continue
            idx=item.data(Qt.ItemDataRole.UserRole)
            if idx>=len(self.batch_outputs):continue
            label,(version,(fits,_,__))=self.batch_outputs[idx]
            for j,r in enumerate(fits):
                if tuple(r.peak_key)==tuple(key):
                    rows.append((label,version,j,replace(r,peak_label=label+" · "+r.peak_label,peak_key=(version,*r.peak_key))));break
        return rows

    def _scope_jobs(self):
        mode=self.output_scope.currentIndex()
        chosen={self.output_groups.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.output_groups.count()) if self.output_groups.item(i).checkState()==Qt.CheckState.Checked}
        return [(i,label,packet) for i,(label,packet) in enumerate(self.batch_outputs)
                if packet[0] and packet[1][0] and (mode==0 or mode==1 and i==self.batch_result_combo.currentIndex() or mode==2 and i in chosen)]

    def _show_batch_group(self,index):
        if not 0<=index<len(self.batch_outputs):return
        self._remember_group_view()
        label,(version,(fits,inputs,errors))=self.batch_outputs[index];binding=self.project_analysis
        self._active_group_view=index;self._preview_color_context=[]
        state=self._group_views.get(index,{})
        self._plot_color_overrides=state.get("colors",{}).copy()
        if version: binding.versions["ellipse"]=version
        else: binding.versions.pop("ellipse",None)
        binding.active_version=version; binding.view_only.discard("ellipse")
        self.fit_results=list(fits); self.fit_input_rows=list(inputs);self.fit_handedness={}
        self._populate_fit_results();self._populate_preview_combo()
        with QSignalBlocker(self.preview_peak_combo),QSignalBlocker(self.overlay_peak_list),QSignalBlocker(self.normalize_intensity_check):
            self.preview_peak_combo.setCurrentIndex(min(state.get("peak",0),len(fits)-1))
            self.normalize_intensity_check.setChecked(state.get("normalize",True))
            for j,fit in enumerate(fits):self.overlay_peak_list.item(j).setCheckState(Qt.CheckState.Checked if fit.peak_key in state.get("overlays",[]) else Qt.CheckState.Unchecked)
        for c,checked in zip((self.export_excel_check,self.export_polar_check,self.export_fit_curve_check,self.export_ellipse_check,self.export_overlay_check),state.get("checks",[True,True,True,True,False])):c.setChecked(checked)
        self.export_image_size.use_default_check.setChecked(state.get("default_size",True))
        if "size" in state:
            self.export_image_size.width_spin.setValue(state["size"][0]);self.export_image_size.height_spin.setValue(state["size"][1])
        self._update_fit_preview();binding._refresh_graphs()
        self.log_panel.append(f"{label} · {len(fits)} 个拟合结果"+(" · "+"；".join(errors) if errors else ""))

    def _ellipse_input_state(self):
        # User-facing inputs only. Preview selection/zoom and the stop flag
        # do not change any of the numerical inputs.
        settings={k:v for k,v in self._project_ellipse_settings().items() if k not in {"plot","imin_overrides"}}
        return (self._selection_applied, self.batch_fit_check.isChecked(), settings,
                tuple(self._qwp_assignment_key(self.peak_data[i]) for i in self._checked_data_indices()),
                tuple((self._qwp_assignment_key(r), self._group_record(r), self.manual_angles.get(r.source_key,r.mechanical_angle_deg))
                      for r in self.selected_data),
                {k:dict(v) for k,v in self.angle_overrides.items()})

    def _fit_busy_controls(self):
        return (self.angle_override_button,self.angle_reset_button,self.angle_tabs,self.bulk_pick,self.bulk_clear,
                self.quick_start_spin,self.quick_step_spin,self.peak_scope,self.bulk_peak,
                self.qwp_experiment_type_selector,
                self.clear_qwp_button,self.qwp_table,self.qwp_metric_combo,self.handedness_threshold_check,
                self.handedness_threshold_spin,self.assign_qwp_plus_button,self.assign_qwp_minus_button,
                self.assign_qwp_clear_button,self.qwp_select_all_button,self.qwp_select_none_button,self.run_handedness_button,
                self.fit_result_table,self.imin_override_peak_combo,self.imin_override_check,
                self.batch_result_combo,self.output_groups,self.output_scope,
                self.run_fit_button,self.selection_tree,self.select_all_button,self.select_none_button,self.clear_peak_button,
                self.apply_selection_button,self.quick_fill_button,self.reparse_angle_button,self.angle_table,
                self.polarizer_mode_radio,self.hwp_mode_radio,self.polarizer_initial_axis_spin,self.hwp_fixed_analyzer_spin,
                self.hwp_initial_fast_relative_spin,self.polarizer_direction_combo,self.hwp_direction_combo,self.analysis_metric_combo,self.batch_fit_check)

    def _run_fit(self):
        if self._professional_job_token is not None:return
        if not self._selection_applied or not self.selected_data:
            QMessageBox.warning(
                self,
                "数据选择尚未应用",
                "请先在 B 中点击“确认所选数据并生成角度表”，再执行椭圆偏振分析。",
            )
            return
        metric = self._analysis_metric()
        if metric == ANALYSIS_METRIC_HALF_AREA:
            missing = [datum for datum in self.selected_data if analysis_value_for_datum(datum, metric) is None]
            if missing and not (self.project_analysis and self.batch_fit_check.isChecked()):
                QMessageBox.warning(
                    self,
                    "缺少半峰面积数据",
                    f"当前选择中有 {len(missing)} 条记录没有有效半峰面积。\n\n"
                    "请返回“区间寻峰”，勾选“计算半峰面积（FWHM 区间）”重新执行并导出，"
                    "或切换回“峰高”分析。",
                )
                return
        try:
            angle_mapping = {} if self.project_analysis and self.batch_fit_check.isChecked() else self._angle_mapping()
        except ValueError as exc:
            QMessageBox.warning(self, "机械角度不完整", str(exc))
            return
        measurement_mode = (
            "rotate_polarizer"
            if self.polarizer_mode_radio.isChecked()
            else "rotate_hwp_fixed_polarizer"
        )

        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            if self.batch_fit_check.isChecked():
                try:
                    groups = self._batch_groups()
                except ValueError as exc:
                    QMessageBox.warning(self,"实验组待确认",str(exc));return
                per_group = []
                for key, label, records in groups:
                    angle_mapping.update(self._group_converted(key, records, strict=True))
                    per_group.append((label,records,{"experiment_group_id":key,"imin_overrides":[],**self.angle_overrides.get(key,{})}))
                self._batch_cancel.clear()
                self.cancel_batch_button.show()
                task = self.project_analysis.run("ellipse_batch", per_group, angle_mapping,
                                                 self._project_ellipse_settings(), cancelled=self._batch_cancel.is_set,defer_publish=True)
            else:
                if len({self._group_record(r) for r in self.selected_data})>1:
                    QMessageBox.warning(self,"不能混合实验组","当前选择属于多个实验组。请分别拟合，或在 B 中只选择一个实验组。"); return
                task = self.project_analysis.run("ellipse", list(self.selected_data), dict(angle_mapping),
                                                 self._project_ellipse_settings(),defer_publish=True)
        else:
            task = (fit_selected_peak_data, list(self.selected_data), dict(angle_mapping),
                    measurement_mode, self._analysis_metric())

        self._active_analysis_kind='ellipse'
        token=object();request_state=self._ellipse_input_state() if self.project_analysis else None
        self._professional_job_token=token
        def on_result(payload):
            binding=self.project_analysis
            if self._professional_job_token is not token or binding and binding._closed:return
            if binding and self._ellipse_input_state()!=request_state:
                self._invalidate_fit_for_settings()
                binding.workflow_errors["ellipse"]="拟合期间输入已变化。本次结果未写入项目，请重新运行。"
                binding.changed()
                self.log_panel.append(binding.workflow_errors["ellipse"])
                return
            if binding:
                service=binding.data.analysis
                if isinstance(payload,list):
                    finalized=[]
                    for label,(proposal,(fits,inputs,errors)) in payload:
                        try:version=service.publish_ellipse(proposal)
                        except (OSError,ValueError,RuntimeError) as exc:
                            version=None;fits=[];inputs=[];errors=[*errors,f"保存失败：{exc}"]
                        finalized.append((label,(version,(fits,inputs,errors))))
                    payload=finalized
                else:
                    proposal,output=payload;payload=service.publish_ellipse(proposal),output
            self._reset_batch_results()
            if self.project_analysis and isinstance(payload, list):
                self.batch_outputs = payload
                self.project_analysis.changed()
                self.batch_result_combo.blockSignals(True)
                for label,(version,(_,__,errors)) in payload:
                    state=("部分完成" if errors else "已计算") if version else ("未执行" if any("未执行" in x for x in errors) else "失败")
                    self.batch_result_combo.addItem(f"{label} · {state}")
                self._build_result_scopes()
                self.batch_result_combo.blockSignals(False)
                self.batch_result_combo.show()
                self._show_batch_group(0)
                outcomes = [f"{label}：{'；'.join(packet[1][2])}" for label, packet in payload if packet[1][2]]
                if outcomes:
                    QMessageBox.warning(self, "部分实验组未完成", "\n".join(outcomes[:10]))
                return
            if self.project_analysis:
                payload = self.project_analysis.accept("ellipse", payload)
            results, input_rows, errors = payload
            self.fit_results = results
            self.fit_input_rows = input_rows
            self._populate_fit_results()
            self._populate_preview_combo()
            self._update_fit_preview()
            self.log_panel.append(
                f"椭圆偏振分析完成：成功拟合 {len(results)} 个峰区间，失败 {len(errors)} 个。"
            )
            if errors:
                QMessageBox.warning(self, "部分峰区间无法拟合", "\n".join(errors[:12]))

            negative_results = [result for result in results if result.imin_fit < 0.0]
            if negative_results:
                names = "\n".join(f"• {result.peak_label}" for result in negative_results[:10])
                extra = "" if len(negative_results) <= 10 else f"\n……另有 {len(negative_results) - 10} 个峰区间"
                first_negative_index = next(
                    (index for index, item in enumerate(results) if item.imin_fit < 0.0),
                    0,
                )
                self.imin_override_peak_combo.setCurrentIndex(first_negative_index)
                symbol = self._analysis_symbol()
                QMessageBox.warning(
                    self,
                    f"部分峰区间拟合 {symbol}min 小于 0",
                    f"下列峰区间的最佳拟合 {symbol}min<0：\n"
                    f"{names}{extra}\n\n"
                    + _imin_override_help(symbol),
                )
            elif results and not errors:
                QMessageBox.information(self, "分析完成", f"成功拟合 {len(results)} 个峰区间。")

        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda message: self.project_analysis.calculation_failed("ellipse",message) if self.project_analysis else QMessageBox.critical(self, "椭圆偏振分析失败", message),
            on_finished=lambda:self._professional_job_done(token),
            progress_bar=self.progress,
            busy_widgets=(
                self.run_fit_button, self.load_peak_button, self.clear_peak_button,
                self.select_all_button, self.select_none_button, self.apply_selection_button,
                self.selection_tree, self.export_button,
                self.angle_table, self.quick_fill_button, self.reparse_angle_button,
                self.polarizer_mode_radio, self.hwp_mode_radio,
                self.polarizer_initial_axis_spin, self.hwp_fixed_analyzer_spin,
                self.hwp_initial_fast_relative_spin, self.polarizer_initial_axis_remember_check,
                self.hwp_fixed_analyzer_remember_check, self.hwp_initial_fast_relative_remember_check,
                self.polarizer_direction_combo, self.hwp_direction_combo, self.analysis_metric_combo, self.batch_fit_check,
                *self._fit_busy_controls(),*(self.project_analysis.actions if self.project_analysis else ()),
            ),
        )

    def _professional_job_done(self,token):
        if self._professional_job_token is not token:return
        self._professional_job_token=None
        self.cancel_batch_button.hide()
        self._rebuild_angle_table()
        self._mark_selection_pending(message=False)
        self._sync_imin_override_control()
        if self.project_analysis:self.project_analysis._refresh_graphs()

    def _populate_fit_results(self):
        self._fit_table_updating = True
        self.fit_result_table.setRowCount(len(self.fit_results))
        for row, result in enumerate(self.fit_results):
            values = [
                result.peak_label,
                result.point_count,
                result.imax,
                result.imin_fit,
                result.data_min,
            ]
            for column, value in enumerate(values):
                if isinstance(value, float):
                    text = "" if not np.isfinite(value) else f"{value:.8g}"
                else:
                    text = str(value)
                item = QTableWidgetItem(text)
                if column != 0:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.fit_result_table.setItem(row, column, item)

            force_item = QTableWidgetItem("")
            force_item.setFlags(
                (force_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                & ~Qt.ItemFlag.ItemIsEditable
            )
            force_item.setCheckState(
                Qt.CheckState.Checked
                if bool(result.use_data_min_for_ellipse)
                else Qt.CheckState.Unchecked
            )
            force_item.setData(Qt.ItemDataRole.UserRole, row)
            symbol = "A" if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else "I"
            force_item.setToolTip(_imin_override_help(symbol))
            self.fit_result_table.setItem(row, 5, force_item)
            self._refresh_fit_result_row(row)
        self._fit_table_updating = False

    def _refresh_fit_result_row(self, row):
        if not (0 <= row < len(self.fit_results)):
            return
        result = self.fit_results[row]
        symbol = "A" if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else "I"
        display_status = result.status.replace(
            f"，建议勾选“强制 {symbol}min=实测最小值”",
            "，仅在理论椭圆无法正常绘制时考虑强制替换",
        )
        tail_values = [
            result.imin_for_ellipse,
            result.axis_ratio_b_over_a,
            result.long_axis_angle_deg,
            result.r_squared,
            display_status,
        ]
        for column, value in zip(range(6, 11), tail_values):
            if isinstance(value, float):
                text = "" if not np.isfinite(value) else f"{value:.8g}"
            else:
                text = str(value)
            item = self.fit_result_table.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.fit_result_table.setItem(row, column, item)
            item.setText(text)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def _on_fit_result_item_changed(self, item):
        if self._fit_table_updating or item.column() != 5:
            return
        row = item.row()
        if not (0 <= row < len(self.fit_results)):
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        if not self._save_imin_change(row, enabled):
            self._populate_fit_results()
            self._sync_imin_override_control()
            return
        set_imin_data_min_override(self.fit_results[row], enabled)
        self._fit_table_updating = True
        self._refresh_fit_result_row(row)
        self._fit_table_updating = False
        if self.imin_override_peak_combo.currentData() == row:
            self._sync_imin_override_control()
        self._update_fit_preview()

    def _sync_imin_override_control(self, *_args):
        index = self.imin_override_peak_combo.currentData()
        valid = index is not None and 0 <= int(index) < len(self.fit_results)
        self.imin_override_check.setEnabled(valid)
        self.imin_override_check.blockSignals(True)
        self.imin_override_check.setChecked(
            bool(self.fit_results[int(index)].use_data_min_for_ellipse) if valid else False
        )
        self.imin_override_check.blockSignals(False)

    def _on_imin_override_toggled(self, enabled):
        index = self.imin_override_peak_combo.currentData()
        if index is None:
            return
        row = int(index)
        if not (0 <= row < len(self.fit_results)):
            return
        if not self._save_imin_change(row, bool(enabled)):
            self._sync_imin_override_control()
            return
        set_imin_data_min_override(self.fit_results[row], bool(enabled))
        self._fit_table_updating = True
        force_item = self.fit_result_table.item(row, 5)
        if force_item is not None:
            force_item.setCheckState(
                Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked
            )
        self._refresh_fit_result_row(row)
        self._fit_table_updating = False
        self._update_fit_preview()

    def _populate_preview_combo(self):
        self.preview_peak_combo.blockSignals(True)
        self.preview_peak_combo.clear()
        self.imin_override_peak_combo.blockSignals(True)
        self.imin_override_peak_combo.clear()
        self.overlay_peak_list.blockSignals(True)
        self.overlay_peak_list.clear()
        for index, result in enumerate(self.fit_results):
            self.preview_peak_combo.addItem(result.peak_label, index)
            self.imin_override_peak_combo.addItem(result.peak_label, index)
            item = QListWidgetItem(result.peak_label)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, index)
            self.overlay_peak_list.addItem(item)
        self.overlay_peak_list.blockSignals(False)
        self.preview_peak_combo.blockSignals(False)
        self.imin_override_peak_combo.blockSignals(False)
        self.imin_override_peak_combo.setEnabled(bool(self.fit_results))
        self.imin_override_check.setEnabled(bool(self.fit_results))
        self._sync_imin_override_control()

    def _set_overlay_check_state(self, state):
        self.overlay_peak_list.blockSignals(True)
        for row in range(self.overlay_peak_list.count()):
            self.overlay_peak_list.item(row).setCheckState(state)
        self.overlay_peak_list.blockSignals(False)
        self._update_fit_preview()

    def _selected_overlay_results(self):
        results = []
        for row in range(self.overlay_peak_list.count()):
            item = self.overlay_peak_list.item(row)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            index = item.data(Qt.ItemDataRole.UserRole)
            try:
                results.append(self.fit_results[int(index)])
            except Exception:
                continue
        return results

    @staticmethod
    def _default_cycle_color(index):
        colors = list(matplotlib.rcParams.get("axes.prop_cycle").by_key().get("color", []))
        if not colors:
            colors = ["C0"]
        return to_hex(colors[int(index) % len(colors)])

    def _color_override(self, category, result):
        return self._plot_color_overrides.get(category, {}).get(tuple(result.peak_key))

    def _capture_preview_color_overrides(self):
        """从当前三张预览图读取曲线颜色，忽略所有其它交互式样式修改。"""
        for figure, line_index, category, peak_key, default_color in list(self._preview_color_context):
            if not figure.axes:
                continue
            lines = figure.axes[0].lines
            if line_index < 0 or line_index >= len(lines):
                continue
            try:
                current = to_hex(lines[line_index].get_color())
            except Exception:
                continue
            mapping = self._plot_color_overrides.setdefault(category, {})
            if current.lower() == str(default_color).lower():
                mapping.pop(tuple(peak_key), None)
                if not mapping:
                    self._plot_color_overrides.pop(category, None)
            else:
                mapping[tuple(peak_key)] = current

    def _rebuild_preview_color_context(self, results, overlay_mode):
        context = []
        if not results:
            self._preview_color_context = context
            return

        if overlay_mode:
            # Polar/Fit：每个峰区间各有一条拟合曲线。
            for result_index, result in enumerate(results):
                key = tuple(result.peak_key)
                default = self._default_cycle_color(result_index)
                context.append((self.polar_figure, result_index, "overlay_polar", key, default))
                context.append((self.fit_curve_figure, result_index, "overlay_fit", key, default))

            # Ellipse 模式中，每个有效峰对应“椭圆 + 长轴”两条曲线，并按有效峰顺序索引。
            line_index = 0
            for result_index, result in enumerate(results):
                x, _y = normalized_ellipse_xy(result)
                if not x.size:
                    continue
                key = tuple(result.peak_key)
                context.append((
                    self.ellipse_figure, line_index, "overlay_ellipse", key,
                    self._default_cycle_color(2 * result_index),
                ))
                context.append((
                    self.ellipse_figure, line_index + 1, "overlay_ellipse_axis", key,
                    self._default_cycle_color(2 * result_index + 1),
                ))
                line_index += 2
        else:
            result = results[0]
            key = tuple(result.peak_key)
            context.append((self.polar_figure, 0, "polar_fit", key, self._default_cycle_color(0)))
            context.append((self.fit_curve_figure, 0, "fit_curve", key, self._default_cycle_color(0)))
            x, _y = normalized_ellipse_xy(result)
            if x.size:
                context.append((self.ellipse_figure, 0, "ellipse", key, self._default_cycle_color(0)))
                context.append((self.ellipse_figure, 1, "ellipse_axis", key, self._default_cycle_color(1)))
        self._preview_color_context = context

    def _export_color_overrides(self):
        # 读取用户在预览图中最后一次确认的曲线颜色。
        self._capture_preview_color_overrides()
        return {category: dict(mapping) for category, mapping in self._plot_color_overrides.items()}

    def _update_fit_preview(self, *_args):
        # 重建图形前保存当前曲线颜色设置。
        self._capture_preview_color_overrides()
        self.polar_figure.clear()
        self.fit_curve_figure.clear()
        self.ellipse_figure.clear()
        self._preview_color_context = []
        if self.compare_radio.isChecked():
            from processing.ellipse_compare import paint_comparison
            paint_comparison([self.polar_figure,self.fit_curve_figure,self.ellipse_figure],self._compare_rows(),self.normalize_intensity_check.isChecked())
            for canvas in (self.polar_canvas,self.fit_curve_canvas,self.ellipse_canvas):canvas.draw_idle()
            return
        if not self.fit_results:
            self.polar_canvas.draw_idle()
            self.fit_curve_canvas.draw_idle()
            self.ellipse_canvas.draw_idle()
            return

        normalize = bool(self.normalize_intensity_check.isChecked())
        overlay_mode = bool(self.overlay_preview_radio.isChecked())
        context_results = []
        if overlay_mode:
            results = self._selected_overlay_results()
            context_results = list(results)
            if not results:
                for figure, message in (
                    (self.polar_figure, "请在“重合显示峰区间”中勾选峰区间"),
                    (self.fit_curve_figure, "请在“重合显示峰区间”中勾选峰区间"),
                    (self.ellipse_figure, "请在“重合显示峰区间”中勾选峰区间"),
                ):
                    ax = figure.add_subplot(111)
                    ax.text(0.5, 0.5, message, ha="center", va="center", transform=ax.transAxes)
                    ax.set_axis_off()
            else:
                draw_overlay_polar(
                    self.polar_figure, results, normalize_intensity=normalize,
                    line_colors=self._plot_color_overrides.get("overlay_polar", {}),
                )
                draw_overlay_fit(
                    self.fit_curve_figure, results, normalize_intensity=normalize,
                    line_colors=self._plot_color_overrides.get("overlay_fit", {}),
                )
                draw_overlay_ellipse(
                    self.ellipse_figure, results,
                    ellipse_colors=self._plot_color_overrides.get("overlay_ellipse", {}),
                    axis_colors=self._plot_color_overrides.get("overlay_ellipse_axis", {}),
                )
        else:
            index = self.preview_peak_combo.currentData()
            if index is None:
                index = 0
            result = self.fit_results[int(index)]
            context_results = [result]
            draw_polar(
                self.polar_figure, result, normalize_intensity=normalize,
                fit_color=self._color_override("polar_fit", result),
            )
            draw_fit_curve(
                self.fit_curve_figure, result, normalize_intensity=normalize,
                fit_color=self._color_override("fit_curve", result),
            )
            draw_ellipse(
                self.ellipse_figure, result,
                ellipse_color=self._color_override("ellipse", result),
                axis_color=self._color_override("ellipse_axis", result),
            )

        if self.ellipse_figure.axes and self.fit_handedness:
            from processing.polarization_tasks import handedness_arrow
            for result in context_results:
                judgement = self.fit_handedness.get(result.peak_key)
                x, y = handedness_arrow(result, judgement)
                if x:
                    axis = self.ellipse_figure.axes[0]
                    axis.annotate(judgement, xy=(x[-1], y[-1]), xytext=(x[0], y[0]),
                                  arrowprops={"arrowstyle": "->", "color": "#245970"}, color="#245970")
        self._rebuild_preview_color_context(context_results, overlay_mode)
        self.polar_canvas.draw_idle()
        self.fit_curve_canvas.draw_idle()
        self.ellipse_canvas.draw_idle()

    @staticmethod
    def _qwp_assignment_key(datum):
        return (
            datum.source_key,
            int(datum.row_number),
            tuple(datum.peak_key),
        )

    def _load_qwp_data(self):
        paths, _ = get_open_file_names(
            self,
            "读取 QWP 区间寻峰结果 Excel",
            "",
            "Excel files (*.xlsx *.xlsm)",
        )
        if not paths:
            return
        new_paths, duplicates = filter_new_import_paths(paths, self.qwp_paths)
        if duplicates:
            QMessageBox.information(
                self,
                "已跳过重复 Excel",
                f"有 {len(duplicates)} 个 QWP Excel 已经读取过，本次不会重复追加。",
            )
        if not new_paths:
            return
        paths = [str(path) for path in new_paths]

        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.import_call(paths, "peak")
            if task is None:
                return
        else:
            task = (load_peak_workbooks, list(paths))

        def on_result(result):
            loaded, successful_paths, errors = result
            if self.project_analysis:
                self._add_project_peaks(loaded, qwp=True)
                self.qwp_paths.extend(path for path in successful_paths if path not in self.qwp_paths)
                if errors:
                    QMessageBox.warning(self, "部分 QWP Excel 读取失败", "\n".join(errors[:10]))
                return
            if loaded:
                self._invalidate_handedness_for_settings()
            self.qwp_data.extend(loaded)
            for path in successful_paths:
                if path not in self.qwp_paths:
                    self.qwp_paths.append(path)
            self._rebuild_qwp_table()
            self.qwp_experiment_type_selector.set_records(self.qwp_data)
            self.log_panel.append(
                f"已读取 QWP 峰值数据 {len(loaded)} 条。请在表格中标记 +45° / -45°。"
            )
            if errors:
                QMessageBox.warning(self, "部分 QWP Excel 读取失败", "\n".join(errors[:10]))

        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "QWP Excel 读取失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.load_qwp_button, self.clear_qwp_button, self.run_handedness_button, self.export_button),
        )

    def _invalidate_handedness_for_settings(self, *_args):
        """Invalidate the live result even if its view is already empty."""
        invalidated=bool(self.handedness_results)
        binding=self.project_analysis
        if binding:
            invalidated=binding.invalidate_result("qwp") or invalidated
        self.handedness_results=[]
        if binding:
            binding.update_result_status();binding.changed()
        self.handedness_table.setRowCount(0)
        self.qwp_chart_panel.hide()
        if invalidated:
            self.qwp_figure.clear();self.qwp_canvas.draw_idle()
            self.log_panel.append("QWP 参与数据、±45° 标记或判断阈值已修改，旋性判断结果已重置，请重新执行。")

    def _on_qwp_assignment_changed(self, key, combo):
        self._invalidate_handedness_for_settings()
        self.qwp_assignments[key] = combo.currentData()

    def _rebuild_qwp_table(self, *, preserve_checks=True):
        old={}
        if preserve_checks:
            for i in range(self.qwp_table.rowCount()):
                item=self.qwp_table.item(i,0)
                datum=item.data(Qt.ItemDataRole.UserRole) if item else None
                if datum is not None:old[self._qwp_assignment_key(datum)]=item.checkState()
        blocker=QSignalBlocker(self.qwp_table)
        self.qwp_table.setRowCount(len(self.qwp_data))
        for row, datum in enumerate(self.qwp_data):
            key = self._qwp_assignment_key(datum)
            use_item = QTableWidgetItem("")
            use_item.setFlags(use_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            use_item.setCheckState(old.get(key,Qt.CheckState.Checked))
            use_item.setData(Qt.ItemDataRole.UserRole, datum)
            self.qwp_table.setItem(row, 0, use_item)

            side_combo = NoWheelComboBox()
            side_combo.addItem("未指定", None)
            side_combo.addItem("+45°", "+45°")
            side_combo.addItem("-45°", "-45°")
            saved_side = self.qwp_assignments.get(key)
            side_index = side_combo.findData(saved_side)
            side_combo.setCurrentIndex(max(0, side_index))
            side_combo.setToolTip(
                "标记这条峰数据对应的 QWP 位置。同一来源中不同记录可以分别设置为 +45° 或 -45°。"
            )
            side_combo.currentIndexChanged.connect(
                lambda _index, k=key, combo=side_combo: self._on_qwp_assignment_changed(k, combo)
            )
            self.qwp_table.setCellWidget(row, 1, side_combo)

            values = [
                self._source_text(datum)[0],
                datum.display_name,
                datum.peak_label,
                self._format_analysis_value(datum),
            ]
            for column, value in enumerate(values, start=2):
                item = QTableWidgetItem(str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column in (2, 3):
                    item.setToolTip(self._source_text(datum)[1])
                self.qwp_table.setItem(row, column, item)
        blocker.unblock()

    def _set_all_qwp_checked(self, checked):
        if self._professional_job_token is not None:return
        self._invalidate_handedness_for_settings()
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.qwp_table.rowCount()):
            item = self.qwp_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self.log_panel.append("QWP 数据已全选。" if checked else "QWP 数据已全部取消。")

    def _set_qwp_experiment_types(self, type_numbers):
        if self._professional_job_token is not None:return
        """只勾选属于指定实验类型的 QWP 数据。"""

        self._invalidate_handedness_for_settings()
        selected_types = {int(value) for value in (type_numbers or set())}
        previous = self.qwp_table.blockSignals(True)
        selected_count = 0
        try:
            for row in range(self.qwp_table.rowCount()):
                item = self.qwp_table.item(row, 0)
                if item is None:
                    continue
                datum = item.data(Qt.ItemDataRole.UserRole)
                checked = record_experiment_type_number(datum) in selected_types
                item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                if checked:
                    selected_count += 1
        finally:
            self.qwp_table.blockSignals(previous)
        self.log_panel.append(
            f"已按实验类型选择 QWP 数据 {selected_count} 条。"
        )

    def _assign_selected_qwp_rows(self, side):
        if self._professional_job_token is not None:return
        rows = sorted({index.row() for index in self.qwp_table.selectionModel().selectedRows()})
        if not rows:
            QMessageBox.information(self, "未选择行", "请先在 QWP 数据表中选择一行或多行。")
            return
        for row in rows:
            combo = self.qwp_table.cellWidget(row, 1)
            if combo is None:
                continue
            index = combo.findData(side)
            combo.setCurrentIndex(max(0, index))
        label = "未指定" if side is None else side
        self.log_panel.append(f"已将 {len(rows)} 行 QWP 数据标记为 {label}。")

    def _clear_qwp_data(self):
        if self._professional_job_token is not None:return
        if not confirm_clear_loaded_data(self, bool(self.qwp_data or self.handedness_results), "QWP ±45° 数据和旋性判断结果"):
            return
        self.qwp_data = []
        self.qwp_paths = []
        self.qwp_assignments = {}
        self._invalidate_handedness_for_settings()
        self.qwp_table.setRowCount(0)
        self.qwp_experiment_type_selector.set_records([])
        self.handedness_table.setRowCount(0)
        self.qwp_chart_panel.hide()
        self.log_panel.append("已清空 QWP 峰值数据和方向标记。")

    def _checked_qwp_data(self):
        plus = []
        minus = []
        unspecified = 0
        for row in range(self.qwp_table.rowCount()):
            item = self.qwp_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            datum = item.data(Qt.ItemDataRole.UserRole)
            combo = self.qwp_table.cellWidget(row, 1)
            side = combo.currentData() if combo is not None else None
            if side == "+45°":
                plus.append(datum)
            elif side == "-45°":
                minus.append(datum)
            else:
                unspecified += 1
        return plus, minus, unspecified

    def _run_handedness(self):
        if self._professional_job_token is not None:return
        plus, minus, unspecified = self._checked_qwp_data()
        if unspecified:
            self.log_panel.append(f"有 {unspecified} 条已勾选 QWP 数据尚未指定方向，将暂不参与旋性判断。")
        if not plus or not minus:
            QMessageBox.warning(
                self,
                "QWP 数据不完整",
                "请在 QWP 数据表中至少标记并勾选一条 +45° 和一条 -45° 数据。",
            )
            return
        metric = self.qwp_metric_combo.currentData()
        if metric == ANALYSIS_METRIC_HALF_AREA:
            missing = [datum for datum in list(plus) + list(minus) if analysis_value_for_datum(datum, metric) is None]
            if missing:
                QMessageBox.warning(
                    self,
                    "缺少半峰面积数据",
                    f"当前 QWP 选择中有 {len(missing)} 条记录没有有效半峰面积。\n\n"
                    "请使用已计算半峰面积的区间寻峰结果，或切换回“峰高”分析。",
                )
                return

        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.run("qwp", list(plus), list(minus), self._project_qwp_settings(),defer_publish=True)
        else:
            task = (calculate_handedness, list(plus), list(minus), float(self.handedness_threshold_spin.value()),
                    bool(self.handedness_threshold_check.isChecked()), self.qwp_metric_combo.currentData())

        def state():
            a,z,u=self._checked_qwp_data()
            return (tuple(self._qwp_assignment_key(r) for r in a),tuple(self._qwp_assignment_key(r) for r in z),u,self._project_qwp_settings())

        self._active_analysis_kind='qwp'
        token=object();request_state=state() if self.project_analysis else None
        self._professional_job_token=token
        def on_result(results):
            binding=self.project_analysis
            if self._professional_job_token is not token or binding and binding._closed:return
            if binding:
                if state()!=request_state:
                    self._invalidate_handedness_for_settings()
                    binding.workflow_errors["qwp"]="旋性计算期间输入已变化。本次结果未写入项目，请重新运行。"
                    binding.changed()
                    self.log_panel.append(binding.workflow_errors["qwp"])
                    return
                proposal,output=results
                results=binding.accept("qwp",(binding.data.analysis.publish_qwp(proposal),output))
            if not results:
                QMessageBox.warning(
                    self,
                    "没有可匹配峰区间",
                    "+45° 与 -45° 数据中没有名称和波数范围一致的峰区间。",
                )
                return
            self._show_handedness_results(results)
            if self.project_analysis:self.project_analysis.update_result_status()
            self.log_panel.append(f"旋性判断完成：{len(results)} 个峰区间。")

        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda message: self.project_analysis.calculation_failed("qwp",message) if self.project_analysis else QMessageBox.critical(self, "旋性判断失败", message),
            on_finished=lambda:self._professional_job_done(token),
            progress_bar=self.progress,
            busy_widgets=(
                self.run_handedness_button, self.load_qwp_button, self.clear_qwp_button,
                self.qwp_table, self.assign_qwp_plus_button, self.assign_qwp_minus_button,
                self.assign_qwp_clear_button, self.qwp_select_all_button, self.qwp_select_none_button,
                self.handedness_threshold_check, self.handedness_threshold_spin, self.export_button,
                self.qwp_metric_combo,*self._fit_busy_controls(),*(self.project_analysis.actions if self.project_analysis else ()),
            ),
        )

    def _show_handedness_results(self, results):
        self.handedness_results = results
        self.qwp_figure.clear()
        self.qwp_chart_panel.setVisible(bool(results))
        if results:
            from processing.polarization_tasks import draw_handedness_comparison
            draw_handedness_comparison(self.qwp_figure, results)
            self.qwp_canvas.draw_idle()
        self.handedness_table.setRowCount(len(results))
        for row, result in enumerate(results):
            values = [
                result.peak_label,
                result.plus_count,
                result.minus_count,
                result.plus_mean,
                result.minus_mean,
                result.chirality_index,
                result.judgement,
            ]
            for column, value in enumerate(values):
                if isinstance(value, float):
                    text = "" if not np.isfinite(value) else f"{value:.8g}"
                else:
                    text = str(value)
                self.handedness_table.setItem(row, column, QTableWidgetItem(text))

    def _all_imported_excel_paths(self):
        paths = []
        for path in list(self.peak_excel_paths) + list(self.qwp_paths):
            if path not in paths:
                paths.append(path)
        return paths

    def _default_output_parent(self):
        parents = distinct_parent_directories(self._all_imported_excel_paths())
        return parents[0] if parents else Path.cwd()

    def _choose_manual_output_parent(self):
        folder = get_existing_directory(
            self,
            "选择椭圆偏振分析输出目录",
            str(self._default_output_parent()),
        )
        return Path(folder) if folder else None

    def _export_results(self, *, mode="default"):
        qwp_page = self.analysis_tabs.currentIndex() == 1
        if not qwp_page and self.project_analysis and not self._selection_applied:
            self.project_analysis.report("请先确认当前勾选数据，再导出有效结果。");return
        fit_results = [] if qwp_page else list(self.fit_results)
        qwp_results = list(self.handedness_results) if qwp_page else []
        metric = self.qwp_metric_combo.currentData() if qwp_page else self._analysis_metric()
        if not fit_results and not qwp_results and not (self.batch_outputs and not qwp_page):
            QMessageBox.warning(self, "没有可导出结果", "请先执行椭圆偏振分析或旋性判断。")
            return
        options = {
            "export_excel": self.export_excel_check.isChecked(),
            "export_polar": not qwp_page and self.export_polar_check.isChecked(),
            "export_fit_curve": not qwp_page and self.export_fit_curve_check.isChecked(),
            "export_ellipse": not qwp_page and self.export_ellipse_check.isChecked(),
            "export_overlay": not qwp_page and self.export_overlay_check.isChecked(),
            "export_handedness": qwp_page and self.export_handedness_check.isChecked(),
        }
        kind = "qwp" if qwp_page else "ellipse"
        if not any(options.values()) and not (self.project_analysis and (self.project_analysis.extra_output(kind) or self.batch_outputs and not qwp_page)):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选一种导出内容。")
            return
        if self.project_analysis:
            code, image = self.project_analysis.output_settings["ellipse"]
            if code.isChecked() and not image.isEnabled():
                if qwp_page:
                    options["export_handedness"] = True
                else:
                    options.update(export_polar=True, export_fit_curve=True, export_ellipse=True)
        if self.project_analysis and self.batch_outputs and not qwp_page:
            self._export_ellipse_batch(options, mode)
            return
        if not self.project_analysis:
            all_excel_paths = self.qwp_paths if qwp_page else self.peak_excel_paths
            if self.export_origin_check.isChecked():
                parent = choose_original_export_parent(
                    self,
                    imported_paths=all_excel_paths,
                    records=None,
                    dialog_title="选择椭圆偏振分析输出目录",
                    source_description="当前椭圆偏振分析输入 Excel",
                )
                if parent is None:
                    return
            else:
                parent = self._choose_manual_output_parent()
                if parent is None:
                    return
            output = unique_timestamped_output_dir(parent, "polarization_analysis")

        plus, minus, _unspecified = self._checked_qwp_data()
        qwp_rows = []
        for side, data in (("+45°", plus), ("-45°", minus)):
            for datum in data:
                qwp_rows.append(
                    {
                        "qwp_position": side,
                        **source_fields(datum),
                        "source_file": datum.source_file,
                        "display_name": datum.display_name,
                        "peak_label": datum.peak_label,
                        "peak_intensity": datum.peak_intensity,
                        "half_peak_area_ir_cm-1_intensity": datum.half_peak_area_ir,
                        "half_peak_area_sfg_nm_intensity": datum.half_peak_area_sfg,
                        "analysis_metric": metric,
                        "analysis_value": analysis_value_for_datum(datum, metric),
                    }
                )
        measurement_mode = (
            "rotate_polarizer"
            if self.polarizer_mode_radio.isChecked()
            else "rotate_hwp_fixed_polarizer"
        )
        overlay_results = self._selected_overlay_results()
        overlay_peak_keys = [tuple(result.peak_key) for result in overlay_results]
        if options["export_overlay"] and len(overlay_peak_keys) < 2:
            QMessageBox.warning(
                self,
                "重合图峰区间不足",
                "已勾选导出多峰重合图，但 D 区域当前少于 2 个重合峰区间。"
                "请至少勾选两个峰区间，或取消“导出多峰重合图与绘图数据”。",
            )
            return

        if self.project_analysis:
            from functools import partial
            from gui.project_manager.analysis_binding import write_ellipse_export

            fit = fit_results
            handedness = qwp_results
            versions = [self.project_analysis.versions[kind] for kind, present in
                        (("ellipse", fit), ("qwp", handedness))
                        if present and kind in self.project_analysis.versions]
            writer = partial(write_ellipse_export, inputs=list(self.fit_input_rows) if fit else [], fits=fit,
                             qwp=handedness, qwp_rows=qwp_rows if qwp_page else [], options=options, overlays=overlay_peak_keys,
                             normalize=self.normalize_intensity_check.isChecked(), measurement=measurement_mode,
                             image_size=self.export_image_size.value() or (8.2, 5.2),
                             colors=self._export_color_overrides(),metric=metric,legacy_links=dict(self.fit_handedness) if fit else {})
            self.project_analysis.export(kind, versions, writer if any(options.values()) else None, mode)
            return

        def on_result(result_path):
            self.log_panel.append(f"椭圆偏振分析结果已导出：{result_path}")
            QMessageBox.information(self, "导出完成", str(result_path))

        start_analysis_task(
            self,
            export_polarization_package,
            output,
            list(self.fit_results),
            list(self.fit_input_rows),
            list(self.handedness_results),
            qwp_rows if qwp_page else [],
            options["export_excel"],
            options["export_polar"],
            options["export_fit_curve"],
            options["export_ellipse"],
            options["export_handedness"],
            options["export_overlay"],
            overlay_peak_keys,
            bool(self.normalize_intensity_check.isChecked()),
            measurement_mode,
            self.export_image_size.value(),
            self._export_color_overrides(),
            metric,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "导出失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.run_fit_button, self.run_handedness_button),
        )

    def _export_ellipse_batch(self, options, mode):
        from functools import partial
        from gui.project_manager.analysis_binding import write_ellipse_batch,write_ellipse_export
        self._remember_group_view()
        binding=self.project_analysis;jobs=[];versions=[]
        for i,label,(version,(fits,inputs,errors)) in self._scope_jobs():
            view=self._group_views.get(i,{})
            prefs=dict(options)
            for k,v in zip(("export_excel","export_polar","export_fit_curve","export_ellipse","export_overlay"),view.get("checks",[True,True,True,True,False])):prefs[k]=v
            if prefs["export_overlay"] and len(view.get("overlays",[]))<2:
                binding.report(f"{label}：多峰重合图需要至少勾选两个峰。");return
            if not any(prefs.values()) and not binding.output_settings["ellipse"][0].isChecked():
                binding.report(f"{label}：没有选择输出内容。");return
            snap=binding.data.analysis.snapshot(version)
            overlays=view.get("overlays",[])
            size=view.get("size",self.export_image_size.value() or (8.2,5.2));norm=view.get("normalize",True)
            renderer=partial(write_ellipse_export,inputs=inputs,fits=fits,qwp=[],qwp_rows=[],
                options={**prefs,"export_overlay":bool(prefs["export_overlay"] and overlays)},overlays=overlays,
                normalize=norm,measurement=snap["measurement_mode"],image_size=size,colors=view.get("colors",{}),metric=snap["metric"])
            jobs.append((label,version,{"size":size,"normalize":norm,"has_content":any(prefs.values())},renderer));versions.append(version)
        if not jobs:binding.report("输出范围没有可用结果。");return
        python,image=binding.output_settings["ellipse"]
        compare=[r for r in self._compare_rows() if r[1] in versions] if self.compare_radio.isChecked() else []
        if self.compare_radio.isChecked() and len(compare)<2:
            binding.report("同峰对比需要输出范围内至少两个已勾选且具有该峰的成功实验组。");return
        writer=partial(write_ellipse_batch,binding.root,jobs,options,python.isChecked(),image.currentData() if image.isEnabled() else None,
            comparison=compare,compare_normalize=self.normalize_intensity_check.isChecked(),compare_size=self.export_image_size.value() or (8.2,5.2),
            incomplete=[{"group":label,"details":p[1][2]} for label,p in self.batch_outputs if p[1][2]])
        binding.export("ellipse",versions,writer,mode,grouped=True)

    def _project_plot_settings(self):
        colors = [(category, peak, color) for category, mapping in self._export_color_overrides().items()
                  for peak, color in mapping.items()]
        return {"normalize": self.normalize_intensity_check.isChecked(),
                "overlay": self.overlay_preview_radio.isChecked(),
                "overlay_peaks": [result.peak_key for result in self._selected_overlay_results()],
                "image_size": self.export_image_size.value() or (8.2, 5.2), "colors": colors}

    def _project_ellipse_settings(self):
        overrides = [result.peak_key for result in self.fit_results if result.use_data_min_for_ellipse]
        return {
            "measurement_mode": "rotate_polarizer" if self.polarizer_mode_radio.isChecked()
            else "rotate_hwp_fixed_polarizer",
            "metric": self._analysis_metric(),
            "polarizer_axis": self.polarizer_initial_axis_spin.value(),
            "polarizer_ccw": bool(self.polarizer_direction_combo.currentData()),
            "hwp_fixed_axis": self.hwp_fixed_analyzer_spin.value(),
            "hwp_initial_relative": self.hwp_initial_fast_relative_spin.value(),
            "hwp_ccw": bool(self.hwp_direction_combo.currentData()),
            "imin_overrides": overrides if self.fit_results else self._project_imin_defaults,
            "plot": self._project_plot_settings(),
        }

    def _project_qwp_settings(self):
        return {"metric": self.qwp_metric_combo.currentData(), "threshold": self.handedness_threshold_spin.value(),
                "use_threshold": self.handedness_threshold_check.isChecked(),
                "plot": self._project_plot_settings()}

    def _save_imin_change(self, row, enabled):
        if not self.project_analysis:
            return True
        binding = self.project_analysis
        version = binding.versions.get("ellipse")
        if not version:
            return True
        if not binding.idle():
            return False
        try:
            updated = binding.data.analysis.update_ellipse(version, row, enabled, {"plot": self._project_plot_settings()})
        except (ValueError, OSError, RuntimeError) as exc:
            binding.report(exc)
            return False
        binding.versions["ellipse"] = updated
        if updated != version:
            binding.view_only.discard("ellipse")
            if self.batch_outputs:
                index = self.batch_result_combo.currentIndex()
                label, (_, old) = self.batch_outputs[index]
                self.batch_outputs[index] = label, (updated, old)
            binding.update_result_status()
        self._project_imin_defaults = binding.data.analysis.snapshot(updated).get("imin_overrides", [])
        return True

    def _restore_ellipse_configuration(self, settings, records, angles):
        self.peak_data = list(records)
        self.peak_excel_paths = list(dict.fromkeys(
            record.workbook_path for record in records if not record.metadata.get("project_peak_version")))
        self._rebuild_selection_tree()
        self.selected_data = list(records)
        self.manual_angles = dict(angles)
        self._selection_applied = bool(records)
        self.source_status.setText(f"{len(self.peak_data)} 条峰记录")
        self.analysis_metric_combo.setCurrentIndex(self.analysis_metric_combo.findData(settings["metric"]))
        self.polarizer_initial_axis_spin.setValue(settings["polarizer_axis"])
        self.hwp_fixed_analyzer_spin.setValue(settings["hwp_fixed_axis"])
        self.hwp_initial_fast_relative_spin.setValue(settings["hwp_initial_relative"])
        self.polarizer_direction_combo.setCurrentIndex(self.polarizer_direction_combo.findData(settings["polarizer_ccw"]))
        self.hwp_direction_combo.setCurrentIndex(self.hwp_direction_combo.findData(settings["hwp_ccw"]))
        polarizer = settings["measurement_mode"] == "rotate_polarizer"
        self.polarizer_mode_radio.setChecked(polarizer)
        self.hwp_mode_radio.setChecked(not polarizer)
        self._sync_angle_groups()
        self._rebuild_angle_table()
        self._mark_selection_pending(message=False)
        self.run_fit_button.setEnabled(bool(records))
        self._project_imin_defaults = list(settings.get("imin_overrides", []))
        self._restore_project_plot(settings.get("plot", {}))

    def _restore_project_plot(self, plot):
        self.normalize_intensity_check.setChecked(plot.get("normalize", True))
        self._preview_color_context = []
        self._plot_color_overrides = {}
        for category, key, color in plot.get("colors", []):
            self._plot_color_overrides.setdefault(category, {})[key] = color
        if plot.get("image_size"):
            width, height = plot["image_size"]
            self.export_image_size.use_default_check.setChecked(False)
            self.export_image_size.width_spin.setValue(width)
            self.export_image_size.height_spin.setValue(height)

    def _restore_qwp_configuration(self, settings, plus, minus, *, other=()):
        self.qwp_data = [*plus, *minus, *other]
        self.qwp_paths = list(dict.fromkeys(
            record.workbook_path for record in self.qwp_data if not record.metadata.get("project_peak_version")))
        self.qwp_assignments = {self._qwp_assignment_key(record): side
                                for side, records in (("+45°", plus), ("-45°", minus))
                                for record in records}
        self.qwp_metric_combo.setCurrentIndex(self.qwp_metric_combo.findData(settings["metric"]))
        self.handedness_threshold_spin.setValue(settings["threshold"])
        self.handedness_threshold_check.setChecked(settings["use_threshold"])
        self._invalidate_handedness_for_settings()
        self._rebuild_qwp_table(preserve_checks=False)
        self.qwp_experiment_type_selector.set_records(self.qwp_data)

    def restore_analysis(self, row, settings, payload, sources, *, mode):
        binding = self.project_analysis
        self.analysis_tabs.setCurrentIndex(0 if row["kind"] == "ellipse" else 1)
        if row["kind"] == "ellipse":
            self._reset_batch_results()
            self.angle_overrides.clear();self.group_assignments.clear()
            binding.invalidate_result("ellipse")
            self._restore_ellipse_configuration(settings, payload["records"],
                                                [(key, angle[0]) for key, angle in payload["angles"]])
            if mode == "view":
                self.fit_results = payload["results"]
                self.fit_input_rows = payload["input_rows"]
                self.fit_handedness = dict(payload.get("qwp_links", ()))
                binding.versions["ellipse"] = row["version_id"]
                self._populate_fit_results()
                self._populate_preview_combo()
                plot = settings.get("plot", {})
                for index in range(self.overlay_peak_list.count()):
                    item = self.overlay_peak_list.item(index)
                    result_index = item.data(Qt.ItemDataRole.UserRole)
                    key = self.fit_results[int(result_index)].peak_key
                    checked = key in plot.get("overlay_peaks", [])
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                self.overlay_preview_radio.setChecked(plot.get("overlay", False))
                self.single_preview_radio.setChecked(not plot.get("overlay", False))
                self._update_fit_preview()
        else:
            self._restore_qwp_configuration(settings, payload["plus"], payload["minus"])
            if mode == "view":
                self._show_handedness_results(payload["results"])
                binding.versions["qwp"] = row["version_id"]
        self.log_panel.append(f"{'已打开历史结果' if mode == 'view' else '已复制分析设置'} · {row['version_id']}")

    def capture_analysis_draft(self):
        source=self.project_analysis.data.analysis._source
        checked=self._checked_data_indices()
        plus,minus,_=self._checked_qwp_data()
        marked={self._qwp_assignment_key(d) for d in (*plus,*minus)}
        self._remember_group_view()
        views=[(idx,{**v,"colors":[(cat,list(k),c) for cat,m in v.get("colors",{}).items() for k,c in m.items()]}) for idx,v in self._group_views.items()]
        comparison={"mode":"compare" if self.compare_radio.isChecked() else "overlay" if self.overlay_preview_radio.isChecked() else "single",
                    "peak":self.compare_peak.currentData(),
                    "checked":[self.compare_groups.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.compare_groups.count()) if self.compare_groups.item(i).checkState()==Qt.CheckState.Checked]}
        return {"schema":4,"comparison":comparison,"workflow_errors":dict(self.project_analysis.workflow_errors),"group_views":views,"scope":self.output_scope.currentIndex(),"output_groups":[self.output_groups.item(i).checkState()==Qt.CheckState.Checked for i in range(self.output_groups.count())],"ellipse":self._project_ellipse_settings(),"qwp":self._project_qwp_settings(),
                "loaded":[source(d,"peak") for d in self.peak_data],"records":[source(d,"peak") for d in self.selected_data],
                "checked":[self._qwp_assignment_key(self.peak_data[i]) for i in checked],"applied":self._selection_applied,
                "angles":list(self.manual_angles.items()),"angle_overrides":self.angle_overrides.copy(),
                "assignments":list(self.group_assignments.items()),"group_tab":self.angle_group_combo.currentData(),
                "batch_mode":self.batch_fit_check.isChecked(),"view_group":self.batch_result_combo.currentIndex(),
                "batch":[(label,p[0],p[1][2]) for label,p in self.batch_outputs],
                "versions":dict(self.project_analysis.versions),"view_only":list(self.project_analysis.view_only),
                "plus":[source(d,"plus_45") for d in plus],"minus":[source(d,"minus_45") for d in minus],
                "other":[source(d,"qwp") for d in self.qwp_data if self._qwp_assignment_key(d) not in marked],
                "qwp_choices":[(self._qwp_assignment_key(d),self.qwp_table.item(i,0).checkState()==Qt.CheckState.Checked,self.qwp_assignments.get(self._qwp_assignment_key(d))) for i,d in enumerate(self.qwp_data)]}

    def restore_analysis_draft(self,draft):
        analysis=self.project_analysis.data.analysis
        loaded=analysis.resolve_sources(draft.get("loaded",draft["records"]),"peak")
        records=analysis.resolve_sources(draft["records"],"peak")
        plus,minus,other=[analysis.resolve_sources(draft[k],"peak") for k in ("plus","minus","other")]
        self._invalidate_fit_for_settings()
        self._invalidate_handedness_for_settings()
        self.group_assignments=dict(draft.get("assignments",()))
        self.angle_overrides=draft.get("angle_overrides",{}).copy()
        self.batch_fit_check.setChecked(draft.get("batch_mode",True))
        self._restore_ellipse_configuration(draft["ellipse"],records,draft["angles"])
        self.peak_data=loaded
        self._rebuild_selection_tree(checked=set(draft.get("checked",[self._qwp_assignment_key(r) for r in records])))
        self._sync_angle_groups();self._rebuild_angle_table()
        ix=self.angle_group_combo.findData(draft.get("group_tab"));self.angle_tabs.setCurrentIndex(max(0,ix))
        self._restore_qwp_configuration(draft["qwp"],plus,minus,other=other)
        choices={key:(check,side) for key,check,side in draft.get("qwp_choices",[])}
        for i,d in enumerate(self.qwp_data):
            key=self._qwp_assignment_key(d)
            if key in choices:
                checked,side=choices[key];self.qwp_table.item(i,0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                c=self.qwp_table.cellWidget(i,1);c.setCurrentIndex(max(0,c.findData(side)))
        batch=[]
        for label,version,errors in draft.get("batch",()):
            if version:
                data=analysis.load(version);batch.append((label,(version,(data["results"],data["input_rows"],data.get("errors",errors)))))
            else:batch.append((label,(None,([],[],errors))))
        if batch:
            self.batch_outputs=batch
            self._group_views={}
            for idx,v in draft.get('group_views',[]):
                colors={}
                for cat,key,col in v.get('colors',[]):colors.setdefault(cat,{})[tuple(key)]=col
                self._group_views[int(idx)]={**v,'colors':colors}
            with QSignalBlocker(self.batch_result_combo):
                self.batch_result_combo.clear()
                for label,(v,(_,__,err)) in batch:self.batch_result_combo.addItem(label+(" · 部分完成" if v and err else " · 已计算" if v else " · 未完成"))
                ix=max(0,min(draft.get("view_group",0),len(batch)-1));self.batch_result_combo.setCurrentIndex(ix)
            self.batch_result_combo.show();self._build_result_scopes();self._show_batch_group(ix)
            self.output_scope.setCurrentIndex(draft.get('scope',0))
            for i,checked in enumerate(draft.get('output_groups',[])[:self.output_groups.count()]):self.output_groups.item(i).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        for kind,v in draft.get("versions",{}).items():
            if kind=="ellipse" and not batch and records:
                data=analysis.load(v)
                if {self._qwp_assignment_key(r) for r in records}!={self._qwp_assignment_key(r) for r in data["records"]}:continue
                self.fit_results=data["results"];self.fit_input_rows=data["input_rows"];self.fit_handedness=dict(data.get("qwp_links",[]))
                self.project_analysis.versions[kind]=v;self._populate_fit_results();self._populate_preview_combo();self._update_fit_preview()
            elif kind=="qwp":
                active_plus,active_minus,_=self._checked_qwp_data()
                if active_plus and active_minus:
                    data=analysis.load(v)
                    if all({self._qwp_assignment_key(r) for r in current}=={self._qwp_assignment_key(r) for r in data[side]} for current,side in ((active_plus,"plus"),(active_minus,"minus"))):
                        self._show_handedness_results(data["results"]);self.project_analysis.versions[kind]=v
        view=draft.get("comparison",{})
        peak=view.get("peak")
        if peak is not None:
            i=next((i for i in range(self.compare_peak.count()) if tuple(self.compare_peak.itemData(i))==tuple(peak)), -1)
            if i>=0:self.compare_peak.setCurrentIndex(i)
        mode=view.get("mode") or ("overlay" if draft["ellipse"].get("plot",{}).get("overlay") else "single")
        {"compare":self.compare_radio,"overlay":self.overlay_preview_radio,"single":self.single_preview_radio}[mode].setChecked(True)
        if batch and "checked" in view:
            chosen=set(view["checked"])
            with QSignalBlocker(self.compare_groups):
                for i in range(self.compare_groups.count()):
                    item=self.compare_groups.item(i)
                    if item.flags() & Qt.ItemFlag.ItemIsEnabled:item.setCheckState(Qt.CheckState.Checked if item.data(Qt.ItemDataRole.UserRole) in chosen else Qt.CheckState.Unchecked)
        self._update_fit_preview()
        self.project_analysis.workflow_errors=dict(draft.get("workflow_errors",{}))
        self.project_analysis.view_only=set(draft.get("view_only",[])) & self.project_analysis.versions.keys()
        self.project_analysis.active_version=self.project_analysis.versions.get("ellipse" if self.analysis_tabs.currentIndex()==0 else "qwp")
        self._mark_selection_pending(message=False)

