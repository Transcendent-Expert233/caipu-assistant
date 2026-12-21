# -*- coding: utf-8 -*-

from __future__ import annotations

from app_info import APP_VERSION

import json
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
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

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.file_dialogs import get_open_file_names, get_existing_directory

from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.project_export_actions import export_failed, has_extra_output, pick_export_parent, project_export_call
from gui.spectrum_analysis.project_runs import (
    accept_project_batch, can_start_project_step, project_call, project_skip, result_payload,
)
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    ImageExportSizeWidget,
    PlotRangeWidget,
    SpectrumPreviewWidget,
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
    confirm_processing_input_compatibility,
)
from gui.widgets.table_layout import configure_scrollable_table, configure_table_height_policy
from gui.spectrum_analysis.step_feedback import show_feedback, start_step_task
from gui.widgets import theme
from gui.widgets.button_styles import (
    style_primary_action_button,
    style_workflow_continue_button,
    style_workflow_export_button,
)
from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    add_workflow_action_row,
    create_export_settings_layout,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import NoWheelComboBox
from utils.output_paths import unique_timestamped_output_dir
from processing.experiment_type import record_experiment_type_number, record_experiment_identity
from processing.background_pairing import PairRule, expand_rules, suggest_rules, background_identity, SEQUENCE_HINT
from gui.spectrum_analysis.common_widgets import stage_display_name
from processing.axis_conversion import display_range_to_ir_range, spectrum_display_axis
from processing.excel_io import export_records_to_excel, load_records_from_excel
from processing.plot_export import export_record_plots
from processing.spectrum_math import subtract_backgrounds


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
    from processing.scan_basis import KEY, background, encode, infer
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
                    KEY: encode(background(infer(experiment.metadata),
                                [infer(r.metadata) for r in (ir_bg, nir_bg) if r is not None])),
                },
            )
        )
    if progress:
        progress(total, total, "背景扣除完成")
    return output


def _export_background_task(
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
        self._updating_rules = False
        self._suggestion_notes = []
        self._build_ui()
        self._connect_signals()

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
        configure_page_scroll_area(scroll)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        source_group = QGroupBox("A. 选择数据来源")
        source_layout = QVBoxLayout(source_group)
        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("载入当前流程结果")
        self.import_button = QPushButton("读取处理结果 Excel")
        theme.style_button(self.import_button, "auxiliary")
        self.clear_button = QPushButton("清空本页数据")
        set_uniform_button_width(self.refresh_button, self.import_button, self.clear_button)
        self.refresh_button.setToolTip("使用当前处理流程传入的结果。")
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
            ["序号", "使用", "名称", "实验标识", "背景类型", "处理阶段", "状态"]
        )
        self.source_table.verticalHeader().hide()
        self.source_table.setSortingEnabled(False)
        self.source_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_table_height_policy(self.source_table, populated_min_height=220)
        self.source_table.setToolTip(
            "序号是唯一配对依据，取消使用不改变序号。拖动或双击表头分隔线调整列宽，可横向滚动查看完整文字。"
        )
        configure_scrollable_table(
            self.source_table,
            {0: 75, 1: 70, 2: 480, 3: 200, 4: 150, 5: 200, 6: 180},
            no_elide_columns=(2,),
        )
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

        process_group = QGroupBox("B. 背景配对与扣除")
        self._build_pairing_ui(QVBoxLayout(process_group))
        layout.addWidget(process_group)

        preview_group = QGroupBox("C. 背景扣除结果预览")
        preview_layout = QVBoxLayout(preview_group)
        preview_select_row = QHBoxLayout()
        preview_select_row.addWidget(QLabel("预览实验光谱："))
        self.preview_combo = NoWheelComboBox()
        self.preview_combo.setToolTip("选择一张已完成背景扣除的实验光谱进行预览。")
        preview_select_row.addWidget(self.preview_combo, 1)
        preview_layout.addLayout(preview_select_row)
        self.preview_widget = SpectrumPreviewWidget()
        self.preview_widget.set_scroll_area(scroll)
        preview_layout.addWidget(self.preview_widget)
        layout.addWidget(preview_group)

        output_group = QGroupBox("D. 输出与后续步骤")
        output_layout = create_export_settings_layout(output_group)
        self.plot_range = PlotRangeWidget(include_y_range=True)
        add_labeled_widget_row(output_layout, "导出图坐标范围：", self.plot_range)
        self.export_image_size = ImageExportSizeWidget(8.2, 5.2)
        add_labeled_widget_row(output_layout, "导出图片尺寸 / 长宽比：", self.export_image_size)
        self.export_processed_check = QCheckBox("处理结果 Excel")
        self.export_processed_check.setChecked(True)
        self.export_processed_check.setToolTip(
            "导出 processing_results.xlsx，保存本阶段处理结果，并以背景扣除后的 Final Intensity 作为后续主谱。"
        )
        self.export_plot_check = QCheckBox("处理后谱图")
        self.export_plot_check.setChecked(True)
        self.export_plot_check.setToolTip("在 images 子文件夹导出背景扣除后的谱图。")
        self.auto_export_check = QCheckBox("优先使用输入文件所在目录")
        self.auto_export_check.setChecked(True)
        self.auto_export_check.setToolTip(
            "勾选后，点击“导出本步骤结果”会在输入 Excel 的原目录新建结果文件夹；若输入 Excel 来自多个文件夹，会提示并改为手动选择位置。未勾选时始终手动选择导出位置。"
        )
        add_export_option_rows(
            output_layout,
            [self.export_processed_check, self.export_plot_check],
            location_checkbox=self.auto_export_check,
        )
        self.export_button = QPushButton("导出本步骤结果")
        self.export_button.setEnabled(False)
        style_workflow_export_button(self.export_button)
        self.export_button.setToolTip("按上方勾选内容导出背景扣除结果。")
        self.next_button = QPushButton("继续光谱平滑与缩放")
        self.next_button.setEnabled(False)
        style_workflow_continue_button(self.next_button)
        self.next_button.setToolTip("把背景扣除结果传递到第三阶段的光谱平滑与缩放。")
        self.skip_button = QPushButton()
        set_skip_button_state(self.skip_button, "背景扣除", processed=False, next_name="光谱平滑与缩放")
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

    def _build_pairing_ui(self, layout):
        note = QLabel("自动建议仅供核对，也可完全按序号手动配置。同一 Excel 中的各条光谱独立编号。")
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        self.suggest_button = QPushButton("自动建议配对")
        self.clear_rules_button = QPushButton("清空配对规则")
        self.add_rule_button = QPushButton("添加规则")
        self.remove_rule_button = QPushButton("删除所选规则")
        for button in (self.suggest_button, self.add_rule_button, self.remove_rule_button, self.clear_rules_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)

        self.rule_table = QTableWidget(0, 4)
        self.rule_table.setHorizontalHeaderLabels(["实验谱序号", "IR BG 序号", "NIR BG 序号", "匹配来源"])
        self.rule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rule_table.setSortingEnabled(False)
        configure_scrollable_table(self.rule_table, {0:240,1:220,2:220,3:120})
        configure_table_height_policy(self.rule_table, populated_min_height=150)
        layout.addWidget(self.rule_table)

        hint = QLabel(SEQUENCE_HINT + " 直接双击规则单元格编辑；支持中文标点及降序。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addWidget(QLabel("展开配对结果："))
        self.mapping_table = QTableWidget(0, 8)
        self.mapping_table.setHorizontalHeaderLabels([
            "实验谱序号", "实验谱名称",
            "IR BG 序号", "IR BG 名称",
            "NIR BG 序号", "NIR BG 名称",
            "匹配来源", "状态",
        ])
        self.mapping_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_scrollable_table(
            self.mapping_table,
            {0:90, 1:380, 2:90, 3:380, 4:90, 5:380, 6:105, 7:105},
            no_elide_columns=(1, 3, 5),
        )
        configure_table_height_policy(self.mapping_table, populated_min_height=230)
        layout.addWidget(self.mapping_table)

        self.mapping_status_label = QLabel("请输入配对规则，或生成自动建议。")
        self.mapping_status_label.setWordWrap(True)
        layout.addWidget(self.mapping_status_label)

        # 配对检查在执行按钮内部完成；复用公共操作行组件保持右对齐。
        self.process_button = QPushButton("执行背景扣除")
        style_primary_action_button(self.process_button)
        add_output_action_row(layout, [self.process_button])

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
        self.add_rule_button.clicked.connect(self._add_empty_rule)
        self.remove_rule_button.clicked.connect(self._remove_rules)
        self.clear_rules_button.clicked.connect(self._clear_rules)
        self.process_button.clicked.connect(self._process_pairs)
        self.rule_table.itemChanged.connect(self._rule_changed)
        # 仅在用户离开单元格、编辑器提交内容后刷新配对预览。
        self.rule_table.itemDelegate().closeEditor.connect(
            self._on_rule_editor_closed
        )
        self.export_button.clicked.connect(self._export)
        from .project_export_actions import confirm_step
        self.next_button.clicked.connect(lambda _checked=False: confirm_step(self) and self.request_next_page.emit())
        self.skip_button.clicked.connect(self._skip)
        self.preview_combo.currentIndexChanged.connect(self._update_preview)
        self.preview_widget.bind_plot_range(self.plot_range, self._update_preview)

    def _invalidate_mapping_preview(self, *_args):
        """配对输入发生变化时清空旧展示；执行时始终重新计算，不复用旧检查状态。"""
        if hasattr(self, "mapping_table"):
            self.mapping_table.setRowCount(0)
        if hasattr(self, "mapping_status_label"):
            self.mapping_status_label.setText(
                "配对设置已变化；点击“执行背景扣除”后将重新检查并显示确认结果。"
            )


    def _input_records(self):
        # 这里保存本步骤处理前的完整输入，参数变化时据此重置当前结果。
        # 失效处理基于本页完整输入集合，使局部勾选只影响本次背景扣除选择。
        return [
            record for record in self.records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]

    def _set_result_valid(self, valid, *, feedback=True):
        self._result_valid = bool(valid)
        self.export_button.setEnabled(self._result_valid)
        self.next_button.setEnabled(self._result_valid)
        set_skip_button_state(
            self.skip_button, "背景扣除", processed=self._result_valid, next_name="光谱平滑与缩放"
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
        self.session.invalidate_from_stage(
            "background_corrected", records, input_stage=input_stage
        )
        self._refresh_preview_records()
        self._set_result_valid(False)
        show_feedback(self.result_state_label, "attention", "输入或参数已变更 · 待重新执行")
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
        accepted, rejected = ((records, []) if explicit_project_input(self)
                              else split_records_before_stage(records, "background_corrected"))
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
        paths, _ = get_open_file_names(self, "读取处理结果 Excel", "", "Excel files (*.xlsx *.xlsm)")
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
            if accepted and self._result_valid:
                self._mark_result_dirty()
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
            on_finished=lambda: self._set_result_valid(self._result_valid, feedback=False),
            progress_bar=self.progress,
            busy_widgets=(self.import_button, self.refresh_button, self.clear_button, self.process_button, self.export_button, self.next_button, self.skip_button, self.rule_table, self.source_table, self.select_all_source_button, self.select_none_source_button, self.experiment_type_selector, self.suggest_button, self.add_rule_button, self.remove_rule_button, self.clear_rules_button),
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

    def add_project_background(self, record):
        checks = [self.source_table.item(row, 1).checkState() for row in range(self.source_table.rowCount())]
        rules = self._rules()
        self.records.append(record)
        self._refresh_views()
        self._source_table_updating = True
        try:
            for row, state in enumerate(checks):
                self.source_table.item(row, 1).setCheckState(state)
            for rule in rules:
                self._append_rule(rule)
        finally:
            self._source_table_updating = False
        self._preview_mapping()
        self._mark_result_dirty()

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
            identity_warning = str(record.metadata.get("sidecar_identity_warning") or "")
            background_warning = background_identity(record)[1]
            status_text = (
                record.error
                or ("JSON 文件身份不匹配" if record.metadata.get("sidecar_identity_mismatch") else "")
                or ("附加背景候选" if record.metadata.get("project_background_candidate") else "")
                or background_warning
                or "正常"
            )
            values = [
                record.display_name,
                record_experiment_identity(record, self.config_manager.get("experiment_type_names", {})),
                background_identity(record)[0] or ("待确认" if background_warning else "未标记"),
                stage_display_name(record.metadata.get("processing_stage", "")),
                status_text,
            ]
            for column, value in enumerate(values, start=2):
                item = QTableWidgetItem(str(value))
                if column == 6 and identity_warning:
                    item.setToolTip(identity_warning)
                self.source_table.setItem(row, column, item)
        self._source_table_updating = False
        self.experiment_type_selector.set_records(self.records)
        self._reset_rules_for_data()
        self.source_label.setText(
            workflow_source_text(
                valid, self._source_mode, input_stage=str(self.session.settings.get("current_stage", "") or "")
            )
        )
        self.mapping_table.setRowCount(0)
        self._suspend_dirty = False
        self._refresh_preview_records()

    def _refresh_preview_records(self):
        records = [
            record for record in self.session.background_corrected_records
            if self._result_valid and record.is_valid and record.spectrum_for_stage() is not None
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
            self.preview_combo.setCurrentIndex(selected_index if records else -1)
        finally:
            self.preview_combo.blockSignals(was_blocked)
        self._update_preview()

    def _update_preview(self, *_args):
        record = self.preview_combo.currentData()
        axis_mode, high_left = self.preview_widget.axis_display()
        if record is None:
            self.preview_widget.clear("完成背景扣除后，可在此预览处理结果。")
            return
        values = record.spectrum_for_stage()
        if values is None:
            self.preview_widget.clear("当前实验光谱没有可用于预览的数据。")
            return
        try:
            x = np.asarray(
                spectrum_display_axis(
                    record,
                    axis_mode,
                    float(
                        record.metadata.get("nir_wavelength_nm")
                        or self.config_manager.get("nir_wavelength_nm", 800.0)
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
            [{"y": y, "linewidth": 1.0, "label": "背景扣除后光谱"}],
            xlabel=(
                "SFG Wavelength / nm"
                if axis_mode == "wavelength_nm"
                else r"IR Wavenumber / cm$^{-1}$"
            ),
            ylabel="Intensity",
            status=(
                f"预览：{record.display_name}；IR BG：{record.metadata.get('ir_background') or '未扣除'}；"
                f"NIR BG：{record.metadata.get('nir_background') or '未扣除'}。"
                "坐标范围只控制图像显示，不会截断传递到光谱平滑页面的完整结果数据。"
            ),
            data_key=data_key,
        )

    def _on_source_item_changed(self, item):
        if self._source_table_updating or item.column() != 1:
            return
        self.experiment_type_selector.reset_filter()
        self._invalidate_mapping_preview()
        self.mapping_status_label.setText("数据使用勾选已变化，请重新检查配对。")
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
        self._invalidate_mapping_preview()
        self.mapping_status_label.setText("数据使用勾选已变化，请重新检查配对。")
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

    def _reset_rules_for_data(self):
        self._updating_rules = True
        try:
            self.rule_table.setRowCount(0)
            self._suggestion_notes = []
        finally:
            self._updating_rules = False
        self._invalidate_mapping_preview()

    def _add_empty_rule(self):
        # 编辑新规则期间保留当前预览；离开单元格后再刷新。
        self._append_rule(PairRule(""), invalidate_preview=False)
        row = self.rule_table.rowCount() - 1
        self.rule_table.setCurrentCell(row, 0)
        self.rule_table.editItem(self.rule_table.item(row, 0))

    def _append_rule(self, rule, *, invalidate_preview=True):
        self._updating_rules = True
        try:
            row = self.rule_table.rowCount()
            self.rule_table.insertRow(row)
            source_label = "手动规则" if rule.source == "手动规则" else "自动规则"
            for col, value in enumerate((rule.experiment, rule.ir, rule.nir, source_label)):
                item = QTableWidgetItem(value)
                if col == 3:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.rule_table.setItem(row, col, item)
        finally:
            self._updating_rules = False
        if invalidate_preview:
            self._invalidate_mapping_preview()
        self._mark_result_dirty()

    def _rule_changed(self, item):
        if self._updating_rules or item.column() == 3:
            return
        self._updating_rules = True
        try:
            source = self.rule_table.item(item.row(), 3)
            if source is not None:
                source.setText("手动规则")
        finally:
            self._updating_rules = False
        # 保留旧预览直到编辑器关闭；避免用户输入过程中反复清空表格。
        self.mapping_status_label.setText(
            "配对规则已修改；离开当前单元格后自动更新展开配对结果。"
        )
        self._mark_result_dirty()

    def _on_rule_editor_closed(self, *_args):
        """编辑器关闭并提交单元格后，在下一轮事件循环刷新预览。"""
        QTimer.singleShot(0, self, self._refresh_mapping_preview_after_rule_edit)

    def _refresh_mapping_preview_after_rule_edit(self):
        # Tab/方向键可能在关闭一个编辑器后立即打开下一个；若仍处于编辑态，
        # 等待下一次 closeEditor 信号，避免在用户继续输入时重绘预览。
        if self.rule_table.state() == QAbstractItemView.State.EditingState:
            return
        if not self.records:
            self.mapping_table.setRowCount(0)
            self.mapping_status_label.setText("请先读取实验光谱，再输入配对规则。")
            return
        self._preview_mapping()

    def _clear_rules(self):
        self._reset_rules_for_data()
        self._mark_result_dirty()

    def _remove_rules(self):
        for row in sorted({i.row() for i in self.rule_table.selectedIndexes()}, reverse=True):
            self.rule_table.removeRow(row)
        self._mark_result_dirty()
        if self.records:
            self._preview_mapping()
        else:
            self._invalidate_mapping_preview()

    @staticmethod
    def _suggestion_issue_summary(notes):
        """Return a short, categorized summary; detailed notes remain expandable."""
        categories = {}
        serials = set()
        for note in notes:
            text = str(note)
            if "文件身份记录与当前 SPE 文件名不一致" in text:
                category = "JSON 身份不匹配"
            elif "多个同名候选" in text or "无法唯一" in text or "仍无法唯一" in text:
                category = "背景候选不唯一"
            elif "冲突" in text:
                category = "元数据冲突"
            elif "未找到可靠背景" in text or "未找到" in text:
                category = "未找到背景"
            else:
                category = "其他需核对项"
            categories[category] = categories.get(category, 0) + 1
            serials.update(int(value) for value in re.findall(r"(?:序号|实验谱)\s*(\d+)", text))
        parts = [f"{name} {count} 项" for name, count in categories.items()]
        if serials:
            parts.append("涉及序号 " + "、".join(map(str, sorted(serials))))
        return "；".join(parts) if parts else "无额外问题"

    def _show_suggestion_notes(self, rules, notes):
        if not notes:
            return
        summary = self._suggestion_issue_summary(notes)
        details = "\n\n".join(
            f"{index}. {note}" for index, note in enumerate(notes, start=1)
        )
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Information)
        message.setWindowTitle("自动建议说明")
        message.setText(f"自动建议完成：生成 {len(rules)} 条规则。")
        message.setInformativeText(
            f"发现 {len(notes)} 项需要留意：{summary}。\n"
            "详细原因可展开“显示详细信息”查看。"
        )
        message.setDetailedText(details)
        message.setStandardButtons(QMessageBox.StandardButton.Ok)
        message.exec()

    def _suggest_backgrounds(self):
        if self.rule_table.rowCount() and not ask_yes_no(self, "替换配对规则", "自动建议将替换现有规则，是否继续？"):
            return
        rules, notes = suggest_rules(dict(self._checked_entries()))
        self._clear_rules()
        for rule in rules:
            self._append_rule(rule)
        self._suggestion_notes = notes
        self._preview_mapping()
        if notes:
            self._show_suggestion_notes(rules, notes)
            for note in notes:
                self.log_panel.append(note)
        elif not rules:
            QMessageBox.information(self, "自动建议配对", "未找到可以可靠建议的配对，请手动配置序号。")

    def _rules(self):
        def text(row, column):
            item = self.rule_table.item(row, column)
            return item.text() if item is not None else ""
        return [PairRule(*(text(row,col) for col in range(4))) for row in range(self.rule_table.rowCount())]

    @staticmethod
    def _pair_warning_details(pair, warnings):
        related = []
        background_numbers = {number for number in (pair.ir, pair.nir) if number is not None}
        for warning in warnings:
            if warning.startswith(f"实验谱 {pair.experiment}："):
                related.append(warning)
                continue
            if any(
                warning.startswith(f"背景 {number}：")
                or warning.startswith(f"背景谱 {number} ")
                for number in background_numbers
            ):
                related.append(warning)
        return list(dict.fromkeys(related))

    def _preview_mapping(self):
        entries = dict(self._checked_entries())
        pairs, errors, warnings, missing = expand_rules(
            self._rules(), entries, maximum=len(self.records)
        )
        self.mapping_table.setRowCount(len(pairs))
        for row, pair in enumerate(pairs):
            experiment = entries[pair.experiment]
            ir_record = entries.get(pair.ir) if pair.ir is not None else None
            nir_record = entries.get(pair.nir) if pair.nir is not None else None
            row_warnings = self._pair_warning_details(pair, warnings)
            automatic = pair.source != "手动规则"
            status = "有警告" if row_warnings else ("待核对" if automatic else "正常")
            source_label = "手动规则" if not automatic else "自动规则"
            values = [
                str(pair.experiment),
                experiment.display_name,
                str(pair.ir) if pair.ir is not None else "—",
                ir_record.display_name if ir_record is not None else "不扣除",
                str(pair.nir) if pair.nir is not None else "—",
                nir_record.display_name if nir_record is not None else "不扣除",
                source_label,
                status,
            ]
            details = "\n\n".join(row_warnings)
            if automatic and not details:
                details = "自动建议配对，请人工核对实验谱与背景谱是否对应。"
            if not details:
                details = "序号检查通过。"
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(details if col == 7 else value)
                self.mapping_table.setItem(row, col, item)

        summary = [
            f"配对检查结果：{len(pairs)} 组；硬性错误 {len(errors)} 项；警告 {len(warnings)} 项。"
        ]
        if missing:
            summary.append(f"另有 {len(missing)} 条光谱未参与配对。")
        if errors:
            summary.append("存在必须修正的序号或规则错误。")
        elif pairs:
            summary.append("点击执行按钮后将弹出完整配对明细供确认。")
        if self._suggestion_notes:
            summary.append(f"自动建议另有 {len(self._suggestion_notes)} 项说明。")
        if not pairs:
            summary.append("尚无可执行配对。")
        self.mapping_status_label.setText(" ".join(summary))
        if errors or warnings:
            if not self._result_valid:
                show_feedback(self.result_state_label, "attention", "配对预览需要核查")
        elif pairs and not self._result_valid:
            show_feedback(self.result_state_label, "preview", "配对预览已生成 · 尚未执行")
        return entries, pairs, errors, warnings, missing

    def _confirm_mapping_execution(self, entries, pairs, warnings, missing):
        """展示本次实时配对检查结果；用户确认后才允许开始扣除。"""
        automatic_count = sum(pair.source != "手动规则" for pair in pairs)
        manual_count = len(pairs) - automatic_count
        details = ["配对明细："]
        for index, pair in enumerate(pairs, start=1):
            experiment = entries[pair.experiment]
            ir_record = entries.get(pair.ir) if pair.ir is not None else None
            nir_record = entries.get(pair.nir) if pair.nir is not None else None
            ir_text = (
                f"{pair.ir}｜{ir_record.display_name}"
                if pair.ir is not None and ir_record is not None else "不扣除"
            )
            nir_text = (
                f"{pair.nir}｜{nir_record.display_name}"
                if pair.nir is not None and nir_record is not None else "不扣除"
            )
            source = "自动规则" if pair.source != "手动规则" else "手动规则"
            details.append(
                f"{index}. 实验谱 {pair.experiment}｜{experiment.display_name}\n"
                f"   IR BG：{ir_text}\n"
                f"   NIR BG：{nir_text}\n"
                f"   来源：{source}"
            )

        if warnings:
            details.append("检查警告：")
            details.extend(
                f"{index}. {warning}"
                for index, warning in enumerate(warnings, start=1)
            )
        if missing:
            details.append(
                "未参与配对的光谱："
                + "、".join(map(str, missing))
                + "。这些光谱不会进入本次背景扣除结果。"
            )

        message = QMessageBox(self)
        message.setIcon(
            QMessageBox.Icon.Warning if warnings or missing
            else QMessageBox.Icon.Question
        )
        message.setWindowTitle("确认背景配对")
        message.setText(f"配对检查通过：共 {len(pairs)} 组，可以执行背景扣除。")
        visible_pairs = []
        for pair in pairs[:5]:
            ir_value = str(pair.ir) if pair.ir is not None else "不扣除"
            nir_value = str(pair.nir) if pair.nir is not None else "不扣除"
            visible_pairs.append(
                f"实验谱 {pair.experiment} → IR BG {ir_value} / NIR BG {nir_value}"
            )
        if len(pairs) > 5:
            visible_pairs.append(f"其余 {len(pairs) - 5} 组请展开详细信息查看。")
        message.setInformativeText(
            f"自动规则 {automatic_count} 组；手动规则 {manual_count} 组；"
            f"警告 {len(warnings)} 项；未参与配对 {len(missing)} 条。\n"
            + "\n".join(visible_pairs)
            + "\n请核对配对结果。确认后将立即执行背景扣除。"
        )
        message.setDetailedText("\n\n".join(details))
        message.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        message.button(QMessageBox.StandardButton.Yes).setText("确认并执行")
        message.button(QMessageBox.StandardButton.No).setText("返回修改")
        message.setDefaultButton(QMessageBox.StandardButton.No)
        return message.exec() == QMessageBox.StandardButton.Yes

    def _show_pairing_errors(self, errors, pair_count):
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Warning)
        message.setWindowTitle("配对检查未通过")
        message.setText("当前配对存在必须修正的问题，尚未执行背景扣除。")
        message.setInformativeText(
            f"发现 {len(errors)} 项硬性错误；已在页面配对结果表中显示可解析的配对（{pair_count} 组）。"
        )
        message.setDetailedText(
            "\n\n".join(
                f"{index}. {error}" for index, error in enumerate(errors, start=1)
            )
        )
        message.setStandardButtons(QMessageBox.StandardButton.Ok)
        message.exec()

    def _process_pairs(self):
        """单按钮完整流程：实时检查 → 展示结果 → 用户确认 → 执行。"""
        entries, pairs, errors, warnings, missing = self._preview_mapping()

        if errors:
            self._show_pairing_errors(errors, len(pairs))
            return
        if not pairs:
            QMessageBox.information(
                self,
                "没有可执行的配对",
                "当前没有有效配对。请先添加规则或使用“自动建议配对”，再执行背景扣除。",
            )
            return

        if not self._confirm_mapping_execution(entries, pairs, warnings, missing):
            return

        mapping = [
            (entries[pair.experiment], entries.get(pair.ir), entries.get(pair.nir))
            for pair in pairs
        ]
        inputs = [record for row in mapping for record in row if record is not None]
        if not confirm_processing_input_compatibility(self, inputs, "背景扣除"):
            return
        self._start_subtraction(mapping, "display_order_rules")

    def _start_subtraction(self, mapping, matching_name):
        if not can_start_project_step(self):
            return
        start_revision = session_revision(self.session)

        def on_result(output):
            if not accept_analysis_result_for_revision(
                self, self.log_panel, self.session, start_revision, "背景扣除"
            ):
                return
            if not accept_project_batch(self, output):
                return
            output = result_payload(output)
            self._finish_processing(output)

        start_step_task(
            self,
            *project_call(self, "background_corrected", _subtract_background_task,
                list(mapping),
                matching_name,
            ),
            on_result=on_result,
            on_error=lambda message: QMessageBox.critical(self, "背景扣除失败", message),
            on_finished=lambda: self._set_result_valid(self._result_valid, feedback=False),
            progress_bar=self.progress,
            busy_widgets=(
                self.process_button, self.import_button, self.refresh_button, self.clear_button,
                self.source_table, self.select_all_source_button, self.select_none_source_button,
                self.experiment_type_selector, self.rule_table, self.mapping_table,
                self.add_rule_button, self.remove_rule_button,
                self.clear_rules_button, self.suggest_button, self.export_button, self.next_button, self.skip_button,
            ),
        )

    def _finish_processing(self, output):
        if self._source_mode == "excel":
            self.session.clear_pipeline_history()
        self.session.set_stage("background_corrected", output)
        self._set_result_valid(bool(output))
        self._refresh_preview_records()
        self.records_changed.emit()
        self.log_panel.append(f"背景扣除完成：{len(output)} 张实验谱。")
        QMessageBox.information(self, "背景扣除完成", f"已生成 {len(output)} 张结果谱。")

    def _skip(self):
        had_result = bool(self._result_valid)
        # “跳过本步骤”表示原样传递本页输入，不受背景扣除页面的实验谱勾选状态影响。
        records = [record for record in self._input_records() if not record.metadata.get("project_background_candidate")]
        if records and self._result_valid:
            if not ask_yes_no(
                self,
                "确认跳过背景扣除",
                "本次会话已经生成背景扣除结果。\n"
                "点击“是”将改用背景扣除前的当前页面数据进入光谱平滑与缩放；"
                "如需使用已扣背景结果，请点击“继续光谱平滑与缩放”。",
            ):
                return
        if records:
            if not project_skip(self, "background_corrected", records, records_stage(records)):
                return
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
        self._refresh_preview_records()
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
        if not self.export_processed_check.isChecked() and not self.export_plot_check.isChecked() and not has_extra_output(self):
            QMessageBox.warning(self, "未选择导出内容", "请至少勾选“处理结果 Excel”或“处理后谱图”。")
            return None
        limits, high_left, x_axis_mode = self._plot_limits(records[0])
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
                "选择背景扣除导出位置",
                str(self._default_output_parent(records)),
            )
            if not folder:
                return None
            parent = Path(folder)
        output = unique_timestamped_output_dir(parent, "background_corrected")
        settings = {
            "export_x_axis": x_axis_mode,
            "export_y_limits": y_limits,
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

        start_step_task(
            self,
            *project_export_call(self, "background_corrected", _export_background_task,
                records,
                output,
                limits,
                y_limits,
                high_left,
                settings,
                bool(self.export_processed_check.isChecked()),
                bool(self.export_plot_check.isChecked()),
                self.export_image_size.value(),
                x_axis_mode,
            ),
            on_result=on_result,
            on_error=lambda message: export_failed(self, message),
            exporting=True,
            progress_bar=self.progress,
            busy_widgets=(self.export_button, self.process_button, self.import_button, self.refresh_button, self.clear_button, self.source_table, self.rule_table, self.select_all_source_button, self.select_none_source_button, self.experiment_type_selector, self.suggest_button, self.add_rule_button, self.remove_rule_button, self.clear_rules_button, self.next_button, self.skip_button),
            on_finished=lambda: self._set_result_valid(self._result_valid, feedback=False),
        )
        return output
