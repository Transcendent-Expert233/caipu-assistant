# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gui.spectrum_analysis.analysis_worker import AnalysisWorker
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    ImageExportSizeWidget,
    MetadataConflictDialogTable,
    PlotRangeWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    set_uniform_button_width,
    session_revision,
    accept_analysis_result_for_revision,
)
from gui.spectrum_analysis.cosmic_review_dialog import CosmicReviewDialog
from gui.widgets.log_panel import LogPanel
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    NoWheelSpinBox,
)
from utils.output_paths import unique_timestamped_output_dir
from processing.experiment_type import record_experiment_type_number
from processing.axis_conversion import (
    display_range_to_ir_range,
    ir_limits_to_display_limits,
)
from processing.cosmic_ray import correct_cosmic_rays, detect_cosmic_rays
from processing.excel_io import export_records_to_excel
from processing.plot_export import export_record_plots
from processing.spectrum_importer import load_spe_records
from processing.spectrum_models import SpectrumRecord
from processing.time_normalization import (
    normalization_metadata_issues,
    normalize_frames_to_target_time,
    record_normalization_parameters,
    resolve_normalization_parameters,
)


def _detached_record(record):
    """为后台分析建立独立记录。

    原始坐标与 Frame 作为只读数组共享；元数据和各处理阶段数组独立复制，
    使后台计算与界面当前记录保持清晰的数据边界。
    """

    copied = SpectrumRecord(
        source_path=Path(record.source_path),
        display_name=str(record.display_name),
        wavelength_nm=np.asarray(record.wavelength_nm, dtype=float),
        ir_wavenumber_cm=np.asarray(record.ir_wavenumber_cm, dtype=float),
        raw_frames=np.asarray(record.raw_frames, dtype=float),
        metadata=dict(record.metadata),
        conflicts=list(record.conflicts),
        error=str(record.error or ""),
        selected=bool(record.selected),
    )
    copied.cosmic_masks = (
        None if record.cosmic_masks is None else np.asarray(record.cosmic_masks, dtype=bool).copy()
    )
    copied.cleaned_frames = (
        None if record.cleaned_frames is None else np.asarray(record.cleaned_frames, dtype=float).copy()
    )
    copied.normalized_frames = (
        None if record.normalized_frames is None else np.asarray(record.normalized_frames, dtype=float).copy()
    )
    copied.final_spectrum = (
        None if record.final_spectrum is None else np.asarray(record.final_spectrum, dtype=float).copy()
    )
    return copied


def _detect_batch(
    records,
    sigma_threshold,
    kernel_size,
    max_width,
    progress=None,
):
    working_records = [_detached_record(record) for record in records]
    valid = [record for record in working_records if record.is_valid and record.selected]
    total = len(valid)
    for index, record in enumerate(valid, start=1):
        if progress:
            progress(index - 1, total, f"正在检测宇宙射线：{record.display_name}")
        record.metadata["excluded_frame_indices"] = []
        record.metadata["excluded_frame_count"] = 0
        record.cosmic_masks = detect_cosmic_rays(
            record.raw_frames,
            sigma_threshold=sigma_threshold,
            kernel_size=kernel_size,
            max_width=max_width,
        )
        record.metadata["cosmic_detection_algorithm"] = (
            "shared_peak_consistency_cross_frame_v5"
            if record.frame_count > 1
            else "thumbnail_salience_single_frame_v4"
        )
        record.metadata["cosmic_cross_frame_comparison_used"] = bool(
            record.frame_count > 1
        )
        record.metadata["cosmic_detected_points_per_frame"] = [
            int(value) for value in record.cosmic_masks.sum(axis=1)
        ]
    if progress:
        progress(total, total, "宇宙射线自动判定完成")
    return working_records


def _correct_batch(records, progress=None):
    # 核验结果先复制到 worker 私有记录中，后台修复只操作线程自己的可变数据。
    working_records = [_detached_record(record) for record in records]
    valid = [record for record in working_records if record.is_valid and record.selected]
    total = len(valid)
    output = []
    for index, record in enumerate(valid, start=1):
        if progress:
            progress(index - 1, total, f"正在修复宇宙射线：{record.display_name}")
        if record.cosmic_masks is None:
            record.cosmic_masks = record.raw_frames.astype(bool) & False

        excluded = set()
        for value in record.metadata.get("excluded_frame_indices", []) or []:
            try:
                frame_index = int(value)
            except Exception:
                continue
            if 0 <= frame_index < record.frame_count:
                excluded.add(frame_index)
        keep_indices = [
            frame_index for frame_index in range(record.frame_count)
            if frame_index not in excluded
        ]
        record.metadata["excluded_frame_indices"] = sorted(excluded)
        record.metadata["excluded_frame_count"] = len(excluded)
        record.metadata["used_frame_indices_after_review"] = [
            frame_index + 1 for frame_index in keep_indices
        ]
        record.metadata["used_frame_count_after_review"] = len(keep_indices)

        if not keep_indices:
            record.cleaned_frames = np.empty((0, record.point_count), dtype=float)
            record.normalized_frames = None
            record.final_spectrum = None
            record.metadata["cosmic_repaired_point_count"] = 0
            record.metadata["processing_stage"] = "excluded_no_valid_frames"
            record.metadata["excluded_from_downstream"] = True
            continue

        raw_frames = np.asarray(record.raw_frames, dtype=float)[keep_indices]
        masks = np.asarray(record.cosmic_masks, dtype=bool)[keep_indices]
        record.cleaned_frames = correct_cosmic_rays(raw_frames, masks)
        record.normalized_frames = None
        record.final_spectrum = None
        record.metadata["cosmic_repaired_point_count"] = int(masks.sum())
        record.metadata["processing_stage"] = "cosmic_cleaned"
        record.metadata["excluded_from_downstream"] = False
        output.append(record)
    if progress:
        progress(total, total, "宇宙射线修复完成")
    return output, working_records


def _normalize_batch(
    records,
    manual_defaults_enabled,
    manual_exposure,
    manual_epf,
    manual_mode,
    target_seconds,
    progress=None,
):
    valid = [_detached_record(record) for record in records if record.is_valid]
    total = len(valid)
    for index, record in enumerate(valid, start=1):
        if progress:
            progress(index - 1, total, f"正在时间归一化：{record.display_name}")
        if record.cleaned_frames is None:
            raise ValueError(f"{record.display_name} 尚未完成宇宙射线处理。")

        try:
            parameters = resolve_normalization_parameters(
                record.metadata,
                manual_defaults_enabled=bool(manual_defaults_enabled),
                manual_exposure_seconds=float(manual_exposure),
                manual_exposures_per_frame=int(manual_epf),
                manual_combination_mode=str(manual_mode),
            )
        except ValueError as exc:
            raise ValueError(f"{record.display_name}：{exc}") from exc

        record.normalized_frames, record.final_spectrum = normalize_frames_to_target_time(
            record.cleaned_frames,
            exposure_seconds=parameters.exposure_seconds,
            exposures_per_frame=parameters.exposures_per_frame,
            combination_mode=parameters.combination_mode,
            target_seconds=float(target_seconds),
        )
        record_normalization_parameters(record.metadata, parameters)
        record.metadata["target_normalization_seconds"] = float(target_seconds)
        record.metadata["processing_stage"] = "cosmic_time_normalized"

    if progress:
        progress(total, total, "时间归一化与帧平均完成")
    return valid


def _export_first_stage_bundle(
    records,
    output_folder,
    export_processed_excel,
    export_plots,
    x_limits,
    high_on_left,
    settings_payload,
    error_rows,
    figure_size=None,
    x_axis_mode="ir_wavenumber_cm",
    progress=None,
):
    """后台按用户勾选内容导出第一阶段结果。"""

    output_folder = Path(output_folder)
    output_folder.mkdir(parents=True, exist_ok=True)

    tasks = []
    if export_processed_excel:
        tasks.append("processed_excel")
    if export_plots:
        tasks.append("plots")
    tasks.append("metadata")
    total = len(tasks)
    current = 0

    if export_processed_excel:
        if progress:
            progress(current, total, "正在导出处理结果 Excel……")
        export_records_to_excel(
            records,
            output_folder / "processing_results.xlsx",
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
            output_folder / "images",
            x_lower=None if x_limits is None else x_limits[0],
            x_upper=None if x_limits is None else x_limits[1],
            x_high_on_left=bool(high_on_left),
            figure_size=figure_size,
            x_axis_mode=x_axis_mode,
        )
        current += 1

    if progress:
        progress(current, total, "正在写入处理设置和错误清单……")
    settings_payload = dict(settings_payload or {})
    settings_payload["app_version"] = APP_VERSION
    (output_folder / "processing_settings.json").write_text(
        json.dumps(settings_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if error_rows:
        error_frame = pd.DataFrame(error_rows)
        error_frame["app_version"] = APP_VERSION
        error_frame.to_excel(output_folder / "import_errors.xlsx", index=False)
    current += 1
    if progress:
        progress(current, total, "第一阶段结果导出完成")
    return str(output_folder)


class ImportCosmicPage(QWidget):
    records_changed = Signal()
    request_next_page = Signal()

    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.pending_paths: list[Path] = []
        self.worker = None
        self._worker_task = None
        self._worker_expected_revision = None
        self._busy = False
        self._pending_detected_records = None
        self._last_progress_log_key = None
        self._table_population_records = []
        self._table_population_index = 0
        self._table_population_active = False
        self._pending_load_summary = None
        self._pending_normalization_count = 0
        # 人工核验窗口中的横坐标显示设置会同步到第一阶段谱图导出。
        self._review_axis_mode = "ir_wavenumber_cm"
        self._review_high_on_left = False
        self._build_ui()
        self._connect_signals()
        self._update_manual_default_controls()
        self._update_action_states()

    @staticmethod
    def _style_group(group):
        group.setStyleSheet(
            "QGroupBox {font-size: 12pt; font-weight: bold;}"
            "QGroupBox * {font-size: 9.75pt; font-weight: normal;}"
        )

    @staticmethod
    def _style_subgroup(group):
        group.setStyleSheet(
            "QGroupBox {font-size: 10.5pt; font-weight: bold;}"
            "QGroupBox * {font-size: 9.75pt; font-weight: normal;}"
        )

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel("1. 宇宙射线去除、时间归一化与帧平均")
        title.setStyleSheet("font-size: 14.25pt; font-weight: bold;")
        note = QLabel(
            "逐 Frame 去除宇宙射线，再进行时间归一化和有效 Frame 平均；后续分析以每个 SPE 的帧平均最终谱为准。"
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

        # A. 文件选择与读取
        file_group = QGroupBox("A. 选择并读取 SPE")
        self._style_group(file_group)
        file_layout = QVBoxLayout(file_group)
        file_buttons = QHBoxLayout()
        self.select_folder_button = QPushButton("选择 SPE 文件夹")
        self.recursive_check = QCheckBox("包含子文件夹")
        self.select_files_button = QPushButton("选择 SPE 文件")
        self.clear_button = QPushButton("清空本页数据")
        self.load_button = QPushButton("读取所选 SPE")
        set_uniform_button_width(
            self.select_folder_button,
            self.select_files_button,
            self.clear_button,
            self.load_button,
            width=150,
        )
        self.select_folder_button.setToolTip(
            "选择一个文件夹，并加入其中的 SPE 文件。是否递归搜索由右侧复选框决定。"
        )
        self.recursive_check.setToolTip(
            "勾选后，选择文件夹时还会搜索其所有子文件夹中的 SPE 文件。"
        )
        self.select_files_button.setToolTip("直接选择一张或多张 SPE 文件。")
        self.clear_button.setToolTip("清空本页文件清单和本阶段生成的结果，不影响原始 SPE 文件。")
        self.load_button.setToolTip(
            "读取已选择的 SPE 数据、波长横坐标和采集元数据，并检查外部信息是否冲突。"
        )
        file_buttons.addWidget(self.select_folder_button)
        file_buttons.addWidget(self.recursive_check)
        file_buttons.addSpacing(16)
        file_buttons.addWidget(self.select_files_button)
        file_buttons.addWidget(self.clear_button)
        file_buttons.addStretch()

        self.nir_label = QLabel("默认近红外波长：")
        self.nir_label.setStyleSheet("color:#c62828;font-weight:bold;")
        self.nir_label.setToolTip(
            "当文件没有记录近红外波长时，用此值把 SFG 波长换算为红外波数。"
        )
        self.nir_spin = NoWheelDoubleSpinBox()
        self.nir_spin.setRange(1.0, 10000.0)
        self.nir_spin.setDecimals(3)
        self.nir_spin.setSingleStep(0.1)
        self.nir_spin.setSuffix(" nm")
        self.nir_spin.setValue(
            float(self.config_manager.get("nir_wavelength_nm", 800.0))
        )
        self.nir_spin.setToolTip(
            "仅在 SPE、同名 JSON 或清单中缺少近红外波长时使用。"
            "修改此值不会改写原始 SPE。"
        )
        file_buttons.addWidget(self.nir_label)
        file_buttons.addWidget(self.nir_spin)
        file_buttons.addWidget(self.load_button)
        file_layout.addLayout(file_buttons)

        self.file_table = QTableWidget(0, 9)
        self.file_table.setHorizontalHeaderLabels(
            [
                "处理",
                "文件",
                "Frame 数",
                "点数",
                "曝光时间 / s",
                "每帧曝光次数",
                "组合方式",
                "元数据",
                "状态",
            ]
        )
        self.file_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.file_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.file_table.setMinimumHeight(230)
        self.file_table.setToolTip(
            "勾选需要处理的文件。采集参数发生冲突时，最终值优先采用 SPE 直接读取结果。"
            "将鼠标停在文件名或相关单元格上可查看完整内容，表格可横向滚动浏览各列信息。"
        )
        self.file_table.setWordWrap(False)
        self.file_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.file_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        )
        table_header = self.file_table.horizontalHeader()
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.file_table.setColumnWidth(1, 900)
        for column in range(2, 8):
            table_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        table_header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        file_layout.addWidget(self.file_table)
        file_action = QHBoxLayout()
        self.select_all_button = QPushButton("全选")
        self.select_none_button = QPushButton("取消全选")
        self.conflict_button = QPushButton("查看元数据冲突")
        self.file_count_label = QLabel("尚未读取文件")
        self.select_all_button.setToolTip("勾选清单中所有读取正常的 SPE。")
        self.select_none_button.setToolTip("取消所有文件的处理勾选。")
        self.conflict_button.setToolTip(
            "查看 SPE、同名 JSON、manifest 和文件名之间不一致的采集参数。"
        )
        file_action.addWidget(self.select_all_button)
        file_action.addWidget(self.select_none_button)
        file_action.addWidget(self.conflict_button)
        file_action.addStretch()
        file_action.addWidget(self.file_count_label)
        file_layout.addLayout(file_action)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        file_layout.addWidget(self.experiment_type_selector)
        layout.addWidget(file_group)

        # B. 宇宙射线去除
        cosmic_group = QGroupBox("B. 宇宙射线去除")
        self._style_group(cosmic_group)
        cosmic_layout = QVBoxLayout(cosmic_group)

        mode_box = QGroupBox("处理模式")
        self._style_subgroup(mode_box)
        mode_layout = QHBoxLayout(mode_box)
        self.auto_radio = QRadioButton("信任程序自动处理")
        self.review_radio = QRadioButton("自动判定后人工核验")
        self.review_radio.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.auto_radio)
        self.mode_group.addButton(self.review_radio)
        self.auto_radio.setToolTip(
            "自动判定并修复候选点，不打开人工核验窗口。单 Frame 数据误判风险更高。"
        )
        self.review_radio.setToolTip(
            "自动判定后打开人工核验窗口，可逐点增删候选点或直接弃用失效 Frame。"
        )
        mode_layout.addWidget(self.auto_radio)
        mode_layout.addSpacing(24)
        mode_layout.addWidget(self.review_radio)
        mode_layout.addStretch()
        cosmic_layout.addWidget(mode_box)

        parameter_box = QGroupBox("宇宙射线去除参数设置")
        self._style_subgroup(parameter_box)
        parameter_layout = QGridLayout(parameter_box)
        self.sigma_label = QLabel("检测阈值 / robust σ：")
        self.sigma_spin = NoWheelDoubleSpinBox()
        self.sigma_spin.setRange(2.0, 100.0)
        self.sigma_spin.setDecimals(1)
        self.sigma_spin.setValue(10.0)
        self.sigma_spin.setFixedWidth(95)
        sigma_tip = (
            "控制宇宙射线候选需要达到的异常显著程度。多 Frame 数据会同时比较其他 Frame："
            "在多张 Frame 中重复出现的真实尖锐谱峰会结合局部峰面积和峰形进行保护，"
            "当前 Frame 独有的窄尖异常才会继续进入候选。调低可检出更多较弱异常，"
            "调高会优先保留更突出的异常。推荐默认 10.0。"
        )
        self.sigma_label.setToolTip(sigma_tip)
        self.sigma_spin.setToolTip(sigma_tip)

        self.kernel_label = QLabel("局部中值窗口：")
        self.kernel_spin = NoWheelSpinBox()
        self.kernel_spin.setRange(3, 51)
        self.kernel_spin.setSingleStep(2)
        self.kernel_spin.setValue(15)
        self.kernel_spin.setFixedWidth(85)
        kernel_tip = (
            "局部基线估计窗口。较小值更保留窄结构，较大值更强调孤立尖峰；过大会增加误判风险。默认 15 点。"
        )
        self.kernel_label.setToolTip(kernel_tip)
        self.kernel_spin.setToolTip(kernel_tip)

        self.max_width_label = QLabel("宇宙射线最大连续宽度：")
        self.max_width_spin = NoWheelSpinBox()
        self.max_width_spin.setRange(1, 31)
        self.max_width_spin.setValue(15)
        self.max_width_spin.setFixedWidth(85)
        width_tip = (
            "限制单个宇宙射线最多连续修复的数据点数。过小可能残留尖峰两侧，过大可能误伤真实结构。默认 15 点。"
        )
        self.max_width_label.setToolTip(width_tip)
        self.max_width_spin.setToolTip(width_tip)

        parameter_layout.addWidget(self.sigma_label, 0, 0)
        parameter_layout.addWidget(self.sigma_spin, 0, 1)
        parameter_layout.addWidget(self.kernel_label, 0, 2)
        parameter_layout.addWidget(self.kernel_spin, 0, 3)
        parameter_layout.addWidget(self.max_width_label, 0, 4)
        parameter_layout.addWidget(self.max_width_spin, 0, 5)
        parameter_layout.setColumnStretch(6, 1)
        cosmic_layout.addWidget(parameter_box)

        cosmic_action = QHBoxLayout()
        self.cosmic_process_button = QPushButton("开始宇宙射线处理")
        self.cosmic_process_button.setStyleSheet(
            "QPushButton {background:#2e7d32;color:white;font-size:11.25pt;"
            "font-weight:bold;padding:8px 14px;border-radius:5px;}"
        )
        self.cosmic_process_button.setToolTip(
            "按当前参数检测宇宙射线。人工核验模式下会先打开核验窗口；"
            "确认后只执行宇宙射线修复，不进行时间归一化。"
        )
        cosmic_action.addStretch()
        cosmic_action.addWidget(self.cosmic_process_button)
        cosmic_layout.addLayout(cosmic_action)
        layout.addWidget(cosmic_group)

        # C. 时间归一化与帧平均
        normalize_group = QGroupBox("C. 时间归一化与帧平均")
        self._style_group(normalize_group)
        normalize_layout = QGridLayout(normalize_group)
        self.target_time_spin = NoWheelDoubleSpinBox()
        self.target_time_spin.setRange(0.001, 86400.0)
        self.target_time_spin.setDecimals(3)
        self.target_time_spin.setValue(1.0)
        self.target_time_spin.setSuffix(" s")
        self.target_time_spin.setToolTip(
            "将每个 frame 换算为该目标时间对应的探测器计数，然后对同一 SPE 的所有 frame 求平均。"
        )
        normalize_layout.addWidget(QLabel("目标归一化时间："), 0, 0)
        normalize_layout.addWidget(self.target_time_spin, 0, 1)
        count_note = QLabel("输出量为探测器 counts / 目标时间，不等同于绝对光子数。")
        count_note.setWordWrap(True)
        normalize_layout.addWidget(count_note, 0, 2, 1, 4)

        self.manual_default_enable_check = QCheckBox("SPE 缺失采集参数时启用人工默认值")
        self.manual_default_enable_check.setChecked(False)
        self.manual_default_enable_check.setToolTip(
            "勾选后，当文件缺少曝光时间、每帧曝光次数或组合方式时，使用下方人工默认值补充缺失项。"
            "文件中已经读取到的采集参数保持原值。"
        )
        normalize_layout.addWidget(self.manual_default_enable_check, 1, 0, 1, 6)

        self.manual_default_exposure_label = QLabel("曝光时间：")
        self.manual_default_exposure_spin = NoWheelDoubleSpinBox()
        self.manual_default_exposure_spin.setRange(0.001, 86400.0)
        self.manual_default_exposure_spin.setDecimals(3)
        self.manual_default_exposure_spin.setValue(1.0)
        self.manual_default_exposure_spin.setSuffix(" s")
        self.manual_default_exposure_spin.setToolTip(
            "文件缺少曝光时间时使用该值，表示单次曝光时间。"
        )

        self.manual_default_epf_label = QLabel("每帧曝光次数：")
        self.manual_default_epf_spin = NoWheelSpinBox()
        self.manual_default_epf_spin.setRange(1, 100000)
        self.manual_default_epf_spin.setValue(1)
        self.manual_default_epf_spin.setToolTip(
            "每个保存 frame 内包含的曝光次数。设为 1 时无需选择 Average 或 Sum。"
        )

        self.manual_default_mode_label = QLabel("组合方式：")
        self.manual_default_mode_combo = NoWheelComboBox()
        self.manual_default_mode_combo.addItem("Average", "average")
        self.manual_default_mode_combo.addItem("Sum", "sum")
        self.manual_default_mode_combo.setToolTip(
            "每帧曝光次数大于 1 时请选择组合方式：Average 表示多次曝光取平均，Sum 表示多次曝光求和。"
        )
        normalize_layout.addWidget(self.manual_default_exposure_label, 2, 0)
        normalize_layout.addWidget(self.manual_default_exposure_spin, 2, 1)
        normalize_layout.addWidget(self.manual_default_epf_label, 2, 2)
        normalize_layout.addWidget(self.manual_default_epf_spin, 2, 3)
        normalize_layout.addWidget(self.manual_default_mode_label, 2, 4)
        normalize_layout.addWidget(self.manual_default_mode_combo, 2, 5)

        missing_note = QLabel(
            "采集参数来自 SPE、同名 JSON、manifest 或文件名。来源之间存在差异时会显示冲突；"
            "人工默认值用于补充没有读取到的参数。"
        )
        missing_note.setWordWrap(True)
        missing_note.setStyleSheet("color: #8a5a00;")
        normalize_layout.addWidget(missing_note, 3, 0, 1, 6)

        normalize_action = QHBoxLayout()
        self.normalize_button = QPushButton("开始时间归一化与帧平均")
        self.normalize_button.setStyleSheet(
            "QPushButton {background:#2e7d32;color:white;font-size:11.25pt;"
            "font-weight:bold;padding:8px 14px;border-radius:5px;}"
        )
        self.normalize_button.setToolTip(
            "对已经完成宇宙射线修复的每个 frame 进行时间归一化，"
            "再把同一 SPE 的所有 frame 求平均为一张最终谱。"
        )
        normalize_action.addStretch()
        normalize_action.addWidget(self.normalize_button)
        normalize_layout.addLayout(normalize_action, 4, 0, 1, 6)
        layout.addWidget(normalize_group)

        # D. 输出与下一阶段
        output_group = QGroupBox("D. 输出与后续步骤")
        self._style_group(output_group)
        output_layout = QGridLayout(output_group)
        output_layout.addWidget(QLabel("导出图横坐标设置："), 0, 0)
        self.output_plot_range = PlotRangeWidget()
        output_layout.addWidget(self.output_plot_range, 0, 1, 1, 5)

        output_layout.addWidget(QLabel("导出图片尺寸 / 长宽比："), 1, 0)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        output_layout.addWidget(self.export_image_size, 1, 1, 1, 5)

        output_content_label = QLabel("导出内容：")
        self.export_processed_check = QCheckBox("处理结果Excel")
        self.export_processed_check.setChecked(True)
        self.export_processed_check.setToolTip(
            "导出 processing_results.xlsx，保存本阶段处理结果。文件包含处理后的 Frame 数据，"
            "并以时间归一化和帧平均后的 Final Intensity 作为后续分析主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip(
            "在 images 子文件夹中仅导出每个 SPE 时间归一化并完成有效 Frame 平均后的最终谱图。"
        )
        self.export_to_source_check = QCheckBox("在原目录导出当前结果")
        self.export_to_source_check.setChecked(True)
        self.export_to_source_check.setToolTip(
            "勾选后，点击“导出”会在输入文件的原目录新建 cosmic_time_processed_日期时间 文件夹。"
            "不勾选时，点击“导出”会让你选择导出位置，并在所选位置新建结果文件夹。"
        )
        output_layout.addWidget(output_content_label, 2, 0)
        output_layout.addWidget(self.export_processed_check, 2, 1)
        output_layout.addWidget(self.export_plot_check, 2, 2)
        output_layout.addWidget(self.export_to_source_check, 2, 3, 1, 3)

        action = QHBoxLayout()
        self.export_button = QPushButton("导出")
        self.export_button.setEnabled(False)
        self.export_button.setStyleSheet(
            "QPushButton {background:#2e7d32;color:white;font-size:11.25pt;"
            "font-weight:bold;padding:8px 22px;border-radius:5px;}"
        )
        self.export_button.setToolTip(
            "按上方勾选内容导出。勾选“在原目录导出当前结果”时在原目录新建结果子文件夹；"
            "未勾选时选择导出位置。"
        )
        self.next_button = QPushButton("继续进行背景扣除")
        self.next_button.setEnabled(False)
        self.next_button.setToolTip("把当前最终谱传递到第二阶段背景扣除页面。")
        action.addStretch()
        action.addWidget(self.export_button)
        action.addWidget(self.next_button)
        output_layout.addLayout(action, 3, 0, 1, 6)
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        self.log_panel.setMinimumHeight(170)
        layout.addWidget(self.log_panel)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _connect_signals(self):
        self.select_folder_button.clicked.connect(self._select_folder)
        self.select_files_button.clicked.connect(self._select_files)
        self.clear_button.clicked.connect(self._clear)
        self.load_button.clicked.connect(self._load)
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.select_none_button.clicked.connect(lambda: self._set_all_checked(False))
        self.experiment_type_selector.selection_requested.connect(
            self._set_checked_experiment_types
        )
        self.conflict_button.clicked.connect(self._show_conflicts)
        self.cosmic_process_button.clicked.connect(self._start_detection)
        self.normalize_button.clicked.connect(self._start_normalization)
        self.export_button.clicked.connect(self._export_current)
        self.next_button.clicked.connect(lambda _checked=False: self.request_next_page.emit())
        self.file_table.itemChanged.connect(self._table_item_changed)
        self.manual_default_enable_check.toggled.connect(self._update_manual_default_controls)
        self.manual_default_epf_spin.valueChanged.connect(self._update_manual_default_controls)

        # 参数变更按处理依赖关系重置结果：宇宙射线设置重建第一阶段结果，
        # 时间归一化设置保留 cosmic_cleaned，并从归一化阶段重新计算。
        for widget in (self.sigma_spin, self.kernel_spin, self.max_width_spin):
            widget.valueChanged.connect(self._invalidate_cosmic_settings)
        self.auto_radio.toggled.connect(self._invalidate_cosmic_settings)
        self.review_radio.toggled.connect(self._invalidate_cosmic_settings)
        self.target_time_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_enable_check.toggled.connect(self._invalidate_normalization_settings)
        self.manual_default_exposure_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_epf_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_mode_combo.currentIndexChanged.connect(self._invalidate_normalization_settings)


    def _invalidate_cosmic_settings(self, *_args):
        """宇宙射线参数或核验模式变化后重置第一阶段处理结果。"""
        if self._busy:
            return
        if not (self.session.cosmic_cleaned_records or self.session.time_normalized_records):
            return
        self.session.set_stage("imported", self.session.imported_records)
        self.records_changed.emit()
        self._update_action_states()
        self.log_panel.append(
            "宇宙射线参数或核验模式已修改，第一阶段结果已重置，请重新处理。"
        )

    def _invalidate_normalization_settings(self, *_args):
        """目标时间或人工默认参数变化后重置时间归一化及其下游结果。"""
        if self._busy or not self.session.time_normalized_records:
            return
        cosmic_records = list(self.session.cosmic_cleaned_records)
        if cosmic_records:
            self.session.set_stage("cosmic_cleaned", cosmic_records)
        else:
            self.session.set_stage("imported", self.session.imported_records)
        self.records_changed.emit()
        self._update_action_states()
        self.log_panel.append(
            "时间归一化参数已修改，当前归一化结果已重置，请重新执行 C 区域。"
        )

    def _update_manual_default_controls(self):
        if not hasattr(self, "manual_default_enable_check"):
            return
        enabled = self.manual_default_enable_check.isChecked()
        for widget in (
            self.manual_default_exposure_label,
            self.manual_default_exposure_spin,
            self.manual_default_epf_label,
            self.manual_default_epf_spin,
        ):
            widget.setEnabled(enabled)
        mode_enabled = enabled and self.manual_default_epf_spin.value() > 1
        self.manual_default_mode_label.setEnabled(mode_enabled)
        self.manual_default_mode_combo.setEnabled(mode_enabled)

    def _update_action_states(self):
        has_imported = any(
            record.is_valid and record.selected
            for record in self.session.imported_records
        )
        has_cosmic = bool(self.session.cosmic_cleaned_records)
        has_normalized = bool(self.session.time_normalized_records)
        self.load_button.setEnabled(not self._busy)
        self.cosmic_process_button.setEnabled(not self._busy and has_imported)
        self.normalize_button.setEnabled(not self._busy and has_cosmic)
        self.export_button.setEnabled(not self._busy and has_normalized)
        self.next_button.setEnabled(not self._busy and has_normalized)

    def _set_busy(self, busy, text=""):
        self._busy = bool(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
            if text:
                self.progress.setFormat(text)
        self.select_folder_button.setEnabled(not busy)
        self.select_files_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.file_table.setEnabled(not busy)
        for widget in (
            self.nir_spin,
            self.auto_radio, self.review_radio,
            self.sigma_spin, self.kernel_spin, self.max_width_spin,
            self.target_time_spin, self.manual_default_enable_check,
            self.manual_default_exposure_spin, self.manual_default_epf_spin, self.manual_default_mode_combo,
        ):
            widget.setEnabled(not busy)
        if not busy:
            self._update_manual_default_controls()
        self._update_action_states()

    def _select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择包含 SPE 的文件夹")
        if not folder:
            return
        root = Path(folder)
        iterator = (
            root.rglob("*.spe")
            if self.recursive_check.isChecked()
            else root.glob("*.spe")
        )
        self._add_paths(sorted(iterator))

    def _select_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择 SPE 文件",
            "",
            "SPE files (*.spe)",
        )
        self._add_paths(paths)

    def _add_paths(self, paths):
        # 保留 QFileDialog 返回的路径文本，使网络盘和云占位文件沿用用户实际选择的路径。
        def path_key(value):
            return os.path.normcase(os.path.abspath(os.fspath(value)))

        existing = {path_key(path) for path in self.pending_paths}
        missing = []
        for value in paths:
            path = Path(value).expanduser()
            if path.suffix.lower() != ".spe":
                continue
            if not path.is_file():
                missing.append(str(path))
                continue
            key = path_key(path)
            if key not in existing:
                self.pending_paths.append(path)
                existing.add(key)
        self.file_count_label.setText(f"已选择 {len(self.pending_paths)} 个 SPE，尚未读取")
        self.log_panel.append(f"当前待读取 SPE：{len(self.pending_paths)} 个")
        if missing:
            QMessageBox.warning(
                self,
                "部分 SPE 无法访问",
                "下列文件在加入列表时已经不存在或无法访问，因此没有加入：\n"
                + "\n".join(missing[:12])
                + (f"\n……另有 {len(missing)-12} 个" if len(missing) > 12 else ""),
            )

    def _clear(self):
        has_data = bool(
            self.pending_paths
            or self.session.imported_records
            or self.session.cosmic_cleaned_records
            or self.session.time_normalized_records
        )
        if not confirm_clear_loaded_data(
            self, has_data, "第一阶段已选择文件、处理结果以及由本阶段产生的下游流程状态"
        ):
            return
        self.pending_paths = []
        self.session.set_stage("imported", [])
        self.records_changed.emit()
        self.file_table.setRowCount(0)
        self.experiment_type_selector.set_records([])
        self.file_count_label.setText("尚未读取文件")
        self._update_action_states()
        self.log_panel.append("已清空第一阶段文件与处理结果。")

    def _load(self):
        if not self.pending_paths:
            QMessageBox.warning(self, "没有文件", "请先选择 SPE 文件夹或 SPE 文件。")
            return
        missing = [str(path) for path in self.pending_paths if not Path(path).is_file()]
        if missing:
            QMessageBox.warning(
                self,
                "SPE 文件已移动或不可访问",
                "选择文件后，有文件被移动、删除或当前无法访问。为保证整批数据完整读取，本次读取已取消。\n\n"
                + "\n".join(missing[:12])
                + (f"\n……另有 {len(missing)-12} 个" if len(missing) > 12 else "")
                + "\n\n请点击“清空”后重新选择正确文件。",
            )
            return
        self.config_manager.set("nir_wavelength_nm", float(self.nir_spin.value()))
        self._set_busy(True, "正在读取 SPE 文件……")
        self._worker_task = "load"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            load_spe_records,
            self.pending_paths,
            float(self.nir_spin.value()),
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(
            self.worker, self._on_loaded,
            expected_revision=self._worker_expected_revision,
            task_label="SPE 读取",
        )
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _connect_guarded_worker_result(
        self, worker, handler, *, expected_revision=None, task_label="后台任务"
    ):
        """只提交与当前分析状态一致的后台结果。"""

        def guarded(result):
            try:
                if expected_revision is not None and not accept_analysis_result_for_revision(
                    self, self.log_panel, self.session, expected_revision, task_label
                ):
                    return
                handler(result)
            except Exception as exc:
                self._on_worker_error(
                    f"结果处理回调异常：{type(exc).__name__}: {exc}"
                )
        worker.result_ready.connect(guarded)

    def _on_progress(self, current, total, message):
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(current)
        self.progress.setFormat(message)

        # 大批量任务按约 20 个节点写入日志，进度条持续显示当前文件，
        # 从而把日志重绘开销控制在稳定范围内。
        if total <= 0:
            should_log = True
        else:
            step = max(1, total // 20)
            should_log = current in {0, total} or current % step == 0
        key = (self._worker_task, int(current), int(total), str(message))
        if should_log and key != self._last_progress_log_key:
            self.log_panel.append(message)
            self._last_progress_log_key = key

    def _on_loaded(self, records):
        self.session.set_stage("imported", records)
        self.records_changed.emit()
        valid = sum(record.is_valid for record in records)
        errors = len(records) - valid
        conflicts = sum(len(record.conflicts) for record in records)
        self._pending_load_summary = (len(records), valid, errors, conflicts)
        self._begin_populate_table(records)

    def _begin_populate_table(self, records):
        """分批填充文件表，使大量 QTableWidgetItem 的创建分散到多个事件循环。"""

        self._table_population_records = list(records)
        self._table_population_index = 0
        self._table_population_active = True
        self._set_busy(True, "正在更新文件列表……")
        self.file_table.blockSignals(True)
        self.file_table.setUpdatesEnabled(False)
        self.file_table.setSortingEnabled(False)
        self.file_table.clearContents()
        self.file_table.setRowCount(len(records))
        self.progress.setRange(0, max(1, len(records)))
        self.progress.setValue(0)
        QTimer.singleShot(0, self._populate_table_chunk)

    def _populate_table_chunk(self):
        records = self._table_population_records
        start = self._table_population_index
        end = min(start + 30, len(records))

        for row in range(start, end):
            record = records[row]
            include_item = QTableWidgetItem("")
            include_item.setFlags(
                include_item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            )
            include_item.setCheckState(
                Qt.CheckState.Checked
                if record.is_valid
                else Qt.CheckState.Unchecked
            )
            self.file_table.setItem(row, 0, include_item)
            metadata = record.metadata
            values = [
                record.display_name,
                record.frame_count or "",
                record.point_count or "",
                metadata.get("exposure_seconds", ""),
                metadata.get("exposures_per_frame", ""),
                metadata.get("frame_combination", ""),
                "冲突" if record.conflicts else "一致/无外部信息",
                record.error or "正常",
            ]
            for column, value in enumerate(values, start=1):
                self.file_table.setItem(
                    row, column, QTableWidgetItem(str(value))
                )
            # 文件名列按当前批次遇到的最长名称逐步扩宽。这样不需要执行
            # resizeColumnsToContents 的全表扫描，同时横向滚动后仍能看到完整文件名。
            name_width = self.file_table.fontMetrics().horizontalAdvance(
                str(record.display_name)
            ) + 48
            if name_width > self.file_table.columnWidth(1):
                self.file_table.setColumnWidth(1, min(name_width, 3200))
            record.selected = record.is_valid

        self._table_population_index = end
        self.progress.setValue(end)
        self.progress.setFormat(
            f"正在更新文件列表：{end}/{len(records)}"
        )
        if end < len(records):
            QTimer.singleShot(0, self._populate_table_chunk)
            return

        self.file_table.setUpdatesEnabled(True)
        self.file_table.blockSignals(False)
        self.file_table.scrollToTop()
        self._table_population_active = False
        self._table_population_records = []

        if self._pending_load_summary is not None:
            total, valid, errors, conflicts = self._pending_load_summary
            self._pending_load_summary = None
            self.file_count_label.setText(
                f"共 {total} 个：正常 {valid}，错误 {errors}，元数据冲突 {conflicts}"
            )
            self.log_panel.append(
                f"SPE 读取完成：正常 {valid} 个，错误 {errors} 个，"
                f"冲突 {conflicts} 项。"
            )
        self.experiment_type_selector.set_records(self.session.imported_records)
        self._set_busy(False)
        self._update_action_states()

    def _invalidate_processed_results(self):
        if self.session.cosmic_cleaned_records or self.session.time_normalized_records:
            self.session.set_stage("imported", self.session.imported_records)
            self.records_changed.emit()
            self.log_panel.append("文件勾选状态已改变，请重新执行宇宙射线处理。")

    def _table_item_changed(self, item):
        if item.column() != 0:
            return
        self.experiment_type_selector.reset_filter()
        row = item.row()
        if 0 <= row < len(self.session.imported_records):
            record = self.session.imported_records[row]
            record.selected = (
                item.checkState() == Qt.CheckState.Checked and record.is_valid
            )
            self._invalidate_processed_results()
            self._update_action_states()

    def _set_all_checked(self, checked):
        self.experiment_type_selector.reset_filter()
        self.file_table.blockSignals(True)
        for row, record in enumerate(self.session.imported_records):
            state = checked and record.is_valid
            item = self.file_table.item(row, 0)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked if state else Qt.CheckState.Unchecked
                )
            record.selected = state
        self.file_table.blockSignals(False)
        self._invalidate_processed_results()
        self._update_action_states()

    def _set_checked_experiment_types(self, type_numbers):
        selected_types = {int(value) for value in (type_numbers or set())}
        self.file_table.blockSignals(True)
        try:
            for row, record in enumerate(self.session.imported_records):
                state = bool(
                    record.is_valid
                    and record_experiment_type_number(record) in selected_types
                )
                item = self.file_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked if state else Qt.CheckState.Unchecked
                    )
                record.selected = state
        finally:
            self.file_table.blockSignals(False)
        self._invalidate_processed_results()
        self._update_action_states()

    def _show_conflicts(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("元数据一致性检查")
        dialog.resize(1100, 500)
        layout = QVBoxLayout(dialog)
        note = QLabel(
            "曝光时间、frame 数、每帧曝光次数和 Sum/Average 不一致时，"
            "最终值按 SPE 文件直接读取结果优先。"
        )
        note.setWordWrap(True)
        table = MetadataConflictDialogTable()
        table.set_records(self.session.imported_records)
        close_button = QPushButton("关闭")
        close_button.setToolTip("关闭元数据冲突查看窗口。")
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(note)
        layout.addWidget(table)
        layout.addWidget(close_button)
        dialog.exec()

    def _start_detection(self):
        selected = [
            record
            for record in self.session.imported_records
            if record.selected and record.is_valid
        ]
        if not selected:
            QMessageBox.warning(self, "没有可处理文件", "请至少勾选一个正常 SPE。")
            return
        kernel = int(self.kernel_spin.value())
        if kernel % 2 == 0:
            kernel += 1
            self.kernel_spin.setValue(kernel)

        # 每次检测都从已载入的原始记录建立新的第一阶段处理链。
        self.session.set_stage("imported", self.session.imported_records)
        self.records_changed.emit()
        self._set_busy(True, "正在自动判定宇宙射线……")
        self._worker_task = "detect"
        self._worker_expected_revision = session_revision(self.session)
        self._pending_detected_records = None
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            _detect_batch,
            self.session.imported_records,
            float(self.sigma_spin.value()),
            kernel,
            int(self.max_width_spin.value()),
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(
            self.worker, self._on_detected,
            expected_revision=self._worker_expected_revision,
            task_label="宇宙射线检测",
        )
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _plot_limits_for_record(self, record, widget, target_axis_mode="ir_wavenumber_cm"):
        """把输出范围转换到最终导出所使用的横坐标单位。"""

        lower, upper, unit, high_left = widget.values()
        if lower is None:
            return None, high_left
        nir = float(record.metadata.get("nir_wavelength_nm") or self.nir_spin.value())
        ir_lower, ir_upper = display_range_to_ir_range(lower, upper, unit, nir)
        ir_limits = (min(ir_lower, ir_upper), max(ir_lower, ir_upper))
        if target_axis_mode == "wavelength_nm":
            display_limits = ir_limits_to_display_limits(
                record, ir_limits, "wavelength_nm", nir
            )
            if display_limits is None:
                return None, False
            return (min(display_limits), max(display_limits)), False
        return ir_limits, high_left

    def _on_detected(self, records):
        """保存检测结果，并在检测任务结束后进入核验与修复阶段。"""

        self._pending_detected_records = records

    def _open_pending_detection_review(self):
        """在检测线程结束后启动核验对话框或自动修复。"""

        records = self._pending_detected_records
        self._pending_detected_records = None
        if records is None:
            return
        QTimer.singleShot(0, lambda data=records: self._review_and_start_correction(data))

    def _review_and_start_correction(self, records):
        selected = [
            record for record in records if record.selected and record.is_valid
        ]
        if not selected:
            self._set_busy(False)
            QMessageBox.warning(self, "没有可处理文件", "没有正常且已勾选的 SPE。")
            return

        if self.review_radio.isChecked():
            dialog = CosmicReviewDialog(
                selected,
                x_limits=None,
                high_on_left=self._review_high_on_left,
                axis_mode=self._review_axis_mode,
                parent=self,
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self.log_panel.append(
                    "用户取消了宇宙射线人工核验，未执行修复。"
                )
                self._set_busy(False)
                self._update_action_states()
                return

            # 核验窗口中的横坐标类型/方向同步到第一阶段正式导出。
            # “使用文件完整横坐标范围”只控制 X 范围，不因预览设置变化而改变。
            self._review_axis_mode = dialog.axis_mode()
            self._review_high_on_left = dialog.high_wavenumber_on_left()
            self.output_plot_range.set_axis_display(
                self._review_axis_mode,
                self._review_axis_mode == "ir_wavenumber_cm"
                and self._review_high_on_left,
            )

        self._start_correction(records)

    def _start_correction(self, records):
        self._set_busy(True, "正在修复宇宙射线……")
        self._worker_task = "correct"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            _correct_batch,
            records,
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(
            self.worker, self._on_cosmic_corrected,
            expected_revision=self._worker_expected_revision,
            task_label="宇宙射线修复",
        )
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _on_cosmic_corrected(self, result):
        """接收修复结果，并用完整核验记录生成处理摘要。"""

        records, reviewed_records = result
        self.session.settings.update(
            {
                "cosmic_sigma_threshold": float(self.sigma_spin.value()),
                "cosmic_kernel_size": int(self.kernel_spin.value()),
                "cosmic_max_width": int(self.max_width_spin.value()),
                "cosmic_review_mode": (
                    "manual_review" if self.review_radio.isChecked() else "automatic"
                ),
                "default_nir_wavelength_nm": float(self.nir_spin.value()),
            }
        )
        self.session.set_stage("cosmic_cleaned", records)
        self.records_changed.emit()
        total_points = sum(
            int(record.metadata.get("cosmic_repaired_point_count", 0) or 0)
            for record in records
        )
        excluded_frames = sum(
            int(record.metadata.get("excluded_frame_count", 0) or 0)
            for record in reviewed_records
            if record.selected and record.is_valid
        )
        skipped_files = [
            record.display_name
            for record in reviewed_records
            if record.selected
            and record.is_valid
            and bool(record.metadata.get("excluded_from_downstream", False))
        ]
        self.log_panel.append(
            f"宇宙射线处理完成：{len(records)} 个 SPE 保留进入后续流程，"
            f"共修复 {total_points} 个候选点；人工弃用 {excluded_frames} 个 Frame。"
        )
        if skipped_files:
            self.log_panel.append(
                "以下 SPE 因全部 Frame 被弃用而不进入后续处理："
                + "；".join(skipped_files)
            )
        self._update_action_states()
        if not records:
            QMessageBox.warning(
                self,
                "没有可继续处理的 Frame",
                "人工核验后，所有已选 SPE 都没有可用 Frame。\n"
                "请重新执行宇宙射线处理并恢复至少一帧后再继续。",
            )
            return
        extra = (
            f"\n有 {len(skipped_files)} 个 SPE 因全部 Frame 被弃用而从后续流程排除。"
            if skipped_files else ""
        )
        QMessageBox.information(
            self,
            "宇宙射线处理完成",
            f"已完成 {len(records)} 个 SPE 的宇宙射线修复；人工弃用 {excluded_frames} 个 Frame。"
            f"{extra}\n请在 C 区域设置目标时间并开始时间归一化与帧平均。",
        )

    def _normalization_issues(self, records):
        if self.manual_default_enable_check.isChecked():
            return []
        issues = []
        for record in records:
            missing = normalization_metadata_issues(record.metadata)
            if missing:
                issues.append(f"{record.display_name}: " + "、".join(missing))
        return issues

    def _start_normalization(self):
        records = list(self.session.cosmic_cleaned_records)
        if not records:
            QMessageBox.warning(self, "尚未处理宇宙射线", "请先完成 B 区域的宇宙射线处理。")
            return
        issues = self._normalization_issues(records)
        if issues:
            preview = "\n".join(issues[:12])
            if len(issues) > 12:
                preview += f"\n……另有 {len(issues) - 12} 个文件"
            QMessageBox.warning(
                self,
                "缺少时间归一化参数",
                "以下文件缺少必要采集参数：\n\n"
                f"{preview}\n\n"
                "请检查元数据，或勾选“SPE 缺失采集参数时启用人工默认值”。",
            )
            return

        manual_mode = (
            "none"
            if self.manual_default_epf_spin.value() == 1
            else str(self.manual_default_mode_combo.currentData())
        )
        self._pending_normalization_count = 0
        self._set_busy(True, "正在时间归一化与帧平均……")
        self._worker_task = "normalize"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            _normalize_batch,
            records,
            bool(self.manual_default_enable_check.isChecked()),
            float(self.manual_default_exposure_spin.value()),
            int(self.manual_default_epf_spin.value()),
            manual_mode,
            float(self.target_time_spin.value()),
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(
            self.worker, self._on_normalized,
            expected_revision=self._worker_expected_revision,
            task_label="时间归一化与帧平均",
        )
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _on_normalized(self, records):
        self.session.settings.update(
            {
                "target_normalization_seconds": float(self.target_time_spin.value()),
                "default_nir_wavelength_nm": float(self.nir_spin.value()),
                "manual_defaults_enabled": bool(
                    self.manual_default_enable_check.isChecked()
                ),
            }
        )
        self.session.set_stage("time_normalized", records)
        self.records_changed.emit()
        self._update_action_states()
        self._pending_normalization_count = len(records)
        self.log_panel.append(
            f"时间归一化与帧平均完成：得到 {len(records)} 张最终谱。"
        )

    def _default_output_parent(self):
        records = list(self.session.time_normalized_records)
        parents = []
        for record in records:
            try:
                parent = Path(record.source_path).parent
            except Exception:
                continue
            if parent not in parents:
                parents.append(parent)
        return parents[0] if parents else Path.cwd()

    def _export_current(self):
        records = list(self.session.time_normalized_records)
        if not records:
            QMessageBox.warning(self, "没有结果", "请先完成时间归一化与帧平均。")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "正在处理", "请等待当前后台任务完成。")
            return

        export_processed = bool(self.export_processed_check.isChecked())
        export_plots = bool(self.export_plot_check.isChecked())
        if not (export_processed or export_plots):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选一种导出内容。")
            return

        if self.export_to_source_check.isChecked():
            parent = choose_original_export_parent(
                self,
                records=records,
                dialog_title="选择第一阶段导出位置",
                source_description="当前第一阶段输入文件",
            )
            if parent is None:
                return
        else:
            folder = QFileDialog.getExistingDirectory(
                self,
                "选择第一阶段导出位置",
                str(self._default_output_parent()),
            )
            if not folder:
                return
            parent = Path(folder)
        output_folder = unique_timestamped_output_dir(parent, "cosmic_time_processed")

        _lower, _upper, export_axis_mode, _output_high_left = self.output_plot_range.values()
        export_axis_mode = str(export_axis_mode or "ir_wavenumber_cm")
        limits, high_left = self._plot_limits_for_record(
            records[0], self.output_plot_range, export_axis_mode
        )
        settings_payload = {
            "app_version": APP_VERSION,
            "stage": "cosmic_time_normalized",
            "target_normalization_seconds": float(
                self.target_time_spin.value()
            ),
            "cosmic_sigma_threshold": float(self.sigma_spin.value()),
            "cosmic_kernel_size": int(self.kernel_spin.value()),
            "cosmic_max_width": int(self.max_width_spin.value()),
            "review_mode": (
                "manual_review"
                if self.review_radio.isChecked()
                else "automatic"
            ),
            "export_x_axis": export_axis_mode,
            "export_high_wavenumber_on_left": bool(
                export_axis_mode == "ir_wavenumber_cm" and high_left
            ),
            "manual_defaults_enabled": bool(
                self.manual_default_enable_check.isChecked()
            ),
            "default_nir_wavelength_nm": float(self.nir_spin.value()),
            "export_results_excel": export_processed,
            "export_processed_plots": export_plots,
            "export_image_size_inches": self.export_image_size.value(),
            "export_to_source_directory": bool(
                self.export_to_source_check.isChecked()
            ),
            "files": [str(record.source_path) for record in records],
        }
        error_rows = [
            {
                "file": record.display_name,
                "source_path": str(record.source_path),
                "error": record.error,
            }
            for record in self.session.imported_records
            if not record.is_valid
        ]

        self._set_busy(True, "正在后台导出第一阶段结果……")
        self._worker_task = "export"
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            _export_first_stage_bundle,
            records,
            output_folder,
            export_processed,
            export_plots,
            limits,
            bool(high_left),
            settings_payload,
            error_rows,
            self.export_image_size.value(),
            export_axis_mode,
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(self.worker, self._on_exported)
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _on_exported(self, output_folder):
        self._pending_normalization_count = 0
        self.log_panel.append(f"第一阶段结果已输出：{output_folder}")
        QMessageBox.information(self, "导出完成", str(output_folder))

    def _show_normalization_completed(self):
        count = int(self._pending_normalization_count)
        self._pending_normalization_count = 0
        if count <= 0:
            return
        QMessageBox.information(
            self,
            "第一阶段完成",
            f"已得到 {count} 张时间归一化并完成 frame 平均的最终谱。\n"
            "现在可以导出、结束本次工作，或继续进行背景扣除。",
        )

    def _on_worker_error(self, message):
        self.log_panel.append(f"处理失败：{message}")
        QMessageBox.critical(self, "处理失败", message)

    def _worker_finished(self):
        finished_worker = self.sender()
        finished_task = self._worker_task
        if finished_worker is not None:
            finished_worker.deleteLater()
        if self.worker is finished_worker:
            self.worker = None
            self._worker_task = None
            self._worker_expected_revision = None

        if finished_task == "detect":
            self._set_busy(False)
            self._open_pending_detection_review()
            return

        if finished_task == "load" and self._table_population_active:
            # 表格仍在分批更新，完成后由 _populate_table_chunk 解除 busy。
            return

        if finished_task == "normalize":
            self._set_busy(False)
            QTimer.singleShot(0, self._show_normalization_completed)
            return

        self._set_busy(False)
