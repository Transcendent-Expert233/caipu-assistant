# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from gui.widgets.matplotlib_toolbar import SvgPreferredNavigationToolbar as NavigationToolbar
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    ImageExportSizeWidget,
    PlotRangeWidget,
    RecordListWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    confirm_replace_loaded_data,
    confirm_switch_to_excel_mode,
    filter_new_import_paths,
    set_uniform_button_width,
    split_records_before_stage,
    records_stage,
    workflow_source_text,
    set_skip_button_state,
    style_export_button,
    session_revision,
    session_stage_is_ready,
    accept_analysis_result_for_revision,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import NoWheelComboBox, NoWheelDoubleSpinBox
from utils.output_paths import unique_timestamped_output_dir
from processing.axis_conversion import (
    display_range_to_ir_range,
    ir_limits_to_display_limits,
    spectrum_display_axis,
)
from processing.excel_io import export_records_to_excel, load_records_from_excel
from processing.plot_export import export_record_plots
from processing.plot_style import configure_matplotlib_chinese
from processing.spectrum_math import divide_by_reference


class ReferencePreviewToolbar(NavigationToolbar):
    """参考归一化预览工具栏；正式导出只继承曲线颜色。"""

    def __init__(self, canvas, parent):
        super().__init__(canvas, parent)
        note = (
            "预览图工具栏中的曲线颜色会应用到导出图片；"
            "线宽、线型、坐标范围、字体、网格和标题使用本页的标准导出设置。"
        )
        self.setToolTip(note)
        for action in self.actions():
            description = f"{action.text()} {action.toolTip()}".lower()
            if "customize" in description or ("axis" in description and "curve" in description):
                action.setToolTip(note)
                action.setStatusTip(note)


def _load_reference_excels(paths, progress=None):
    loaded = []
    errors = []
    total = len(paths)
    for index, value in enumerate(paths, start=1):
        path = Path(value)
        if progress:
            progress(index - 1, total, f"正在后台读取 {path.name}（{index}/{total}）")
        try:
            loaded.extend(load_records_from_excel(path))
        except Exception as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
    if progress:
        progress(total, total, "Excel 读取完成")
    return loaded, errors


def _reference_normalize_task(samples, reference, threshold, progress=None):
    output = []
    used_thresholds = []
    total = len(samples)
    for index, sample in enumerate(samples, start=1):
        if progress:
            progress(index - 1, total, f"正在归一化 {sample.display_name}")
        result, used = divide_by_reference(
            sample.ir_wavenumber_cm,
            sample.spectrum_for_stage(),
            reference.ir_wavenumber_cm,
            reference.spectrum_for_stage(),
            threshold=threshold,
        )
        used_thresholds.append(used)
        output.append(
            sample.copy_with_spectrum(
                result,
                "reference_normalized",
                {
                    "reference_spectrum": reference.display_name,
                    "reference_zero_threshold": used,
                },
            )
        )
    if progress:
        progress(total, total, "参考样品归一化完成")
    return output, used_thresholds


def _export_reference_task(
    records,
    output,
    limits,
    y_limits,
    high_left,
    settings,
    export_processed_excel=True,
    export_plots=True,
    figure_size=None,
    x_axis_mode="ir_wavenumber_cm",
    line_color=None,
    progress=None,
):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    tasks = []
    if export_processed_excel:
        tasks.append("processed_excel")
    if export_plots:
        tasks.append("plots")
    tasks.append("settings")
    total = len(tasks)
    current = 0

    if export_processed_excel:
        if progress:
            progress(current, total, "正在导出处理结果 Excel……")
        export_records_to_excel(
            records,
            output / "processing_results.xlsx",
            include_processed_frames=True,
            include_raw_frames=False,
            include_final_spectrum=True,
        )
        current += 1
    if export_plots:
        if progress:
            progress(current, total, "正在导出处理后谱图……")
        export_record_plots(
            records,
            output / "images",
            x_lower=None if limits is None else limits[0],
            x_upper=None if limits is None else limits[1],
            y_lower=None if y_limits is None else y_limits[0],
            y_upper=None if y_limits is None else y_limits[1],
            x_high_on_left=high_left,
            figure_size=figure_size,
            x_axis_mode=x_axis_mode,
            line_color=line_color,
        )
        current += 1
    if progress:
        progress(current, total, "正在写入处理设置……")
    settings = dict(settings or {})
    settings["app_version"] = APP_VERSION
    (output / "processing_settings.json").write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    current += 1
    if progress:
        progress(current, total, "导出完成")
    return output


class ReferencePage(QWidget):
    records_changed = Signal()
    request_next_page = Signal()

    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.records = []
        self.imported_excel_paths = []
        self._analysis_workers = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._result_valid = False
        self._suspend_dirty = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_range_key = None
        self._range_syncing = False
        self._preview_color_overrides = {}
        self._preview_default_color = to_hex("C0")
        self._build_ui()
        self._connect_signals()
        self._update_preview_axis_controls()
        self._sync_output_from_preview()

    @staticmethod
    def _style_group(group):
        group.setStyleSheet(
            "QGroupBox{font-size:12pt;font-weight:bold;}"
            "QGroupBox *{font-size:9.75pt;font-weight:normal;}"
        )

    @staticmethod
    def _configure_range_spin(spin, value=0.0):
        spin.setRange(-1.0e100, 1.0e100)
        spin.setDecimals(2)
        spin.setSingleStep(10.0)
        spin.setValue(float(value))

    def _build_ui(self):
        configure_matplotlib_chinese()
        outer = QVBoxLayout(self)
        title = QLabel("4. 参考样品归一化（可选）")
        title.setStyleSheet("font-size:14.25pt;font-weight:bold;")
        note = QLabel(
            "可选。样品谱除以参考谱；参考谱会自动插值到样品坐标，接近零的位置输出 NaN。"
        )
        note.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(note)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        source_group = QGroupBox("A. 选择数据来源")
        self._style_group(source_group)
        source_layout = QGridLayout(source_group)
        self.refresh_button = QPushButton("载入当前流程结果")
        self.import_button = QPushButton("读取处理结果 Excel")
        self.clear_button = QPushButton("清空本页数据")
        set_uniform_button_width(self.refresh_button, self.import_button, self.clear_button)
        self.refresh_button.setToolTip("载入第三阶段光谱平滑结果；若平滑被跳过，则载入前一阶段传递的当前结果。")
        self.import_button.setToolTip("读取前面任一分析阶段导出的处理结果 Excel。读取在后台执行。")
        self.clear_button.setToolTip("清空本页已载入数据和本页生成的结果，不影响上一步数据。")
        self.source_label = QLabel("尚未载入数据")
        source_layout.addWidget(self.refresh_button, 0, 0)
        source_layout.addWidget(self.import_button, 0, 1)
        source_layout.addWidget(self.clear_button, 0, 2)
        source_layout.addWidget(self.source_label, 0, 3)

        self.sample_list = RecordListWidget()
        self.sample_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sample_list.setToolTip("逐项勾选需要除以参考样品谱的被除数光谱。默认全部勾选。")
        sample_title_row = QHBoxLayout()
        sample_title_row.addWidget(QLabel("被除数光谱："))
        sample_title_row.addStretch()
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.select_all_button.setToolTip("勾选全部被除数光谱。")
        self.select_none_button.setToolTip("取消勾选全部被除数光谱。")
        sample_title_row.addWidget(self.select_all_button)
        sample_title_row.addWidget(self.select_none_button)
        source_layout.addLayout(sample_title_row, 1, 0, 1, 4)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        source_layout.addWidget(self.experiment_type_selector, 2, 0, 1, 4)
        source_layout.addWidget(self.sample_list, 3, 0, 1, 4)
        source_layout.setRowMinimumHeight(3, 150)

        self.reference_combo = NoWheelComboBox()
        self.reference_combo.setToolTip("选择一张作为除数的参考样品谱。参考谱可以来自当前列表中的任意一张。")
        source_layout.addWidget(QLabel("参考样品谱："), 4, 0)
        source_layout.addWidget(self.reference_combo, 4, 1, 1, 3)
        source_layout.setColumnStretch(1, 1)
        source_layout.setColumnStretch(2, 1)
        source_layout.setColumnStretch(3, 1)
        layout.addWidget(source_group)

        setting_group = QGroupBox("B. 参考样品归一化设置与实时预览")
        self._style_group(setting_group)
        setting_layout = QVBoxLayout(setting_group)

        threshold_row = QHBoxLayout()
        self.auto_threshold_check = QCheckBox("使用自动除零阈值")
        self.auto_threshold_check.setChecked(True)
        self.auto_threshold_check.setToolTip(
            "自动取参考谱最大绝对值的 1e-12（不低于浮点精度）。"
            "参考谱绝对值不大于阈值的位置输出 NaN，用于保持归一化结果稳定。"
        )
        self.threshold_spin = NoWheelDoubleSpinBox()
        self.threshold_spin.setRange(0.0, 1.0e20)
        self.threshold_spin.setDecimals(8)
        self.threshold_spin.setValue(0.0)
        self.threshold_spin.setEnabled(False)
        self.threshold_spin.setToolTip("关闭自动阈值后使用。参考谱绝对值小于该值的位置输出 NaN。")
        threshold_row.addWidget(self.auto_threshold_check)
        threshold_row.addSpacing(12)
        threshold_row.addWidget(QLabel("人工阈值："))
        threshold_row.addWidget(self.threshold_spin)
        threshold_row.addStretch()
        setting_layout.addLayout(threshold_row)

        threshold_note = QLabel(
            "自动阈值用于识别接近 0 的参考谱数值，正常低信号区会保留。"
            "预览会实时采用当前阈值；点击‘执行参考样品归一化’后，结果写入分析流程。"
        )
        threshold_note.setWordWrap(True)
        threshold_note.setStyleSheet("color:#555;")
        setting_layout.addWidget(threshold_note)

        preview_select_row = QHBoxLayout()
        preview_select_row.addWidget(QLabel("预览被除数光谱："))
        self.preview_combo = NoWheelComboBox()
        self.preview_combo.setToolTip("选择一张被除数光谱，实时预览其除以当前参考谱后的结果。")
        preview_select_row.addWidget(self.preview_combo, 1)
        preview_select_row.addSpacing(12)
        preview_select_row.addWidget(QLabel("预览横坐标："))
        self.preview_axis_combo = NoWheelComboBox()
        self.preview_axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.preview_axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.preview_axis_combo.setToolTip("选择实时预览的横坐标；默认红外波数。")
        preview_select_row.addWidget(self.preview_axis_combo)
        self.preview_high_left_check = QCheckBox("高波数在左侧")
        self.preview_high_left_check.setChecked(False)
        self.preview_high_left_check.setToolTip(
            "仅在红外波数横坐标下生效。该选择会自动同步到下方正式导出的谱图。"
        )
        preview_select_row.addWidget(self.preview_high_left_check)
        self.reset_preview_range_button = QPushButton("恢复当前谱完整范围")
        self.reset_preview_range_button.setToolTip("把预览横纵坐标范围重置为当前归一化预览谱的完整有限数据范围。")
        preview_select_row.addWidget(self.reset_preview_range_button)
        setting_layout.addLayout(preview_select_row)

        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("预览 X 下限："))
        self.preview_x_lower = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.preview_x_lower, 800.0)
        range_row.addWidget(self.preview_x_lower)
        range_row.addWidget(QLabel("X 上限："))
        self.preview_x_upper = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.preview_x_upper, 1800.0)
        range_row.addWidget(self.preview_x_upper)
        range_row.addSpacing(12)
        range_row.addWidget(QLabel("Y 下限："))
        self.preview_y_lower = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.preview_y_lower, 0.0)
        range_row.addWidget(self.preview_y_lower)
        range_row.addWidget(QLabel("Y 上限："))
        self.preview_y_upper = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.preview_y_upper, 2.0)
        range_row.addWidget(self.preview_y_upper)
        range_row.addStretch()
        setting_layout.addLayout(range_row)

        range_note = QLabel(
            "可直接限制预览的横纵坐标范围，以排除参考谱接近零时非峰区产生的大幅波动。"
            "预览的波数/波长类型和高波数方向会同步到正式导出；"
            "‘使用文件完整横坐标范围’只控制导出时是否裁剪 X 范围，与横坐标类型无关。"
        )
        range_note.setWordWrap(True)
        range_note.setStyleSheet("color:#555;")
        setting_layout.addWidget(range_note)

        self.preview_status = QLabel("载入数据并选择参考样品谱后可实时预览。")
        self.preview_status.setWordWrap(True)
        self.preview_status.setStyleSheet("QLabel{background:#eef6ff;border:1px solid #90caf9;padding:6px;}")
        setting_layout.addWidget(self.preview_status)

        self.preview_figure = Figure(figsize=(10, 4.4), dpi=100)
        self.preview_canvas = FigureCanvas(self.preview_figure)
        self.preview_canvas.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.preview_canvas.setFixedSize(1000, 440)
        self.preview_figure.set_size_inches(10.0, 4.4, forward=False)
        self.preview_toolbar = ReferencePreviewToolbar(self.preview_canvas, self)
        setting_layout.addWidget(self.preview_toolbar)
        setting_layout.addWidget(self.preview_canvas, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        process_row = QHBoxLayout()
        process_row.addStretch()
        self.process_button = QPushButton("执行参考样品归一化")
        self.process_button.setToolTip("在后台执行参考样品归一化、横坐标插值和除零保护。")
        self.process_button.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-weight:bold;padding:8px 14px;}"
        )
        process_row.addWidget(self.process_button)
        setting_layout.addLayout(process_row)
        layout.addWidget(setting_group)

        output_group = QGroupBox("C. 输出与后续步骤")
        self._style_group(output_group)
        output_layout = QGridLayout(output_group)
        output_layout.addWidget(QLabel("导出图横坐标设置："), 0, 0)
        self.plot_range = PlotRangeWidget()
        # 参考样品归一化默认采用预览/手动 X 范围；横坐标类型/方向独立同步。
        self.plot_range.full_range_check.setChecked(False)
        output_layout.addWidget(self.plot_range, 0, 1, 1, 4)

        output_layout.addWidget(QLabel("导出图纵坐标范围："), 1, 0)
        y_range_layout = QHBoxLayout()
        y_range_layout.addWidget(QLabel("下限："))
        self.export_y_lower = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.export_y_lower, 0.0)
        y_range_layout.addWidget(self.export_y_lower)
        y_range_layout.addWidget(QLabel("上限："))
        self.export_y_upper = NoWheelDoubleSpinBox()
        self._configure_range_spin(self.export_y_upper, 2.0)
        y_range_layout.addWidget(self.export_y_upper)
        y_range_layout.addStretch()
        output_layout.addLayout(y_range_layout, 1, 1, 1, 4)

        output_layout.addWidget(QLabel("导出图片尺寸 / 长宽比："), 2, 0)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        output_layout.addWidget(self.export_image_size, 2, 1, 1, 4)
        output_layout.addWidget(QLabel("导出内容："), 3, 0)
        self.export_processed_check = QCheckBox("处理结果Excel")
        self.export_processed_check.setChecked(True)
        self.export_processed_check.setToolTip(
            "导出 processing_results.xlsx，保存本阶段处理结果，并以参考归一化后的 Final Intensity 作为后续主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip("在 images 子文件夹导出参考样品归一化后的谱图。")
        self.auto_export_check = QCheckBox("在原目录导出当前结果")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后点击‘导出’使用当前输入数据的唯一原目录；来源不唯一时会提示选择。"
        )
        output_layout.addWidget(self.export_processed_check, 3, 1)
        output_layout.addWidget(self.export_plot_check, 3, 2)
        output_layout.addWidget(self.auto_export_check, 3, 3, 1, 2)
        self.export_button = QPushButton("导出")
        self.export_button.setEnabled(False)
        style_export_button(self.export_button)
        self.export_button.setToolTip(
            "按输出区域当前设置导出参考归一化结果。横坐标类型和方向与预览同步；"
            "勾选完整范围时使用完整 X 范围，取消勾选后使用手动 X 下限/上限。"
        )
        self.skip_button = QPushButton()
        set_skip_button_state(self.skip_button, "参考样品归一化", processed=False, next_name="区间寻峰")
        self.next_button = QPushButton("继续区间寻峰")
        self.next_button.setEnabled(False)
        self.result_state_label = QLabel("当前结果：尚未执行参考样品归一化")
        self.result_state_label.setStyleSheet("color:#555555;")
        output_layout.addWidget(self.result_state_label, 4, 0, 1, 5)
        action = QHBoxLayout()
        action.addStretch()
        action.addWidget(self.export_button)
        action.addWidget(self.skip_button)
        action.addWidget(self.next_button)
        output_layout.addLayout(action, 5, 0, 1, 5)
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        self.log_panel.setMinimumHeight(180)
        layout.addWidget(self.log_panel)
        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _connect_signals(self):
        self.refresh_button.clicked.connect(self.refresh_from_session)
        self.import_button.clicked.connect(self._import_excel)
        self.clear_button.clicked.connect(self._clear)
        self.select_all_button.clicked.connect(lambda: self.sample_list.set_all_checked(True))
        self.select_none_button.clicked.connect(lambda: self.sample_list.set_all_checked(False))
        self.select_all_button.clicked.connect(self.experiment_type_selector.reset_filter)
        self.select_none_button.clicked.connect(self.experiment_type_selector.reset_filter)
        self.experiment_type_selector.selection_requested.connect(
            self._set_checked_experiment_types
        )
        self.auto_threshold_check.toggled.connect(self._on_threshold_mode_changed)
        self.auto_threshold_check.toggled.connect(self._mark_result_dirty)
        self.threshold_spin.valueChanged.connect(self._schedule_preview)
        self.threshold_spin.valueChanged.connect(self._mark_result_dirty)
        self.sample_list.itemChanged.connect(
            lambda _item: self.experiment_type_selector.reset_filter()
        )
        self.sample_list.itemChanged.connect(self._mark_result_dirty)
        self.reference_combo.currentIndexChanged.connect(self._mark_result_dirty)
        self.reference_combo.currentIndexChanged.connect(self._on_preview_source_changed)
        self.preview_combo.currentIndexChanged.connect(self._on_preview_source_changed)
        self.preview_axis_combo.currentIndexChanged.connect(self._on_preview_axis_changed)
        self.preview_high_left_check.toggled.connect(self._on_preview_high_left_changed)
        for spin in (self.preview_x_lower, self.preview_x_upper, self.preview_y_lower, self.preview_y_upper):
            spin.valueChanged.connect(self._on_preview_range_changed)
        self.reset_preview_range_button.clicked.connect(self._reset_preview_ranges)
        self._preview_timer.timeout.connect(self._update_preview)
        self.plot_range.range_changed.connect(self._sync_preview_x_from_output)
        self.export_y_lower.valueChanged.connect(self._sync_preview_y_from_output)
        self.export_y_upper.valueChanged.connect(self._sync_preview_y_from_output)
        self.process_button.clicked.connect(self._process)
        self.export_button.clicked.connect(self._export)
        self.skip_button.clicked.connect(self._skip)
        self.next_button.clicked.connect(lambda _checked=False: self.request_next_page.emit())

    def _on_threshold_mode_changed(self, checked):
        self.threshold_spin.setEnabled(not checked)
        self._schedule_preview()

    def _schedule_preview(self, *_args):
        self._preview_timer.start()

    def _on_preview_source_changed(self, *_args):
        self._preview_range_key = None
        self._schedule_preview()

    def _update_preview_axis_controls(self):
        is_ir = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm") == "ir_wavenumber_cm"
        self.preview_high_left_check.setEnabled(is_ir)

    def _on_preview_axis_changed(self, *_args):
        self._update_preview_axis_controls()
        if not self._range_syncing:
            self._preview_range_key = None
            self._sync_output_from_preview()
        self._schedule_preview()

    def _on_preview_high_left_changed(self, *_args):
        if not self._range_syncing:
            self._preview_range_key = None
            self._sync_output_from_preview()
        self._schedule_preview()

    def _on_preview_range_changed(self, *_args):
        if self._range_syncing:
            return
        self._sync_output_from_preview()
        self._schedule_preview()

    def _current_threshold(self):
        return None if self.auto_threshold_check.isChecked() else float(self.threshold_spin.value())

    def _capture_preview_color_override(self):
        if not self.preview_figure.axes:
            return
        for line in self.preview_figure.axes[0].lines:
            if str(line.get_label()) != "归一化预览":
                continue
            try:
                current = to_hex(line.get_color())
            except Exception:
                return
            if current.lower() == self._preview_default_color.lower():
                self._preview_color_overrides.pop("归一化预览", None)
            else:
                self._preview_color_overrides["归一化预览"] = current

    def _export_curve_color_override(self):
        self._capture_preview_color_override()
        return self._preview_color_overrides.get("归一化预览")

    def _set_preview_range_values(self, x_lower, x_upper, y_lower, y_upper):
        self._range_syncing = True
        try:
            self.preview_x_lower.setValue(float(x_lower))
            self.preview_x_upper.setValue(float(x_upper))
            self.preview_y_lower.setValue(float(y_lower))
            self.preview_y_upper.setValue(float(y_upper))
        finally:
            self._range_syncing = False
        # 数据源变化时恢复完整预览范围，同时保留用户是否手动调整过预览设置的状态。
        self._sync_output_from_preview()

    @staticmethod
    def _finite_range(values, margin_fraction=0.04):
        values = np.asarray(values, dtype=float)
        finite = values[np.isfinite(values)]
        if finite.size == 0:
            return 0.0, 1.0
        lower = float(np.nanmin(finite))
        upper = float(np.nanmax(finite))
        span = upper - lower
        margin = max(abs(upper) * 0.02, 1.0) if span <= 0 else span * margin_fraction
        return lower - margin, upper + margin

    def _reset_preview_ranges(self):
        # 只恢复预览范围，不改变“使用文件完整横坐标范围”的勾选状态。
        self._preview_range_key = None
        self._update_preview(force_reset_range=True)

    def _sync_output_from_preview(self, _preview_changed=False):
        """预览与输出同步，但完整范围勾选状态始终独立。

        横坐标类型/方向始终跟随预览；预览 X/Y 数值也写入输出区作为
        “取消完整范围”后的候选值；完整范围勾选状态由用户单独控制。
        """
        if self._range_syncing:
            return
        self._range_syncing = True
        try:
            axis_mode = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm")
            self.plot_range.set_axis_display(
                axis_mode,
                axis_mode == "ir_wavenumber_cm" and self.preview_high_left_check.isChecked(),
            )
            self.plot_range.lower_spin.setValue(float(self.preview_x_lower.value()))
            self.plot_range.upper_spin.setValue(float(self.preview_x_upper.value()))
            self.export_y_lower.setValue(float(self.preview_y_lower.value()))
            self.export_y_upper.setValue(float(self.preview_y_upper.value()))
        finally:
            self._range_syncing = False

    def _sync_preview_x_from_output(self):
        if self._range_syncing or self.plot_range.full_range_check.isChecked():
            return
        lower, upper, unit, high_left = self.plot_range.values()
        if lower is None:
            return
        self._range_syncing = True
        try:
            index = self.preview_axis_combo.findData(unit)
            if index >= 0:
                self.preview_axis_combo.setCurrentIndex(index)
            self.preview_high_left_check.setChecked(
                unit == "ir_wavenumber_cm" and bool(high_left)
            )
            self.preview_x_lower.setValue(float(lower))
            self.preview_x_upper.setValue(float(upper))
        finally:
            self._range_syncing = False
        sample = self.preview_combo.currentData()
        reference = self.reference_combo.currentData()
        if sample is not None and reference is not None:
            axis_mode = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm")
            self._preview_range_key = (
                str(sample.source_path), sample.display_name,
                str(reference.source_path), reference.display_name, axis_mode,
                bool(axis_mode == "ir_wavenumber_cm" and self.preview_high_left_check.isChecked()),
            )
        self._schedule_preview()

    def _sync_preview_y_from_output(self, *_args):
        if self._range_syncing:
            return
        self._range_syncing = True
        try:
            self.preview_y_lower.setValue(float(self.export_y_lower.value()))
            self.preview_y_upper.setValue(float(self.export_y_upper.value()))
        finally:
            self._range_syncing = False
        self._schedule_preview()

    def _update_preview(self, force_reset_range=False):
        sample = self.preview_combo.currentData()
        reference = self.reference_combo.currentData()
        axis_mode = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm")

        self._capture_preview_color_override()
        self.preview_figure.clear()
        if sample is None or reference is None:
            self.preview_status.setText("载入数据并选择参考样品谱后可实时预览。")
            self.preview_canvas.draw_idle()
            return
        sample_values = sample.spectrum_for_stage()
        reference_values = reference.spectrum_for_stage()
        if sample_values is None or reference_values is None:
            self.preview_status.setText("当前样品谱或参考谱没有可用于预览的数据。")
            self.preview_canvas.draw_idle()
            return
        try:
            normalized, used_threshold = divide_by_reference(
                sample.ir_wavenumber_cm,
                sample_values,
                reference.ir_wavenumber_cm,
                reference_values,
                threshold=self._current_threshold(),
            )
            x = np.asarray(
                spectrum_display_axis(
                    sample,
                    axis_mode,
                    float(self.config_manager.get("nir_wavelength_nm", 800.0)),
                ),
                dtype=float,
            )
            y = np.asarray(normalized, dtype=float)
        except Exception as exc:
            self.preview_status.setText(f"当前归一化预览无法计算：{type(exc).__name__}: {exc}")
            self.preview_canvas.draw_idle()
            return

        high_left = bool(axis_mode == "ir_wavenumber_cm" and self.preview_high_left_check.isChecked())
        range_key = (
            str(sample.source_path), sample.display_name,
            str(reference.source_path), reference.display_name, axis_mode, high_left,
        )
        if force_reset_range or self._preview_range_key != range_key:
            x_lower, x_upper = self._finite_range(x, 0.01)
            y_lower, y_upper = self._finite_range(y, 0.04)
            self._set_preview_range_values(x_lower, x_upper, y_lower, y_upper)
            self._preview_range_key = range_key

        x_lower = float(self.preview_x_lower.value())
        x_upper = float(self.preview_x_upper.value())
        y_lower = float(self.preview_y_lower.value())
        y_upper = float(self.preview_y_upper.value())
        if x_lower >= x_upper or y_lower >= y_upper:
            self.preview_status.setText("预览范围无效：请保证 X 下限 < X 上限，且 Y 下限 < Y 上限。")
            self.preview_canvas.draw_idle()
            return

        axis = self.preview_figure.add_subplot(111)
        axis.plot(
            x,
            y,
            linewidth=1.0,
            color=self._preview_color_overrides.get("归一化预览", "C0"),
            label="归一化预览",
        )
        axis.set_xlabel("SFG Wavelength / nm" if axis_mode == "wavelength_nm" else r"IR Wavenumber / cm$^{-1}$")
        axis.set_ylabel("Normalized Intensity")
        axis.set_xlim(x_upper, x_lower) if high_left else axis.set_xlim(x_lower, x_upper)
        axis.set_ylim(y_lower, y_upper)
        axis.grid(True, alpha=0.22)
        axis.legend(loc="best")
        self.preview_figure.tight_layout()
        self.preview_toolbar.update()
        self.preview_canvas.draw_idle()
        self.preview_status.setText(
            f"实时预览：{sample.display_name} ÷ {reference.display_name}；"
            f"除零阈值 {used_threshold:.6g}。可在上方直接限制 X/Y 范围观察峰区。"
        )

    def _input_records(self):
        return [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]

    def _set_result_valid(self, valid):
        self._result_valid = bool(valid)
        self.export_button.setEnabled(self._result_valid)
        self.next_button.setEnabled(self._result_valid)
        set_skip_button_state(
            self.skip_button, "参考样品归一化", processed=self._result_valid, next_name="区间寻峰"
        )
        if hasattr(self, "result_state_label"):
            self.result_state_label.setText(
                "当前结果：✓ 参考样品归一化结果有效" if self._result_valid else "当前结果：尚未执行参考样品归一化"
            )
            self.result_state_label.setStyleSheet(
                "color:#2e7d32;font-weight:bold;" if self._result_valid else "color:#555555;"
            )

    def _mark_result_dirty(self, *_args):
        if self._suspend_dirty or not self._result_valid:
            return
        records = self._input_records()
        input_stage = records_stage(
            records, default=str(self.session.settings.get("current_stage", "") or "")
        )
        self.session.invalidate_from_stage(
            "reference_normalized", records, input_stage=input_stage
        )
        self._set_result_valid(False)
        self.result_state_label.setText("当前结果：⚠ 参考谱、阈值或被除数选择已修改，需要重新执行")
        self.result_state_label.setStyleSheet("color:#ef6c00;font-weight:bold;")
        self.records_changed.emit()
        self.log_panel.append("参考谱、阈值或被除数选择已修改，参考归一化结果已重置，请重新执行。")

    def invalidate_upstream_session_data(self):
        """当前流程更新时重置本页流程输入，使页面与最新结果保持一致。"""
        if self._source_mode != "session":
            return
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._preview_range_key = None
        self._set_result_valid(False)
        self._refresh_views()
        self.source_label.setText("上游流程已变化，请重新载入当前流程结果")
        self.log_panel.append("当前流程结果已更新，本页已清除先前载入的流程数据，请重新载入最新结果。")

    def refresh_from_session(self):
        if not session_stage_is_ready(
            self,
            self.session,
            step_name="参考样品归一化",
            minimum_stage="time_normalized",
            output_stage="reference_normalized",
            input_hint="在本页读取适合作为输入的处理结果 Excel。",
        ):
            return
        current_revision = session_revision(self.session)
        if self.records and self._loaded_session_revision == current_revision:
            self.log_panel.append("当前流程结果已经载入，本页保持现有数据。")
            return
        if not confirm_replace_loaded_data(self, self.records, self.imported_excel_paths, "当前分析结果"):
            return
        records = [record for record in self.session.current_records if record.is_valid and record.spectrum_for_stage() is not None]
        accepted, rejected = split_records_before_stage(records, "reference_normalized")
        if rejected:
            QMessageBox.warning(self, "部分数据阶段不适用", f"有 {len(rejected)} 张光谱已经到达本步骤输出阶段或更后阶段，本页只载入其余可处理数据。")
        self.records = accepted
        self.imported_excel_paths = []
        self._loaded_session_revision = current_revision
        self._source_mode = "session"
        self._set_result_valid(False)
        self._refresh_views()
        self.log_panel.append(f"已载入当前分析结果：{len(self.records)} 张谱。")

    def _import_excel(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "读取处理结果 Excel", "", "Excel files (*.xlsx *.xlsm)")
        if not paths:
            return
        proceed, replace_existing = confirm_switch_to_excel_mode(self, self.records, self.imported_excel_paths)
        if not proceed:
            return
        new_paths, duplicates = filter_new_import_paths(paths, self.imported_excel_paths)
        if duplicates:
            QMessageBox.information(self, "已跳过重复 Excel", f"有 {len(duplicates)} 个 Excel 已经在本页读取过，本次不会重复追加。")
        if not new_paths:
            return
        paths = [str(path) for path in new_paths]

        def on_result(result):
            loaded, errors = result
            valid = [record for record in loaded if record.is_valid and record.spectrum_for_stage() is not None]
            accepted, rejected = split_records_before_stage(valid, "reference_normalized")
            if replace_existing and accepted:
                self.records = []
                self.imported_excel_paths = []
                self._loaded_session_revision = None
            self.records.extend(accepted)
            if accepted:
                self._loaded_session_revision = None
                self._source_mode = "excel"
                self._set_result_valid(False)
            if accepted or not replace_existing:
                for value in paths:
                    path = Path(value)
                    if path not in self.imported_excel_paths:
                        self.imported_excel_paths.append(path)
            self._refresh_views()
            self.log_panel.append(f"Excel 导入完成，新增 {len(accepted)} 张可用谱，当前 {len(self.records)} 张。")
            if rejected:
                QMessageBox.warning(
                    self,
                    "已阻止重复归一化输入",
                    f"所选 Excel 中有 {len(rejected)} 张光谱已经完成参考样品归一化，已自动跳过。",
                )
            if errors:
                QMessageBox.warning(self, "部分 Excel 读取失败", "\n".join(errors[:12]))

        start_analysis_task(
            self,
            _load_reference_excels,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "Excel 读取失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid),
            progress_bar=self.progress,
            busy_widgets=(self.import_button, self.refresh_button, self.clear_button, self.process_button, self.export_button, self.next_button, self.skip_button),
        )

    def _clear(self):
        if not confirm_clear_loaded_data(self, bool(self.records or self.imported_excel_paths or self._result_valid), "第四阶段当前数据、参考谱选择和未导出归一化结果"):
            return
        # 清空已生成结果时同步重置 AnalysisSession，使界面状态与流程状态一致。
        if self._result_valid:
            input_records = self._input_records()
            input_stage = records_stage(
                input_records,
                default=str(self.session.settings.get("current_stage", "") or ""),
            )
            self.session.invalidate_from_stage(
                "reference_normalized", input_records, input_stage=input_stage
            )
            self.records_changed.emit()
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._preview_range_key = None
        self._set_result_valid(False)
        self._refresh_views()
        self.log_panel.append("已清空第四阶段数据。")

    def _refresh_views(self):
        self._suspend_dirty = True
        self.sample_list.set_records(self.records, checkable=True)
        self.experiment_type_selector.set_records(self.records)
        self.reference_combo.clear()
        self.reference_combo.addItem("请选择参考谱", None)
        self.preview_combo.clear()
        for record in self.records:
            self.reference_combo.addItem(record.display_name, record)
            self.preview_combo.addItem(record.display_name, record)
        self.source_label.setText(
            workflow_source_text(
                self.records, self._source_mode, input_stage=str(self.session.settings.get("current_stage", "") or "")
            )
        )
        self._preview_range_key = None
        self._suspend_dirty = False
        self._schedule_preview()

    def _set_checked_experiment_types(self, type_numbers):
        self.sample_list.set_checked_experiment_types(type_numbers)
        self._mark_result_dirty()

    def _process(self):
        samples = self.sample_list.checked_records()
        reference = self.reference_combo.currentData()
        if not samples:
            QMessageBox.warning(self, "未选择被除数", "请选择一张或多张被除数光谱。")
            return
        if reference is None:
            QMessageBox.warning(self, "未选择参考谱", "请选择一张参考样品谱。")
            return
        if any(sample is reference for sample in samples):
            if not ask_yes_no(
                self,
                "参考谱同时被选为被除数",
                "参考样品谱也位于被除数选择中，将产生一张接近 1 的结果。是否继续？",
            ):
                return
        threshold = self._current_threshold()

        start_revision = session_revision(self.session)

        def on_result(result):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "参考样品归一化"
            ):
                return
            output, used_thresholds = result
            if self._source_mode == "excel":
                self.session.clear_pipeline_history()
            self.session.set_stage("reference_normalized", output)
            self.records_changed.emit()
            self._set_result_valid(bool(output))
            if used_thresholds:
                self.log_panel.append(
                    f"参考样品归一化完成：{len(output)} 张谱；除零阈值范围 "
                    f"{min(used_thresholds):.3g}–{max(used_thresholds):.3g}。"
                )
            QMessageBox.information(self, "归一化完成", f"已生成 {len(output)} 张结果谱。")

        start_analysis_task(
            self,
            _reference_normalize_task,
            list(samples),
            reference,
            threshold,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "归一化失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid),
            progress_bar=self.progress,
            busy_widgets=(
                self.process_button, self.import_button, self.refresh_button, self.clear_button,
                self.sample_list, self.select_all_button, self.select_none_button,
                self.reference_combo, self.auto_threshold_check, self.threshold_spin,
                self.export_button, self.next_button, self.skip_button,
            ),
        )

    def _skip(self):
        had_result = bool(self._result_valid)
        records = [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        if not records:
            self.request_next_page.emit()
            return

        # “跳过本步骤”将当前页面输入直接传递到区间寻峰，并同步流程阶段。
        if self._result_valid:
            if not ask_yes_no(
                self,
                "确认跳过参考归一化",
                "本次会话已经生成参考样品归一化结果。\n"
                "点击“是”将放弃本次归一化结果作为后续输入，改用归一化前的当前页面数据进入区间寻峰。\n"
                "如需使用已经归一化的结果，请点击“继续区间寻峰”。",
            ):
                return

        if self._source_mode == "excel" and not had_result:
            self.session.clear_pipeline_history()
        pass_through_stage = records_stage(
            records,
            default=str(self.session.settings.get("current_stage", "") or ""),
        )
        if had_result:
            self.session.invalidate_from_stage(
                "reference_normalized", records, input_stage=pass_through_stage
            )
        else:
            self.session.set_current_records(records, stage=pass_through_stage)
        self._set_result_valid(False)
        self.records_changed.emit()
        self.request_next_page.emit()

    def _export_plot_limits(self, record):
        lower, upper, unit, output_high_left = self.plot_range.values()
        # 正式导出统一读取“输出与后续步骤”区域中的横坐标类型和范围设置。
        axis_mode = str(unit or "ir_wavenumber_cm")
        high_left = bool(axis_mode == "ir_wavenumber_cm" and output_high_left)
        if lower is None:
            return None, high_left, axis_mode
        if axis_mode == "wavelength_nm":
            return (min(float(lower), float(upper)), max(float(lower), float(upper))), False, axis_mode
        nir = float(record.metadata.get("nir_wavelength_nm") or self.config_manager.get("nir_wavelength_nm", 800.0))
        limits = display_range_to_ir_range(lower, upper, axis_mode, nir)
        return (min(limits), max(limits)), high_left, axis_mode

    def _default_output_parent(self, records):
        parents = [str(Path(record.source_path).parent) for record in records]
        if not parents:
            return Path.cwd()
        try:
            common = Path(os.path.commonpath(parents))
            return common if common.exists() else Path(parents[0])
        except Exception:
            return Path(parents[0])

    def _automatic_export_parent_or_prompt(self, records):
        return choose_original_export_parent(
            self,
            imported_paths=self.imported_excel_paths,
            records=records,
            dialog_title="选择参考归一化导出位置",
            source_description="当前参考样品归一化输入数据",
        )

    def _export(self):
        records = list(self.session.reference_normalized_records)
        if not records:
            QMessageBox.warning(self, "没有结果", "请先完成参考样品归一化。")
            return None
        if not self.export_processed_check.isChecked() and not self.export_plot_check.isChecked():
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选‘处理结果Excel’或‘处理后谱图’。")
            return None
        y_lower = float(self.export_y_lower.value())
        y_upper = float(self.export_y_upper.value())
        if y_lower >= y_upper:
            QMessageBox.warning(self, "纵坐标范围错误", "请保证导出图 Y 下限小于 Y 上限。")
            return None

        if self.auto_export_check.isChecked():
            parent = self._automatic_export_parent_or_prompt(records)
            if parent is None:
                return None
        else:
            folder = QFileDialog.getExistingDirectory(self, "选择参考归一化导出位置", str(self._default_output_parent(records)))
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "reference_normalized")
        limits, high_left, axis_mode = self._export_plot_limits(records[0])
        y_limits = (y_lower, y_upper)
        settings = {
            "stage": "reference_normalized",
            "export_x_axis": axis_mode,
            "export_x_limits": limits,
            "export_y_limits": y_limits,
            "export_image_size_inches": self.export_image_size.value(),
            "records": [
                {
                    "display_name": record.display_name,
                    "reference_spectrum": record.metadata.get("reference_spectrum", ""),
                    "reference_zero_threshold": record.metadata.get("reference_zero_threshold", ""),
                }
                for record in records
            ],
        }

        def on_result(result_path):
            self.log_panel.append(f"参考归一化结果已输出：{result_path}")
            QMessageBox.information(self, "输出完成", str(result_path))

        start_analysis_task(
            self,
            _export_reference_task,
            records,
            output,
            limits,
            y_limits,
            high_left,
            settings,
            bool(self.export_processed_check.isChecked()),
            bool(self.export_plot_check.isChecked()),
            self.export_image_size.value(),
            axis_mode,
            self._export_curve_color_override(),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "输出失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.process_button),
        )
        return output
