# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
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
from gui.widgets.no_wheel_spinbox import NoWheelComboBox
from utils.output_paths import unique_timestamped_output_dir
from processing.experiment_type import record_experiment_type_number
from processing.axis_conversion import display_range_to_ir_range
from processing.excel_io import export_records_to_excel, load_records_from_excel
from processing.plot_export import export_record_plots
from processing.spectrum_math import subtract_backgrounds


def _parse_identifier_spec(text):
    """解析编号表达式，例如 ``1-10,31-40,45``。

    返回 ``(numbers, error)``。编号必须为正整数；区间支持升序和降序，
    并按用户输入顺序展开。编号保持唯一，使一一对应模式中的每条数据只参与
    一次映射。
    """

    value = str(text or "").strip()
    if not value:
        return [], "编号输入为空。"
    value = value.replace("–", "-").replace("—", "-")
    tokens = [
        token.strip()
        for token in re.split(r"[,，;；\n]+", value)
        if token.strip()
    ]
    numbers = []
    seen = set()
    for token in tokens:
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
        if match:
            start = int(match.group(1))
            end = int(match.group(2))
            if start < 1 or end < 1:
                return [], f"编号必须从 1 开始：{token}"
            step = 1 if end >= start else -1
            expanded = list(range(start, end + step, step))
        elif re.fullmatch(r"\d+", token):
            number = int(token)
            if number < 1:
                return [], f"编号必须从 1 开始：{token}"
            expanded = [number]
        else:
            return [], (
                f"无法识别编号片段“{token}”。"
                "请使用例如 1-10,31-40,45 的格式。"
            )
        for number in expanded:
            if number in seen:
                return [], f"编号 {number} 在输入中重复出现。"
            seen.add(number)
            numbers.append(number)
    return numbers, None


def _load_background_excels(paths, progress=None):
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


def _subtract_background_task(mapping, matching_name, progress=None):
    output = []
    total = len(mapping)
    for index, (experiment, ir_bg, nir_bg) in enumerate(mapping, start=1):
        if progress:
            progress(index - 1, total, f"正在处理 {experiment.display_name}")
        corrected = subtract_backgrounds(
            experiment.ir_wavenumber_cm,
            experiment.spectrum_for_stage(),
            None if ir_bg is None else (ir_bg.ir_wavenumber_cm, ir_bg.spectrum_for_stage()),
            None if nir_bg is None else (nir_bg.ir_wavenumber_cm, nir_bg.spectrum_for_stage()),
        )
        output.append(
            experiment.copy_with_spectrum(
                corrected,
                "background_corrected",
                {
                    "ir_background": "" if ir_bg is None else ir_bg.display_name,
                    "nir_background": "" if nir_bg is None else nir_bg.display_name,
                    "background_matching": matching_name,
                },
            )
        )
    if progress:
        progress(total, total, "背景扣除完成")
    return output


def _export_background_task(
    records, output, limits, high_left, settings,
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


def _explicit_background_type(record):
    """仅按文件名中的明确 BG 标记进行自动背景识别。

    自动判据只读取文件名中的明确 BG 标记；``background_type`` 元数据用于
    记录与导出，不参与本页自动分类。
    """

    candidates = [
        str(getattr(record, "display_name", "") or ""),
        Path(getattr(record, "source_path", "")).name,
    ]
    nir_pattern = re.compile(r"(?:^|[-_\s])NIR(?:[-_\s]*)BG(?:$|[-_\s.])", re.I)
    ir_pattern = re.compile(r"(?:^|[-_\s])IR(?:[-_\s]*)BG(?:$|[-_\s.])", re.I)
    for value in candidates:
        if nir_pattern.search(value):
            return "NIR BG"
    for value in candidates:
        if ir_pattern.search(value) and not nir_pattern.search(value):
            return "IR BG"
    return ""


class BackgroundPage(QWidget):
    records_changed = Signal()
    request_next_page = Signal()

    def __init__(self, config_manager, session, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = session
        self.records = []
        self.imported_excel_paths = []
        self._source_table_updating = False
        self._analysis_workers = []
        self._loaded_session_revision = None
        self._source_mode = None
        self._result_valid = False
        self._suspend_dirty = False
        self._build_ui()
        self._connect_signals()

    @staticmethod
    def _style_group(group):
        group.setStyleSheet(
            "QGroupBox {font-size:12pt;font-weight:bold;}"
            "QGroupBox * {font-size:9.75pt;font-weight:normal;}"
        )

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel("2. 背景扣除（可选）")
        title.setStyleSheet("font-size:14.25pt;font-weight:bold;")
        note = QLabel(
            "可选。支持扣除 IR BG、NIR BG 或两者；背景会自动插值到实验谱坐标，并只在有效重叠区间计算。"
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
        source_layout = QVBoxLayout(source_group)
        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("载入当前流程结果")
        self.import_button = QPushButton("读取处理结果 Excel")
        self.clear_button = QPushButton("清空本页数据")
        set_uniform_button_width(self.refresh_button, self.import_button, self.clear_button)
        self.refresh_button.setToolTip("载入当前处理流程正在向后传递的数据。")
        self.import_button.setToolTip(
            "读取第一阶段导出的处理结果 Excel，或后续分析阶段导出的结果 Excel。"
            "读取在后台执行，不会阻塞界面。"
        )
        self.clear_button.setToolTip("清空本页已载入数据和本页生成的结果，不影响上一步数据。")
        self.source_label = QLabel("尚未载入数据")
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch()
        buttons.addWidget(self.source_label)
        source_layout.addLayout(buttons)

        self.source_table = QTableWidget(0, 7)
        self.source_table.setHorizontalHeaderLabels(
            ["排列编号", "使用", "名称", "实验轮数编号", "背景类型", "处理阶段", "状态"]
        )
        self.source_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.source_table.setMinimumHeight(220)
        self.source_table.setToolTip(
            "最左侧“排列编号”是当前数据列表中的固定行序号。取消“使用”勾选可排除不可靠数据；"
            "按编号配对时可选择使用排列编号或实验轮数编号。"
            "将鼠标停在名称等单元格上可查看完整内容，表格可横向滚动浏览各列信息。"
        )
        self.source_table.setWordWrap(False)
        self.source_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.source_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        )
        header = self.source_table.horizontalHeader()
        for column in (0, 1, 3, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.source_table.setColumnWidth(2, 900)
        source_layout.addWidget(self.source_table)
        source_select_row = QHBoxLayout()
        self.select_all_source_button = QPushButton("全选")
        self.select_none_source_button = QPushButton("取消全选")
        self.select_all_source_button.setToolTip("勾选当前列表中的全部可用数据。")
        self.select_none_source_button.setToolTip("取消当前列表中的全部数据勾选。")
        source_select_row.addWidget(self.select_all_source_button)
        source_select_row.addWidget(self.select_none_source_button)
        source_select_row.addStretch()
        source_layout.addLayout(source_select_row)
        self.experiment_type_selector = ExperimentTypeQuickSelector()
        source_layout.addWidget(self.experiment_type_selector)
        layout.addWidget(source_group)

        process_group = QGroupBox("B. 选择背景并执行扣除")
        self._style_group(process_group)
        process_layout = QVBoxLayout(process_group)
        self.mode_tabs = QTabWidget()
        self.mode_tabs.addTab(self._build_manual_tab(), "手动选择背景")
        self.mode_tabs.addTab(self._build_numbered_tab(), "按编号顺序一一对应")
        self.mode_tabs.setToolTip(
            "可手动指定一张公共背景，也可按实验轮数编号或数据排列编号逐组配对。"
        )
        process_layout.addWidget(self.mode_tabs)
        layout.addWidget(process_group)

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
            "导出 processing_results.xlsx，保存本阶段处理结果，并以背景扣除后的 Final Intensity 作为后续主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip("在 images 子文件夹导出背景扣除后的谱图。")
        self.auto_export_check = QCheckBox("在原目录导出当前结果")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后，点击“导出”会在输入 Excel 的原目录新建结果文件夹；若输入 Excel 来自多个文件夹，会提示并改为手动选择位置。未勾选时始终手动选择导出位置。"
        )
        output_layout.addWidget(self.export_processed_check, 2, 1)
        output_layout.addWidget(self.export_plot_check, 2, 2)
        output_layout.addWidget(self.auto_export_check, 2, 3, 1, 2)
        self.export_button = QPushButton("导出")
        self.export_button.setEnabled(False)
        style_export_button(self.export_button)
        self.export_button.setToolTip("按上方勾选内容导出背景扣除结果。")
        self.next_button = QPushButton("继续光谱平滑")
        self.next_button.setEnabled(False)
        self.next_button.setToolTip("把背景扣除结果传递到第三阶段的光谱平滑。")
        self.skip_button = QPushButton()
        set_skip_button_state(self.skip_button, "背景扣除", processed=False, next_name="光谱平滑")
        self.result_state_label = QLabel("当前结果：尚未执行背景扣除")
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
        outer.addWidget(scroll, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)

    def _build_manual_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.experiment_list = RecordListWidget()
        self.experiment_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.experiment_list.setToolTip(
            "逐项勾选需要扣除背景的实验光谱。可一次勾选多张；明确识别为 IR BG / NIR BG 的记录默认不勾选。"
        )
        layout.addWidget(QLabel("实验光谱："))
        layout.addWidget(self.experiment_list)

        background_layout = QGridLayout()
        self.ir_bg_combo = NoWheelComboBox()
        self.ir_bg_combo.setToolTip("选择作为 IR BG 的一张背景谱。")
        self.nir_bg_combo = NoWheelComboBox()
        self.nir_bg_combo.setToolTip("选择作为 NIR BG 的一张背景谱。")
        self.subtract_ir_check = QCheckBox("扣除 IR BG")
        self.subtract_ir_check.setChecked(True)
        self.subtract_nir_check = QCheckBox("扣除 NIR BG")
        self.subtract_nir_check.setChecked(True)
        background_layout.addWidget(self.subtract_ir_check, 0, 0)
        background_layout.addWidget(self.ir_bg_combo, 0, 1)
        background_layout.addWidget(self.subtract_nir_check, 1, 0)
        background_layout.addWidget(self.nir_bg_combo, 1, 1)
        background_layout.setColumnStretch(1, 1)
        layout.addLayout(background_layout)

        action = QHBoxLayout()
        self.suggest_button = QPushButton("按名称/元数据辅助识别背景")
        self.suggest_button.setToolTip("根据元数据和名称中的 IR BG、NIR BG 关键词推荐背景谱。")
        self.manual_process_button = QPushButton("执行手动背景扣除")
        self.manual_process_button.setToolTip("在后台对勾选的实验谱扣除指定的 IR BG 和/或 NIR BG。")
        self.manual_process_button.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-weight:bold;padding:7px 12px;}"
        )
        action.addWidget(self.suggest_button)
        action.addStretch()
        action.addWidget(self.manual_process_button)
        layout.addLayout(action)
        return tab

    def _build_numbered_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        basis_row = QHBoxLayout()
        basis_row.addWidget(QLabel("编号依据："))
        self.round_basis_radio = QRadioButton("实验轮数编号")
        self.display_basis_radio = QRadioButton("数据排列编号（A 列表最左列）")
        self.round_basis_radio.setChecked(True)
        self.round_basis_radio.setToolTip(
            "使用文件元数据中的 round_number / 实验轮数编号解释下面的编号表达式。"
        )
        self.display_basis_radio.setToolTip(
            "使用 A 区域最左侧从 1 开始的排列编号解释下面的编号表达式。"
        )
        basis_row.addWidget(self.round_basis_radio)
        basis_row.addWidget(self.display_basis_radio)
        basis_row.addStretch()
        layout.addLayout(basis_row)

        spec_note = QLabel(
            "编号可分段输入，也可加入单个编号，例如：1-10,31-40,45。"
            "程序按输入顺序展开后进行一一对应。"
        )
        spec_note.setWordWrap(True)
        spec_note.setStyleSheet("color:#555555;")
        layout.addWidget(spec_note)

        range_layout = QGridLayout()
        self.exp_spec_edit = QLineEdit("1-3")
        self.ir_spec_edit = QLineEdit("4-6")
        self.nir_spec_edit = QLineEdit("7-9")
        for edit in (self.exp_spec_edit, self.ir_spec_edit, self.nir_spec_edit):
            edit.setPlaceholderText("例如 1-10,31-40,45")
            edit.setMinimumWidth(330)
            edit.setToolTip(
                "支持连续区间和独立编号混合输入，例如 1-10,31-40,45。"
                "多个片段用逗号分隔；编号的含义由上方“编号依据”决定。"
            )
        self.numbered_ir_check = QCheckBox("匹配并扣除 IR BG")
        self.numbered_ir_check.setChecked(True)
        self.numbered_nir_check = QCheckBox("匹配并扣除 NIR BG")
        self.numbered_nir_check.setChecked(True)
        range_layout.addWidget(QLabel("实验谱编号："), 0, 0)
        range_layout.addWidget(self.exp_spec_edit, 0, 1, 1, 3)
        range_layout.addWidget(self.numbered_ir_check, 1, 0)
        range_layout.addWidget(self.ir_spec_edit, 1, 1, 1, 3)
        range_layout.addWidget(self.numbered_nir_check, 2, 0)
        range_layout.addWidget(self.nir_spec_edit, 2, 1, 1, 3)
        range_layout.setColumnStretch(4, 1)
        layout.addLayout(range_layout)

        self.force_sequence_check = QCheckBox("编号缺失时，按当前可用数据的顺序强制一一对应")
        self.force_sequence_check.setChecked(False)
        self.force_sequence_check.setToolTip(
            "未勾选：严格按编号表达式展开后的位置配对；某个编号缺失或重复时，该位置保留为空。"
            "勾选：各组先跳过缺失编号，再按照编号表达式中的现有数据顺序依次对应。"
            "例如实验谱 1-7 缺 6、IR 8-14 缺 11，会把现有 6 张实验谱与现有 6 张 IR BG 顺序对应。"
        )
        layout.addWidget(self.force_sequence_check)

        actions = QHBoxLayout()
        self.preview_mapping_button = QPushButton("生成/重置配对预览")
        self.preview_mapping_button.setToolTip(
            "按当前编号依据、编号表达式、使用勾选和缺失处理方式生成配对表。"
        )
        self.add_mapping_row_button = QPushButton("添加空配对行")
        self.add_mapping_row_button.setToolTip("增加一行空配对；随后可选中该行并点击“编辑所选配对”指定文件。")
        self.edit_mapping_row_button = QPushButton("编辑所选配对")
        self.edit_mapping_row_button.setToolTip("在单独窗口中修改当前配对行；主表始终直接显示完整文件名。")
        self.remove_mapping_row_button = QPushButton("删除所选配对行")
        self.remove_mapping_row_button.setToolTip("删除当前选中的配对行。")
        self.numbered_process_button = QPushButton("按当前配对表批量扣除")
        self.numbered_process_button.setToolTip("读取当前配对表中显示的实验谱与背景文件，在后台逐组执行背景扣除。")
        self.numbered_process_button.setStyleSheet(
            "QPushButton{background:#2e7d32;color:white;font-weight:bold;padding:7px 12px;}"
        )
        actions.addWidget(self.preview_mapping_button)
        actions.addWidget(self.add_mapping_row_button)
        actions.addWidget(self.edit_mapping_row_button)
        actions.addWidget(self.remove_mapping_row_button)
        actions.addStretch()
        actions.addWidget(self.numbered_process_button)
        layout.addLayout(actions)

        self.mapping_table = QTableWidget(0, 3)
        self.mapping_table.setHorizontalHeaderLabels(["实验谱", "IR BG", "NIR BG"])
        self.mapping_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.mapping_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.mapping_table.setMinimumHeight(230)
        self.mapping_table.setToolTip(
            "配对结果直接显示完整文件名，不需要展开下拉框查看。需要修改时选中一行并点击“编辑所选配对”。"
        )
        self.mapping_table.setWordWrap(False)
        self.mapping_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.mapping_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        header = self.mapping_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column in range(3):
            self.mapping_table.setColumnWidth(column, 620)
        layout.addWidget(self.mapping_table)

        self.mapping_status_label = QLabel(
            "严格模式按编号表达式的位置对应；强制模式跳过缺失编号后按现有数据顺序对应。"
        )
        self.mapping_status_label.setWordWrap(True)
        self.mapping_status_label.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:6px;}"
        )
        layout.addWidget(self.mapping_status_label)
        return tab

    def _connect_signals(self):
        self.refresh_button.clicked.connect(self.refresh_from_session)
        self.import_button.clicked.connect(self._import_excel)
        self.clear_button.clicked.connect(self._clear)
        self.source_table.itemChanged.connect(self._on_source_item_changed)
        self.select_all_source_button.clicked.connect(
            lambda: self._set_all_source_checked(True)
        )
        self.select_none_source_button.clicked.connect(
            lambda: self._set_all_source_checked(False)
        )
        self.experiment_type_selector.selection_requested.connect(
            self._set_checked_experiment_types
        )
        self.suggest_button.clicked.connect(self._suggest_backgrounds)
        self.manual_process_button.clicked.connect(self._process_manual)
        self.preview_mapping_button.clicked.connect(self._preview_mapping)
        self.add_mapping_row_button.clicked.connect(self._add_empty_mapping_row)
        self.edit_mapping_row_button.clicked.connect(self._edit_selected_mapping_row)
        self.remove_mapping_row_button.clicked.connect(self._remove_mapping_rows)
        self.numbered_process_button.clicked.connect(self._process_numbered)
        for edit in (self.exp_spec_edit, self.ir_spec_edit, self.nir_spec_edit):
            edit.textChanged.connect(self._invalidate_mapping_preview)
        self.round_basis_radio.toggled.connect(self._invalidate_mapping_preview)
        self.display_basis_radio.toggled.connect(self._invalidate_mapping_preview)
        self.force_sequence_check.toggled.connect(self._invalidate_mapping_preview)
        self.numbered_ir_check.toggled.connect(self._invalidate_mapping_preview)
        self.numbered_nir_check.toggled.connect(self._invalidate_mapping_preview)
        self.experiment_list.itemChanged.connect(self._mark_result_dirty)
        self.ir_bg_combo.currentIndexChanged.connect(self._mark_result_dirty)
        self.nir_bg_combo.currentIndexChanged.connect(self._mark_result_dirty)
        self.subtract_ir_check.toggled.connect(self._mark_result_dirty)
        self.subtract_nir_check.toggled.connect(self._mark_result_dirty)
        self.exp_spec_edit.textChanged.connect(self._mark_result_dirty)
        self.ir_spec_edit.textChanged.connect(self._mark_result_dirty)
        self.nir_spec_edit.textChanged.connect(self._mark_result_dirty)
        self.round_basis_radio.toggled.connect(self._mark_result_dirty)
        self.display_basis_radio.toggled.connect(self._mark_result_dirty)
        self.force_sequence_check.toggled.connect(self._mark_result_dirty)
        self.numbered_ir_check.toggled.connect(self._mark_result_dirty)
        self.numbered_nir_check.toggled.connect(self._mark_result_dirty)
        self.mapping_table.itemChanged.connect(self._mark_result_dirty)
        self.export_button.clicked.connect(self._export)
        self.next_button.clicked.connect(lambda _checked=False: self.request_next_page.emit())
        self.skip_button.clicked.connect(self._skip)

    def _invalidate_mapping_preview(self, *_args):
        if hasattr(self, "mapping_table"):
            self.mapping_table.setRowCount(0)
        if hasattr(self, "mapping_status_label"):
            self.mapping_status_label.setText(
                "配对设置已变化，请重新生成配对预览。"
            )

    def _input_records(self):
        # 这里保存本步骤处理前的完整输入，参数变化时据此重置当前结果。
        # 失效处理基于本页完整输入集合，使局部勾选只影响本次背景扣除选择。
        return [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]

    def _set_result_valid(self, valid):
        self._result_valid = bool(valid)
        self.export_button.setEnabled(self._result_valid)
        self.next_button.setEnabled(self._result_valid)
        set_skip_button_state(
            self.skip_button, "背景扣除", processed=self._result_valid, next_name="光谱平滑"
        )
        if hasattr(self, "result_state_label"):
            self.result_state_label.setText(
                "当前结果：✓ 背景扣除结果有效" if self._result_valid else "当前结果：尚未执行背景扣除"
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
            "background_corrected", records, input_stage=input_stage
        )
        self._set_result_valid(False)
        self.result_state_label.setText("当前结果：⚠ 输入或设置已修改，需要重新执行背景扣除")
        self.result_state_label.setStyleSheet("color:#ef6c00;font-weight:bold;")
        self.records_changed.emit()
        self.log_panel.append("背景扣除输入或设置已修改，当前结果已重置，请重新执行背景扣除。")

    def invalidate_upstream_session_data(self):
        """当前流程更新时清除本页流程输入，等待重新载入最新结果。"""
        if self._source_mode != "session":
            return
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self.mapping_table.setRowCount(0)
        self._set_result_valid(False)
        self._refresh_views()
        self.source_label.setText("上游流程已变化，请重新载入当前流程结果")
        self.log_panel.append("当前流程结果已更新，本页已清除先前载入的流程数据，请重新载入最新结果。")

    def refresh_from_session(self):
        if not session_stage_is_ready(
            self,
            self.session,
            step_name="背景扣除",
            minimum_stage="time_normalized",
            output_stage="background_corrected",
            input_hint="在本页读取适合作为输入的处理结果 Excel。",
        ):
            return
        current_revision = session_revision(self.session)
        if self.records and self._loaded_session_revision == current_revision:
            self.log_panel.append("当前流程结果已经载入，本页保持现有数据。")
            return
        if not confirm_replace_loaded_data(self, self.records, self.imported_excel_paths, "当前分析结果"):
            return
        records = list(self.session.current_records)
        accepted, rejected = split_records_before_stage(records, "background_corrected")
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
            accepted, rejected = split_records_before_stage(loaded, "background_corrected")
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
                f"Excel 导入完成：新增 {len(accepted)} 张可用输入；当前共 {len(self.records)} 张谱。"
            )
            if rejected:
                QMessageBox.warning(
                    self, "已阻止重复背景扣除输入",
                    f"所选 Excel 中有 {len(rejected)} 张光谱已经完成背景扣除或处于更后阶段，已自动跳过。",
                )
            if errors:
                QMessageBox.warning(self, "部分 Excel 读取失败", "\n".join(errors[:12]))

        start_analysis_task(
            self,
            _load_background_excels,
            list(paths),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "Excel 读取失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid),
            progress_bar=self.progress,
            busy_widgets=(self.import_button, self.refresh_button, self.clear_button, self.manual_process_button, self.numbered_process_button, self.export_button, self.next_button, self.skip_button),
        )

    def _clear(self):
        if not confirm_clear_loaded_data(self, bool(self.records or self.imported_excel_paths or self._result_valid), "第二阶段当前数据、配对设置和未导出背景扣除结果"):
            return
        # 清空已生成结果时同步重置 AnalysisSession，使界面状态与流程状态一致。
        if self._result_valid:
            input_records = self._input_records()
            input_stage = records_stage(
                input_records,
                default=str(self.session.settings.get("current_stage", "") or ""),
            )
            self.session.invalidate_from_stage(
                "background_corrected", input_records, input_stage=input_stage
            )
            self.records_changed.emit()
        self.records = []
        self.imported_excel_paths = []
        self._loaded_session_revision = None
        self._source_mode = None
        self.mapping_table.setRowCount(0)
        self._set_result_valid(False)
        self._refresh_views()
        self.log_panel.append("已清空第二阶段数据。")

    def _refresh_views(self):
        valid = [record for record in self.records if record.is_valid and record.spectrum_for_stage() is not None]
        self._suspend_dirty = True
        self._source_table_updating = True
        self.source_table.setRowCount(len(self.records))
        for row, record in enumerate(self.records):
            order_item = QTableWidgetItem(str(row + 1))
            order_item.setData(Qt.ItemDataRole.UserRole, record)
            order_item.setFlags(order_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            use_item = QTableWidgetItem("")
            use_item.setFlags(use_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            # 本页“数据使用”属于背景扣除的局部选择，与上游 record.selected 状态独立。
            # SpectrumRecord.selected。进入本页的有效流程记录默认全部勾选。
            use_item.setCheckState(
                Qt.CheckState.Checked
                if record.is_valid and record.spectrum_for_stage() is not None
                else Qt.CheckState.Unchecked
            )
            use_item.setData(Qt.ItemDataRole.UserRole, record)
            self.source_table.setItem(row, 0, order_item)
            self.source_table.setItem(row, 1, use_item)
            values = [
                record.display_name,
                record.metadata.get("round_number", ""),
                _explicit_background_type(record),
                record.metadata.get("processing_stage", ""),
                record.error or "正常",
            ]
            for column, value in enumerate(values, start=2):
                self.source_table.setItem(row, column, QTableWidgetItem(str(value)))
            name_width = self.source_table.fontMetrics().horizontalAdvance(
                str(record.display_name)
            ) + 48
            if name_width > self.source_table.columnWidth(2):
                self.source_table.setColumnWidth(2, min(name_width, 3200))
        self._source_table_updating = False
        self.experiment_type_selector.set_records(self.records)
        self._refresh_background_combos()
        self.source_label.setText(
            workflow_source_text(
                valid, self._source_mode, input_stage=str(self.session.settings.get("current_stage", "") or "")
            )
        )
        self.mapping_table.setRowCount(0)
        self._suspend_dirty = False

    def _on_source_item_changed(self, item):
        if self._source_table_updating or item.column() != 1:
            return
        self.experiment_type_selector.reset_filter()
        self._refresh_background_combos()
        self.mapping_table.setRowCount(0)
        self.mapping_status_label.setText("数据使用勾选已变化，请重新生成配对预览。")
        self._mark_result_dirty()

    def _set_source_checks(self, predicate):
        """按当前页面的选择规则统一更新“使用”勾选。"""

        self._source_table_updating = True
        self.source_table.blockSignals(True)
        try:
            for row in range(self.source_table.rowCount()):
                order_item = self.source_table.item(row, 0)
                use_item = self.source_table.item(row, 1)
                record = order_item.data(Qt.ItemDataRole.UserRole) if order_item else None
                if use_item is None or record is None:
                    continue
                available = bool(
                    record.is_valid and record.spectrum_for_stage() is not None
                )
                checked = available and bool(predicate(record))
                use_item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
        finally:
            self.source_table.blockSignals(False)
            self._source_table_updating = False
        self._refresh_background_combos()
        self.mapping_table.setRowCount(0)
        self.mapping_status_label.setText("数据使用勾选已变化，请重新生成配对预览。")
        self._mark_result_dirty()

    def _set_all_source_checked(self, checked):
        self.experiment_type_selector.reset_filter()
        self._set_source_checks(lambda _record: bool(checked))

    def _set_checked_experiment_types(self, type_numbers):
        selected_types = {int(value) for value in (type_numbers or set())}
        self._set_source_checks(
            lambda record: record_experiment_type_number(record) in selected_types
        )

    def _checked_entries(self):
        entries = []
        for row in range(self.source_table.rowCount()):
            use_item = self.source_table.item(row, 1)
            order_item = self.source_table.item(row, 0)
            if use_item is None or use_item.checkState() != Qt.CheckState.Checked:
                continue
            record = order_item.data(Qt.ItemDataRole.UserRole) if order_item else None
            if record is not None and record.is_valid and record.spectrum_for_stage() is not None:
                entries.append((row + 1, record))
        return entries

    def _refresh_background_combos(self):
        previous_ir = self.ir_bg_combo.currentData()
        previous_nir = self.nir_bg_combo.currentData()
        valid = [record for _, record in self._checked_entries()]
        self.experiment_list.set_records(valid, checkable=True)
        for index in range(self.experiment_list.count()):
            item = self.experiment_list.item(index)
            record = item.data(Qt.ItemDataRole.UserRole)
            if _explicit_background_type(record):
                item.setCheckState(Qt.CheckState.Unchecked)
        self.ir_bg_combo.clear()
        self.nir_bg_combo.clear()
        self.ir_bg_combo.addItem("未选择", None)
        self.nir_bg_combo.addItem("未选择", None)
        for record in valid:
            self.ir_bg_combo.addItem(record.display_name, record)
            self.nir_bg_combo.addItem(record.display_name, record)

        def restore_previous(combo, previous):
            if previous is None:
                return False
            for index in range(1, combo.count()):
                if combo.itemData(index) is previous:
                    combo.setCurrentIndex(index)
                    return True
            return False

        restore_previous(self.ir_bg_combo, previous_ir)
        restore_previous(self.nir_bg_combo, previous_nir)
        # 数据源勾选变化时保留用户已选背景，仅为空的背景选择补充自动推荐。
        self._suggest_backgrounds(preserve_existing=True)

    def _suggest_backgrounds(self, _checked=False, preserve_existing=False):
        """保守地辅助推荐背景。

        自动推荐只读取文件名中的独立 ``IR BG`` / ``NIR BG`` 标记；
        ``background_type`` 元数据保持记录用途。用户可在下拉框中指定任意背景谱。
        """

        if not preserve_existing:
            self.ir_bg_combo.setCurrentIndex(0)
            self.nir_bg_combo.setCurrentIndex(0)
        if self.ir_bg_combo.currentData() is None:
            for index in range(1, self.ir_bg_combo.count()):
                record = self.ir_bg_combo.itemData(index)
                if _explicit_background_type(record) == "IR BG":
                    self.ir_bg_combo.setCurrentIndex(index)
                    break
        if self.nir_bg_combo.currentData() is None:
            for index in range(1, self.nir_bg_combo.count()):
                record = self.nir_bg_combo.itemData(index)
                if _explicit_background_type(record) == "NIR BG":
                    self.nir_bg_combo.setCurrentIndex(index)
                    break

    def _process_manual(self):
        experiments = self.experiment_list.checked_records()
        if not experiments:
            QMessageBox.warning(self, "未选择实验谱", "请勾选一张或多张实验光谱。")
            return
        ir_record = self.ir_bg_combo.currentData() if self.subtract_ir_check.isChecked() else None
        nir_record = self.nir_bg_combo.currentData() if self.subtract_nir_check.isChecked() else None
        if self.subtract_ir_check.isChecked() and ir_record is None:
            QMessageBox.warning(self, "缺少 IR BG", "已勾选扣除 IR BG，但未选择背景谱。")
            return
        if self.subtract_nir_check.isChecked() and nir_record is None:
            QMessageBox.warning(self, "缺少 NIR BG", "已勾选扣除 NIR BG，但未选择背景谱。")
            return
        if ir_record is None and nir_record is None:
            QMessageBox.warning(self, "未选择背景", "请至少选择并启用一种背景扣除。")
            return
        mapping = [(record, ir_record, nir_record) for record in experiments]
        self._start_subtraction(mapping, "manual")

    @staticmethod
    def _round_number(record):
        try:
            return int(float(record.metadata.get("round_number")))
        except (TypeError, ValueError):
            return None

    def _entry_key(self, display_index, record):
        return self._round_number(record) if self.round_basis_radio.isChecked() else int(display_index)

    def _checked_buckets(self):
        buckets = {}
        for display_index, record in self._checked_entries():
            key = self._entry_key(display_index, record)
            if key is not None:
                buckets.setdefault(int(key), []).append(record)
        return buckets

    def _records_for_identifiers(self, identifiers, *, strict):
        """按编号表达式的展开顺序返回记录。

        strict=True 时保留每个编号的位置，缺失或重复编号返回 None；
        strict=False 时跳过缺失编号，重复编号取第一条并给出警告。
        """

        buckets = self._checked_buckets()
        records = []
        warnings = []
        for number in identifiers:
            matches = buckets.get(int(number), [])
            if len(matches) == 1:
                records.append(matches[0])
                continue
            if len(matches) == 0:
                if strict:
                    records.append(None)
                continue
            if strict:
                records.append(None)
                warnings.append(f"编号 {number} 对应 {len(matches)} 条数据，严格模式保留为空")
            else:
                records.append(matches[0])
                warnings.append(f"编号 {number} 对应 {len(matches)} 条数据，强制模式暂取第一条")
        return records, warnings

    def _read_identifier_specs(self):
        specs = {}
        requests = [("实验谱", self.exp_spec_edit, True)]
        requests.append(("IR BG", self.ir_spec_edit, self.numbered_ir_check.isChecked()))
        requests.append(("NIR BG", self.nir_spec_edit, self.numbered_nir_check.isChecked()))
        for label, edit, enabled in requests:
            if not enabled:
                specs[label] = []
                continue
            numbers, error = _parse_identifier_spec(edit.text())
            if error:
                return None, f"{label}：{error}"
            specs[label] = numbers
        if not specs.get("实验谱"):
            return None, "实验谱编号不能为空。"
        return specs, None

    def _build_mapping(self):
        specs, error = self._read_identifier_specs()
        if error:
            return [], error

        exp_ids = specs["实验谱"]
        ir_ids = specs["IR BG"]
        nir_ids = specs["NIR BG"]
        force = self.force_sequence_check.isChecked()
        warnings = []

        if force:
            experiments, notes = self._records_for_identifiers(exp_ids, strict=False)
            warnings.extend(notes)
            ir = []
            if self.numbered_ir_check.isChecked():
                ir, notes = self._records_for_identifiers(ir_ids, strict=False)
                warnings.extend(notes)
            nir = []
            if self.numbered_nir_check.isChecked():
                nir, notes = self._records_for_identifiers(nir_ids, strict=False)
                warnings.extend(notes)

            mapping = []
            for index, experiment in enumerate(experiments):
                ir_bg = (
                    ir[index]
                    if self.numbered_ir_check.isChecked() and index < len(ir)
                    else None
                )
                nir_bg = (
                    nir[index]
                    if self.numbered_nir_check.isChecked() and index < len(nir)
                    else None
                )
                mapping.append((experiment, ir_bg, nir_bg))

            if self.numbered_ir_check.isChecked() and len(ir) != len(experiments):
                warnings.append(f"实验谱 {len(experiments)} 张，IR BG {len(ir)} 张")
            if self.numbered_nir_check.isChecked() and len(nir) != len(experiments):
                warnings.append(f"实验谱 {len(experiments)} 张，NIR BG {len(nir)} 张")

            message = (
                "强制顺序配对：已按编号表达式的输入顺序展开，并跳过缺失编号。"
            )
            if warnings:
                message += " " + "；".join(warnings) + "。可选中对应行并点击“编辑所选配对”手动修改。"
            return mapping, message

        experiments, notes = self._records_for_identifiers(exp_ids, strict=True)
        warnings.extend(notes)
        ir = []
        if self.numbered_ir_check.isChecked():
            ir, notes = self._records_for_identifiers(ir_ids, strict=True)
            warnings.extend(notes)
        nir = []
        if self.numbered_nir_check.isChecked():
            nir, notes = self._records_for_identifiers(nir_ids, strict=True)
            warnings.extend(notes)

        lengths = [len(experiments)]
        if self.numbered_ir_check.isChecked():
            lengths.append(len(ir))
        if self.numbered_nir_check.isChecked():
            lengths.append(len(nir))
        row_count = max(lengths) if lengths else 0
        mapping = []
        for index in range(row_count):
            experiment = experiments[index] if index < len(experiments) else None
            ir_bg = (
                ir[index]
                if self.numbered_ir_check.isChecked() and index < len(ir)
                else None
            )
            nir_bg = (
                nir[index]
                if self.numbered_nir_check.isChecked() and index < len(nir)
                else None
            )
            mapping.append((experiment, ir_bg, nir_bg))

        if self.numbered_ir_check.isChecked() and len(ir_ids) != len(exp_ids):
            warnings.append(
                f"实验谱编号位置 {len(exp_ids)} 个，IR BG 编号位置 {len(ir_ids)} 个"
            )
        if self.numbered_nir_check.isChecked() and len(nir_ids) != len(exp_ids):
            warnings.append(
                f"实验谱编号位置 {len(exp_ids)} 个，NIR BG 编号位置 {len(nir_ids)} 个"
            )

        incomplete = any(
            exp is None
            or (self.numbered_ir_check.isChecked() and ir_bg is None)
            or (self.numbered_nir_check.isChecked() and nir_bg is None)
            for exp, ir_bg, nir_bg in mapping
        )
        if incomplete:
            message = (
                "严格按编号表达式展开后的位置配对：存在缺失、重复编号或三组位置数量不一致。"
                "可在配对表中逐项修改，或勾选强制顺序配对。"
            )
        else:
            message = "严格按编号表达式展开后的位置配对完成。"
        if warnings:
            message += " " + "；".join(warnings) + "。"
        return mapping, message

    def _record_combo(self, selected, allow_none=True):
        """仅在“编辑配对”对话框中使用的文件选择框。"""
        combo = NoWheelComboBox()
        if allow_none:
            combo.addItem("未选择", None)
        entries = self._checked_entries()
        for display_index, record in entries:
            round_number = self._round_number(record)
            full_name = str(record.display_name or Path(record.source_path).name)
            label = f"排列 {display_index}"
            if round_number is not None:
                label += f" / 轮数 {round_number}"
            label += f"：{full_name}"
            combo.addItem(label, record)
            combo.setItemData(combo.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
        if selected is not None:
            for index in range(combo.count()):
                if combo.itemData(index) is selected:
                    combo.setCurrentIndex(index)
                    break
        combo.setMinimumWidth(760)
        try:
            combo.view().setMinimumWidth(1100)
        except Exception:
            pass
        return combo

    @staticmethod
    def _mapping_item(record, disabled_text="不扣除"):
        if record is None:
            text = "未选择"
        elif isinstance(record, str):
            text = record
        else:
            text = str(record.display_name or Path(record.source_path).name)
        item = QTableWidgetItem(text if text else disabled_text)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        item.setData(Qt.ItemDataRole.UserRole, None if isinstance(record, str) else record)
        item.setToolTip(text)
        return item

    def _set_mapping_row(self, row, experiment, ir_bg, nir_bg):
        self.mapping_table.setItem(row, 0, self._mapping_item(experiment))
        if self.numbered_ir_check.isChecked():
            self.mapping_table.setItem(row, 1, self._mapping_item(ir_bg))
        else:
            self.mapping_table.setItem(row, 1, self._mapping_item("不扣除"))
        if self.numbered_nir_check.isChecked():
            self.mapping_table.setItem(row, 2, self._mapping_item(nir_bg))
        else:
            self.mapping_table.setItem(row, 2, self._mapping_item("不扣除"))
        for column in range(3):
            item = self.mapping_table.item(row, column)
            if item is not None:
                width = self.mapping_table.fontMetrics().horizontalAdvance(item.text()) + 48
                if width > self.mapping_table.columnWidth(column):
                    self.mapping_table.setColumnWidth(column, min(width, 3200))

    def _append_mapping_row(self, experiment, ir_bg, nir_bg):
        row = self.mapping_table.rowCount()
        self.mapping_table.insertRow(row)
        self._set_mapping_row(row, experiment, ir_bg, nir_bg)

    def _add_empty_mapping_row(self):
        self._append_mapping_row(None, None, None)
        row = self.mapping_table.rowCount() - 1
        if row >= 0:
            self.mapping_table.selectRow(row)
            self._edit_mapping_row(row)

    def _edit_selected_mapping_row(self):
        rows = sorted({index.row() for index in self.mapping_table.selectedIndexes()})
        if len(rows) != 1:
            QMessageBox.information(self, "请选择一行", "请先选择且只选择一行配对记录。")
            return
        self._edit_mapping_row(rows[0])

    def _edit_mapping_row(self, row):
        current = []
        for column in range(3):
            item = self.mapping_table.item(row, column)
            current.append(item.data(Qt.ItemDataRole.UserRole) if item is not None else None)

        dialog = QDialog(self)
        dialog.setWindowTitle(f"编辑第 {row + 1} 行配对")
        form = QFormLayout(dialog)
        exp_combo = self._record_combo(current[0])
        form.addRow("实验谱：", exp_combo)
        ir_combo = None
        if self.numbered_ir_check.isChecked():
            ir_combo = self._record_combo(current[1])
            form.addRow("IR BG：", ir_combo)
        nir_combo = None
        if self.numbered_nir_check.isChecked():
            nir_combo = self._record_combo(current[2])
            form.addRow("NIR BG：", nir_combo)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._set_mapping_row(
            row,
            exp_combo.currentData(),
            ir_combo.currentData() if ir_combo is not None else None,
            nir_combo.currentData() if nir_combo is not None else None,
        )

    def _preview_mapping(self):
        mapping, message = self._build_mapping()
        self.mapping_table.setRowCount(0)
        for experiment, ir_bg, nir_bg in mapping:
            self._append_mapping_row(experiment, ir_bg, nir_bg)
        basis = "实验轮数编号" if self.round_basis_radio.isChecked() else "数据排列编号"
        self.mapping_status_label.setText(f"编号依据：{basis}。{message}")
        if not mapping:
            QMessageBox.warning(self, "未生成配对", message)

    def _remove_mapping_rows(self):
        rows = sorted({index.row() for index in self.mapping_table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.mapping_table.removeRow(row)

    def _mapping_from_table(self):
        mapping = []
        errors = []
        for row in range(self.mapping_table.rowCount()):
            exp_item = self.mapping_table.item(row, 0)
            ir_item = self.mapping_table.item(row, 1)
            nir_item = self.mapping_table.item(row, 2)
            experiment = exp_item.data(Qt.ItemDataRole.UserRole) if exp_item is not None else None
            ir_bg = ir_item.data(Qt.ItemDataRole.UserRole) if self.numbered_ir_check.isChecked() and ir_item is not None else None
            nir_bg = nir_item.data(Qt.ItemDataRole.UserRole) if self.numbered_nir_check.isChecked() and nir_item is not None else None
            missing = []
            if experiment is None:
                missing.append("实验谱")
            if self.numbered_ir_check.isChecked() and ir_bg is None:
                missing.append("IR BG")
            if self.numbered_nir_check.isChecked() and nir_bg is None:
                missing.append("NIR BG")
            if missing:
                errors.append(f"第 {row + 1} 行缺少：{', '.join(missing)}")
            else:
                mapping.append((experiment, ir_bg, nir_bg))
        return mapping, errors

    def _process_numbered(self):
        if self.mapping_table.rowCount() == 0:
            self._preview_mapping()
            if self.mapping_table.rowCount() == 0:
                return
        if not self.numbered_ir_check.isChecked() and not self.numbered_nir_check.isChecked():
            QMessageBox.warning(self, "未选择背景", "请至少启用一种编号背景匹配。")
            return
        mapping, errors = self._mapping_from_table()
        if errors:
            QMessageBox.warning(self, "配对表不完整", "\n".join(errors[:20]))
            return
        if not mapping:
            QMessageBox.warning(self, "没有配对", "请先生成或手动建立至少一行完整配对。")
            return
        matching_name = (
            "display_order_forced_sequence" if self.display_basis_radio.isChecked() and self.force_sequence_check.isChecked()
            else "display_order_strict" if self.display_basis_radio.isChecked()
            else "round_number_forced_sequence" if self.force_sequence_check.isChecked()
            else "round_number_strict"
        )
        self._start_subtraction(mapping, matching_name)

    def _start_subtraction(self, mapping, matching_name):
        start_revision = session_revision(self.session)

        def on_result(output):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "背景扣除"
            ):
                return
            self._finish_processing(output)

        start_analysis_task(
            self,
            _subtract_background_task,
            list(mapping),
            matching_name,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "背景扣除失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid),
            progress_bar=self.progress,
            busy_widgets=(
                self.manual_process_button, self.numbered_process_button,
                self.import_button, self.refresh_button, self.clear_button,
                self.source_table, self.experiment_list,
                self.ir_bg_combo, self.nir_bg_combo,
                self.subtract_ir_check, self.subtract_nir_check,
                self.mapping_table, self.preview_mapping_button,
                self.add_mapping_row_button, self.edit_mapping_row_button, self.remove_mapping_row_button,
                self.exp_spec_edit, self.ir_spec_edit, self.nir_spec_edit,
                self.round_basis_radio, self.display_basis_radio, self.force_sequence_check,
                self.numbered_ir_check, self.numbered_nir_check, self.suggest_button,
                self.export_button, self.next_button, self.skip_button,
            ),
        )

    def _finish_processing(self, output):
        if self._source_mode == "excel":
            self.session.clear_pipeline_history()
        self.session.set_stage("background_corrected", output)
        self.records_changed.emit()
        self._set_result_valid(bool(output))
        self.log_panel.append(f"背景扣除完成：{len(output)} 张实验谱。")
        QMessageBox.information(self, "背景扣除完成", f"已生成 {len(output)} 张结果谱。")

    def _skip(self):
        had_result = bool(self._result_valid)
        # “跳过本步骤”表示原样传递本页输入，不受背景扣除页面的实验谱勾选状态影响。
        records = self._input_records()
        if records and self._result_valid:
            if not ask_yes_no(
                self,
                "确认跳过背景扣除",
                "本次会话已经生成背景扣除结果。\n"
                "点击“是”将改用背景扣除前的当前页面数据进入光谱平滑；"
                "如需使用已扣背景结果，请点击“继续光谱平滑”。",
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
                self.session.invalidate_from_stage("background_corrected", records, input_stage=pass_through_stage)
            else:
                self.session.set_current_records(records, stage=pass_through_stage)
        self._set_result_valid(False)
        self.records_changed.emit()
        self.request_next_page.emit()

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
            dialog_title="选择背景扣除导出位置",
            source_description="当前背景扣除输入数据",
        )

    def _export(self):
        records = list(self.session.background_corrected_records)
        if not records:
            QMessageBox.warning(self, "没有结果", "请先完成背景扣除。")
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
                "选择背景扣除导出位置",
                str(self._default_output_parent(records)),
            )
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "background_corrected")
        limits, high_left, x_axis_mode = self._plot_limits(records[0])
        settings = {
            "export_x_axis": x_axis_mode,
            "stage": "background_corrected",
            "export_image_size_inches": self.export_image_size.value(),
            "records": [
                {
                    "display_name": record.display_name,
                    "ir_background": record.metadata.get("ir_background", ""),
                    "nir_background": record.metadata.get("nir_background", ""),
                    "matching": record.metadata.get("background_matching", "manual"),
                }
                for record in records
            ],
        }

        def on_result(result_path):
            self.log_panel.append(f"背景扣除结果已输出：{result_path}")
            QMessageBox.information(self, "输出完成", str(result_path))

        start_analysis_task(
            self,
            _export_background_task,
            records,
            output,
            limits,
            high_left,
            settings,
            bool(self.export_processed_check.isChecked()),
            bool(self.export_plot_check.isChecked()),
            self.export_image_size.value(),
            x_axis_mode,
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "输出失败", message),
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.manual_process_button, self.numbered_process_button),
        )
        return output
