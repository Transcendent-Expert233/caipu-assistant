# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
import stat
from utils.windows_paths import children, disk, external, logical, problem
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gui.spectrum_analysis.step_feedback import show_feedback
from gui.widgets.button_styles import (
    style_auxiliary_action_button,
    style_primary_action_button,
    style_workflow_continue_button,
    style_workflow_export_button,
)

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.file_dialogs import (
    get_open_file_names,
    get_existing_directory,
    get_existing_directories,
)

from gui.spectrum_analysis.analysis_worker import AnalysisWorker
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    metadata_display_value,
    ImageExportSizeWidget,
    MetadataConflictDialogTable,
    PlotRangeWidget,
    SpectrumPreviewWidget,
    choose_original_export_parent,
    confirm_clear_loaded_data,
    set_uniform_button_width,
    create_or_separator,
    session_revision,
    accept_analysis_result_for_revision,
)
from gui.spectrum_analysis.cosmic_review_dialog import CosmicReviewDialog
from gui.widgets.table_layout import (
    apply_table_column_widths,
    configure_scrollable_table,
    configure_table_height_policy,
)
from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    add_workflow_action_row,
    apply_subgroup_box_style,
    create_export_settings_layout,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    NoWheelSpinBox,
)
from utils.output_paths import unique_timestamped_output_dir
from processing.experiment_type import experiment_selection_key, record_experiment_type_number
from processing.axis_conversion import (
    display_range_to_ir_range,
    ir_limits_to_display_limits,
    spectrum_display_axis,
)
from processing.cosmic_ray import (
    DEFAULT_KERNEL_SIZE,
    DEFAULT_MAX_WIDTH,
    DEFAULT_SIGMA_THRESHOLD,
    correct_cosmic_rays,
    cosmic_review_reasons,
    detect_cosmic_rays,
)
from gui.spectrum_analysis.project_export_actions import export_failed, has_extra_output, pick_export_parent, project_export_call
from gui.spectrum_analysis.project_runs import accept_project_batch, can_start_project_step, project_call, result_payload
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


def _discover_spe_files(folders, recursive=True):
    """从所选文件夹收集 SPE 文件；统一处理大小写扩展名、去重和访问错误。"""
    discovered = {}
    errors = []

    def add_candidate(path):
        path = external(path)
        if path.suffix.casefold() != ".spe":
            return
        try:
            if not stat.S_ISREG(disk(path).stat().st_mode):
                return
            key = os.path.normcase(os.path.abspath(os.fspath(path)))
            discovered.setdefault(key, path)
        except (OSError, ValueError) as exc:
            errors.append(problem("检查 SPE 文件失败", path, exc))

    for folder_value in folders:
        folder = external(folder_value)
        try:
            if recursive:
                def on_walk_error(error):
                    errors.append(problem("扫描目录失败", error.filename or folder, error))

                for current_root, _directories, filenames in os.walk(
                    disk(folder), onerror=on_walk_error, followlinks=False
                ):
                    for filename in filenames:
                        add_candidate(logical(current_root) / filename)
            else:
                for path in children(folder):
                    add_candidate(path)
        except (OSError, ValueError) as exc:
            errors.append(problem("扫描目录失败", folder, exc))

    ordered = sorted(
        discovered.values(),
        key=lambda path: os.path.normcase(os.path.abspath(os.fspath(path))),
    )
    return ordered, errors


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
        selected=bool(record.selected), project_experiment=getattr(record,"project_experiment",None),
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
        record.metadata["cosmic_review_reasons"] = cosmic_review_reasons(
            record.raw_frames, record.cosmic_masks
        )
        record.metadata["cosmic_detection_algorithm"] = (
            "local_peak_excess_cross_frame_v7"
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
        record.metadata.pop("peak_intensity_basis", None)  # New measurement basis replaces any earlier scale.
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
    y_limits,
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
            y_lower=None if y_limits is None else y_limits[0],
            y_upper=None if y_limits is None else y_limits[1],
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
        from processing.excel_guide import explain
        explain(output_folder / "import_errors.xlsx","光谱导入错误")
    current += 1
    if progress:
        progress(current, total, "第一阶段结果导出完成")
    return str(output_folder)



def _file_table_status_text(error: str | None) -> str:
    """保留完整错误文字，由公共表格组件负责显示省略及扩宽。"""
    return str(error or "").strip() or "正常"


class ImportCosmicPage(QWidget):
    records_changed = Signal()
    request_next_page = Signal()

    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.pending_paths: list[Path] = []
        self.registered_inputs = ()
        self.confirmed_project_default = None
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
        configure_page_scroll_area(scroll)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # A. SPE 导入：文件与文件夹是两个并列入口，选择后均自动读取。
        file_group = QGroupBox("A. 读取 SPE")
        file_layout = QVBoxLayout(file_group)
        file_buttons = QHBoxLayout()
        file_buttons.setSpacing(8)

        self.load_files_button = QPushButton("读取 SPE 文件")
        self.load_folder_button = QPushButton("读取 SPE 文件夹")
        style_auxiliary_action_button(self.load_files_button)
        style_auxiliary_action_button(self.load_folder_button)
        set_uniform_button_width(self.load_files_button, self.load_folder_button)
        self.read_or_label = create_or_separator()

        self.recursive_check = QCheckBox("包含子文件夹")
        self.clear_button = QPushButton("清空本页数据")
        self.clear_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.load_files_button.setToolTip(
            "选择一个或多个 SPE 文件，确认后自动读取并导入。"
        )
        self.load_folder_button.setToolTip(
            "选择一个或多个文件夹，程序自动搜索其中的 SPE 文件并导入。"
            "是否搜索子文件夹由紧邻的复选框控制。"
        )
        self.recursive_check.setToolTip(
            "勾选后递归搜索所选文件夹的全部子文件夹；不勾选时仅搜索所选文件夹的直接内容。"
        )
        self.clear_button.setToolTip(
            "清空本页文件清单和本阶段生成的结果，不影响原始 SPE 文件。"
        )
        file_buttons.addWidget(self.load_files_button)
        file_buttons.addWidget(self.read_or_label)
        file_buttons.addWidget(self.load_folder_button)
        file_buttons.addWidget(self.recursive_check)
        file_buttons.addWidget(self.clear_button)
        file_buttons.addStretch(1)
        file_layout.addLayout(file_buttons)

        nir_override_row = QHBoxLayout()
        self.nir_override_check = QCheckBox("手动设置 NIR Laser Line")
        self.nir_override_check.setChecked(False)
        self.nir_override_check.setToolTip(
            "默认逐文件读取 SPE/JSON/manifest 中的 Laser Line。"
            "如果旧版 SPE 缺少 WavelengthMapping@laserLine 且没有配套元数据，"
            "请先确认采集时实际使用的 NIR 波长，再勾选此项补充。"
            "勾选后，本次导入的全部光谱都会统一使用右侧数值，即使文件已有 Laser Line 也会覆盖；"
            "不会改写原始 SPE 或 JSON 文件。"
            "已有文件导入后再启用或修改覆盖值，程序会自动重新读取当前文件清单并应用新值；"
            "如果已经执行宇宙射线处理或后续分析，重新读取会重置这些结果，需要重新处理。"
        )
        self.nir_label = QLabel("手动 NIR 波长：")
        self.nir_label.setToolTip(
            "仅在勾选手动覆盖时生效；不会改写原始 SPE 或 JSON。"
        )
        self.nir_spin = NoWheelDoubleSpinBox()
        self.nir_spin.setRange(1.0, 10000.0)
        self.nir_spin.setDecimals(3)
        self.nir_spin.setSingleStep(0.1)
        self.nir_spin.setKeyboardTracking(False)
        self.nir_spin.setSuffix(" nm")
        self.nir_spin.setValue(
            float(self.config_manager.get("nir_wavelength_nm", 800.0))
        )
        self.nir_spin.setToolTip(
            "勾选手动覆盖后，本次导入的所有光谱均使用此值；"
            "确认输入或调整数值后会自动重新读取并应用；"
            "重新读取会重置已有处理结果，原始 SPE 或 JSON 不会被改写。"
        )
        self.nir_spin.setEnabled(False)
        nir_override_row.addWidget(self.nir_override_check)
        nir_override_row.addSpacing(12)
        nir_override_row.addWidget(self.nir_label)
        nir_override_row.addWidget(self.nir_spin)
        self.nir_scope_combo = NoWheelComboBox()
        self.nir_scope_combo.addItem("仅补充缺失值", False)
        self.nir_scope_combo.addItem("覆盖全部光谱", True)
        self.nir_scope_combo.setCurrentIndex(0)
        self.nir_scope_combo.setEnabled(False)
        nir_override_row.addWidget(self.nir_scope_combo)
        nir_override_row.addStretch(1)
        file_layout.addLayout(nir_override_row)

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
        configure_table_height_policy(self.file_table, populated_min_height=230)
        self.file_table.setToolTip(
            "勾选要处理的光谱。列宽不足时可调整表头，或悬停查看完整内容。"
            "采集参数发生冲突时，最终值优先采用 SPE 直接读取结果。"
        )
        configure_scrollable_table(
            self.file_table,
            {
                0: 70, 1: 300, 2: 85, 3: 75, 4: 115,
                5: 120, 6: 115, 7: 210, 8: 270,
            },
            content_columns=(1, 7),
            no_elide_columns=(1,),
        )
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
        cosmic_layout = QVBoxLayout(cosmic_group)

        cosmic_note = QLabel(
            "程序会自动识别并修复光谱中的宇宙射线尖点。"
            "核验窗口默认显示疑难帧及同一文件的参考帧，也可切换为显示全部帧。"
        )
        cosmic_note.setWordWrap(True)
        cosmic_layout.addWidget(cosmic_note)

        self.cosmic_process_button = QPushButton("开启宇宙射线处理")
        style_primary_action_button(self.cosmic_process_button)
        self.cosmic_process_button.setToolTip(
            "自动检测宇宙射线，确认核验结果后修复光谱。"
        )
        add_output_action_row(cosmic_layout, [self.cosmic_process_button])
        layout.addWidget(cosmic_group)

        # C. 时间归一化与帧平均
        normalize_group = QGroupBox("C. 时间归一化与帧平均")
        # 该区域的参数数量固定，使用紧凑的水平分组行而非六列网格。
        # 原 QGridLayout 会把列的剩余宽度分配给输入控件，窗口较宽时
        # 造成标签与输入框之间出现异常空隙、数值框被拉得过长。
        normalize_layout = QVBoxLayout(normalize_group)
        normalize_layout.setContentsMargins(10, 12, 10, 10)
        normalize_layout.setSpacing(5)
        self.target_time_spin = NoWheelDoubleSpinBox()
        self.target_time_spin.setRange(0.001, 86400.0)
        self.target_time_spin.setDecimals(3)
        self.target_time_spin.setValue(1.0)
        self.target_time_spin.setSuffix(" s")
        self.target_time_spin.setFixedWidth(180)
        self.target_time_spin.setToolTip(
            "将每个 frame 换算为该目标时间对应的探测器计数，然后对同一 SPE 的所有 frame 求平均。"
        )
        target_time_row = QHBoxLayout()
        target_time_row.setContentsMargins(0, 0, 0, 0)
        target_time_row.setSpacing(8)
        target_time_row.addWidget(QLabel("目标归一化时间："))
        target_time_row.addWidget(self.target_time_spin)
        count_note = QLabel("输出量为探测器 counts / 目标时间，不等同于绝对光子数。")
        count_note.setWordWrap(True)
        target_time_row.addWidget(count_note, 1)
        normalize_layout.addLayout(target_time_row)

        self.manual_default_enable_check = QCheckBox("SPE 缺失采集参数时启用人工默认值")
        self.manual_default_enable_check.setChecked(False)
        self.manual_default_enable_check.setToolTip(
            "勾选后，当文件缺少曝光时间、每帧曝光次数或组合方式时，使用下方人工默认值补充缺失项。"
            "文件中已经读取到的采集参数保持原值。"
        )
        normalize_layout.addWidget(self.manual_default_enable_check)

        self.manual_default_exposure_label = QLabel("曝光时间：")
        self.manual_default_exposure_spin = NoWheelDoubleSpinBox()
        self.manual_default_exposure_spin.setRange(0.001, 86400.0)
        self.manual_default_exposure_spin.setDecimals(3)
        self.manual_default_exposure_spin.setValue(1.0)
        self.manual_default_exposure_spin.setSuffix(" s")
        self.manual_default_exposure_spin.setFixedWidth(150)
        self.manual_default_exposure_spin.setToolTip(
            "文件缺少曝光时间时使用该值，表示单次曝光时间。"
        )

        self.manual_default_epf_label = QLabel("每帧曝光次数：")
        self.manual_default_epf_spin = NoWheelSpinBox()
        self.manual_default_epf_spin.setRange(1, 100000)
        self.manual_default_epf_spin.setValue(1)
        self.manual_default_epf_spin.setFixedWidth(120)
        self.manual_default_epf_spin.setToolTip(
            "每个保存 frame 内包含的曝光次数。设为 1 时无需选择 Average 或 Sum。"
        )

        self.manual_default_mode_label = QLabel("组合方式：")
        self.manual_default_mode_combo = NoWheelComboBox()
        self.manual_default_mode_combo.addItem("Average", "average")
        self.manual_default_mode_combo.addItem("Sum", "sum")
        self.manual_default_mode_combo.setFixedWidth(150)
        self.manual_default_mode_combo.setToolTip(
            "每帧曝光次数大于 1 时请选择组合方式：Average 表示多次曝光取平均，Sum 表示多次曝光求和。"
        )

        manual_defaults_row = QHBoxLayout()
        manual_defaults_row.setContentsMargins(0, 0, 0, 0)
        manual_defaults_row.setSpacing(8)
        manual_defaults_row.addWidget(self.manual_default_exposure_label)
        manual_defaults_row.addWidget(self.manual_default_exposure_spin)
        manual_defaults_row.addSpacing(12)
        manual_defaults_row.addWidget(self.manual_default_epf_label)
        manual_defaults_row.addWidget(self.manual_default_epf_spin)
        manual_defaults_row.addSpacing(12)
        manual_defaults_row.addWidget(self.manual_default_mode_label)
        manual_defaults_row.addWidget(self.manual_default_mode_combo)
        manual_defaults_row.addStretch(1)
        normalize_layout.addLayout(manual_defaults_row)

        missing_note = QLabel(
            "采集参数来自 SPE、同名 JSON、manifest 或文件名。来源之间存在差异时会显示冲突；"
            "人工默认值用于补充没有读取到的参数。"
        )
        missing_note.setWordWrap(True)
        missing_note.setStyleSheet("color: #8a5a00;")
        normalize_layout.addWidget(missing_note)

        self.normalize_button = QPushButton("开始时间归一化与帧平均")
        style_primary_action_button(self.normalize_button)
        self.normalize_button.setToolTip(
            "对已经完成宇宙射线修复的每个 frame 进行时间归一化，"
            "再把同一 SPE 的所有 frame 求平均为一张最终谱。"
        )
        add_output_action_row(normalize_layout, [self.normalize_button])
        layout.addWidget(normalize_group)

        # D. 时间归一化结果预览
        preview_group = QGroupBox("D. 时间归一化结果预览")
        preview_layout = QVBoxLayout(preview_group)
        preview_select_row = QHBoxLayout()
        preview_select_row.addWidget(QLabel("预览光谱："))
        self.preview_combo = NoWheelComboBox()
        self.preview_combo.setToolTip("选择一张已完成时间归一化与帧平均的光谱进行预览。")
        preview_select_row.addWidget(self.preview_combo, 1)
        preview_layout.addLayout(preview_select_row)
        self.preview_widget = SpectrumPreviewWidget()
        self.preview_widget.set_scroll_area(scroll)
        preview_layout.addWidget(self.preview_widget)
        layout.addWidget(preview_group)

        # E. 输出与下一阶段
        output_group = QGroupBox("E. 输出与后续步骤")
        output_layout = create_export_settings_layout(output_group)
        self.output_plot_range = PlotRangeWidget(include_y_range=True)
        add_labeled_widget_row(output_layout, "导出图坐标范围：", self.output_plot_range)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        add_labeled_widget_row(output_layout, "导出图片尺寸 / 长宽比：", self.export_image_size)

        self.export_processed_check = QCheckBox("处理结果 Excel")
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
        self.export_to_source_check = QCheckBox("优先使用输入文件所在目录")
        self.export_to_source_check.setChecked(True)
        self.export_to_source_check.setToolTip(
            "勾选后，点击“导出本步骤结果”会在输入文件的原目录新建 cosmic_time_processed_日期时间 文件夹。"
            "不勾选时，点击“导出本步骤结果”会让你选择导出位置，并在所选位置新建结果文件夹。"
        )
        add_export_option_rows(
            output_layout,
            [self.export_processed_check, self.export_plot_check],
            location_checkbox=self.export_to_source_check,
        )

        self.export_button = QPushButton("导出本步骤结果")
        self.export_button.setEnabled(False)
        style_workflow_export_button(self.export_button)
        self.export_button.setToolTip(
            "按上方勾选内容导出。勾选“优先使用输入文件所在目录”时在原目录新建结果子文件夹；"
            "未勾选时选择导出位置。"
        )
        self.next_button = QPushButton("继续进行背景扣除")
        self.next_button.setEnabled(False)
        style_workflow_continue_button(self.next_button)
        self.next_button.setToolTip("使用本步骤的输出继续背景扣除。")
        self.result_state_label = QLabel()
        self.result_state_label.setWordWrap(True)
        show_feedback(self.result_state_label, "idle", "尚未执行")
        output_layout.addWidget(self.result_state_label)
        add_workflow_action_row(output_layout, [self.export_button, self.next_button])
        layout.addWidget(output_group)

        layout.addWidget(QLabel("日志："))
        self.log_panel = LogPanel()
        layout.addWidget(self.log_panel)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _connect_signals(self):
        self.load_files_button.clicked.connect(self._select_files)
        self.load_folder_button.clicked.connect(self._select_folder)
        self.clear_button.clicked.connect(self._clear)
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.select_none_button.clicked.connect(lambda: self._set_all_checked(False))
        self.experiment_type_selector.selection_requested.connect(
            self._set_checked_experiment_types
        )
        self.conflict_button.clicked.connect(self._show_conflicts)
        self.cosmic_process_button.clicked.connect(self._start_detection)
        self.normalize_button.clicked.connect(self._start_normalization)
        self.export_button.clicked.connect(self._export_current)
        from .project_export_actions import confirm_step
        self.next_button.clicked.connect(lambda _checked=False: confirm_step(self) and self.request_next_page.emit())
        self.preview_combo.currentIndexChanged.connect(self._update_preview)
        self.preview_widget.bind_plot_range(self.output_plot_range, self._update_preview)
        self.file_table.itemChanged.connect(self._table_item_changed)
        self.manual_default_enable_check.toggled.connect(self._update_manual_default_controls)
        self.manual_default_epf_spin.valueChanged.connect(self._update_manual_default_controls)
        self.nir_override_check.toggled.connect(self._on_nir_override_toggled)
        self.nir_spin.valueChanged.connect(self._on_nir_override_value_changed)
        self.nir_scope_combo.currentIndexChanged.connect(self._on_nir_override_value_changed)

        self.target_time_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_enable_check.toggled.connect(self._invalidate_normalization_settings)
        self.manual_default_exposure_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_epf_spin.valueChanged.connect(self._invalidate_normalization_settings)
        self.manual_default_mode_combo.currentIndexChanged.connect(self._invalidate_normalization_settings)


    def _invalidate_normalization_settings(self, *_args):
        """目标时间或人工默认参数变化后重置时间归一化及其下游结果。"""
        if self._busy or not self.session.time_normalized_records:
            return
        show_feedback(self.result_state_label, "attention", "归一化参数已变更 · 待重新执行")
        cosmic_records = list(self.session.cosmic_cleaned_records)
        if cosmic_records:
            self.session.set_stage("cosmic_cleaned", cosmic_records)
        else:
            self.session.set_stage("imported", self.session.imported_records)
        self._refresh_preview_records()
        self.records_changed.emit()
        self._update_action_states()
        self.log_panel.append(
            "时间归一化参数已更改，当前归一化结果已重置。请重新执行时间归一化。"
        )

    def set_nir_selection(self, value, manual):
        from PySide6.QtCore import QSignalBlocker
        with QSignalBlocker(self.nir_override_check), QSignalBlocker(self.nir_spin), QSignalBlocker(self.nir_scope_combo):
            self.nir_override_check.setChecked(value is not None)
            if value is not None:
                self.nir_spin.setValue(value)
            self.nir_scope_combo.setCurrentIndex(1 if manual else 0)
        self.nir_spin.setEnabled(value is not None and not self._busy)
        self.nir_scope_combo.setEnabled(value is not None and not self._busy)
        self._committed_nir_selection = (value, bool(manual) if value is not None else False)

    def _on_nir_override_toggled(self, checked):
        self.nir_spin.setEnabled(bool(checked) and not self._busy)
        self.nir_scope_combo.setEnabled(bool(checked) and not self._busy)
        self._request_nir_reload()

    def _on_nir_override_value_changed(self, _value):
        if self.nir_override_check.isChecked():
            self._request_nir_reload()

    def _request_nir_reload(self):
        if self._busy or not self.pending_paths:
            return
        previous = getattr(self, "_committed_nir_selection", (None, False))
        current = (self.nir_spin.value() if self.nir_override_check.isChecked() else None,
                   bool(self.nir_scope_combo.currentData()) if self.nir_override_check.isChecked() else False)
        if current == previous:
            return
        if self.session.imported_records and not confirm_clear_loaded_data(
                self, True, "当前光谱的坐标及下游处理结果"):
            self.set_nir_selection(*previous)
            return
        self._load()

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
        self.load_files_button.setEnabled(not self._busy)
        self.load_folder_button.setEnabled(not self._busy)
        self.cosmic_process_button.setEnabled(not self._busy and has_imported)
        self.normalize_button.setEnabled(not self._busy and has_cosmic)
        self.export_button.setEnabled(not self._busy and has_normalized)
        self.next_button.setEnabled(not self._busy and has_normalized)

    def _refresh_preview_records(self):
        records = [
            record for record in self.session.time_normalized_records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        previous = self.preview_combo.currentData()
        previous_key = (
            None if previous is None
            else (str(previous.source_path), str(previous.display_name))
        )
        was_blocked = self.preview_combo.blockSignals(True)
        try:
            self.preview_combo.clear()
            for record in records:
                self.preview_combo.addItem(record.display_name, record)
            selected_index = 0
            if previous_key is not None:
                for index in range(self.preview_combo.count()):
                    record = self.preview_combo.itemData(index)
                    if (str(record.source_path), str(record.display_name)) == previous_key:
                        selected_index = index
                        break
            if records:
                self.preview_combo.setCurrentIndex(selected_index)
            else:
                self.preview_combo.setCurrentIndex(-1)
        finally:
            self.preview_combo.blockSignals(was_blocked)
        self._update_preview()

    def _update_preview(self, *_args):
        record = self.preview_combo.currentData()
        axis_mode, high_left = self.preview_widget.axis_display()
        if record is None:
            self.preview_widget.clear("完成时间归一化与帧平均后，可在此预览最终光谱。")
            return
        values = record.spectrum_for_stage()
        if values is None:
            self.preview_widget.clear("当前光谱没有可用于预览的数据。")
            return
        try:
            x = np.asarray(
                spectrum_display_axis(
                    record,
                    axis_mode,
                    float(
                        record.metadata.get("nir_wavelength_nm")
                        or self.nir_spin.value()
                    ),
                ),
                dtype=float,
            )
            y = np.asarray(values, dtype=float)
        except Exception as exc:
            self.preview_widget.clear(f"当前光谱无法生成预览：{type(exc).__name__}: {exc}")
            return
        data_key = (
            str(record.source_path), record.display_name,
            axis_mode, high_left, session_revision(self.session),
        )
        self.preview_widget.set_plot_data(
            x,
            [{"y": y, "linewidth": 1.0, "label": "时间归一化后光谱"}],
            xlabel=(
                "SFG Wavelength / nm"
                if axis_mode == "wavelength_nm"
                else r"IR Wavenumber / cm$^{-1}$"
            ),
            ylabel="Intensity / target time",
            status=(
                f"预览：{record.display_name}；时间归一化目标 {self.target_time_spin.value():g} s。"
                "坐标范围只控制图像显示，不会截断传递到背景扣除页面的光谱数据。"
            ),
            data_key=data_key,
        )

    def _set_busy(self, busy, text=""):
        self._busy = bool(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
            if text:
                self.progress.setFormat(text)
        self.load_files_button.setEnabled(not busy)
        self.load_folder_button.setEnabled(not busy)
        self.recursive_check.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.file_table.setEnabled(not busy)
        for widget in (
            self.nir_override_check, self.nir_scope_combo,
            self.target_time_spin, self.manual_default_enable_check,
            self.manual_default_exposure_spin, self.manual_default_epf_spin, self.manual_default_mode_combo,
        ):
            widget.setEnabled(not busy)
        self.nir_spin.setEnabled((not busy) and self.nir_override_check.isChecked())
        self.nir_scope_combo.setEnabled((not busy) and self.nir_override_check.isChecked())
        if not busy:
            self._update_manual_default_controls()
        self._update_action_states()

    def _select_files(self):
        paths, _ = get_open_file_names(
            self,
            "选择 SPE 文件",
            "",
            "SPE files (*.spe *.SPE)",
        )
        if paths:
            accepted = self._add_paths(paths)
            if accepted:
                self._load()

    def _select_folder(self):
        selected_folders = get_existing_directories(
            self,
            "选择一个或多个包含 SPE 的文件夹",
        )
        if not selected_folders:
            return

        folders = [
            Path(value).expanduser()
            for value in selected_folders
            if value
        ]
        recursive = self.recursive_check.isChecked()
        discovered, scan_errors = _discover_spe_files(folders, recursive=recursive)
        before = len(self.pending_paths)
        self._add_paths(discovered)
        added = len(self.pending_paths) - before
        self.log_panel.append(
            f"文件夹扫描完成：选择 {len(folders)} 个文件夹，"
            f"发现 {len(discovered)} 个 SPE，新增 {added} 个（已自动去重）。"
        )
        if scan_errors:
            QMessageBox.warning(
                self,
                "部分文件夹无法完整扫描",
                "以下目录在扫描时遇到访问错误，可能有部分 SPE 未被加入：\n"
                + "\n".join(scan_errors[:12])
                + (f"\n……另有 {len(scan_errors)-12} 项" if len(scan_errors) > 12 else ""),
            )
        elif not discovered:
            QMessageBox.information(
                self, "未发现 SPE 文件",
                "所选文件夹中没有找到 .spe 文件。"
                + ("\n当前未启用递归搜索；如需搜索子文件夹，请勾选“包含子文件夹”。"
                   if not recursive else ""),
            )
        if discovered:
            self._load()

    def _add_paths(self, paths):
        # 保留 QFileDialog 返回的路径文本，使网络盘和云占位文件沿用用户实际选择的路径。
        def path_key(value):
            return os.path.normcase(os.path.abspath(os.fspath(value)))

        existing = {path_key(path) for path in self.pending_paths}
        missing = []
        accepted_count = 0
        for value in paths:
            path = external(value)
            if path.suffix.casefold() != ".spe":
                continue
            if not disk(path).is_file():
                missing.append(str(path))
                continue
            accepted_count += 1
            key = path_key(path)
            if key not in existing:
                self.pending_paths.append(path)
                existing.add(key)
        self.file_count_label.setText(
            f"已选择 {len(self.pending_paths)} 个 SPE，尚未读取"
        )
        self.log_panel.append(f"当前待读取 SPE：{len(self.pending_paths)} 个")
        if missing:
            QMessageBox.warning(
                self,
                "部分 SPE 无法访问",
                "下列文件在加入列表时已经不存在或无法访问，因此没有加入：\n"
                + "\n".join(missing[:12])
                + (f"\n……另有 {len(missing)-12} 个" if len(missing) > 12 else ""),
            )
        return accepted_count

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
        show_feedback(self.result_state_label, "idle", "尚未执行")
        self.pending_paths = []
        self.registered_inputs = ()
        self.confirmed_project_default = None
        self.session.set_stage("imported", [])
        self._refresh_preview_records()
        self.records_changed.emit()
        self.file_table.setRowCount(0)
        self.experiment_type_selector.set_records([])
        self.file_count_label.setText("尚未读取文件")
        self._update_action_states()
        self.log_panel.append("已清空第一阶段文件与处理结果。")

    def load_registered_selection(self, inputs, confirmed_project_default=None):
        if not inputs or self._busy:
            return
        if not confirm_clear_loaded_data(
            self, bool(self.session.imported_records), "当前光谱处理数据及其下游流程状态",
        ):
            return
        self.registered_inputs = tuple(inputs)
        self.confirmed_project_default = confirmed_project_default
        self.set_nir_selection(confirmed_project_default, False)
        self.pending_paths = [item.path for item in inputs]
        self._load()

    def _load(self):
        if not self.pending_paths:
            QMessageBox.warning(
                self, "没有文件",
                "请先选择 SPE 文件或包含 SPE 文件的文件夹。",
            )
            return
        missing = [str(path) for path in self.pending_paths if not disk(path).is_file()]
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
        manual_set = self.nir_override_check.isChecked()
        manual_override = manual_set and bool(self.nir_scope_combo.currentData())
        fallback = float(self.nir_spin.value()) if manual_set and not manual_override else None
        self._set_busy(True, "正在读取 SPE 文件……")
        self._worker_task = "load"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            load_spe_records,
            self.pending_paths,
            float(self.nir_spin.value()) if manual_set else None,
            parent=self,
            manual_override=manual_override,
            registered_inputs=self.registered_inputs,
            confirmed_project_default=fallback,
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
                    show_feedback(self.result_state_label, "attention", "输入已变更 · 待重新执行")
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
        if not self.registered_inputs:
            missing = [record for record in records if "没有有效 NIR Laser Line" in (record.error or "")]
            if missing:
                from gui.widgets.nir_confirmation import confirm_nir
                candidates = [record for record in records if record.is_valid or "没有有效 NIR Laser Line" in (record.error or "")]
                selection = confirm_nir(self, candidates, self.nir_spin.value())
                if selection is None:
                    self.log_panel.append("已取消补充 NIR，保留当前处理结果。")
                    self.pending_paths = [record.source_path for record in self.session.imported_records]
                    self.set_nir_selection(*getattr(self, "_committed_nir_selection", (None, False)))
                    return
                value, manual = selection
                self._pending_nir_retry = (records, missing, value, manual)
                return
        if not all(record.is_valid for record in records) and self.session.imported_records:
            QMessageBox.warning(self, "读取失败", "部分光谱读取失败，已保留当前处理结果。请核对所选文件后重试。")
            self.pending_paths = [record.source_path for record in self.session.imported_records]
            self.set_nir_selection(*getattr(self, "_committed_nir_selection", (None, False)))
            return
        self._commit_loaded(records)

    def _retry_missing_nir(self):
        records, missing, value, manual = self._pending_nir_retry
        self._pending_nir_retry = None
        selected = records if manual else missing
        self._set_busy(True, "正在补充 NIR 波长……")
        self._worker_task = "load"
        self._worker_expected_revision = session_revision(self.session)
        self.worker = AnalysisWorker(load_spe_records, [record.source_path for record in selected],
                                     value, parent=self, manual_override=manual)
        def complete(updated):
            if not all(record.is_valid for record in updated):
                QMessageBox.warning(self, "读取失败", "补充波长后仍有光谱读取失败，已保留当前处理结果。")
                self.pending_paths = [record.source_path for record in self.session.imported_records]
                return
            by_path = {record.source_path: record for record in updated}
            self.set_nir_selection(value, manual)
            self._commit_loaded([by_path.get(record.source_path, record) for record in records])
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(self.worker, complete, expected_revision=self._worker_expected_revision,
                                            task_label="NIR 补参")
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _commit_loaded(self, records):
        previous_nir = getattr(self, "_committed_nir_selection", (None, False))
        self._committed_nir_selection = (self.nir_spin.value() if self.nir_override_check.isChecked() else None,
                                         bool(self.nir_scope_combo.currentData()) if self.nir_override_check.isChecked() else False)
        show_feedback(self.result_state_label, "idle", "尚未执行")
        self.session.set_stage("imported", records)
        self.records_changed.emit()
        valid = sum(record.is_valid for record in records)
        errors = len(records) - valid
        conflicts = sum(len(record.conflicts) for record in records)
        affected = sum(bool(record.conflicts) for record in records)
        self._pending_load_summary = (len(records), valid, errors, affected, conflicts)
        binding = getattr(self.session, "project_processing", None)
        if binding is not None and self.registered_inputs:
            value, manual = self._committed_nir_selection
            if previous_nir != self._committed_nir_selection and binding.branch_id and not binding.pending_raw:
                binding.pending_raw = tuple(item.spectrum_id for item in self.registered_inputs)
                binding.branch_id = None
                binding.task_id = None
                binding.history_step = None
                binding.view_only = False
                binding.restored_output_page = None
                binding._override_draft = {}
            if binding.pending_raw:
                binding.pending_nir = value
                binding.pending_manual_nir = value if manual else None
                binding._step_actions()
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
        QTimer.singleShot(0, self, self._populate_table_chunk)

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
                metadata_display_value("frame_combination", metadata.get("frame_combination", "")),
                ("冲突" if record.conflicts else "一致/无外部信息")
                + (
                    f"；NIR {metadata.get('nir_wavelength_nm')} nm "
                    f"({metadata_display_value('nir_wavelength_source', metadata.get('nir_wavelength_source', ''))})"
                    if metadata.get("nir_wavelength_nm") is not None
                    else "；NIR 缺失"
                ),
                _file_table_status_text(record.error),
            ]
            for column, value in enumerate(values, start=1):
                item = QTableWidgetItem(str(value))
                item.setToolTip(
                    str(record.error)
                    if column == 8 and record.error
                    else str(value)
                )
                self.file_table.setItem(row, column, item)
            record.selected = record.is_valid

        self._table_population_index = end
        self.progress.setValue(end)
        self.progress.setFormat(
            f"正在更新文件列表：{end}/{len(records)}"
        )
        if end < len(records):
            QTimer.singleShot(0, self, self._populate_table_chunk)
            return

        self.file_table.setUpdatesEnabled(True)
        self.file_table.blockSignals(False)
        self.file_table.scrollToTop()
        apply_table_column_widths(
            self.file_table,
            {
                0: 70, 1: 300, 2: 85, 3: 75, 4: 115,
                5: 120, 6: 115, 7: 210, 8: 270,
            },
            content_columns=(1, 7),
            unbounded_content_columns=(1,),
        )
        self._table_population_active = False
        self._table_population_records = []

        if self._pending_load_summary is not None:
            total, valid, errors, affected, conflicts = self._pending_load_summary
            self._pending_load_summary = None
            self.file_count_label.setText(
                f"共 {total} 个：正常 {valid}，错误 {errors}，{affected} 个文件有元数据冲突（{conflicts} 项）"
            )
            self.log_panel.append(
                f"SPE 读取完成：正常 {valid} 个，错误 {errors} 个，"
                f"{affected} 个文件有元数据冲突，共 {conflicts} 项。"
            )
        self.experiment_type_selector.set_records(self.session.imported_records)
        self._set_busy(False)
        self._update_action_states()

    def _invalidate_processed_results(self):
        if self.session.cosmic_cleaned_records or self.session.time_normalized_records:
            show_feedback(self.result_state_label, "attention", "光谱选择已变更 · 待重新执行")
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
        selected_types = set(type_numbers or ())
        self.file_table.blockSignals(True)
        try:
            for row, record in enumerate(self.session.imported_records):
                state = bool(
                    record.is_valid
                    and experiment_selection_key(record) in selected_types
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
            "最终值按 SPE 文件直接读取结果优先；NIR Laser Line 按逐文件 SPE 优先，"
            "并显示 SPE、JSON、manifest 的来源差异。"
        )
        note.setWordWrap(True)
        table = MetadataConflictDialogTable()
        selector = QComboBox()
        selector.addItems(["仅显示冲突", "显示全部元数据检查记录"])
        summary = QLabel()
        summary.setWordWrap(True)
        def refresh():
            table.set_records(self.session.imported_records, conflicts_only=selector.currentIndex() == 0)
            files, conflicted, items = table.summary
            summary.setText(f"已检查 {files} 个光谱文件，{conflicted} 个文件存在元数据冲突，共 {items} 项冲突。")
        selector.currentIndexChanged.connect(refresh)
        refresh()
        close_button = QPushButton("关闭")
        close_button.setToolTip("关闭元数据冲突查看窗口。")
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(note)
        layout.addWidget(selector)
        layout.addWidget(summary)
        layout.addWidget(table)
        layout.addWidget(close_button)
        dialog.exec()

    def _start_detection(self):
        if not can_start_project_step(self):
            return
        selected = [
            record
            for record in self.session.imported_records
            if record.selected and record.is_valid
        ]
        if not selected:
            QMessageBox.warning(self, "没有可处理文件", "请至少勾选一个正常 SPE。")
            return
        single_frame_count = sum(record.frame_count == 1 for record in selected)
        if single_frame_count >= 2:
            QMessageBox.warning(
                self, "单帧光谱核验",
                f"本批选中的光谱中有 {single_frame_count} 个单帧 SPE。"
                "程序会逐条检测尖点，建议在核验窗口切换到“显示全部帧”，"
                "查看这些光谱的峰形。",
            )

        # 每次检测都从已载入的原始记录建立新的第一阶段处理链。
        self.session.set_stage("imported", self.session.imported_records)
        self.records_changed.emit()
        self._set_busy(True, "正在自动判定宇宙射线……")
        show_feedback(self.result_state_label, "running", "正在检测宇宙射线…")
        self._worker_task = "detect"
        self._worker_expected_revision = session_revision(self.session)
        self._pending_detected_records = None
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            _detect_batch,
            self.session.imported_records,
            DEFAULT_SIGMA_THRESHOLD,
            DEFAULT_KERNEL_SIZE,
            DEFAULT_MAX_WIDTH,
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

        show_feedback(self.result_state_label, "attention", "检测已完成 · 等待人工核验")
        self._pending_detected_records = records

    def _open_pending_detection_review(self):
        """在检测线程结束后启动核验对话框或自动修复。"""

        records = self._pending_detected_records
        self._pending_detected_records = None
        if records is None:
            return
        QTimer.singleShot(0, self, lambda data=records: self._review_and_start_correction(data))

    def _review_and_start_correction(self, records):
        selected = [
            record for record in records if record.selected and record.is_valid
        ]
        if not selected:
            self._set_busy(False)
            QMessageBox.warning(self, "没有可处理文件", "没有正常且已勾选的 SPE。")
            return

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
        show_feedback(self.result_state_label, "running", "正在修复宇宙射线…")
        self._worker_task = "correct"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            *project_call(self, "cosmic_cleaned", _correct_batch, records),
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

        status = getattr(result, "status", None)
        if not accept_project_batch(self, result):
            show_feedback(self.result_state_label, "error", "执行失败" if status == "failed" else "执行已中止")
            return
        records, reviewed_records = result_payload(result)
        show_feedback(self.result_state_label, "attention" if status == "partial" else "idle",
                      "部分光谱已修复 · 请核查" if status == "partial" else "宇宙射线已修复 · 待时间归一化")
        self.session.settings.update(
            {
                "cosmic_sigma_threshold": DEFAULT_SIGMA_THRESHOLD,
                "cosmic_kernel_size": DEFAULT_KERNEL_SIZE,
                "cosmic_max_width": DEFAULT_MAX_WIDTH,
                "cosmic_review_mode": "targeted_review",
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
        if not can_start_project_step(self):
            return
        records = list(self.session.cosmic_cleaned_records)
        if not records:
            QMessageBox.warning(self, "尚未处理宇宙射线", "请先完成 B 区域的宇宙射线处理。")
            return
        issues = self._normalization_issues(records)
        if issues and getattr(self.session, "project_processing", None) is None:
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
        show_feedback(self.result_state_label, "running", "正在时间归一化与帧平均…")
        self._worker_task = "normalize"
        self._worker_expected_revision = session_revision(self.session)
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            *project_call(self, "time_normalized", _normalize_batch,
            records,
            bool(self.manual_default_enable_check.isChecked()),
            float(self.manual_default_exposure_spin.value()),
            int(self.manual_default_epf_spin.value()),
            manual_mode,
            float(self.target_time_spin.value()),
            ),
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
        status = getattr(records, "status", None)
        if not accept_project_batch(self, records):
            show_feedback(self.result_state_label, "error", "执行失败" if status == "failed" else "执行已中止")
            return
        records = result_payload(records)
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
        self._refresh_preview_records()
        self.records_changed.emit()
        self._update_action_states()
        self._pending_normalization_count = len(records)
        if not records or status == "partial":
            show_feedback(self.result_state_label, "attention", "部分完成 · 请核查结果" if records else "未生成结果")
        else:
            show_feedback(self.result_state_label, "success", "已完成时间归一化与帧平均")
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
        if not (export_processed or export_plots or has_extra_output(self)):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选一种导出内容。")
            return

        _lower, _upper, export_axis_mode, _output_high_left = self.output_plot_range.values()
        export_axis_mode = str(export_axis_mode or "ir_wavenumber_cm")
        limits, high_left = self._plot_limits_for_record(
            records[0], self.output_plot_range, export_axis_mode
        )
        y_limits = self.output_plot_range.y_values()
        if export_plots and (y_limits is None or y_limits[0] >= y_limits[1]):
            QMessageBox.warning(self, "纵坐标范围错误", "请保证导出图 Y 下限小于 Y 上限。")
            return

        if getattr(self.session, "project_processing", None) is not None:
            parent = pick_export_parent(self)
            if parent is None:
                return
        elif self.export_to_source_check.isChecked():
            parent = choose_original_export_parent(
                self,
                records=records,
                dialog_title="选择第一阶段导出位置",
                source_description="当前第一阶段输入文件",
            )
            if parent is None:
                return
        else:
            folder = get_existing_directory(
                self,
                "选择第一阶段导出位置",
                str(self._default_output_parent()),
            )
            if not folder:
                return
            parent = Path(folder)
        output_folder = unique_timestamped_output_dir(parent, "cosmic_time_processed")

        settings_payload = {
            "app_version": APP_VERSION,
            "stage": "cosmic_time_normalized",
            "target_normalization_seconds": float(
                self.target_time_spin.value()
            ),
            "cosmic_sigma_threshold": DEFAULT_SIGMA_THRESHOLD,
            "cosmic_kernel_size": DEFAULT_KERNEL_SIZE,
            "cosmic_max_width": DEFAULT_MAX_WIDTH,
            "review_mode": "targeted_review",
            "export_x_axis": export_axis_mode,
            "export_high_wavenumber_on_left": bool(
                export_axis_mode == "ir_wavenumber_cm" and high_left
            ),
            "export_y_limits": y_limits,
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
        show_feedback(self.result_state_label, "running", "导出中…")
        self._worker_task = "export"
        self._last_progress_log_key = None
        self.worker = AnalysisWorker(
            *project_export_call(self, "time_normalized", _export_first_stage_bundle,
                records,
                output_folder,
                export_processed,
                export_plots,
                limits,
                y_limits,
                bool(high_left),
                settings_payload,
                error_rows,
                self.export_image_size.value(),
                export_axis_mode,
            ),
            parent=self,
        )
        self.worker.progress_changed.connect(self._on_progress)
        self._connect_guarded_worker_result(self.worker, self._on_exported)
        self.worker.error_occurred.connect(self._on_worker_error)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _on_exported(self, output_folder):
        show_feedback(self.result_state_label, "success", "已导出")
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
        if self._worker_task == "load":
            self.set_nir_selection(*getattr(self, "_committed_nir_selection", (None, False)))
        show_feedback(self.result_state_label, "error", "导出失败" if self._worker_task == "export" else "执行失败")
        if self._worker_task == "export":
            self.log_panel.append(f"导出失败：{message}")
            export_failed(self, message)
        else:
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

        if finished_task == "load" and getattr(self, "_pending_nir_retry", None):
            self._retry_missing_nir()
            return

        if finished_task == "load" and self._table_population_active:
            # 表格仍在分批更新，完成后由 _populate_table_chunk 解除 busy。
            return

        if finished_task == "normalize":
            self._set_busy(False)
            QTimer.singleShot(0, self, self._show_normalization_completed)
            return

        self._set_busy(False)
