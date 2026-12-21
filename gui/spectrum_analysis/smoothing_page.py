# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
from gui.spectrum_analysis.step_feedback import show_feedback, show_preview, start_step_task
from gui.widgets import theme
from gui.widgets.button_styles import (
    style_primary_action_button,
    style_workflow_continue_button,
    style_workflow_export_button,
)

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    add_workflow_action_row,
    create_export_settings_layout,
)
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.widgets.file_dialogs import get_open_file_names, get_existing_directory

from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.project_export_actions import export_failed, has_extra_output, pick_export_parent, project_export_call
from gui.spectrum_analysis.project_runs import effective_preview_parameters, show_saved_record
from gui.spectrum_analysis.project_runs import (
    accept_project_batch, can_start_project_step, project_call, project_skip, result_payload,
)
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    ImageExportSizeWidget,
    PlotRangeWidget,
    SpectrumPreviewWidget,
    RecordListWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    confirm_replace_loaded_data,
    confirm_switch_to_excel_mode,
    filter_new_import_paths,
    distinct_parent_directories,
    set_uniform_button_width,
    split_records_before_stage,
    explicit_project_input,
    records_stage,
    workflow_source_text,
    set_skip_button_state,
    session_revision,
    session_stage_is_ready,
    accept_analysis_result_for_revision,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    NoWheelSpinBox,
)
from utils.output_paths import unique_timestamped_output_dir
from processing.axis_conversion import (
    display_range_to_ir_range,
    ir_limits_to_display_limits,
    spectrum_display_axis,
)
from processing.excel_io import export_records_to_excel, load_records_from_excel
from processing.plot_export import export_record_plots
from processing.plot_style import configure_matplotlib_chinese
from processing.spectrum_smoothing import smooth_spectrum


_METHOD_LABELS = {
    "moving_average": "移动平均",
    "savitzky_golay": "Savitzky–Golay",
    "fft": "FFT 低通",
}


def _load_smoothing_excels(paths, progress=None):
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


def _smooth_records_task(records, method, parameters, optical_density=0.0, progress=None):
    output = []
    optical_density = float(optical_density)
    if not np.isfinite(optical_density) or optical_density < 0:
        raise ValueError("收集光路 OD 必须是大于或等于 0 的有限数值")
    scale_factor = 10.0 ** optical_density
    total = len(records)
    for index, record in enumerate(records, start=1):
        if progress:
            progress(index - 1, total, f"正在缩放并平滑：{record.display_name}")
        values = record.spectrum_for_stage()
        scaled_values = np.asarray(values, dtype=float) * scale_factor
        smoothed, used = smooth_spectrum(scaled_values, method, **parameters)
        from processing.scan_basis import KEY, encode, infer
        metadata = {
            KEY: encode(infer(record.metadata)),
            "smoothing_method": used.get("method", method),
            "smoothing_parameters": dict(used),
            "collection_path_od": optical_density,
            "collection_path_scale_factor": scale_factor,
        }
        output.append(record.copy_with_spectrum(smoothed, "smoothed", metadata))
    if progress:
        progress(total, total, "光谱缩放与平滑完成")
    return output


def _export_smoothing_task(
    records, output, limits, y_limits, high_left, settings,
    export_processed_excel=True, export_plots=True, figure_size=None,
    x_axis_mode="ir_wavenumber_cm", progress=None,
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
            records, output / "processing_results.xlsx",
            include_processed_frames=True, include_raw_frames=False,
            include_final_spectrum=True,
        )
        current += 1

    if export_plots:
        if progress:
            progress(current, total, "正在导出处理后谱图……")
        export_record_plots(
            records, output / "images",
            x_lower=None if limits is None else limits[0],
            x_upper=None if limits is None else limits[1],
            y_lower=None if y_limits is None else y_limits[0],
            y_upper=None if y_limits is None else y_limits[1],
            x_high_on_left=high_left,
            figure_size=figure_size,
            x_axis_mode=x_axis_mode,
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



class SmoothingPage(QWidget):
    records_changed = Signal()
    request_next_page = Signal()

    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.records = []
        self.imported_excel_paths = []
        self._analysis_workers = []
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._loaded_session_revision = None
        self._source_mode = None
        self._result_valid = False
        self._suspend_dirty = False
        self._build_ui()
        self._connect_signals()

    def compact_layout(self):
        self.source_label.setWordWrap(True)
        self.collection_scale_factor_label.setMinimumWidth(64)
        for caption in self._export_captions:
            caption.setWordWrap(True)
            caption.setFixedWidth(136)

    def _build_ui(self):
        configure_matplotlib_chinese()
        outer = QVBoxLayout(self)
        title = QLabel("3. 光谱平滑与缩放（可选）")
        title.setStyleSheet("font-size:14.25pt;font-weight:bold;")
        note = QLabel(
            "可选。支持光谱缩放、移动平均、Savitzky–Golay 和 FFT 低通；实时预览不改变流程数据，点击“执行光谱平滑与缩放”后结果才正式生效。"
        )
        note.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(note)

        scroll = QScrollArea()
        self._scroll_area = scroll
        configure_page_scroll_area(scroll)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        source_group = QGroupBox("A. 选择数据来源")
        source_layout = QVBoxLayout(source_group)
        source_layout.setSpacing(6)
        self.refresh_button = QPushButton("载入当前流程结果")
        self.import_button = QPushButton("读取处理结果 Excel")
        theme.style_button(self.import_button, "auxiliary")
        self.clear_button = QPushButton("清空本页数据")
        set_uniform_button_width(self.refresh_button, self.import_button, self.clear_button)
        self.refresh_button.setToolTip("使用当前处理流程传入的结果。")
        self.import_button.setToolTip("读取前面任一分析阶段导出的光谱结果 Excel。")
        self.clear_button.setToolTip("清空本页已载入数据和本页生成的结果，不影响上一步数据。")
        self.source_label = QLabel("尚未载入数据")
        source_action_row = QHBoxLayout()
        source_action_row.addWidget(self.refresh_button)
        source_action_row.addWidget(self.import_button)
        source_action_row.addWidget(self.clear_button)
        source_action_row.addWidget(self.source_label, 1)
        source_layout.addLayout(source_action_row)

        self.sample_list = RecordListWidget()
        self.sample_list.setMinimumHeight(150)
        self.sample_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sample_list.setToolTip("勾选要平滑与缩放的光谱。默认全选。")
        sample_title_row = QHBoxLayout()
        sample_title_row.addWidget(QLabel("待平滑光谱："))
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.select_all_button.setToolTip("勾选全部待平滑光谱。")
        self.select_none_button.setToolTip("取消勾选全部待平滑光谱。")
        sample_title_row.addWidget(self.select_all_button)
        sample_title_row.addWidget(self.select_none_button)
        sample_title_row.addStretch(1)
        source_layout.addLayout(sample_title_row)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        source_layout.addWidget(self.experiment_type_selector)
        source_layout.addWidget(self.sample_list)
        layout.addWidget(source_group)

        setting_group = QGroupBox("B. 光谱缩放、平滑方法、参数与实时预览")
        setting_layout = QVBoxLayout(setting_group)

        method_row = QHBoxLayout()
        method_row.addWidget(QLabel("平滑方法："))
        self.method_combo = NoWheelComboBox()
        self.method_combo.addItem("移动平均", "moving_average")
        self.method_combo.addItem("Savitzky–Golay", "savitzky_golay")
        self.method_combo.addItem("FFT 低通", "fft")
        self.method_combo.setToolTip(
            "移动平均简单稳健；Savitzky–Golay 更有利于保留峰形；FFT 低通按频率成分抑制快速起伏。"
        )
        method_row.addWidget(self.method_combo)
        method_row.addSpacing(12)
        method_row.addWidget(QLabel("预览光谱："))
        self.preview_combo = NoWheelComboBox()
        self.preview_combo.setToolTip("选择一张光谱查看原始/当前输入谱与平滑结果的实时叠加预览。")
        method_row.addWidget(self.preview_combo, 1)
        setting_layout.addLayout(method_row)

        self.parameter_stack = QStackedWidget()
        self.parameter_stack.addWidget(self._build_moving_parameters())
        self.parameter_stack.addWidget(self._build_savgol_parameters())
        self.parameter_stack.addWidget(self._build_fft_parameters())
        setting_layout.addWidget(self.parameter_stack)

        scaling_row = QHBoxLayout()
        scaling_row.addWidget(QLabel("光谱缩放："))
        scaling_row.addWidget(QLabel("收集光路 OD："))
        self.collection_od_spin = NoWheelDoubleSpinBox()
        self.collection_od_spin.setRange(0.0, 10.0)
        self.collection_od_spin.setDecimals(3)
        self.collection_od_spin.setSingleStep(0.1)
        self.collection_od_spin.setValue(0.0)
        self.collection_od_spin.setSuffix(" OD")
        self.collection_od_spin.setToolTip(
            "输入收集光路中使用的光密度 OD。程序按真实强度 = 测量强度 × 10^OD "
            "恢复 counts；OD=0 时不缩放。该缩放会应用于当前输入光谱，并传递到后续流程与导出结果。"
        )
        scaling_row.addWidget(self.collection_od_spin)
        scaling_row.addWidget(QLabel("恢复因子："))
        self.collection_scale_factor_label = QLabel("1")
        self.collection_scale_factor_label.setMinimumWidth(100)
        self.collection_scale_factor_label.setText(f"{10.0 ** self.collection_od_spin.value():.6g}")
        scaling_row.addWidget(self.collection_scale_factor_label)
        self._scaling_note = QLabel("真实 counts = 测量 counts × 10^OD")
        self._scaling_note.setWordWrap(False)
        scaling_row.addStretch()
        setting_layout.addLayout(scaling_row)
        setting_layout.addWidget(self._scaling_note)

        display_row = QHBoxLayout()
        display_row.addWidget(QLabel("预览线宽："))
        self.preview_linewidth_spin = NoWheelDoubleSpinBox()
        self.preview_linewidth_spin.setRange(0.1, 8.0)
        self.preview_linewidth_spin.setDecimals(2)
        self.preview_linewidth_spin.setSingleStep(0.1)
        self.preview_linewidth_spin.setValue(1.0)
        self.preview_linewidth_spin.setToolTip(
            "改变实时预览中平滑前点线和平滑后曲线的线宽；仅影响预览显示，不影响数据和导出结果。"
        )
        display_row.addWidget(self.preview_linewidth_spin)
        display_row.addSpacing(12)
        display_row.addWidget(QLabel("数据点大小："))
        self.preview_markersize_spin = NoWheelDoubleSpinBox()
        self.preview_markersize_spin.setRange(0.5, 20.0)
        self.preview_markersize_spin.setDecimals(1)
        self.preview_markersize_spin.setSingleStep(0.5)
        self.preview_markersize_spin.setValue(3.0)
        self.preview_markersize_spin.setToolTip("仅改变实时预览中平滑前数据点的大小，不影响数据和导出结果。")
        display_row.addWidget(self.preview_markersize_spin)
        display_row.addStretch()
        setting_layout.addLayout(display_row)

        preview_note = QLabel(
            "参数调节建议：先以较弱平滑为起点，逐步增加平滑强度，并观察窄峰是否被明显削弱、展宽或位移。"
            "实时预览仅用于观察，不会改写当前分析数据。"
        )
        preview_note.setWordWrap(True)
        preview_note.setStyleSheet("color:#555555;")
        setting_layout.addWidget(preview_note)

        self.preview_widget = SpectrumPreviewWidget()
        self.preview_widget.set_scroll_area(self._scroll_area)
        setting_layout.addWidget(self.preview_widget)

        self.process_button = QPushButton("执行光谱平滑与缩放")
        self.process_button.setToolTip("先按收集光路 OD 恢复真实 counts，再使用当前方法和参数平滑 A 区域中勾选的光谱。")
        style_primary_action_button(self.process_button)
        add_output_action_row(setting_layout, [self.process_button])
        layout.addWidget(setting_group)

        output_group = QGroupBox("C. 输出与后续步骤")
        output_layout = create_export_settings_layout(output_group)
        self.plot_range = PlotRangeWidget(include_y_range=True)
        range_row = add_labeled_widget_row(output_layout, "导出图坐标范围：", self.plot_range)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        size_row = add_labeled_widget_row(output_layout, "导出图片尺寸 / 长宽比：", self.export_image_size)
        self._export_captions = tuple(row.layout().itemAt(0).widget() for row in (range_row, size_row))
        self.export_processed_check = QCheckBox("处理结果 Excel")
        self.export_processed_check.setChecked(True)
        self.export_processed_check.setToolTip(
            "导出 processing_results.xlsx，保存本阶段处理结果，并以平滑后的 Final Intensity 作为后续主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip("在 images 子文件夹导出本阶段平滑后的谱图。")
        self.auto_export_check = QCheckBox("优先使用输入文件所在目录")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后点击“导出本步骤结果”优先使用输入 Excel 原目录；若来源不唯一会提示选择。未勾选时始终手动选择位置。"
        )
        add_export_option_rows(
            output_layout,
            [self.export_processed_check, self.export_plot_check],
            location_checkbox=self.auto_export_check,
        )
        self.export_button = QPushButton("导出本步骤结果")
        self.export_button.setEnabled(False)
        style_workflow_export_button(self.export_button)
        self.export_button.setToolTip("按上方勾选内容导出已完成光谱缩放与平滑的结果。")
        self.skip_button = QPushButton()
        set_skip_button_state(self.skip_button, "光谱平滑与缩放", processed=False, next_name="参考样品归一化")
        self.next_button = QPushButton("继续参考样品归一化")
        self.next_button.setEnabled(False)
        style_workflow_continue_button(self.next_button)
        self.next_button.setToolTip("把已完成光谱缩放与平滑的结果传递到下一阶段。")
        self.result_state_label = QLabel()
        self.result_state_label.setWordWrap(True)
        show_feedback(self.result_state_label, "idle", "尚未执行")
        output_layout.addWidget(self.result_state_label)
        add_workflow_action_row(
            output_layout,
            [self.export_button, self.skip_button, self.next_button],
        )
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        layout.addWidget(self.log_panel)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _build_moving_parameters(self):
        widget = QWidget()
        grid = QGridLayout(widget)
        grid.setContentsMargins(0, 4, 0, 4)
        self.moving_window_spin = NoWheelSpinBox()
        self.moving_window_spin.setRange(1, 1001)
        self.moving_window_spin.setSingleStep(2)
        self.moving_window_spin.setValue(5)
        self.moving_window_spin.setSuffix(" 点")
        self.moving_window_spin.setToolTip(
            "移动平均窗口包含的数据点数。窗口越大，平滑越强，但窄峰越容易被削弱和展宽。"
            "偶数值在计算时会自动按相邻奇数窗口处理。"
        )
        grid.addWidget(QLabel("窗口点数："), 0, 0)
        grid.addWidget(self.moving_window_spin, 0, 1)
        grid.addWidget(QLabel("较小窗口保留细节；较大窗口更强地抑制高频噪声。"), 0, 2)
        grid.setColumnStretch(2, 1)
        return widget

    def _build_savgol_parameters(self):
        widget = QWidget()
        grid = QGridLayout(widget)
        grid.setContentsMargins(0, 4, 0, 4)
        self.sg_window_spin = NoWheelSpinBox()
        self.sg_window_spin.setRange(3, 1001)
        self.sg_window_spin.setSingleStep(2)
        self.sg_window_spin.setValue(11)
        self.sg_window_spin.setSuffix(" 点")
        self.sg_window_spin.setToolTip(
            "局部拟合窗口点数。增大窗口会增强平滑，但过大可能改变窄峰宽度和峰高。"
            "通常使用奇数；偶数值会按相邻奇数窗口处理。"
        )
        self.sg_poly_spin = NoWheelSpinBox()
        self.sg_poly_spin.setRange(0, 12)
        self.sg_poly_spin.setValue(3)
        self.sg_poly_spin.setToolTip(
            "局部多项式阶数，必须小于窗口点数。阶数较高可保留更多峰形细节，但也会保留更多噪声并增加过拟合风险。"
        )
        grid.addWidget(QLabel("窗口点数："), 0, 0)
        grid.addWidget(self.sg_window_spin, 0, 1)
        grid.addWidget(QLabel("多项式阶数："), 0, 2)
        grid.addWidget(self.sg_poly_spin, 0, 3)
        grid.addWidget(QLabel("常用起点：窗口 11 点、3 阶；再根据实际峰宽调整。"), 0, 4)
        grid.setColumnStretch(4, 1)
        return widget

    def _build_fft_parameters(self):
        widget = QWidget()
        grid = QGridLayout(widget)
        grid.setContentsMargins(0, 4, 0, 4)
        self.fft_cutoff_spin = NoWheelDoubleSpinBox()
        self.fft_cutoff_spin.setRange(0.1, 100.0)
        self.fft_cutoff_spin.setDecimals(1)
        self.fft_cutoff_spin.setSingleStep(1.0)
        self.fft_cutoff_spin.setValue(10.0)
        self.fft_cutoff_spin.setSuffix(" %")
        self.fft_cutoff_spin.setToolTip(
            "相对于 Nyquist 频率保留的低频范围。数值越小，平滑越强；数值越大，保留的快速细节和噪声越多。"
        )
        self.fft_transition_spin = NoWheelDoubleSpinBox()
        self.fft_transition_spin.setRange(0.0, 100.0)
        self.fft_transition_spin.setDecimals(1)
        self.fft_transition_spin.setSingleStep(1.0)
        self.fft_transition_spin.setValue(5.0)
        self.fft_transition_spin.setSuffix(" %")
        self.fft_transition_spin.setToolTip(
            "截止频率之后的余弦过渡带宽。较宽过渡通常可减轻硬截断导致的振铃，但滤波边界会更柔和。"
        )
        grid.addWidget(QLabel("保留低频比例："), 0, 0)
        grid.addWidget(self.fft_cutoff_spin, 0, 1)
        grid.addWidget(QLabel("过渡宽度："), 0, 2)
        grid.addWidget(self.fft_transition_spin, 0, 3)
        grid.addWidget(QLabel("降低“保留低频比例”会明显增强 FFT 平滑。"), 0, 4)
        grid.setColumnStretch(4, 1)
        return widget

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
        self.method_combo.currentIndexChanged.connect(self._on_method_changed)
        self.sample_list.itemChanged.connect(
            lambda _item: self.experiment_type_selector.reset_filter()
        )
        self.sample_list.itemChanged.connect(self._mark_result_dirty)
        self.method_combo.currentIndexChanged.connect(self._mark_result_dirty)
        self.moving_window_spin.valueChanged.connect(self._mark_result_dirty)
        self.sg_window_spin.valueChanged.connect(self._mark_result_dirty)
        self.sg_poly_spin.valueChanged.connect(self._mark_result_dirty)
        self.fft_cutoff_spin.valueChanged.connect(self._mark_result_dirty)
        self.fft_transition_spin.valueChanged.connect(self._mark_result_dirty)
        self.preview_combo.currentIndexChanged.connect(self._schedule_preview)
        self.moving_window_spin.valueChanged.connect(self._schedule_preview)
        self.sg_window_spin.valueChanged.connect(self._schedule_preview)
        self.sg_poly_spin.valueChanged.connect(self._schedule_preview)
        self.fft_cutoff_spin.valueChanged.connect(self._schedule_preview)
        self.fft_transition_spin.valueChanged.connect(self._schedule_preview)
        self.collection_od_spin.valueChanged.connect(self._on_collection_od_changed)
        self.preview_linewidth_spin.valueChanged.connect(self._schedule_preview)
        self.preview_markersize_spin.valueChanged.connect(self._schedule_preview)
        self._preview_timer.timeout.connect(self._update_preview)
        self.preview_widget.bind_plot_range(self.plot_range, self._schedule_preview)
        self.process_button.clicked.connect(self._process)
        self.export_button.clicked.connect(self._export)
        self.skip_button.clicked.connect(self._skip)
        from .project_export_actions import confirm_step
        self.next_button.clicked.connect(lambda _checked=False: confirm_step(self) and self.request_next_page.emit())

    def _on_method_changed(self, index):
        self.parameter_stack.setCurrentIndex(max(0, int(index)))
        self._schedule_preview()

    def _schedule_preview(self, *_args):
        self._preview_timer.start()

    def _input_records(self):
        return [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]

    def _set_result_valid(self, valid, *, feedback=True):
        self._result_valid = bool(valid)
        self.export_button.setEnabled(self._result_valid)
        self.next_button.setEnabled(self._result_valid)
        set_skip_button_state(
            self.skip_button, "光谱平滑与缩放", processed=self._result_valid, next_name="参考样品归一化"
        )
        if feedback and hasattr(self, "result_state_label"):
            show_feedback(self.result_state_label, "success" if self._result_valid else "idle",
                          "已完成" if self._result_valid else "尚未执行")

    def _mark_result_dirty(self, *_args):
        if self._suspend_dirty:
            return
        if not self._result_valid:
            if self.result_state_label.property("caipuStepState") in {"error", "preview"}:
                show_feedback(self.result_state_label, "idle", "尚未执行")
            return
        records = self._input_records()
        input_stage = records_stage(
            records, default=str(self.session.settings.get("current_stage", "") or "")
        )
        self.session.invalidate_from_stage("smoothed", records, input_stage=input_stage)
        self._set_result_valid(False)
        show_feedback(self.result_state_label, "attention", "输入或参数已变更 · 待重新执行")
        self.records_changed.emit()
        self.log_panel.append("平滑方法、参数或待处理光谱已修改，平滑结果已重置，请重新执行。")

    def invalidate_upstream_session_data(self):
        """当前流程更新时重置本页流程输入，使页面与最新结果保持一致。"""
        if self._source_mode != "session":
            return
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._set_result_valid(False)
        self._refresh_views()
        self.source_label.setText("上游流程已变化，请重新载入当前流程结果")
        self.log_panel.append("当前流程结果已更新，本页已清除先前载入的流程数据，请重新载入最新结果。")

    def refresh_from_session(self):
        if not session_stage_is_ready(
            self,
            self.session,
            step_name="光谱平滑与缩放",
            minimum_stage="time_normalized",
            output_stage="smoothed",
            input_hint="在本页读取适合作为输入的处理结果 Excel。",
        ):
            return
        current_revision = session_revision(self.session)
        if self.records and self._loaded_session_revision == current_revision:
            self.log_panel.append("当前流程结果已经载入，本页保持现有数据。")
            return
        if not confirm_replace_loaded_data(self, self.records, self.imported_excel_paths, "当前分析结果"):
            return
        records = [
            record for record in self.session.current_records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        accepted, rejected = ((records, []) if explicit_project_input(self)
                              else split_records_before_stage(records, "smoothed"))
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
        paths, _ = get_open_file_names(
            self, "读取处理结果 Excel", "", "Excel files (*.xlsx *.xlsm)"
        )
        if not paths:
            return
        proceed, replace_existing = confirm_switch_to_excel_mode(
            self, self.records, self.imported_excel_paths
        )
        if not proceed:
            return
        new_paths, duplicates = filter_new_import_paths(paths, self.imported_excel_paths)
        if duplicates:
            QMessageBox.information(
                self, "已跳过重复 Excel",
                f"有 {len(duplicates)} 个 Excel 已经在本页读取过，本次不会重复追加。",
            )
        if not new_paths:
            return
        paths = [str(path) for path in new_paths]

        def on_result(result):
            loaded, errors = result
            valid = [record for record in loaded if record.is_valid and record.spectrum_for_stage() is not None]
            accepted, rejected = split_records_before_stage(valid, "smoothed")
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
            self.log_panel.append(
                f"Excel 导入完成，新增 {len(accepted)} 张可用谱，当前 {len(self.records)} 张。"
            )
            if rejected:
                QMessageBox.warning(
                    self, "已阻止重复平滑输入",
                    f"所选 Excel 中有 {len(rejected)} 张光谱已经处于“平滑”或更后阶段，已自动跳过。",
                )
            if errors:
                QMessageBox.warning(self, "部分 Excel 读取失败", "\n".join(errors[:12]))

        start_analysis_task(
            self,
            _load_smoothing_excels,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "Excel 读取失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid, feedback=False),
            progress_bar=self.progress,
            busy_widgets=(self.import_button, self.refresh_button, self.clear_button, self.process_button, self.export_button, self.next_button, self.skip_button),
        )

    def _clear(self):
        if not confirm_clear_loaded_data(self, bool(self.records or self.imported_excel_paths or self._result_valid), "第三阶段当前数据、平滑设置对应结果和未导出结果"):
            return
        # 清空已生成结果时同步重置 AnalysisSession，使界面状态与流程状态一致。
        if self._result_valid:
            input_records = self._input_records()
            input_stage = records_stage(
                input_records,
                default=str(self.session.settings.get("current_stage", "") or ""),
            )
            self.session.invalidate_from_stage(
                "smoothed", input_records, input_stage=input_stage
            )
            self.records_changed.emit()
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._set_result_valid(False)
        self._refresh_views()
        self.log_panel.append("已清空第三阶段数据。")

    def _refresh_views(self):
        self._suspend_dirty = True
        self.sample_list.set_records(self.records, checkable=True)
        self.experiment_type_selector.set_records(self.records)
        self.preview_combo.clear()
        for record in self.records:
            self.preview_combo.addItem(record.display_name, record)
        self.source_label.setText(
            workflow_source_text(
                self.records, self._source_mode, input_stage=str(self.session.settings.get("current_stage", "") or "")
            )
        )
        self._suspend_dirty = False
        self._schedule_preview()

    def _set_checked_experiment_types(self, type_numbers):
        self.sample_list.set_checked_experiment_types(type_numbers)
        self._mark_result_dirty()

    def _collection_scale_factor(self):
        od = float(self.collection_od_spin.value())
        return 10.0 ** od

    def _on_collection_od_changed(self, *_args):
        factor = self._collection_scale_factor()
        self.collection_scale_factor_label.setText(f"{factor:.6g}")
        self._mark_result_dirty()
        self._schedule_preview()

    def _current_settings(self):
        method = str(self.method_combo.currentData())
        if method == "moving_average":
            return method, {"window": int(self.moving_window_spin.value())}
        if method == "savitzky_golay":
            return method, {
                "window": int(self.sg_window_spin.value()),
                "polyorder": int(self.sg_poly_spin.value()),
            }
        return method, {
            "cutoff_percent": float(self.fft_cutoff_spin.value()),
            "transition_percent": float(self.fft_transition_spin.value()),
        }

    def _settings_payload(self):
        method, parameters = self._current_settings()
        return {
            "stage": "smoothing",
            "method": method,
            "method_label": _METHOD_LABELS.get(method, method),
            "parameters": parameters,
            "collection_path_od": float(self.collection_od_spin.value()),
        }

    def show_saved_project_results(self, records):
        self._saved_preview_records = tuple(records)
        self.records = list(records)
        self._refresh_views()
        self._schedule_preview()

    def _update_preview(self):
        record = self.preview_combo.currentData()
        if self._result_valid and show_saved_record(self, record):
            return
        axis_mode, high_left = self.preview_widget.axis_display()
        if record is None:
            self.preview_widget.clear("载入数据后可实时预览。")
            return
        values = record.spectrum_for_stage()
        if values is None:
            self.preview_widget.clear("当前光谱没有可用于预览的数据。")
            return
        try:
            method, parameters = self._current_settings()
            settings = effective_preview_parameters(self, "smoothed", record, {
                "method": method, "smoothing": parameters, "optical_density": self.collection_od_spin.value(),
            })
            method, parameters = settings["method"], settings["smoothing"]
            optical_density = settings["optical_density"]
            scale_factor = 10.0 ** float(optical_density)
            scaled_values = np.asarray(values, dtype=float) * scale_factor
            smoothed, used = smooth_spectrum(scaled_values, method, **parameters)
            x = np.asarray(
                spectrum_display_axis(
                    record,
                    axis_mode,
                    float(self.config_manager.get("nir_wavelength_nm", 800.0)),
                ),
                dtype=float,
            )
        except Exception as exc:
            self.preview_widget.clear(f"当前参数无效：{exc}")
            return

        record_key = (
            str(record.source_path),
            record.display_name,
            axis_mode,
            high_left,
            self._loaded_session_revision,
            str(record.metadata.get("processing_stage", "")),
        )
        label = _METHOD_LABELS.get(method, method)
        details = ", ".join(
            f"{key}={value:g}" if isinstance(value, (int, float)) else f"{key}={value}"
            for key, value in used.items() if key != "method"
        )
        self.preview_widget.set_plot_data(
            x,
            [
                {
                    "y": scaled_values,
                    "linestyle": ":",
                    "marker": ".",
                    "markersize": float(self.preview_markersize_spin.value()),
                    "markevery": 1,
                    "linewidth": float(self.preview_linewidth_spin.value()),
                    "alpha": 0.78,
                    "label": "平滑前（点线）",
                },
                {
                    "y": smoothed,
                    "linewidth": float(self.preview_linewidth_spin.value()),
                    "label": "平滑后",
                },
            ],
            xlabel=(
                "SFG Wavelength / nm"
                if axis_mode == "wavelength_nm"
                else r"IR Wavenumber / cm$^{-1}$"
            ),
            ylabel="Intensity",
            status=(
                f"实时预览：{record.display_name}；OD={optical_density:g}，"
                f"缩放因子={scale_factor:.6g}；{label}；{details}。"
                "预览范围只影响图像显示，不改变传递给后续页面的完整光谱数据。"
            ),
            data_key=record_key,
        )
        show_preview(self.result_state_label)

    def _process(self):
        if not can_start_project_step(self):
            return
        records = self.sample_list.checked_records()
        if not records:
            QMessageBox.warning(self, "未选择光谱", "请至少勾选一张需要平滑的光谱。")
            return
        method, parameters = self._current_settings()
        optical_density = float(self.collection_od_spin.value())
        if not np.isfinite(optical_density) or optical_density < 0:
            QMessageBox.warning(self, "OD 参数无效", "收集光路 OD 必须是大于或等于 0 的有限数值。")
            return
        # 后台任务启动前完成参数验证，使输入错误直接在主线程反馈。
        try:
            smooth_spectrum(np.asarray([0.0, 1.0, 0.0, 1.0, 0.0]), method, **parameters)
        except Exception as exc:
            QMessageBox.warning(self, "平滑与缩放参数无效", str(exc))
            return

        start_revision = session_revision(self.session)

        def on_result(output):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "光谱平滑与缩放"
            ):
                return
            if not accept_project_batch(self, output):
                return
            output = result_payload(output)
            if self._source_mode == "excel":
                self.session.clear_pipeline_history()
            self.session.set_stage("smoothed", output)
            self.records_changed.emit()
            self._set_result_valid(bool(output))
            self.log_panel.append(
                f"光谱平滑与缩放完成：{len(output)} 张谱；方法 {_METHOD_LABELS.get(method, method)}。"
            )
            QMessageBox.information(self, "光谱平滑与缩放完成", f"已生成 {len(output)} 张结果谱。")

        start_step_task(
            self,
            *project_call(self, "smoothed", _smooth_records_task,
                list(records),
                method,
                dict(parameters),
                optical_density,
            ),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "光谱平滑与缩放失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid, feedback=False),
            progress_bar=self.progress,
            busy_widgets=(
                self.process_button, self.import_button, self.refresh_button, self.clear_button,
                self.sample_list, self.select_all_button, self.select_none_button,
                self.method_combo, self.moving_window_spin, self.sg_window_spin, self.sg_poly_spin,
                self.fft_cutoff_spin, self.fft_transition_spin, self.collection_od_spin,
                self.export_button, self.next_button, self.skip_button,
            ),
        )

    def _skip(self):
        had_result = bool(self._result_valid)
        records = [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        if records and self._result_valid:
            if not ask_yes_no(
                self,
                "确认跳过光谱平滑与缩放",
                "本次会话已经生成光谱平滑与缩放结果。\n"
                "点击“是”将改用平滑前的当前页面数据进入参考样品归一化；"
                "如需使用已平滑结果，请点击“继续参考样品归一化”。",
            ):
                return
        if records:
            if not project_skip(self, "smoothed", records, records_stage(records)):
                return
            if self._source_mode == "excel" and not had_result:
                self.session.clear_pipeline_history()
            pass_through_stage = records_stage(
                records,
                default=str(self.session.settings.get("current_stage", "") or ""),
            )
            if had_result:
                self.session.invalidate_from_stage("smoothed", records, input_stage=pass_through_stage)
            else:
                self.session.set_current_records(records, stage=pass_through_stage)
        self._set_result_valid(False)
        self.records_changed.emit()
        self.request_next_page.emit()

    def _plot_limits(self, record):
        lower, upper, unit, output_high_left = self.plot_range.values()
        # 正式导出统一读取“输出与后续步骤”区域中的横坐标类型和范围设置。
        axis_mode = str(unit or "ir_wavenumber_cm")
        high_left = bool(axis_mode == "ir_wavenumber_cm" and output_high_left)
        if lower is None:
            return None, high_left, axis_mode
        nir = float(
            record.metadata.get("nir_wavelength_nm")
            or self.config_manager.get("nir_wavelength_nm", 800.0)
        )
        if axis_mode == "wavelength_nm":
            # 手动范围本身已经使用输出区域显示的 SFG 波长单位。
            return (min(float(lower), float(upper)), max(float(lower), float(upper))), False, axis_mode
        ir_limits = display_range_to_ir_range(lower, upper, axis_mode, nir)
        return (min(ir_limits), max(ir_limits)), high_left, axis_mode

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
            dialog_title="选择光谱平滑与缩放导出位置",
            source_description="当前光谱平滑与缩放输入数据",
        )

    def _export(self):
        records = list(self.session.smoothed_records)
        if not records:
            QMessageBox.warning(self, "没有结果", "请先执行光谱平滑与缩放。")
            return None
        if not self.export_processed_check.isChecked() and not self.export_plot_check.isChecked() and not has_extra_output(self):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选“处理结果 Excel”或“处理后谱图”。")
            return None
        limits, high_left, axis_mode = self._plot_limits(records[0])
        y_limits = self.plot_range.y_values()
        if self.export_plot_check.isChecked() and (
            y_limits is None or y_limits[0] >= y_limits[1]
        ):
            QMessageBox.warning(self, "纵坐标范围错误", "请保证导出图 Y 下限小于 Y 上限。")
            return None

        if getattr(self.session, "project_processing", None) is not None:
            parent = pick_export_parent(self)
            if parent is None:
                return None
        elif self.auto_export_check.isChecked():
            parent = self._automatic_export_parent_or_prompt(records)
            if parent is None:
                return None
        else:
            folder = get_existing_directory(
                self,
                "选择光谱平滑与缩放导出位置",
                str(self._default_output_parent(records)),
            )
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "smoothed")
        settings = self._settings_payload()
        settings["export_image_size_inches"] = self.export_image_size.value()
        settings["export_x_axis"] = axis_mode
        settings["export_high_wavenumber_on_left"] = bool(high_left)
        settings["export_y_limits"] = y_limits
        settings["records"] = [
            {
                "display_name": record.display_name,
                "smoothing_method": record.metadata.get("smoothing_method", ""),
                "smoothing_parameters": record.metadata.get("smoothing_parameters", {}),
                "collection_path_od": record.metadata.get("collection_path_od", 0.0),
                "collection_path_scale_factor": record.metadata.get("collection_path_scale_factor", 1.0),
            }
            for record in records
        ]

        def on_result(result_path):
            self.log_panel.append(f"光谱平滑与缩放结果已输出：{result_path}")
            QMessageBox.information(self, "输出完成", str(result_path))

        start_step_task(
            self,
            *project_export_call(self, "smoothed", _export_smoothing_task,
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
            ),
            on_result=on_result,
            on_error=lambda message: export_failed(self, message),
            exporting=True,
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.process_button),
        )
        return output
