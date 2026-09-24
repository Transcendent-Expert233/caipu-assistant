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
from matplotlib.figure import Figure
from matplotlib.colors import to_hex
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
    QStackedWidget,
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
    distinct_parent_directories,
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


class SmoothingPreviewToolbar(NavigationToolbar):
    """预览工具栏：Home 恢复当前光谱的完整视图。"""

    def __init__(self, canvas, parent, reset_callback):
        self._reset_callback = reset_callback
        super().__init__(canvas, parent)
        note = (
            "预览图工具栏中的曲线颜色会应用到导出图片；"
            "线宽、线型、数据点、坐标范围、字体、网格和标题使用本页的标准导出设置。"
        )
        self.setToolTip(note)
        for action in self.actions():
            description = f"{action.text()} {action.toolTip()}".lower()
            if "customize" in description or ("axis" in description and "curve" in description):
                action.setToolTip(note + " 当前页导出使用“平滑预览”曲线的颜色。")
                action.setStatusTip(action.toolTip())

    def home(self, *args):
        if callable(self._reset_callback):
            self._reset_callback()
            return
        super().home(*args)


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


def _smooth_records_task(records, method, parameters, progress=None):
    output = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        if progress:
            progress(index - 1, total, f"正在平滑：{record.display_name}")
        values = record.spectrum_for_stage()
        smoothed, used = smooth_spectrum(values, method, **parameters)
        metadata = {
            "smoothing_method": used.get("method", method),
            "smoothing_parameters": dict(used),
        }
        output.append(record.copy_with_spectrum(smoothed, "smoothed", metadata))
    if progress:
        progress(total, total, "光谱平滑完成")
    return output


def _export_smoothing_task(
    records, output, limits, high_left, settings,
    export_processed_excel=True, export_plots=True, figure_size=None,
    x_axis_mode="ir_wavenumber_cm", line_color=None, progress=None,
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
        self._preview_record_key = None
        self._preview_full_limits = None
        # 保存用户在预览图工具栏中调整的曲线颜色；其他预览样式不参与正式导出。
        self._preview_color_overrides = {}
        self._preview_default_colors = {
            "平滑前（点线）": to_hex("C0"),
            "平滑预览": to_hex("C1"),
        }
        self._loaded_session_revision = None
        self._source_mode = None
        self._result_valid = False
        self._suspend_dirty = False
        self._build_ui()
        self._connect_signals()
        self._update_preview_axis_controls()
        # 预览横坐标类型/方向与输出自动同步；完整范围勾选状态独立保持默认值。
        self._sync_output_axis_from_preview()

    @staticmethod
    def _style_group(group):
        group.setStyleSheet(
            "QGroupBox{font-size:12pt;font-weight:bold;}"
            "QGroupBox *{font-size:9.75pt;font-weight:normal;}"
        )

    def _build_ui(self):
        configure_matplotlib_chinese()
        outer = QVBoxLayout(self)
        title = QLabel("3. 光谱平滑（可选）")
        title.setStyleSheet("font-size:14.25pt;font-weight:bold;")
        note = QLabel(
            "可选。支持移动平均、Savitzky–Golay 和 FFT 低通；实时预览不改变流程数据，点击“执行光谱平滑”后结果才正式生效。"
        )
        note.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(note)

        scroll = QScrollArea()
        self._scroll_area = scroll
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
        self.refresh_button.setToolTip("载入当前处理流程正在向后传递的数据。")
        self.import_button.setToolTip("读取前面任一分析阶段导出的结果 Excel。读取在后台执行。")
        self.clear_button.setToolTip("清空本页已载入数据和本页生成的结果，不影响上一步数据。")
        self.source_label = QLabel("尚未载入数据")
        source_layout.addWidget(self.refresh_button, 0, 0)
        source_layout.addWidget(self.import_button, 0, 1)
        source_layout.addWidget(self.clear_button, 0, 2)
        source_layout.addWidget(self.source_label, 0, 3)

        self.sample_list = RecordListWidget()
        self.sample_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sample_list.setToolTip("勾选需要真正执行光谱平滑的光谱。默认全部勾选；可逐项取消。")
        sample_title_row = QHBoxLayout()
        sample_title_row.addWidget(QLabel("待平滑光谱："))
        sample_title_row.addStretch()
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.select_all_button.setToolTip("勾选全部待平滑光谱。")
        self.select_none_button.setToolTip("取消勾选全部待平滑光谱。")
        sample_title_row.addWidget(self.select_all_button)
        sample_title_row.addWidget(self.select_none_button)
        source_layout.addLayout(sample_title_row, 1, 0, 1, 4)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        source_layout.addWidget(self.experiment_type_selector, 2, 0, 1, 4)
        source_layout.addWidget(self.sample_list, 3, 0, 1, 4)
        source_layout.setRowMinimumHeight(3, 150)
        layout.addWidget(source_group)

        setting_group = QGroupBox("B. 平滑方法、参数与实时预览")
        self._style_group(setting_group)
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
        method_row.addSpacing(12)
        method_row.addWidget(QLabel("预览横坐标："))
        self.preview_axis_combo = NoWheelComboBox()
        self.preview_axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.preview_axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.preview_axis_combo.setToolTip("选择实时预览使用红外波数或 SFG 波长作为横坐标；默认红外波数。")
        method_row.addWidget(self.preview_axis_combo)
        self.preview_high_left_check = QCheckBox("高波数在左侧")
        self.preview_high_left_check.setChecked(False)
        self.preview_high_left_check.setToolTip(
            "仅在红外波数横坐标下生效。预览中的横坐标类型和方向会自动同步到正式导出区域，"
            "但不会改变‘使用文件完整横坐标范围’的勾选状态。"
        )
        method_row.addWidget(self.preview_high_left_check)
        self.load_settings_button = QPushButton("加载平滑设置")
        self.save_settings_button = QPushButton("导出平滑设置")
        self.load_settings_button.setToolTip("读取已保存的平滑方法和参数 JSON，并立即更新实时预览。")
        self.save_settings_button.setToolTip("仅导出当前平滑方法和参数为 JSON，不执行光谱处理。")
        method_row.addWidget(self.load_settings_button)
        method_row.addWidget(self.save_settings_button)
        setting_layout.addLayout(method_row)

        self.parameter_stack = QStackedWidget()
        self.parameter_stack.addWidget(self._build_moving_parameters())
        self.parameter_stack.addWidget(self._build_savgol_parameters())
        self.parameter_stack.addWidget(self._build_fft_parameters())
        setting_layout.addWidget(self.parameter_stack)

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
        display_row.addSpacing(12)
        display_row.addWidget(QLabel("实时绘图宽高比："))
        self.preview_aspect_spin = NoWheelDoubleSpinBox()
        self.preview_aspect_spin.setRange(0.7, 4.0)
        self.preview_aspect_spin.setDecimals(3)
        self.preview_aspect_spin.setSingleStep(0.1)
        self.preview_aspect_spin.setValue(10.0 / 4.4)
        self.preview_aspect_spin.setToolTip(
            "调整实时预览画布的宽/高比例。较小的比例会让图更高、峰形视觉上更窄；"
            "较大的比例会让图更扁更宽。只影响实时预览，不改变数据和导出图片。"
        )
        display_row.addWidget(self.preview_aspect_spin)
        display_row.addStretch()
        setting_layout.addLayout(display_row)

        preview_note = QLabel(
            "参数调节建议：先以较弱平滑为起点，逐步增加平滑强度，并观察窄峰是否被明显削弱、展宽或位移。"
            "实时预览仅用于观察，不会改写当前分析数据。"
        )
        preview_note.setWordWrap(True)
        preview_note.setStyleSheet("color:#555555;")
        setting_layout.addWidget(preview_note)

        self.preview_status = QLabel("载入数据后可实时预览。")
        self.preview_status.setWordWrap(True)
        self.preview_status.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:6px;}"
        )
        setting_layout.addWidget(self.preview_status)

        self.preview_figure = Figure(figsize=(10, 4.4), dpi=100)
        self.preview_canvas = FigureCanvas(self.preview_figure)
        # 预览 Canvas 使用受控的固定像素尺寸，Figure 渲染缓冲区同步跟随
        # Canvas 的实际宽高。宽屏窗口保持紧凑预览，滚动重绘时沿用同一缓冲尺寸。
        self.preview_canvas.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.preview_canvas.setAutoFillBackground(True)
        self.preview_toolbar = SmoothingPreviewToolbar(
            self.preview_canvas, self, self._reset_preview_view
        )
        self.preview_toolbar.setToolTip(
            "可使用放大、平移和复位工具局部观察平滑前后的细节。"
            "工具栏中的曲线颜色调整会应用到导出谱图，其余绘图样式采用本页的标准导出设置。"
        )
        self.preview_canvas.setMinimumHeight(280)
        self._update_preview_aspect()
        setting_layout.addWidget(self.preview_toolbar)
        setting_layout.addWidget(
            self.preview_canvas, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )

        process_row = QHBoxLayout()
        process_row.addStretch()
        self.process_button = QPushButton("执行光谱平滑")
        self.process_button.setToolTip("使用当前方法和参数，对 A 区域中勾选的全部光谱执行平滑。")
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
        output_layout.addWidget(self.plot_range, 0, 1, 1, 4)
        output_layout.addWidget(QLabel("导出图片尺寸 / 长宽比："), 1, 0)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        output_layout.addWidget(self.export_image_size, 1, 1, 1, 4)
        output_layout.addWidget(QLabel("导出内容："), 2, 0)
        self.export_processed_check = QCheckBox("处理结果Excel")
        self.export_processed_check.setChecked(True)
        self.export_processed_check.setToolTip(
            "导出 processing_results.xlsx，保存本阶段处理结果，并以平滑后的 Final Intensity 作为后续主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip("在 images 子文件夹导出本阶段平滑后的谱图。")
        self.auto_export_check = QCheckBox("在原目录导出当前结果")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后点击“导出”优先使用输入 Excel 原目录；若来源不唯一会提示选择。未勾选时始终手动选择位置。"
        )
        output_layout.addWidget(self.export_processed_check, 2, 1)
        output_layout.addWidget(self.export_plot_check, 2, 2)
        output_layout.addWidget(self.auto_export_check, 2, 3, 1, 2)
        self.export_button = QPushButton("导出")
        self.export_button.setEnabled(False)
        style_export_button(self.export_button)
        self.export_button.setToolTip("按上方勾选内容导出已执行的光谱平滑结果。")
        self.skip_button = QPushButton()
        set_skip_button_state(self.skip_button, "光谱平滑", processed=False, next_name="参考样品归一化")
        self.next_button = QPushButton("继续参考样品归一化")
        self.next_button.setEnabled(False)
        self.next_button.setToolTip("把已完成平滑的结果传递到下一阶段。")
        self.result_state_label = QLabel("当前结果：尚未执行光谱平滑")
        self.result_state_label.setStyleSheet("color:#555555;")
        output_layout.addWidget(self.result_state_label, 3, 0, 1, 5)
        action = QHBoxLayout()
        action.addStretch()
        action.addWidget(self.export_button)
        action.addWidget(self.skip_button)
        action.addWidget(self.next_button)
        output_layout.addLayout(action, 4, 0, 1, 5)
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        self.log_panel.setMinimumHeight(160)
        layout.addWidget(self.log_panel)

        scroll.setWidget(content)
        # 滚动只请求现有 Canvas 重绘；光谱计算与滚动事件保持解耦。
        scroll.verticalScrollBar().valueChanged.connect(self._repaint_preview_after_scroll)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._update_preview_aspect)

    def _update_preview_aspect(self, *_args):
        """按用户指定的宽高比调整实时预览画布。

        最大预览宽度为 1000 px；窄窗口按可用宽度等比例缩小。Figure 渲染
        缓冲区始终同步 Canvas 的真实像素宽高，数据坐标范围保持独立。
        """
        if not hasattr(self, "preview_canvas") or not hasattr(self, "preview_aspect_spin"):
            return
        ratio = max(0.7, float(self.preview_aspect_spin.value()))
        viewport_width = 0
        if hasattr(self, "_scroll_area") and self._scroll_area is not None:
            try:
                viewport_width = int(self._scroll_area.viewport().width())
            except Exception:
                viewport_width = 0

        available_width = max(560, viewport_width - 70 if viewport_width > 0 else int(self.width()) - 90)
        # 宽屏时保持原先约 1000 px 的预览宽度；只有窗口本身更窄时才缩小。
        canvas_width = max(560, min(1000, available_width))
        height = int(round(canvas_width / ratio))
        height = max(280, min(900, height))

        self.preview_canvas.setFixedSize(canvas_width, height)
        self.preview_canvas.updateGeometry()
        # 等布局真正应用 Canvas 尺寸后，再同步 Figure 的像素缓冲区。
        QTimer.singleShot(0, self._sync_preview_figure_to_canvas)

    def _sync_preview_figure_to_canvas(self):
        """让 Matplotlib Figure 缓冲区与 Qt Canvas 当前像素尺寸严格一致。"""
        if not hasattr(self, "preview_canvas"):
            return
        width = max(1, int(self.preview_canvas.width()))
        height = max(1, int(self.preview_canvas.height()))
        dpi = float(self.preview_figure.get_dpi() or 100.0)
        target = (width / dpi, height / dpi)
        current = tuple(float(v) for v in self.preview_figure.get_size_inches())
        if abs(current[0] - target[0]) > 1e-6 or abs(current[1] - target[1]) > 1e-6:
            self.preview_figure.set_size_inches(*target, forward=False)
        self.preview_canvas.draw_idle()
        self.preview_canvas.update()

    def _repaint_preview_after_scroll(self, *_args):
        """滚动时请求重绘现有 Canvas 缓冲区。"""
        if hasattr(self, "preview_canvas"):
            self.preview_canvas.update()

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
        self.preview_axis_combo.currentIndexChanged.connect(self._on_preview_axis_changed)
        self.preview_high_left_check.toggled.connect(self._on_preview_high_left_changed)
        self.moving_window_spin.valueChanged.connect(self._schedule_preview)
        self.sg_window_spin.valueChanged.connect(self._schedule_preview)
        self.sg_poly_spin.valueChanged.connect(self._schedule_preview)
        self.fft_cutoff_spin.valueChanged.connect(self._schedule_preview)
        self.fft_transition_spin.valueChanged.connect(self._schedule_preview)
        self.preview_linewidth_spin.valueChanged.connect(self._schedule_preview)
        self.preview_markersize_spin.valueChanged.connect(self._schedule_preview)
        self.preview_aspect_spin.valueChanged.connect(self._update_preview_aspect)
        self._preview_timer.timeout.connect(self._update_preview)
        self.load_settings_button.clicked.connect(self._load_settings)
        self.save_settings_button.clicked.connect(self._save_settings)
        self.process_button.clicked.connect(self._process)
        self.export_button.clicked.connect(self._export)
        self.skip_button.clicked.connect(self._skip)
        self.next_button.clicked.connect(lambda _checked=False: self.request_next_page.emit())

    def _sync_output_axis_from_preview(self):
        """只同步横坐标类型和方向，不改变“完整范围”勾选状态或 X 范围数值。"""
        axis_mode = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm")
        self.plot_range.set_axis_display(
            axis_mode,
            axis_mode == "ir_wavenumber_cm" and self.preview_high_left_check.isChecked(),
        )

    def _update_preview_axis_controls(self):
        is_ir = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm") == "ir_wavenumber_cm"
        self.preview_high_left_check.setEnabled(is_ir)

    def _on_preview_axis_changed(self, *_args):
        self._update_preview_axis_controls()
        self._sync_output_axis_from_preview()
        self._preview_record_key = None
        self._schedule_preview()

    def _on_preview_high_left_changed(self, *_args):
        self._sync_output_axis_from_preview()
        self._preview_record_key = None
        self._schedule_preview()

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

    def _set_result_valid(self, valid):
        self._result_valid = bool(valid)
        self.export_button.setEnabled(self._result_valid)
        self.next_button.setEnabled(self._result_valid)
        set_skip_button_state(
            self.skip_button, "光谱平滑", processed=self._result_valid, next_name="参考样品归一化"
        )
        if hasattr(self, "result_state_label"):
            self.result_state_label.setText(
                "当前结果：✓ 光谱平滑结果有效" if self._result_valid else "当前结果：尚未执行光谱平滑"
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
        self.session.invalidate_from_stage("smoothed", records, input_stage=input_stage)
        self._set_result_valid(False)
        self.result_state_label.setText("当前结果：⚠ 平滑方法、参数或光谱选择已修改，需要重新执行")
        self.result_state_label.setStyleSheet("color:#ef6c00;font-weight:bold;")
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
            step_name="光谱平滑",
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
        accepted, rejected = split_records_before_stage(records, "smoothed")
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
        paths, _ = QFileDialog.getOpenFileNames(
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
            on_finished=lambda: self._set_result_valid(self._result_valid),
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
        }

    def _apply_settings_payload(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("设置文件不是有效的 JSON 对象。")
        method = str(payload.get("method", "")).strip()
        parameters = payload.get("parameters", {})
        if not isinstance(parameters, dict):
            raise ValueError("parameters 必须是 JSON 对象。")
        combo_index = self.method_combo.findData(method)
        if combo_index < 0:
            raise ValueError(f"不支持的平滑方法：{method}")
        self.method_combo.setCurrentIndex(combo_index)
        if method == "moving_average":
            self.moving_window_spin.setValue(int(parameters.get("window", 5)))
        elif method == "savitzky_golay":
            self.sg_window_spin.setValue(int(parameters.get("window", 11)))
            self.sg_poly_spin.setValue(int(parameters.get("polyorder", 3)))
        else:
            self.fft_cutoff_spin.setValue(float(parameters.get("cutoff_percent", 10.0)))
            self.fft_transition_spin.setValue(float(parameters.get("transition_percent", 5.0)))
        self._schedule_preview()

    def _save_settings(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出平滑设置",
            "smoothing_settings.json",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(self._settings_payload(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self.log_panel.append(f"平滑设置已导出：{path}")
        except Exception as exc:
            QMessageBox.critical(self, "导出设置失败", f"{type(exc).__name__}: {exc}")

    def _load_settings(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "加载平滑设置",
            "",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            self._apply_settings_payload(payload)
            self.log_panel.append(f"平滑设置已加载：{path}")
        except Exception as exc:
            QMessageBox.critical(self, "加载设置失败", f"{type(exc).__name__}: {exc}")

    def _capture_preview_color_overrides(self):
        """读取当前预览图的曲线颜色，仅保存相对默认值发生变化的颜色。"""
        if not self.preview_figure.axes:
            return
        axis = self.preview_figure.axes[0]
        for line in axis.lines:
            label = str(line.get_label())
            if label not in self._preview_default_colors:
                continue
            try:
                current = to_hex(line.get_color())
            except Exception:
                continue
            default = self._preview_default_colors[label]
            if current.lower() == default.lower():
                self._preview_color_overrides.pop(label, None)
            else:
                self._preview_color_overrides[label] = current

    def _export_curve_color_override(self):
        # 导出前从当前预览图读取最新曲线颜色，确保刚完成的颜色调整也能写入导出设置。
        self._capture_preview_color_overrides()
        return self._preview_color_overrides.get("平滑预览")

    def _reset_preview_view(self):
        """恢复当前光谱对应的完整预览范围。

        完整范围由当前数据单独保存；修改平滑方法或参数后，Home/Reset original view
        仍以当前光谱的完整范围作为复位目标。
        """
        if self._preview_full_limits is None or not self.preview_figure.axes:
            return
        axis = self.preview_figure.axes[0]
        xlim, ylim = self._preview_full_limits
        axis.set_xlim(*xlim)
        axis.set_ylim(*ylim)
        self.preview_canvas.draw_idle()

    def _update_preview(self):
        record = self.preview_combo.currentData()
        axis_mode = str(self.preview_axis_combo.currentData() or "ir_wavenumber_cm")
        high_left = bool(axis_mode == "ir_wavenumber_cm" and self.preview_high_left_check.isChecked())
        record_key = None if record is None else (str(record.source_path), record.display_name, axis_mode, high_left)

        # 重建预览图前保存用户选择的曲线颜色；其他显示参数由当前预览状态管理。
        self._capture_preview_color_overrides()

        # 同一张光谱在实时调参时保留用户通过工具栏得到的局部放大范围；
        # 切换到另一张光谱时重新自动缩放。
        previous_limits = None
        if record_key == self._preview_record_key and self.preview_figure.axes:
            previous_axis = self.preview_figure.axes[0]
            previous_limits = (previous_axis.get_xlim(), previous_axis.get_ylim())

        self.preview_figure.clear()
        if record is None:
            self._preview_record_key = None
            self._preview_full_limits = None
            self.preview_status.setText("载入数据后可实时预览。")
            self.preview_canvas.draw_idle()
            return
        values = record.spectrum_for_stage()
        if values is None:
            self._preview_record_key = record_key
            self.preview_status.setText("当前光谱没有可用于预览的数据。")
            self.preview_canvas.draw_idle()
            return
        try:
            method, parameters = self._current_settings()
            smoothed, used = smooth_spectrum(values, method, **parameters)
        except Exception as exc:
            self._preview_record_key = record_key
            self.preview_status.setText(f"当前参数无效：{exc}")
            self.preview_canvas.draw_idle()
            return

        x = np.asarray(
            spectrum_display_axis(
                record,
                axis_mode,
                float(self.config_manager.get("nir_wavelength_nm", 800.0)),
            ),
            dtype=float,
        )
        y = np.asarray(values, dtype=float)
        axis = self.preview_figure.add_subplot(111)
        axis.plot(
            x,
            y,
            linestyle=":",
            marker=".",
            markersize=float(self.preview_markersize_spin.value()),
            markevery=1,
            linewidth=float(self.preview_linewidth_spin.value()),
            alpha=0.78,
            color=self._preview_color_overrides.get("平滑前（点线）", "C0"),
            label="平滑前（点线）",
        )
        axis.plot(
            x,
            smoothed,
            linewidth=float(self.preview_linewidth_spin.value()),
            color=self._preview_color_overrides.get("平滑预览", "C1"),
            label="平滑预览",
        )
        if axis_mode == "wavelength_nm":
            axis.set_xlabel("SFG Wavelength / nm")
        else:
            axis.set_xlabel(r"IR Wavenumber / cm$^{-1}$")
        axis.set_ylabel("Intensity")
        axis.legend(loc="best")
        axis.grid(True, alpha=0.22)

        # 先记录由当前整张数据自动缩放得到的完整范围，再恢复用户的局部放大范围。
        # Home/Reset original view 始终恢复当前数据对应的完整预览视图。
        axis.relim()
        axis.autoscale_view()
        if high_left:
            left, right = axis.get_xlim()
            if left < right:
                axis.set_xlim(right, left)
        self._preview_full_limits = (axis.get_xlim(), axis.get_ylim())
        if previous_limits is not None:
            axis.set_xlim(*previous_limits[0])
            axis.set_ylim(*previous_limits[1])
        self.preview_figure.tight_layout()
        # Figure 重建后刷新 Matplotlib 导航状态；Home 由
        # SmoothingPreviewToolbar 恢复到 _preview_full_limits。
        self.preview_toolbar.update()
        self.preview_canvas.draw_idle()
        self._preview_record_key = record_key

        label = _METHOD_LABELS.get(method, method)
        details = ", ".join(f"{key}={value:g}" if isinstance(value, (int, float)) else f"{key}={value}" for key, value in used.items() if key != "method")
        self.preview_status.setText(
            f"实时预览：{record.display_name}；{label}；{details}。"
            "可用图上方工具栏放大局部后继续调参。"
        )

    def _process(self):
        records = self.sample_list.checked_records()
        if not records:
            QMessageBox.warning(self, "未选择光谱", "请至少勾选一张需要平滑的光谱。")
            return
        method, parameters = self._current_settings()
        # 后台任务启动前完成参数验证，使输入错误直接在主线程反馈。
        try:
            smooth_spectrum(np.asarray([0.0, 1.0, 0.0, 1.0, 0.0]), method, **parameters)
        except Exception as exc:
            QMessageBox.warning(self, "平滑参数无效", str(exc))
            return

        start_revision = session_revision(self.session)

        def on_result(output):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "光谱平滑"
            ):
                return
            if self._source_mode == "excel":
                self.session.clear_pipeline_history()
            self.session.set_stage("smoothed", output)
            self.records_changed.emit()
            self._set_result_valid(bool(output))
            self.log_panel.append(
                f"光谱平滑完成：{len(output)} 张谱；方法 {_METHOD_LABELS.get(method, method)}。"
            )
            QMessageBox.information(self, "光谱平滑完成", f"已生成 {len(output)} 张结果谱。")

        start_analysis_task(
            self,
            _smooth_records_task,
            list(records),
            method,
            dict(parameters),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "光谱平滑失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid),
            progress_bar=self.progress,
            busy_widgets=(
                self.process_button, self.import_button, self.refresh_button, self.clear_button,
                self.sample_list, self.select_all_button, self.select_none_button,
                self.method_combo, self.moving_window_spin, self.sg_window_spin, self.sg_poly_spin,
                self.fft_cutoff_spin, self.fft_transition_spin, self.load_settings_button,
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
                "确认跳过光谱平滑",
                "本次会话已经生成光谱平滑结果。\n"
                "点击“是”将改用平滑前的当前页面数据进入参考样品归一化；"
                "如需使用已平滑结果，请点击“继续参考样品归一化”。",
            ):
                return
        if records:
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
            dialog_title="选择光谱平滑导出位置",
            source_description="当前光谱平滑输入数据",
        )

    def _export(self):
        records = list(self.session.smoothed_records)
        if not records:
            QMessageBox.warning(self, "没有结果", "请先执行光谱平滑。")
            return None
        if not self.export_processed_check.isChecked() and not self.export_plot_check.isChecked():
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选“处理结果Excel”或“处理后谱图”。")
            return None
        if self.auto_export_check.isChecked():
            parent = self._automatic_export_parent_or_prompt(records)
            if parent is None:
                return None
        else:
            folder = QFileDialog.getExistingDirectory(
                self,
                "选择光谱平滑导出位置",
                str(self._default_output_parent(records)),
            )
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "smoothed")
        limits, high_left, axis_mode = self._plot_limits(records[0])
        settings = self._settings_payload()
        settings["export_image_size_inches"] = self.export_image_size.value()
        settings["export_x_axis"] = axis_mode
        settings["export_high_wavenumber_on_left"] = bool(high_left)
        export_curve_color = self._export_curve_color_override()
        settings["export_curve_color_override"] = export_curve_color
        settings["records"] = [
            {
                "display_name": record.display_name,
                "smoothing_method": record.metadata.get("smoothing_method", ""),
                "smoothing_parameters": record.metadata.get("smoothing_parameters", {}),
            }
            for record in records
        ]

        def on_result(result_path):
            self.log_panel.append(f"光谱平滑结果已输出：{result_path}")
            QMessageBox.information(self, "输出完成", str(result_path))

        start_analysis_task(
            self,
            _export_smoothing_task,
            records,
            output,
            limits,
            high_left,
            settings,
            bool(self.export_processed_check.isChecked()),
            bool(self.export_plot_check.isChecked()),
            self.export_image_size.value(),
            axis_mode,
            export_curve_color,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "输出失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.process_button),
        )
        return output
