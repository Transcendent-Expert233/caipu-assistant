# -*- coding: utf-8 -*-

from __future__ import annotations

import os
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

import numpy as np
import matplotlib
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from gui.widgets.matplotlib_toolbar import SvgPreferredNavigationToolbar as NavigationToolbar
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


class ColorOnlyExportToolbar(NavigationToolbar):
    """说明预览图样式与正式导出图片的关系。"""

    def __init__(self, canvas, parent=None):
        super().__init__(canvas, parent)
        note = (
            "工具栏中的曲线颜色调整会应用到导出图片。"
            "导出图片的线宽、线型、数据点样式、坐标范围、字体、标题和网格采用本页的标准绘图设置。"
        )
        self.setToolTip(note)
        for action in self.actions():
            description = f"{action.text()} {action.toolTip()}".lower()
            if "customize" in description or ("axis" in description and "curve" in description):
                action.setToolTip(note)
                action.setStatusTip(note)


class EllipticalPolarizationTab(QWidget):
    """椭圆偏振光分析页面。"""

    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager

        self.peak_data: list[PeakDatum] = []
        self.peak_excel_paths: list[Path] = []
        self.manual_angles: dict[tuple[str, str], float] = {}
        self.selected_data: list[PeakDatum] = []
        self.fit_results = []
        self.fit_input_rows = []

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
        self._update_analysis_metric_ui()
        # 数据树中的勾选先形成待应用选择；确认后重建角度表并据此执行拟合。
        self.run_fit_button.setEnabled(False)

    @staticmethod
    def _style_group(group):
        group.setStyleSheet(
            "QGroupBox{font-size:12pt;font-weight:bold;}"
            "QGroupBox *{font-size:9.75pt;font-weight:normal;}"
        )

    @staticmethod
    def _checked_item(text, checked=True):
        item = QTreeWidgetItem([text])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel("椭圆偏振光分析")
        title.setStyleSheet("font-size:15pt;font-weight:bold;")
        description = QLabel(
            "本模块读取“光谱数据分析 → 区间寻峰”导出的 Excel。"
            "可使用峰高或半峰面积分析直接旋转偏振片，或固定偏振片、旋转半波片得到的角分布，"
            "输出分析量极坐标图、椭圆偏振参数和理论椭圆；"
            "还可通过 QWP ±45° 的对应分析量比较判断旋性。整个页面可脱离 LightField 和 Kinesis 独立运行。"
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
        convention.setStyleSheet(
            "QLabel{background:#fff3e0;border:1px solid #ffb74d;padding:7px;color:#7a3e00;}"
        )
        outer.addWidget(convention)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # A
        source_group = QGroupBox("A. 读取区间寻峰结果 Excel")
        self._style_group(source_group)
        source_layout = QVBoxLayout(source_group)
        source_actions = QHBoxLayout()
        self.load_peak_button = QPushButton("读取峰值结果 Excel")
        self.clear_peak_button = QPushButton("清空已读取数据")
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
        self._style_group(select_group)
        select_layout = QVBoxLayout(select_group)
        select_actions = QHBoxLayout()
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.apply_selection_button = QPushButton("确认所选数据并生成角度表")
        self.select_all_button.setToolTip("勾选当前已读取的全部 Excel、来源文件和峰区间。")
        self.select_none_button.setToolTip("取消全部峰数据选择。")
        self.apply_selection_button.setToolTip(
            "确认当前勾选的数据，并为这些来源文件生成机械角度表。"
        )
        select_actions.addWidget(self.select_all_button)
        select_actions.addWidget(self.select_none_button)
        select_actions.addStretch()
        select_actions.addWidget(self.apply_selection_button)
        select_layout.addLayout(select_actions)

        self.peak_experiment_type_selector = ExperimentTypeQuickSelector()
        select_layout.addWidget(self.peak_experiment_type_selector)

        self.selection_tree = QTreeWidget()
        self.selection_tree.setHeaderLabels(["Excel / 来源文件 / 峰区间"])
        self.selection_tree.setMinimumHeight(260)
        self.selection_tree.setToolTip(
            "三级勾选结构：Excel → 来源 SPE 文件 → 峰区间。可只分析部分文件、部分峰区间。"
        )
        select_layout.addWidget(self.selection_tree)
        layout.addWidget(select_group)

        # C
        angle_group = QGroupBox("C. 设置测量方式、机械角度与角度换算")
        self._style_group(angle_group)
        angle_layout = QVBoxLayout(angle_group)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("测量方式："))
        self.polarizer_mode_radio = QRadioButton("旋转偏振片")
        self.hwp_mode_radio = QRadioButton("固定偏振片，旋转半波片")
        self.polarizer_mode_radio.setChecked(True)
        self.polarizer_mode_radio.setToolTip(
            "待测椭圆偏振光直接通过旋转的线偏振片；Excel 中机械角度按偏振片实际旋转方向换算。"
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
        quick_layout = QGridLayout(quick_group)
        self.quick_start_spin = NoWheelDoubleSpinBox()
        self.quick_step_spin = NoWheelDoubleSpinBox()
        for spin in (self.quick_start_spin, self.quick_step_spin):
            spin.setRange(-3600.0, 3600.0)
            spin.setDecimals(3)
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
            "放弃当前手动角度，重新从 Excel 元数据和文件名中的 xxdeg 解析机械角度。"
        )
        quick_layout.addWidget(QLabel("起始点："), 0, 0)
        quick_layout.addWidget(self.quick_start_spin, 0, 1)
        quick_layout.addWidget(QLabel("步长："), 0, 2)
        quick_layout.addWidget(self.quick_step_spin, 0, 3)
        quick_layout.addWidget(self.quick_fill_button, 0, 4)
        quick_layout.addWidget(self.reparse_angle_button, 0, 5)
        quick_layout.setColumnStretch(6, 1)
        angle_layout.addWidget(quick_group)

        self.angle_table = QTableWidget(0, 5)
        self.angle_table.setHorizontalHeaderLabels(
            ["Excel", "来源文件", "波片类型", "机械角度 / °", "等效检偏角 / °"]
        )
        self.angle_table.setMinimumHeight(250)
        self.angle_table.setToolTip(
            "“机械角度”可直接双击修改；“等效检偏角”由测量方式和上方参数自动计算。"
            "拟合使用等效检偏角，原机械角仍会保存在导出结果中。"
        )
        self.angle_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.angle_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.angle_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.angle_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.angle_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        angle_layout.addWidget(self.angle_table)
        layout.addWidget(angle_group)

        # D
        fit_group = QGroupBox("D. 分析量角分布、拟合曲线与理论椭圆")
        self._style_group(fit_group)
        fit_layout = QVBoxLayout(fit_group)

        fit_actions = QHBoxLayout()
        self.run_fit_button = QPushButton("执行椭圆偏振分析")
        self.run_fit_button.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-weight:bold;padding:8px 14px;}"
        )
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
        self.imin_override_check.setToolTip(
            "勾选后，仅对左侧所选峰区间，把理论椭圆使用的 Imin 改为该组实验数据的实测最小值。"
            "拟合得到的 Imin、长轴角和 R² 保持不变。"
        )

        fit_actions.addWidget(self.run_fit_button)
        fit_actions.addWidget(self.normalize_intensity_check)
        fit_actions.addSpacing(18)
        self.imin_setting_label = QLabel("Imin 设置峰区间：")
        fit_actions.addWidget(self.imin_setting_label)
        fit_actions.addWidget(self.imin_override_peak_combo)
        fit_actions.addWidget(self.imin_override_check)
        fit_actions.addStretch()
        fit_layout.addLayout(fit_actions)

        preview_mode_row = QHBoxLayout()
        self.single_preview_radio = QRadioButton("单峰区间预览")
        self.overlay_preview_radio = QRadioButton("多峰区间重合预览")
        self.single_preview_radio.setChecked(True)
        self.preview_peak_combo = NoWheelComboBox()
        self.preview_peak_combo.setMinimumWidth(300)
        self.preview_peak_combo.setToolTip("单峰预览模式下选择要显示的峰区间。")
        preview_mode_row.addWidget(self.single_preview_radio)
        preview_mode_row.addWidget(self.preview_peak_combo)
        preview_mode_row.addSpacing(20)
        preview_mode_row.addWidget(self.overlay_preview_radio)
        preview_mode_row.addStretch()
        fit_layout.addLayout(preview_mode_row)

        overlay_row = QHBoxLayout()
        overlay_row.addWidget(QLabel("重合显示峰区间："))
        self.overlay_peak_list = QListWidget()
        self.overlay_peak_list.setMaximumHeight(110)
        self.overlay_peak_list.setMinimumWidth(520)
        self.overlay_peak_list.setToolTip(
            "勾选两个或更多峰区间后选择“多峰区间重合预览”，即可在三张图中同时比较。"
        )
        self.overlay_select_all_button = QPushButton("全选重合峰")
        self.overlay_select_none_button = QPushButton("清空重合峰")
        overlay_row.addWidget(self.overlay_peak_list, 1)
        overlay_buttons = QVBoxLayout()
        overlay_buttons.addWidget(self.overlay_select_all_button)
        overlay_buttons.addWidget(self.overlay_select_none_button)
        overlay_buttons.addStretch()
        overlay_row.addLayout(overlay_buttons)
        fit_layout.addLayout(overlay_row)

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
        self.fit_result_table.setMinimumHeight(210)
        self.fit_result_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.fit_result_table.horizontalHeader().setStretchLastSection(True)
        self.fit_result_table.setToolTip(
            "当某个峰区间拟合 Imin<0 时，程序会提示。推荐在上方“强度角分布归一化”右侧"
            "选择对应峰区间并勾选“强制 Imin=实测最小值”；表格中的同名勾选项也与其同步。"
            "该设置只改变理论椭圆使用的 Imin，不改变最小二乘拟合、长轴角或 R²。"
        )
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
        qwp_group = QGroupBox("E. 四分之一波片旋性判断（可选）")
        self._style_group(qwp_group)
        qwp_layout = QVBoxLayout(qwp_group)
        self.qwp_note = QLabel(
            "光路要求：待测椭圆偏振光 → QWP → 固定偏振片 → 探测器。"
            "以下 +45° / -45° 均指从探测器一侧迎着入射光看，QWP 快轴相对固定偏振片透光轴的角度；"
            "+45° 为逆时针，-45° 为顺时针。程序定义 "
            "<span style=\"font-family:'Times New Roman','Times',serif;\">"
            "C=[I(-45°)-I(+45°)]/[I(-45°)+I(+45°)]"
            "</span>；按本项目约定 "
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
        self.load_qwp_button = QPushButton("读取 QWP 峰值 Excel")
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
            ["使用", "QWP 位置", "Excel", "来源文件", "峰区间", "峰高"]
        )
        self.qwp_table.setMinimumHeight(230)
        self.qwp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.qwp_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.qwp_table.setToolTip(
            "先读取全部 QWP Excel，再在“QWP 位置”列把每条峰数据标记为 +45° 或 -45°。"
            "同一个 Excel 内的不同来源文件可以分别设置成不同方向。"
        )
        self.qwp_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.qwp_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.qwp_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.qwp_table.setColumnWidth(2, 260)
        self.qwp_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.qwp_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.qwp_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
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
        self.run_handedness_button.setToolTip(
            "按相同峰区间匹配 +45° 与 -45° 数据；每一侧有多条数据时先求平均，再计算旋性指标。"
        )
        qwp_run_row.addWidget(self.handedness_threshold_check)
        qwp_run_row.addWidget(self.handedness_threshold_spin)
        qwp_run_row.addStretch()
        qwp_run_row.addWidget(self.run_handedness_button)
        qwp_layout.addLayout(qwp_run_row)

        self.handedness_table = QTableWidget(0, 7)
        self.handedness_table.setHorizontalHeaderLabels(
            ["峰区间", "+45° 数量", "-45° 数量", "I(+45°)", "I(-45°)", "C", "判断"]
        )
        self.handedness_table.setMinimumHeight(180)
        self.handedness_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.handedness_table.horizontalHeader().setStretchLastSection(True)
        qwp_layout.addWidget(self.handedness_table)
        layout.addWidget(qwp_group)

        # F
        export_group = QGroupBox("F. 导出分析结果")
        self._style_group(export_group)
        export_layout = QGridLayout(export_group)
        self.export_excel_check = QCheckBox("导出分析结果 Excel")
        self.export_polar_check = QCheckBox("导出分析量极坐标图")
        self.export_fit_curve_check = QCheckBox("导出拟合曲线图")
        self.export_ellipse_check = QCheckBox("导出理论椭圆图")
        self.export_overlay_check = QCheckBox("导出多峰重合图与绘图数据")
        self.export_handedness_check = QCheckBox("导出旋性判断结果与比较图")
        self.export_origin_check = QCheckBox("在原目录导出当前结果")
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
        self.export_button = QPushButton("导出")
        self.export_button.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-weight:bold;padding:8px 18px;}"
        )
        self.export_button.setToolTip(
            "按勾选内容导出结果。勾选“在原目录导出当前结果”时使用输入 Excel 所在文件夹；"
            "若输入 Excel 来自多个文件夹会提示并让你选择位置。未勾选时直接选择导出位置。"
        )
        export_layout.addWidget(self.export_excel_check, 0, 0)
        export_layout.addWidget(self.export_polar_check, 0, 1)
        export_layout.addWidget(self.export_fit_curve_check, 0, 2)
        export_layout.addWidget(self.export_ellipse_check, 0, 3)
        export_layout.addWidget(self.export_overlay_check, 1, 0, 1, 2)
        export_layout.addWidget(self.export_handedness_check, 1, 2, 1, 2)
        overlay_note = QLabel("多峰重合图的峰区间请在 D 区域“重合显示峰区间”列表中具体勾选。")
        overlay_note.setWordWrap(True)
        overlay_note.setStyleSheet("color:#555555;")
        export_layout.addWidget(overlay_note, 2, 0, 1, 3)
        export_layout.addWidget(QLabel("导出图片尺寸 / 长宽比："), 3, 0)
        self.export_image_size = ImageExportSizeWidget(7.6, 5.2)
        self.export_image_size.setToolTip(
            "勾选默认尺寸时，各类图片使用各自的标准宽高；取消后，本次导出的图片统一使用自定义宽度和高度。"
        )
        export_layout.addWidget(self.export_image_size, 3, 1, 1, 3)
        export_layout.addWidget(self.export_origin_check, 4, 0, 1, 3)
        export_layout.addWidget(self.export_button, 4, 3)
        layout.addWidget(export_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        self.log_panel.setMinimumHeight(160)
        layout.addWidget(self.log_panel)
        layout.addStretch()

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _build_polarizer_settings(self):
        widget = QWidget()
        layout = QGridLayout(widget)
        self.polarizer_initial_axis_spin = NoWheelDoubleSpinBox()
        self.polarizer_initial_axis_spin.setRange(-3600.0, 3600.0)
        self.polarizer_initial_axis_spin.setDecimals(3)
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
        layout.addWidget(QLabel("初始偏振片透光轴与 s 轴夹角："), 0, 0)
        layout.addWidget(self.polarizer_initial_axis_spin, 0, 1)
        layout.addWidget(self.polarizer_initial_axis_remember_check, 0, 2)
        layout.addWidget(QLabel("机械角度增加方向："), 1, 0)
        layout.addWidget(self.polarizer_direction_combo, 1, 1, 1, 3)
        layout.setColumnStretch(4, 1)
        return widget

    def _build_hwp_settings(self):
        widget = QWidget()
        layout = QGridLayout(widget)
        self.hwp_fixed_analyzer_spin = NoWheelDoubleSpinBox()
        self.hwp_initial_fast_relative_spin = NoWheelDoubleSpinBox()
        for spin in (
            self.hwp_fixed_analyzer_spin,
            self.hwp_initial_fast_relative_spin,
        ):
            spin.setRange(-3600.0, 3600.0)
            spin.setDecimals(3)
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
        layout.addWidget(QLabel("固定偏振片透光轴与 s 轴夹角："), 0, 0)
        layout.addWidget(self.hwp_fixed_analyzer_spin, 0, 1)
        layout.addWidget(self.hwp_fixed_analyzer_remember_check, 0, 2)
        layout.addWidget(QLabel("初始 HWP 快轴与偏振片透光轴夹角："), 1, 0)
        layout.addWidget(self.hwp_initial_fast_relative_spin, 1, 1)
        layout.addWidget(self.hwp_initial_fast_relative_remember_check, 1, 2)
        layout.addWidget(QLabel("HWP 机械角度增加方向："), 2, 0)
        layout.addWidget(self.hwp_direction_combo, 2, 1, 1, 3)
        layout.setColumnStretch(4, 1)
        return widget

    def _connect_signals(self):
        self.load_peak_button.clicked.connect(self._load_peak_excels)
        self.clear_peak_button.clicked.connect(self._clear_peak_data)
        self.select_all_button.clicked.connect(lambda: self._set_tree_check_state(Qt.CheckState.Checked))
        self.select_none_button.clicked.connect(lambda: self._set_tree_check_state(Qt.CheckState.Unchecked))
        self.select_all_button.clicked.connect(self.peak_experiment_type_selector.reset_filter)
        self.select_none_button.clicked.connect(self.peak_experiment_type_selector.reset_filter)
        self.peak_experiment_type_selector.selection_requested.connect(
            self._set_peak_experiment_types
        )
        self.apply_selection_button.clicked.connect(self._apply_selection)
        self.selection_tree.itemChanged.connect(self._on_tree_item_changed)

        self.polarizer_mode_radio.toggled.connect(self._on_mode_changed)
        self.polarizer_mode_radio.toggled.connect(self._invalidate_fit_for_settings)
        self.hwp_mode_radio.toggled.connect(self._on_mode_changed)
        self.hwp_mode_radio.toggled.connect(self._invalidate_fit_for_settings)
        for spin in (
            self.polarizer_initial_axis_spin,
            self.hwp_fixed_analyzer_spin,
            self.hwp_initial_fast_relative_spin,
        ):
            spin.valueChanged.connect(self._update_angle_conversion_preview)
            spin.valueChanged.connect(self._invalidate_fit_for_settings)
        self.polarizer_direction_combo.currentIndexChanged.connect(self._update_angle_conversion_preview)
        self.polarizer_direction_combo.currentIndexChanged.connect(self._invalidate_fit_for_settings)
        self.hwp_direction_combo.currentIndexChanged.connect(self._update_angle_conversion_preview)
        self.hwp_direction_combo.currentIndexChanged.connect(self._invalidate_fit_for_settings)
        self.quick_fill_button.clicked.connect(self._quick_fill_angles)
        self.reparse_angle_button.clicked.connect(self._reparse_angles)
        self.angle_table.itemChanged.connect(self._on_angle_table_changed)

        self.analysis_metric_combo.currentIndexChanged.connect(self._on_analysis_metric_changed)
        self.run_fit_button.clicked.connect(self._run_fit)
        self.preview_peak_combo.currentIndexChanged.connect(self._update_fit_preview)
        self.normalize_intensity_check.toggled.connect(self._update_fit_preview)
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
        value = analysis_value_for_datum(datum, self._analysis_metric())
        return "未计算" if value is None else f"{value:.8g}"

    def _datum_metric_text(self, datum):
        value = analysis_value_for_datum(datum, self._analysis_metric())
        name = analysis_metric_short_label(self._analysis_metric())
        value_text = "未计算" if value is None else f"{value:.6g}"
        return f"{datum.peak_label}    {name}={value_text}"

    def _refresh_selection_metric_texts(self):
        root = self.selection_tree.invisibleRootItem()
        for i in range(root.childCount()):
            wb = root.child(i)
            for j in range(wb.childCount()):
                file_item = wb.child(j)
                for k in range(file_item.childCount()):
                    leaf = file_item.child(k)
                    payload = leaf.data(0, Qt.ItemDataRole.UserRole)
                    if not (isinstance(payload, tuple) and payload and payload[0] == "datum"):
                        continue
                    index = int(payload[1])
                    if 0 <= index < len(self.peak_data):
                        leaf.setText(0, self._datum_metric_text(self.peak_data[index]))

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
        self.imin_override_check.setToolTip(
            f"勾选后，仅对左侧所选峰区间，把理论椭圆使用的 {symbol}min 改为该组实验数据的实测最小值。"
            f"拟合得到的 {symbol}min、长轴角和 R² 保持不变。"
        )
        self.imin_override_peak_combo.setToolTip(
            f"选择要应用 {symbol}min 强制设置的峰区间。每个峰区间的设置彼此独立。"
        )
        self.fit_result_table.setToolTip(
            f"当某个峰区间拟合 {symbol}min<0 时，程序会提示。可针对对应峰区间勾选“强制 {symbol}min=实测最小值”。"
            f"该设置只改变理论椭圆使用的 {symbol}min，不改变最小二乘拟合、长轴角或 R²。"
        )
        self.qwp_table.setHorizontalHeaderItem(5, QTableWidgetItem(metric_name))
        self.handedness_table.setHorizontalHeaderLabels(
            ["峰区间", "+45° 数量", "-45° 数量", f"{symbol}(+45°)", f"{symbol}(-45°)", "C", "判断"]
        )
        self.qwp_note.setText(
            "光路要求：待测椭圆偏振光 → QWP → 固定偏振片 → 探测器。"
            "以下 +45° / -45° 均指从探测器一侧迎着入射光看，QWP 快轴相对固定偏振片透光轴的角度；"
            f"+45° 为逆时针，-45° 为顺时针。当前使用{metric_name}，定义 "
            "<span style=\"font-family:'Times New Roman','Times',serif;\">"
            f"C=[{symbol}(-45°)-{symbol}(+45°)]/[{symbol}(-45°)+{symbol}(+45°)]"
            "</span>；按本项目约定 "
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&gt;0</span> 判为 RCP / 右旋，"
            "<span style=\"font-family:'Times New Roman','Times',serif;\">C&lt;0</span> 判为 LCP / 左旋。"
        )
        self._refresh_selection_metric_texts()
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
        self._invalidate_handedness_for_settings()
        self._update_analysis_metric_ui()
        self.log_panel.append(f"分析量已切换为：{analysis_metric_label(self._analysis_metric())}。")

    def _load_peak_excels(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "读取区间寻峰结果 Excel",
            "",
            "Excel files (*.xlsx *.xlsm)",
        )
        if not paths:
            return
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

        def on_result(result):
            loaded, successful_paths, errors = result
            if loaded:
                self.peak_data.extend(loaded)
                for path in successful_paths:
                    if path not in self.peak_excel_paths:
                        self.peak_excel_paths.append(path)
                self._rebuild_selection_tree()
                self.peak_experiment_type_selector.set_records(self.peak_data)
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
            load_peak_workbooks,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "峰值 Excel 读取失败", message),
            on_finished=lambda: self.run_fit_button.setEnabled(
                bool(self._selection_applied and self.selected_data)
            ),
            progress_bar=self.progress,
            busy_widgets=(self.load_peak_button, self.clear_peak_button, self.apply_selection_button, self.run_fit_button, self.export_button),
        )

    def _clear_peak_data(self):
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
        self.peak_experiment_type_selector.set_records([])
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

    def _rebuild_selection_tree(self):
        self._tree_updating = True
        self.selection_tree.clear()
        workbooks: OrderedDict[str, OrderedDict[str, list[int]]] = OrderedDict()
        for index, datum in enumerate(self.peak_data):
            if index and index % 250 == 0:
                QApplication.processEvents()
            wb = str(datum.workbook_path)
            workbooks.setdefault(wb, OrderedDict()).setdefault(datum.display_name, []).append(index)

        for wb_path, files in workbooks.items():
            wb_item = self._checked_item(Path(wb_path).name)
            wb_item.setData(0, Qt.ItemDataRole.UserRole, ("workbook", wb_path))
            self.selection_tree.addTopLevelItem(wb_item)
            for file_name, indices in files.items():
                file_item = self._checked_item(file_name)
                file_item.setData(0, Qt.ItemDataRole.UserRole, ("file", wb_path, file_name))
                wb_item.addChild(file_item)
                for index in indices:
                    datum = self.peak_data[index]
                    text = self._datum_metric_text(datum)
                    leaf = self._checked_item(text)
                    leaf.setData(0, Qt.ItemDataRole.UserRole, ("datum", index))
                    file_item.addChild(leaf)
        self.selection_tree.expandToDepth(1)
        self._tree_updating = False
        self._mark_selection_pending(message=False)

    def _mark_selection_pending(self, message=True):
        """树状列表变化后，等待用户重新确认参与分析的数据。"""

        had_applied = bool(self._selection_applied or self.selected_data or self.fit_results)
        self._invalidate_fit_for_settings()
        self.selected_data = []
        self._selection_applied = False
        self.angle_table.setRowCount(0)
        self.initial_mechanical_label.setText("当前扫描第一点机械角：请先应用当前数据选择")
        self.run_fit_button.setEnabled(False)
        if message and (had_applied or self.peak_data):
            self.log_panel.append("数据勾选已变化，请点击“确认所选数据并生成角度表”后再执行拟合。")

    def _on_tree_item_changed(self, item, column):
        if self._tree_updating or column != 0:
            return
        state = item.checkState(0)
        self._tree_updating = True
        for index in range(item.childCount()):
            item.child(index).setCheckState(0, state)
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

    def _set_peak_experiment_types(self, type_numbers):
        """只勾选属于指定实验类型的主分析峰数据。"""

        selected_types = {int(value) for value in (type_numbers or set())}
        self._tree_updating = True
        try:
            root = self.selection_tree.invisibleRootItem()
            for i in range(root.childCount()):
                workbook_item = root.child(i)
                for j in range(workbook_item.childCount()):
                    file_item = workbook_item.child(j)
                    for k in range(file_item.childCount()):
                        leaf = file_item.child(k)
                        payload = leaf.data(0, Qt.ItemDataRole.UserRole)
                        if not (
                            isinstance(payload, tuple)
                            and payload
                            and payload[0] == "datum"
                        ):
                            continue
                        index = int(payload[1])
                        checked = (
                            0 <= index < len(self.peak_data)
                            and record_experiment_type_number(self.peak_data[index])
                            in selected_types
                        )
                        leaf.setCheckState(
                            0,
                            Qt.CheckState.Checked
                            if checked
                            else Qt.CheckState.Unchecked,
                        )
            self._sync_selection_tree_parent_states()
        finally:
            self._tree_updating = False
        self._mark_selection_pending()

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

    def _invalidate_fit_for_settings(self, *_args):
        if not self.fit_results:
            return
        self.fit_results = []
        self.fit_input_rows = []
        self.fit_result_table.setRowCount(0)
        self._populate_preview_combo()
        self._update_fit_preview()
        self.log_panel.append("参与数据、机械角度或角度换算设置已修改，拟合结果已重置，请重新执行分析。")

    def _apply_selection(self):
        indices = self._checked_data_indices()
        if not indices:
            QMessageBox.warning(self, "没有选择数据", "请至少勾选一个来源文件中的峰数据。")
            return
        self._invalidate_fit_for_settings()
        self.selected_data = [self.peak_data[index] for index in indices]
        self._auto_apply_file_settings()
        self._rebuild_angle_table()
        self._selection_applied = True
        self.run_fit_button.setEnabled(True)
        self.log_panel.append(
            f"已应用选择：{len(self.selected_data)} 条峰记录，来自 {len({item.source_key for item in self.selected_data})} 个来源文件。"
        )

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

    def _rebuild_angle_table(self):
        sources: OrderedDict[tuple[str, str], PeakDatum] = OrderedDict()
        for datum in self.selected_data:
            sources.setdefault(datum.source_key, datum)
        self._angle_table_updating = True
        self.angle_table.setRowCount(len(sources))
        for row, (key, datum) in enumerate(sources.items()):
            if row and row % 100 == 0:
                QApplication.processEvents()
            workbook_item = QTableWidgetItem(datum.workbook_path.name)
            workbook_item.setData(Qt.ItemDataRole.UserRole, key)
            file_item = QTableWidgetItem(datum.display_name)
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

    def _quick_fill_angles(self):
        if self.angle_table.rowCount() == 0:
            QMessageBox.warning(self, "没有角度表", "请先应用数据选择。")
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
        self._invalidate_fit_for_settings()
        self.log_panel.append(
            f"已按表格顺序快速填写机械角度：起始 {start:g}°，步长 {step:g}°。"
        )

    def _reparse_angles(self):
        self._invalidate_fit_for_settings()
        self.manual_angles = {}
        self._rebuild_angle_table()
        self.log_panel.append("已重新按 Excel 元数据和文件名解析机械角度。")

    def _on_angle_table_changed(self, item):
        if self._angle_table_updating or item.column() != 3:
            return
        row = item.row()
        key = self.angle_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        try:
            value = float(item.text())
        except ValueError:
            return
        self.manual_angles[key] = value
        self._update_angle_conversion_preview()
        self._invalidate_fit_for_settings()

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
        self._angle_table_updating = True
        for row in range(self.angle_table.rowCount()):
            try:
                mechanical = float(self.angle_table.item(row, 3).text())
                equivalent = float(np.asarray(self._convert_angles([mechanical]))[0])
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

    def _run_fit(self):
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
            if missing:
                QMessageBox.warning(
                    self,
                    "缺少半峰面积数据",
                    f"当前选择中有 {len(missing)} 条记录没有有效半峰面积。\n\n"
                    "请返回“区间寻峰”，勾选“计算半峰面积（FWHM 区间）”重新执行并导出，"
                    "或切换回“峰高”分析。",
                )
                return
        try:
            angle_mapping = self._angle_mapping()
        except ValueError as exc:
            QMessageBox.warning(self, "机械角度不完整", str(exc))
            return
        measurement_mode = (
            "rotate_polarizer"
            if self.polarizer_mode_radio.isChecked()
            else "rotate_hwp_fixed_polarizer"
        )

        def on_result(payload):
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
                    f"这时程序不会自动把椭圆画成线偏振。请在 D 区域“{analysis_metric_short_label(self._analysis_metric())}角分布归一化”右侧"
                    f"选择对应峰区间，并按需要勾选“强制 {symbol}min=实测最小值”，再检查理论椭圆。",
                )
            elif results and not errors:
                QMessageBox.information(self, "分析完成", f"成功拟合 {len(results)} 个峰区间。")

        start_analysis_task(
            self,
            fit_selected_peak_data,
            list(self.selected_data),
            dict(angle_mapping),
            measurement_mode,
            self._analysis_metric(),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "椭圆偏振分析失败", message),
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
                self.polarizer_direction_combo, self.hwp_direction_combo, self.analysis_metric_combo,
            ),
        )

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
            force_item.setToolTip(
                f"勾选后仅把该峰区间用于理论椭圆的 {symbol}min 改为实测最小值；"
                f"拟合得到的 {symbol}min、长轴角和 R² 不会改变。"
            )
            self.fit_result_table.setItem(row, 5, force_item)
            self._refresh_fit_result_row(row)
        self._fit_table_updating = False

    def _refresh_fit_result_row(self, row):
        if not (0 <= row < len(self.fit_results)):
            return
        result = self.fit_results[row]
        tail_values = [
            result.imin_for_ellipse,
            result.axis_ratio_b_over_a,
            result.long_axis_angle_deg,
            result.r_squared,
            result.status,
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

        self._rebuild_preview_color_context(context_results, overlay_mode)
        self.polar_canvas.draw_idle()
        self.fit_curve_canvas.draw_idle()
        self.ellipse_canvas.draw_idle()

    @staticmethod
    def _qwp_assignment_key(datum):
        return (
            str(datum.workbook_path),
            int(datum.row_number),
            str(datum.source_file),
            tuple(datum.peak_key),
        )

    def _load_qwp_data(self):
        paths, _ = QFileDialog.getOpenFileNames(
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

        def on_result(result):
            loaded, successful_paths, errors = result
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
            load_peak_workbooks,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "QWP Excel 读取失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.load_qwp_button, self.clear_qwp_button, self.run_handedness_button, self.export_button),
        )

    def _invalidate_handedness_for_settings(self, *_args):
        """QWP 输入或判断设置变化时重置旋性分析结果。"""
        if not self.handedness_results:
            return
        self.handedness_results = []
        self.handedness_table.setRowCount(0)
        self.log_panel.append(
            "QWP 参与数据、±45° 标记或判断阈值已修改，旋性判断结果已重置，请重新执行。"
        )

    def _on_qwp_assignment_changed(self, key, combo):
        self._invalidate_handedness_for_settings()
        self.qwp_assignments[key] = combo.currentData()

    def _rebuild_qwp_table(self):
        self.qwp_table.setRowCount(len(self.qwp_data))
        for row, datum in enumerate(self.qwp_data):
            if row and row % 120 == 0:
                QApplication.processEvents()
            key = self._qwp_assignment_key(datum)
            use_item = QTableWidgetItem("")
            use_item.setFlags(use_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            use_item.setCheckState(Qt.CheckState.Checked)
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
                "标记这条峰数据对应的 QWP 位置。同一个 Excel 中不同数据可以分别设置为 +45° 或 -45°。"
            )
            side_combo.currentIndexChanged.connect(
                lambda _index, k=key, combo=side_combo: self._on_qwp_assignment_changed(k, combo)
            )
            self.qwp_table.setCellWidget(row, 1, side_combo)

            values = [
                datum.workbook_path.name,
                datum.display_name,
                datum.peak_label,
                self._format_analysis_value(datum),
            ]
            for column, value in enumerate(values, start=2):
                item = QTableWidgetItem(str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column in (2, 3):
                    item.setToolTip(str(value))
                self.qwp_table.setItem(row, column, item)

    def _set_all_qwp_checked(self, checked):
        self._invalidate_handedness_for_settings()
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.qwp_table.rowCount()):
            item = self.qwp_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self.log_panel.append("QWP 数据已全选。" if checked else "QWP 数据已全部取消。")

    def _set_qwp_experiment_types(self, type_numbers):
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
        if not confirm_clear_loaded_data(self, bool(self.qwp_data or self.handedness_results), "QWP ±45° 数据和旋性判断结果"):
            return
        self.qwp_data = []
        self.qwp_paths = []
        self.qwp_assignments = {}
        self.handedness_results = []
        self.qwp_table.setRowCount(0)
        self.qwp_experiment_type_selector.set_records([])
        self.handedness_table.setRowCount(0)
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
        metric = self._analysis_metric()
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

        def on_result(results):
            if not results:
                QMessageBox.warning(
                    self,
                    "没有可匹配峰区间",
                    "+45° 与 -45° 数据中没有名称和波数范围一致的峰区间。",
                )
                return
            self.handedness_results = results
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
            self.log_panel.append(f"旋性判断完成：{len(results)} 个峰区间。")

        start_analysis_task(
            self,
            calculate_handedness,
            list(plus),
            list(minus),
            float(self.handedness_threshold_spin.value()),
            bool(self.handedness_threshold_check.isChecked()),
            self._analysis_metric(),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "旋性判断失败", message),
            progress_bar=self.progress,
            busy_widgets=(
                self.run_handedness_button, self.load_qwp_button, self.clear_qwp_button,
                self.qwp_table, self.assign_qwp_plus_button, self.assign_qwp_minus_button,
                self.assign_qwp_clear_button, self.qwp_select_all_button, self.qwp_select_none_button,
                self.handedness_threshold_check, self.handedness_threshold_spin, self.export_button,
                self.analysis_metric_combo,
            ),
        )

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
        folder = QFileDialog.getExistingDirectory(
            self,
            "选择椭圆偏振分析输出目录",
            str(self._default_output_parent()),
        )
        return Path(folder) if folder else None

    def _export_results(self):
        if not self.fit_results and not self.handedness_results:
            QMessageBox.warning(self, "没有可导出结果", "请先执行椭圆偏振分析或旋性判断。")
            return
        options = {
            "export_excel": self.export_excel_check.isChecked(),
            "export_polar": self.export_polar_check.isChecked(),
            "export_fit_curve": self.export_fit_curve_check.isChecked(),
            "export_ellipse": self.export_ellipse_check.isChecked(),
            "export_overlay": self.export_overlay_check.isChecked(),
            "export_handedness": self.export_handedness_check.isChecked(),
        }
        if not any(options.values()):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选一种导出内容。")
            return
        all_excel_paths = self._all_imported_excel_paths()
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
                        "workbook": str(datum.workbook_path),
                        "source_file": datum.source_file,
                        "display_name": datum.display_name,
                        "peak_label": datum.peak_label,
                        "peak_intensity": datum.peak_intensity,
                        "half_peak_area_ir_cm-1_intensity": datum.half_peak_area_ir,
                        "half_peak_area_sfg_nm_intensity": datum.half_peak_area_sfg,
                        "analysis_metric": self._analysis_metric(),
                        "analysis_value": analysis_value_for_datum(datum, self._analysis_metric()),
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
            qwp_rows,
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
            self._analysis_metric(),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "导出失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.run_fit_button, self.run_handedness_button),
        )
