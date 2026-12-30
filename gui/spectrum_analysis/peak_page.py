# -*- coding: utf-8 -*-

from __future__ import annotations

from processing.position_identity import FIELDS as POSITION_FIELDS
from app_info import APP_VERSION

import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, QTimer, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gui.spectrum_analysis.step_feedback import show_feedback, start_step_task
from gui.widgets import theme
from gui.widgets.button_styles import (
    style_primary_action_button,
    style_workflow_export_button,
    style_workflow_end_button,
)

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.file_dialogs import get_open_file_names, get_existing_directory

from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.project_export_actions import export_failed, has_extra_output, pick_export_parent, project_export_call
from gui.spectrum_analysis.project_runs import (
    SavedBatch, accept_project_batch, can_start_project_step, effective_preview_parameters,
    project_call, project_skip, result_payload,
)
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    stage_display_name,
    ImageExportSizeWidget,
    PlotRangeWidget,
    RecordListWidget,
    SpectrumPreviewWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    confirm_replace_loaded_data,
    confirm_switch_to_excel_mode,
    filter_new_import_paths,
    distinct_parent_directories,
    set_uniform_button_width,
    workflow_source_text,
    session_revision,
    records_stage,
    session_stage_is_ready,
    accept_analysis_result_for_revision,
)
from gui.widgets.table_layout import configure_scrollable_table, configure_table_height_policy
from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    add_workflow_action_row,
    create_export_settings_layout,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.no_wheel_spinbox import NoWheelComboBox
from utils.output_paths import unique_timestamped_output_dir
from processing.axis_conversion import (
    display_range_to_ir_range,
    ir_wavenumber_to_sfg_wavelength,
    spectrum_display_axis,
)
from processing.excel_io import load_spectrum_workbooks
from processing.plot_export import draw_peak_annotations, export_record_plots, record_plot_key
from processing.scan_basis import KEY as BASIS_KEY, encode as encode_basis, infer as intensity_basis
from processing.spectrum_math import calculate_half_peak_area, find_highest_point


def _record_peak_key(record) -> str:
    """区分不同目录/Excel 中 display_name 相同的光谱。"""
    return record_plot_key(record)



def _peak_search_task(records, definitions, default_nir, calculate_half_area=False, progress=None):
    rows = []
    peak_points = {}
    total = len(records)
    for record_index, record in enumerate(records, start=1):
        if progress:
            progress(record_index - 1, total, f"正在寻峰 {record.display_name}")
        spectrum = record.spectrum_for_stage()
        if spectrum is None:
            continue
        nir = float(record.metadata.get("nir_wavelength_nm") or default_nir)
        wavelength_axis = np.asarray(record.wavelength_nm, dtype=float)
        if wavelength_axis.shape != np.asarray(record.ir_wavenumber_cm).shape or not np.any(np.isfinite(wavelength_axis)):
            wavelength_axis = ir_wavenumber_to_sfg_wavelength(record.ir_wavenumber_cm, nir)

        from processing.controller_identity import fields as controller_fields
        from processing.position_identity import geometry, series_fields
        role={}
        if geometry(record.metadata):
            role=series_fields(record.metadata)
            if any(getattr(c,"field","")=="background_type" for c in getattr(record,"conflicts",())):
                role["position_series_role"]="unknown"
        for definition in definitions:
            lower, upper = display_range_to_ir_range(
                definition["lower"], definition["upper"], definition["unit"], nir
            )
            result = find_highest_point(record.ir_wavenumber_cm, spectrum, lower, upper)
            common = {
                **controller_fields(record.metadata),
                **role,
                "file": record.display_name,
                "source_file": str(record.source_path),
                "range_name": definition["name"],
                "ir_lower": lower,
                "ir_upper": upper,
                BASIS_KEY: encode_basis(intensity_basis(record.metadata)),
                "target_normalization_seconds": record.metadata.get("target_normalization_seconds", ""),
                "processing_stage": record.metadata.get("processing_stage", ""),
                "experiment_type_number": record.metadata.get("experiment_type_number", ""),
                "round_number": record.metadata.get("round_number", ""),
                "target_angle_deg": record.metadata.get("target_angle_deg", ""),
                "actual_angle_deg": record.metadata.get("actual_angle_deg", ""),
                "actual_angle_source": record.metadata.get("actual_angle_source", ""),
                "waveplate_type": record.metadata.get("waveplate_type", ""),
                "polarization": record.metadata.get("polarization", ""),
                "sample": record.metadata.get("sample", ""),
                "nir_wavelength_nm": nir,
                "nir_wavelength_source": record.metadata.get("nir_wavelength_source", ""),
                "rotation_direction": record.metadata.get("rotation_direction", record.metadata.get("mechanical_direction", "")),
                "fixed_polarizer_angle_deg": record.metadata.get(
                    "fixed_polarizer_angle_deg",
                    record.metadata.get("analyzer_axis_deg", record.metadata.get("polarizer_axis_deg", "")),
                ),
                "hwp_fast_axis_relative_deg": record.metadata.get(
                    "hwp_fast_axis_relative_deg",
                    record.metadata.get("fast_axis_relative_analyzer_deg", ""),
                ),
            }
            if result is None:
                row = {
                    **common,
                    "peak_ir_wavenumber_cm": np.nan,
                    "peak_sfg_wavelength_nm": np.nan,
                    "peak_intensity": np.nan,
                    "at_boundary": False,
                    "message": "区间内无有效数据",
                }
                if calculate_half_area:
                    row.update(
                        {
                            "half_peak_area_ir_cm-1_intensity": np.nan,
                            "half_peak_area_sfg_nm_intensity": np.nan,
                        }
                    )
                rows.append(row)
                continue

            sfg_nm = float(ir_wavenumber_to_sfg_wavelength(result["x"], nir))
            message = "峰位于区间边界，建议扩大范围" if result["at_boundary"] else ""
            row = {
                **common,
                "peak_ir_wavenumber_cm": result["x"],
                "peak_sfg_wavelength_nm": sfg_nm,
                "peak_intensity": result["y"],
                "at_boundary": result["at_boundary"],
                "message": message,
            }

            if calculate_half_area:
                area = calculate_half_peak_area(
                    record.ir_wavenumber_cm,
                    wavelength_axis,
                    spectrum,
                    lower,
                    upper,
                    peak_x=result["x"],
                )
                row.update(
                    {
                        "half_peak_area_ir_cm-1_intensity": area["area_ir"],
                        "half_peak_area_sfg_nm_intensity": area["area_wavelength"],
                    }
                )
                if area.get("message"):
                    row["message"] = (row["message"] + "；" if row["message"] else "") + area["message"]

            rows.append(row)
            plot_point = {
                "x": result["x"],
                "y": result["y"],
                "range_name": definition["name"],
            }
            if calculate_half_area:
                plot_point["half_area"] = {
                    **area,
                    "search_unit": str(definition.get("unit") or "ir_wavenumber_cm"),
                }
            peak_points.setdefault(_record_peak_key(record), []).append(plot_point)
    if progress:
        progress(total, total, "区间寻峰完成")
    return rows, peak_points


def _export_peak_task(
    records, peak_rows, peak_points, definitions, output, limits, high_left,
    export_plots=True, figure_size=None,
    calculate_half_area=False, x_axis_mode="ir_wavenumber_cm", export_excel=True, progress=None,
):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)

    tasks = ["peak_results"] if export_excel else []
    if export_plots:
        tasks.append("plots")
    tasks.append("settings")
    total = len(tasks)
    current = 0

    if progress:
        progress(current, total, "正在写入峰值 Excel……")
    peak_columns = [
        "file", "range_name", "ir_lower", "ir_upper", "peak_ir_wavenumber_cm",
        "peak_sfg_wavelength_nm", "peak_intensity",
    ]
    if calculate_half_area:
        peak_columns.extend([
            "half_peak_area_ir_cm-1_intensity",
            "half_peak_area_sfg_nm_intensity",
        ])
    peak_columns.extend([
        "at_boundary", "processing_stage", "message", "source_file",
        "experiment_type_number", "round_number", "target_angle_deg",
        *POSITION_FIELDS,
        "background_type", "position_series_role", "experiment_type_name", "channel",
        "waveplate_controller_model","waveplate_controller_backend","waveplate_serial_number","waveplate_controller_source",
        "target_logical_angle_deg","target_physical_angle_deg","actual_raw_angle_deg","actual_physical_angle_deg",
        "actual_angle_deg", "actual_angle_source", "waveplate_type", "polarization", "sample",
        "nir_wavelength_nm", "nir_wavelength_source", "rotation_direction", "fixed_polarizer_angle_deg",
        "hwp_fast_axis_relative_deg",
    ])
    dataframe = pd.DataFrame(peak_rows)
    dataframe["app_version"] = APP_VERSION
    peak_columns.append("app_version")
    ordered = [column for column in peak_columns if column in dataframe.columns]
    ordered.extend(column for column in dataframe.columns if column not in ordered)
    if export_excel:
        dataframe.to_excel(output / "peak_search_results.xlsx", index=False, columns=ordered)
        from processing.excel_guide import explain
        explain(output / "peak_search_results.xlsx","区间寻峰","peak")
        current += 1

    if export_plots:
        if progress:
            progress(current, total, "正在导出处理后谱图……")
        export_record_plots(
            records,
            output / "images",
            x_lower=None if limits is None else limits[0],
            x_upper=None if limits is None else limits[1],
            x_high_on_left=high_left,
            peak_points=peak_points,
            figure_size=figure_size,
            x_axis_mode=x_axis_mode,
        )
        current += 1

    if progress:
        progress(current, total, "正在写入处理设置……")
    (output / "processing_settings.json").write_text(
        json.dumps(
            {
                "app_version": APP_VERSION,
                "stage": "peak_search",
                "ranges": definitions,
                "record_count": len(records),
                "export_processed_plots": bool(export_plots),
                "export_image_size_inches": figure_size,
                "calculate_half_peak_area": bool(calculate_half_area),
                "export_x_axis": str(x_axis_mode),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    current += 1
    if progress:
        progress(current, total, "导出完成")
    return output


class PeakPage(QWidget):
    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.records = []
        self.imported_excel_paths = []
        self.peak_rows = []
        self.peak_points = {}
        self.processed_records = []
        self._last_definitions = []
        self._last_calculate_half_area = False
        self._analysis_workers = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._build_ui()
        self._preview_records_dirty = True
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(80)
        self._preview_timer.timeout.connect(self._update_preview)
        self._connect_signals()
        self._add_range_row("Peak 1", 900.0, 1100.0, "ir_wavenumber_cm")

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel("5. 区间寻峰（可选）")
        title.setStyleSheet("font-size:14.25pt;font-weight:bold;")
        note = QLabel(
            "可选。在指定红外波数或 SFG 波长区间内寻找最高峰，并可计算 FWHM 范围内的半峰面积。"
        )
        note.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(note)

        scroll = QScrollArea()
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
        self.refresh_button.setToolTip("使用当前处理流程传入的结果。若本页已有 Excel 数据，会先确认是否替换。")
        self.import_button.setToolTip("读取前面阶段导出的处理结果 Excel。读取在后台执行；同一 Excel 不会重复追加。")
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
        self.sample_list.setToolTip("逐项勾选需要执行区间寻峰的光谱。默认全部勾选。")
        sample_title_row = QHBoxLayout()
        sample_title_row.addWidget(QLabel("待区间寻峰光谱："))
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.select_all_button.setToolTip("勾选全部待区间寻峰光谱。")
        self.select_none_button.setToolTip("取消勾选全部待区间寻峰光谱。")
        sample_title_row.addWidget(self.select_all_button)
        sample_title_row.addWidget(self.select_none_button)
        sample_title_row.addStretch(1)
        source_layout.addLayout(sample_title_row)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        source_layout.addWidget(self.experiment_type_selector)
        source_layout.addWidget(self.sample_list)
        # source_layout 是纵向布局，不存在列伸缩设置；横向剩余空间已由
        # source_action_row.addWidget(self.source_label, 1) 统一分配。
        layout.addWidget(source_group)

        range_group = QGroupBox("B. 设置寻峰区间")
        range_layout = QVBoxLayout(range_group)
        self.range_table = QTableWidget(0, 4)
        self.range_table.setHorizontalHeaderLabels(["范围名称", "下限", "上限", "输入单位"])
        configure_scrollable_table(
            self.range_table,
            {0: 180, 1: 115, 2: 115, 3: 170},
        )
        configure_table_height_policy(self.range_table, populated_min_height=190)
        self.range_table.setToolTip(
            "每一行定义一个独立寻峰范围，可直接编辑名称和上下限。表格可横向滚动浏览各列设置。"
        )
        buttons = QHBoxLayout()
        self.add_range_button = QPushButton("添加区间")
        style_primary_action_button(self.add_range_button)
        self.remove_range_button = QPushButton("删除所选区间")
        buttons.addWidget(self.add_range_button)
        buttons.addWidget(self.remove_range_button)
        buttons.addStretch()
        range_layout.addWidget(self.range_table)
        range_layout.addLayout(buttons)
        layout.addWidget(range_group)

        process_group = QGroupBox("C. 寻峰设置与实时预览")
        process_layout = QVBoxLayout(process_group)
        self.half_area_check = QCheckBox("计算半峰面积（FWHM 区间）")
        self.half_area_check.setChecked(False)
        self.half_area_check.setToolTip(
            "勾选后，以寻峰区间两端连线为局部基线，积分峰顶两侧最近半高点之间的基线以上面积（FWHM 区间）。"
            "结果分别给出红外波数域（Intensity·cm⁻¹）和 SFG 波长域（Intensity·nm）的积分值。"
            "若区间未同时包含两个半高点，面积记为 NaN，并提示扩大区间。"
        )
        process_layout.addWidget(self.half_area_check)
        self.process_button = QPushButton("执行区间寻峰")
        style_primary_action_button(self.process_button)
        self.process_button.setToolTip("在后台逐张光谱、逐区间寻找最高峰。")
        preview_group = QGroupBox("实时预览")
        preview_layout = QVBoxLayout(preview_group)
        self.preview_combo = NoWheelComboBox()
        self.preview_combo.setSizeAdjustPolicy(NoWheelComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preview_combo.setMinimumContentsLength(24)
        preview_selector = QHBoxLayout()
        preview_selector.addWidget(QLabel("预览光谱："))
        preview_selector.addWidget(self.preview_combo, 1)
        preview_layout.addLayout(preview_selector)
        self.preview_widget = SpectrumPreviewWidget()
        self.preview_widget.set_scroll_area(scroll)
        preview_layout.addWidget(self.preview_widget)
        process_layout.addWidget(preview_group)
        add_output_action_row(process_layout, [self.process_button])
        layout.addWidget(process_group)

        result_group = QGroupBox("D. 寻峰结果")
        result_layout = QVBoxLayout(result_group)
        self.result_table = QTableWidget(0, 9)
        self.result_table.setHorizontalHeaderLabels(
            ["文件", "范围", "IR 下限", "IR 上限", "峰位 / cm⁻¹", "SFG 波长 / nm", "峰强度", "边界峰", "处理阶段"]
        )
        self.result_state_label = QLabel()
        self.result_state_label.setWordWrap(True)
        show_feedback(self.result_state_label, "idle", "尚未执行")
        result_layout.addWidget(self.result_state_label)
        configure_scrollable_table(
            self.result_table,
            {0: 260, 1: 150, 2: 105, 3: 105, 4: 120, 5: 120, 6: 115, 7: 85, 8: 150},
            content_columns=(0, 1, 8),
            no_elide_columns=(0,),
        )
        configure_table_height_policy(self.result_table, populated_min_height=240)
        result_layout.addWidget(self.result_table)
        layout.addWidget(result_group)

        output_group = QGroupBox("E. 输出与后续步骤")
        output_layout = create_export_settings_layout(output_group)
        self.plot_range = PlotRangeWidget()
        add_labeled_widget_row(output_layout, "导出图横坐标设置：", self.plot_range)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        add_labeled_widget_row(output_layout, "导出图片尺寸 / 长宽比：", self.export_image_size)

        self.export_excel_check = QCheckBox("寻峰结果 Excel")
        self.export_excel_check.setChecked(True)
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip(
            "导出进入寻峰步骤的光谱并标出峰位；若启用半峰面积，同时填色标示实际 FWHM 积分区间。"
        )
        self.auto_export_check = QCheckBox("优先使用输入文件所在目录")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后点击“导出本步骤结果”使用输入 Excel 原目录；若输入 Excel 来自多个文件夹会提示并改为手动选择。"
            "未勾选时直接选择导出位置。"
        )
        add_export_option_rows(
            output_layout,
            [self.export_excel_check, self.export_plot_check],
            location_checkbox=self.auto_export_check,
        )

        self.export_button = QPushButton("导出本步骤结果")
        self.export_button.setEnabled(False)
        style_workflow_export_button(self.export_button)
        self.export_button.setToolTip(
            "导出 peak_search_results.xlsx 和处理设置；勾选“处理后谱图”时，同时导出谱图。本页不生成新的 Frame 数据。"
        )
        self.skip_button = QPushButton("结束分析")
        style_workflow_end_button(self.skip_button)
        add_workflow_action_row(output_layout, [self.export_button, self.skip_button])
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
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
        self.sample_list.itemChanged.connect(
            lambda _item: self.experiment_type_selector.reset_filter()
        )
        self.sample_list.itemChanged.connect(self._on_peak_selection_changed)
        self.range_table.itemChanged.connect(self._on_range_definition_changed)
        self.add_range_button.clicked.connect(lambda: self._add_range_row())
        self.remove_range_button.clicked.connect(self._remove_selected_ranges)
        self.process_button.clicked.connect(self._process)
        self.half_area_check.toggled.connect(self._on_half_area_option_changed)
        self.export_button.clicked.connect(self._export)
        self.skip_button.clicked.connect(self._skip)
        self.preview_combo.currentIndexChanged.connect(self._schedule_preview)
        self.preview_widget.bind_plot_range(self.plot_range, self._schedule_preview)

    def _on_half_area_option_changed(self, _checked):
        self._schedule_preview()
        if self.peak_rows:
            self._invalidate_peak_results()
            show_feedback(self.result_state_label, "attention", "输入或参数已变更 · 待重新执行")
            self.log_panel.append("半峰面积选项已变化，当前寻峰结果已重置，请重新执行区间寻峰。")
        self._configure_result_table(bool(self.half_area_check.isChecked()))

    def _on_range_definition_changed(self, *_args):
        self._schedule_preview()
        if self.peak_rows:
            self._invalidate_peak_results()
            show_feedback(self.result_state_label, "attention", "输入或参数已变更 · 待重新执行")
            self.log_panel.append("寻峰区间设置已修改，当前寻峰结果已重置，请重新执行区间寻峰。")

    def _configure_result_table(self, include_half_area=False):
        headers = [
            "文件", "范围", "IR 下限", "IR 上限", "峰位 / cm⁻¹",
            "SFG 波长 / nm", "峰强度",
        ]
        if include_half_area:
            headers.extend([
                "半峰面积(IR波数) / Intensity·cm⁻¹",
                "半峰面积(SFG波长) / Intensity·nm",
            ])
        headers.extend(["边界峰", "处理阶段"])
        self.result_table.setColumnCount(len(headers))
        self.result_table.setHorizontalHeaderLabels(headers)
        configure_scrollable_table(
            self.result_table,
            {i: (320 if i == 0 else 150) for i in range(len(headers))},
            no_elide_columns=(0,),
        )

    def invalidate_upstream_session_data(self):
        """当前流程更新时重置本页输入与寻峰结果。"""
        if self._source_mode != "session":
            return
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._invalidate_peak_results()
        self.sample_list.clear()
        self._refresh_preview_records()
        self.source_label.setText("上游流程已变化，请重新载入当前流程结果")
        self.log_panel.append("当前流程结果已更新，本页已载入数据和寻峰结果已重置。")

    def refresh_from_session(self):
        if not session_stage_is_ready(
            self,
            self.session,
            step_name="区间寻峰",
            minimum_stage="time_normalized",
            input_hint="读取已经完成前序处理的结果 Excel。",
        ):
            return
        current_revision = session_revision(self.session)
        if self.records and self._loaded_session_revision == current_revision:
            self.log_panel.append("当前流程结果已经载入，本页保持现有数据。")
            return
        if not confirm_replace_loaded_data(self, self.records, self.imported_excel_paths, "当前分析结果"):
            return
        self.records = [
            record for record in self.session.current_records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        self.imported_excel_paths = []
        self._loaded_session_revision = current_revision
        self._source_mode = "session"
        self._invalidate_peak_results()
        self._refresh_source_list()
        if self.records:
            self.log_panel.append(f"已载入当前分析结果：{len(self.records)} 张谱。")
        else:
            self.log_panel.append("当前流程没有可用光谱；区间寻峰页保持为空，可读取处理结果 Excel 或返回前面步骤。")

    def _on_peak_selection_changed(self, _item):
        self._refresh_preview_records()
        if self.peak_rows:
            self._invalidate_peak_results()
            show_feedback(self.result_state_label, "attention", "输入或参数已变更 · 待重新执行")
            self.log_panel.append("待区间寻峰光谱的选择已变化，当前寻峰结果已重置，请重新执行区间寻峰。")

    def _refresh_source_list(self):
        self.sample_list.set_records(self.records, checkable=True)
        self.experiment_type_selector.set_records(self.records)
        self._refresh_preview_records()
        self.source_label.setText(
            workflow_source_text(
                self.records, self._source_mode, input_stage=str(self.session.settings.get("current_stage", "") or "")
            )
        )

    def _set_checked_experiment_types(self, type_numbers):
        self.sample_list.set_checked_experiment_types(type_numbers)
        self._on_peak_selection_changed(None)

    def _invalidate_peak_results(self):
        self.peak_rows = []
        self.peak_points = {}
        self.processed_records = []
        self._last_definitions = []
        self._last_calculate_half_area = False
        self.result_table.setRowCount(0)
        self.export_button.setEnabled(False)
        if hasattr(self, "result_state_label"):
            show_feedback(self.result_state_label, "idle", "尚未执行")

    def _import_excel(self):
        paths, _ = get_open_file_names(self, "读取处理结果 Excel", "", "Excel files (*.xlsx *.xlsm)")
        if not paths:
            return
        self.load_project_excel_paths(paths)

    def load_project_excel_paths(self, paths):
        paths = [str(path) for path in paths]
        proceed, replace_existing = confirm_switch_to_excel_mode(
            self, self.records, self.imported_excel_paths
        )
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
            if replace_existing and valid:
                self.records = []
                self.imported_excel_paths = []
                self._loaded_session_revision = None
            self.records.extend(valid)
            if valid:
                self._source_mode = "excel"
            if valid or not replace_existing:
                for value in paths:
                    path = Path(value)
                    if path not in self.imported_excel_paths:
                        self.imported_excel_paths.append(path)
            self._loaded_session_revision = None
            self._invalidate_peak_results()
            self._refresh_source_list()
            self.log_panel.append(f"Excel 导入完成：新增 {len(valid)} 张可用谱。")
            if errors:
                QMessageBox.warning(self, "部分 Excel 读取失败", "\n".join(errors[:12]))

        start_analysis_task(
            self,
            load_spectrum_workbooks,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "Excel 读取失败", message),
            on_finished=lambda: (
                self.export_button.setEnabled(bool(self.peak_rows)),
                self.skip_button.setEnabled(True),
            ),
            progress_bar=self.progress,
            busy_widgets=(self.import_button, self.refresh_button, self.clear_button, self.process_button, self.export_button, self.skip_button),
        )

    def _clear(self):
        if not confirm_clear_loaded_data(self, bool(self.records or self.imported_excel_paths or self.peak_rows), "第五阶段当前数据、寻峰区间和未导出寻峰结果"):
            return
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._invalidate_peak_results()
        self.sample_list.clear()
        self._refresh_preview_records()
        self.source_label.setText("尚未载入数据")
        self.log_panel.append("已清空第五阶段数据。")

    def _add_range_row(self, name=None, lower=900.0, upper=1100.0, unit="ir_wavenumber_cm"):
        row = self.range_table.rowCount()
        self.range_table.insertRow(row)
        self.range_table.setItem(row, 0, QTableWidgetItem(name or f"Peak {row + 1}"))
        self.range_table.setItem(row, 1, QTableWidgetItem(str(lower)))
        self.range_table.setItem(row, 2, QTableWidgetItem(str(upper)))
        combo = NoWheelComboBox()
        combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        combo.addItem("SFG 波长 / nm", "wavelength_nm")
        if unit == "sfg_wavelength_nm":
            unit = "wavelength_nm"
        index = combo.findData(unit)
        combo.setCurrentIndex(max(0, index))
        self.range_table.setCellWidget(row, 3, combo)
        combo.currentIndexChanged.connect(self._on_range_definition_changed)
        self._on_range_definition_changed()

    def _remove_selected_ranges(self):
        rows = sorted({index.row() for index in self.range_table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.range_table.removeRow(row)
        if rows:
            self._on_range_definition_changed()

    def _range_definitions(self):
        definitions = []
        for row in range(self.range_table.rowCount()):
            name_item = self.range_table.item(row, 0)
            lower_item = self.range_table.item(row, 1)
            upper_item = self.range_table.item(row, 2)
            combo = self.range_table.cellWidget(row, 3)
            try:
                lower = float(lower_item.text())
                upper = float(upper_item.text())
            except Exception:
                raise ValueError(f"第 {row + 1} 行的上下限不是有效数字")
            if not np.isfinite([lower, upper]).all():
                raise ValueError(f"第 {row + 1} 行的上下限必须是有限数值")
            if lower == upper:
                raise ValueError(f"第 {row + 1} 行的上下限不能相同")
            definitions.append(
                {
                    "name": name_item.text().strip() or f"Peak {row + 1}",
                    "lower": lower,
                    "upper": upper,
                    "unit": str(combo.currentData()),
                }
            )
        if not definitions:
            raise ValueError("至少需要一个寻峰区间")
        return definitions

    def _refresh_preview_records(self):
        self._preview_records_dirty = True
        self._schedule_preview()

    def _update_preview_choices(self):
        previous = self.preview_combo.currentData()
        selected = self.sample_list.checked_records()
        with QSignalBlocker(self.preview_combo):
            self.preview_combo.clear()
            for index, record in enumerate(selected):
                self.preview_combo.addItem(record.display_name, record)
                self.preview_combo.setItemData(
                    index, str(record.source_path), Qt.ItemDataRole.ToolTipRole
                )
                if record is previous:
                    self.preview_combo.setCurrentIndex(index)

    def _schedule_preview(self, *_args):
        self._preview_timer.start()

    def _update_preview(self):
        if self._preview_records_dirty:
            self._preview_records_dirty = False
            self._update_preview_choices()
        record = self.preview_combo.currentData()
        if record is None:
            self.preview_widget.clear("勾选待寻峰光谱后可实时预览。")
            return
        y = record.spectrum_for_stage()
        if y is None:
            self.preview_widget.clear("当前光谱没有可用于预览的数据。")
            return
        unit, _ = self.preview_widget.axis_display()
        default_nir = float(self.config_manager.get("nir_wavelength_nm", 800.0))
        x = spectrum_display_axis(record, unit, default_nir)
        area_enabled = self.half_area_check.isChecked()
        points = []
        rows = []
        details = []
        try:
            settings = {"definitions": self._range_definitions(), "default_nir": default_nir, "half_area": area_enabled}
            stored = record.metadata.get("project_peak_parameters") if self.peak_rows else None
            settings = stored or effective_preview_parameters(self, "peak", record, settings)
            area_enabled = settings["half_area"]
            rows, by_record = _peak_search_task([record], settings["definitions"], settings["default_nir"], area_enabled)
            points = by_record.get(_record_peak_key(record), [])
            for row in rows:
                if row["message"]:
                    details.append(f'{row["range_name"]}：{row["message"]}')
        except (ValueError, FloatingPointError) as exc:
            details.append(str(exc))

        def draw_annotations(axis):
            for row in rows:
                edges = (row["ir_lower"], row["ir_upper"])
                if unit == "wavelength_nm":
                    edges = ir_wavenumber_to_sfg_wavelength(edges, row["nir_wavelength_nm"])
                if not np.isfinite(edges).all():
                    continue
                axis.axvspan(*sorted(edges), facecolor="#ffc857", alpha=0.17, zorder=0)
                for edge in edges:
                    axis.axvline(edge, color="#a56816", linestyle="--", linewidth=0.9)
            draw_peak_annotations(
                axis, record, x, y, points, unit, "#2166ac",
                default_nir=default_nir, show_range_names=True,
            )

        status = "浅黄色区域为寻峰范围，圆点为区间内的最高点。"
        if area_enabled:
            status += "蓝色填充表示半高全宽内、局部基线以上的积分区域。"
        if details:
            status += " " + "；".join(details)
        self.preview_widget.set_plot_data(
            x, [{"y": y, "linewidth": 1.1, "color": "#2166ac"}],
            xlabel="SFG Wavelength / nm" if unit == "wavelength_nm" else "IR Wavenumber / cm$^{-1}$",
            status=status, data_key=(id(record), unit), draw_annotations=draw_annotations,
        )

    def _process(self):
        if not can_start_project_step(self):
            return
        records = self.sample_list.checked_records()
        if not records:
            QMessageBox.warning(self, "未选择光谱", "请至少勾选一张待区间寻峰光谱。")
            return
        try:
            definitions = self._range_definitions()
        except ValueError as exc:
            QMessageBox.warning(self, "区间设置错误", str(exc))
            return
        default_nir = float(self.config_manager.get("nir_wavelength_nm", 800.0))
        calculate_half_area = bool(self.half_area_check.isChecked())

        start_revision = session_revision(self.session)

        def on_result(result):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "区间寻峰"
            ):
                return
            if not accept_project_batch(self, result):
                return
            processed_records = result.records if isinstance(result, SavedBatch) else records
            result = result_payload(result)
            rows, peak_points = result
            self.peak_rows = rows
            self.peak_points = peak_points
            self.processed_records = list(processed_records)
            self._last_definitions = definitions
            self._last_calculate_half_area = calculate_half_area or any(
                "half_peak_area_ir_cm-1_intensity" in row for row in rows
            )
            self._populate_results()
            self.export_button.setEnabled(bool(rows))
            show_feedback(self.result_state_label, "success" if rows else "attention",
                          "已完成" if rows else "未找到峰 · 请核查区间")
            boundary_count = sum(bool(row["at_boundary"]) for row in rows)
            self.log_panel.append(f"寻峰完成：{len(rows)} 条结果，其中边界峰 {boundary_count} 条。")
            QMessageBox.information(self, "寻峰完成", f"生成 {len(rows)} 条峰信息。")

        start_step_task(
            self,
            *project_call(self, "peak", _peak_search_task,
                list(records),
                definitions,
                default_nir,
                calculate_half_area,
            ),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "寻峰失败", message),
            on_finished=lambda: (
                self.export_button.setEnabled(bool(self.peak_rows)),
                self.skip_button.setEnabled(True),
            ),
            progress_bar=self.progress,
            busy_widgets=(
                self.process_button, self.import_button, self.refresh_button, self.clear_button,
                self.sample_list, self.select_all_button, self.select_none_button,
                self.range_table, self.add_range_button, self.remove_range_button, self.half_area_check,
                self.export_button, self.skip_button,
            ),
        )

    def _populate_results(self):
        include_half_area = bool(self._last_calculate_half_area)
        self._configure_result_table(include_half_area)
        self.result_table.setRowCount(len(self.peak_rows))
        if getattr(self.session, "project_processing", None) is not None:
            self._schedule_preview()
        keys = [
            "file", "range_name", "ir_lower", "ir_upper", "peak_ir_wavenumber_cm",
            "peak_sfg_wavelength_nm", "peak_intensity",
        ]
        if include_half_area:
            keys.extend([
                "half_peak_area_ir_cm-1_intensity",
                "half_peak_area_sfg_nm_intensity",
            ])
        keys.extend(["at_boundary", "processing_stage"])
        for row_index, row in enumerate(self.peak_rows):
            for column, key in enumerate(keys):
                value = row.get(key, "")
                if key == "processing_stage":
                    text_value = stage_display_name(value)
                elif key == "at_boundary":
                    text_value = "是" if value is True or str(value).lower() == "true" else "否" if value is False or str(value).lower() == "false" else str(value)
                elif isinstance(value, (float, np.floating)):
                    text_value = "" if not np.isfinite(value) else f"{float(value):.10g}"
                else:
                    text_value = str(value)
                self.result_table.setItem(row_index, column, QTableWidgetItem(text_value))

    def _plot_limits(self, record):
        lower, upper, unit, high_left = self.plot_range.values()
        axis_mode = str(unit or "ir_wavenumber_cm")
        if lower is None:
            return None, bool(axis_mode == "ir_wavenumber_cm" and high_left), axis_mode
        if axis_mode == "wavelength_nm":
            return (min(float(lower), float(upper)), max(float(lower), float(upper))), False, axis_mode
        nir = float(record.metadata.get("nir_wavelength_nm") or self.config_manager.get("nir_wavelength_nm", 800.0))
        limits = display_range_to_ir_range(lower, upper, axis_mode, nir)[:2]
        return (min(limits), max(limits)), bool(high_left), axis_mode

    def _default_output_parent(self):
        parents = [str(Path(record.source_path).parent) for record in self.records]
        if not parents:
            return Path.cwd()
        try:
            common = Path(os.path.commonpath(parents))
            return common if common.exists() else Path(parents[0])
        except Exception:
            return Path(parents[0])

    def _automatic_export_parent_or_prompt(self):
        records = self.processed_records or self.records
        return choose_original_export_parent(
            self,
            imported_paths=self.imported_excel_paths,
            records=records,
            dialog_title="选择寻峰结果导出位置",
            source_description="当前区间寻峰输入数据",
        )

    def _export(self):
        if not self.peak_rows:
            QMessageBox.warning(self, "没有结果", "请先执行区间寻峰。")
            return None
        export_records = list(self.processed_records)
        if not export_records:
            QMessageBox.warning(self, "没有已寻峰光谱", "请先执行区间寻峰。")
            return None
        limits, high_left, x_axis_mode = self._plot_limits(export_records[0])
        definitions = self._last_definitions or self._range_definitions()

        if not (self.export_excel_check.isChecked() or self.export_plot_check.isChecked() or has_extra_output(self)):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选一种导出内容。")
            return None

        if getattr(self.session, "project_processing", None) is not None:
            parent = pick_export_parent(self)
            if parent is None:
                return None
        elif self.auto_export_check.isChecked():
            parent = self._automatic_export_parent_or_prompt()
            if parent is None:
                return None
        else:
            folder = get_existing_directory(
                self,
                "选择寻峰结果导出位置",
                str(self._default_output_parent()),
            )
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "peak_search")
        def on_result(result_path):
            self.log_panel.append(f"寻峰结果已输出：{result_path}")
            QMessageBox.information(self, "输出完成", str(result_path))

        start_step_task(
            self,
            *project_export_call(self, "peak", _export_peak_task,
                export_records,
                list(self.peak_rows),
                dict(self.peak_points),
                definitions,
                output,
                limits,
                high_left,
                bool(self.export_plot_check.isChecked()),
                self.export_image_size.value(),
                bool(self._last_calculate_half_area),
                x_axis_mode,
                self.export_excel_check.isChecked(),
            ),
            on_result=on_result,
            on_error=lambda message: export_failed(self, message),
            exporting=True,
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.process_button),
        )
        return output

    def _skip(self):
        records = list(self.records or self.session.current_records)
        if not project_skip(self, "peak", records, records_stage(records)):
            return
        QMessageBox.information(
            self,
            "分析流程结束",
            "区间寻峰分析已结束。当前内存中的处理结果保持不变，可返回前面页面查看或导出。",
        )
