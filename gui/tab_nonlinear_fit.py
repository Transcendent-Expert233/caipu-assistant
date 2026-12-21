# -*- coding: utf-8 -*-

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from gui.widgets.plot_canvas import FigureCanvasQTAgg as FigureCanvas
from gui.project_manager.sections import SECTIONS
from gui.widgets import theme
from gui.widgets.action_icons import decorate
from gui.widgets.button_styles import style_auxiliary_action_button, style_primary_action_button

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.ui_layouts import (
    add_export_option_rows,
    add_labeled_widget_row,
    add_output_action_row,
    create_export_settings_layout,
    wrap_action_row,
)
from gui.widgets.matplotlib_toolbar import COLOR_EXPORT_HINT, SvgPreferredNavigationToolbar as NavigationToolbar
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QInputDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gui.widgets.file_dialogs import (
    get_open_file_names,
    get_open_file_name,
    get_save_file_name,
    get_existing_directory,
)

from app_info import APP_VERSION
from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.spectrum_analysis.common_widgets import (
    ExperimentTypeQuickSelector,
    stage_display_name,
    ImageExportSizeWidget,
    confirm_clear_loaded_data,
    distinct_parent_directories,
    set_uniform_button_width,
    create_or_separator,
    style_export_button,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.table_layout import (
    apply_table_column_widths,
    configure_scrollable_table,
    configure_table_height_policy,
)
from gui.widgets.no_wheel_spinbox import NoWheelComboBox, NoWheelDoubleSpinBox, NoWheelSpinBox
from processing.axis_conversion import ir_wavenumber_to_sfg_wavelength
from processing.excel_io import load_records_from_excel
from processing.experiment_type import record_experiment_type_number
from processing.nonlinear_fit import (
    Chi2ChannelRecord,
    FitResult,
    ReferenceChi2Spec,
    EFFECTIVE_CHI2_UNIT,
    EFFECTIVE_CHI_UNIT,
    OSCILLATOR_AMPLITUDE_UNIT,
    SPECTRAL_UNIT,
    EFFECTIVE_CHI2_PLOT_UNIT,
    REFERENCE_INPUT_CHI2,
    REFERENCE_INPUT_CHI,
    calculate_effective_chi2,
    chi_model,
    export_chi2_workbook,
    export_fit_package,
    fit_global_chi2,
    load_chi2_workbook,
    parse_engineering_number,
    reference_input_unit,
    suggest_peak_initials,
    summarize_amplitude_initials,
    validate_unique_channel_labels,
)
from processing.plot_style import configure_matplotlib_chinese
from utils.output_paths import unique_timestamped_output_dir


FIT_WAVENUMBER_GUIDE = (
    "峰位、Lorentzian HWHM Γ 和 Voigt Gaussian σ 始终以波数作为拟合参数，拟合计算统一使用 cm^-1。"
    "即使预览或导出图片选择 SFG 波长作为横坐标，这些拟合参数仍保持波数定义。"
)

DEFAULT_PEAK_GAMMA_CM = 10.0

EFFECTIVE_UNIT_GUIDE = (
    f"单位约定：χeff^(2) 使用 {EFFECTIVE_CHI_UNIT}，"
    f"|χeff^(2)|^2 使用 {EFFECTIVE_CHI2_UNIT}，"
    f"振子 A 使用 {OSCILLATOR_AMPLITUDE_UNIT}。"
)


NONLINEAR_TABLE_WIDTHS = {
    "spectrum": {0: 72, 1: 210, 2: 500, 3: 180, 4: 320},
    "reference": {0: 160, 1: 100, 2: 190, 3: 180, 4: 320, 5: 220, 6: 100},
    "fit_data": {0: 100, 1: 220, 2: 230, 3: 380, 4: 100},
    "oscillator": {
        0: 140, 1: 95, 2: 105, 3: 95, 4: 95, 5: 95,
        6: 105, 7: 90, 8: 90, 9: 90, 10: 135, 11: 90, 12: 90, 13: 90,
        14: 105, 15: 90, 16: 100, 17: 90,
        18: 105, 19: 95, 20: 100, 21: 95,
    },
    "metrics": {0: 150, 1: 90, 2: 230},
}


def _load_spectrum_workbooks(paths, progress=None):
    paths = [Path(value) for value in paths]
    records = []
    total = len(paths)
    for index, path in enumerate(paths, start=1):
        if progress:
            progress(index - 1, total, f"正在读取 {path.name}")
        loaded = load_records_from_excel(path)
        for record in loaded:
            metadata = dict(getattr(record, "metadata", {}) or {})
            metadata["imported_processing_excel"] = str(path)
            record.metadata = metadata
        records.extend(loaded)
        if progress:
            progress(index, total, f"已读取 {path.name}")
    return records


def _load_chi2_workbooks(paths, coordinate_mode, default_nir, progress=None):
    paths = [Path(value) for value in paths]
    records = []
    total = len(paths)
    for index, path in enumerate(paths, start=1):
        if progress:
            progress(index - 1, total, f"正在读取 χ² 文件 {path.name}")
        try:
            loaded = load_chi2_workbook(
                path,
                coordinate_mode=coordinate_mode,
                channel_label=None,
                default_nir_wavelength_nm=default_nir,
            )
        except ValueError:
            # 普通两列 χ² 文件使用用户选择的坐标类型读取。
            loaded = load_chi2_workbook(
                path,
                coordinate_mode=coordinate_mode,
                channel_label=path.stem,
                default_nir_wavelength_nm=default_nir,
            )
        records.extend(loaded)
        if progress:
            progress(index, total, f"已读取 χ² 文件 {path.name}")
    return records


class ColorOnlyToolbar(NavigationToolbar):
    def __init__(self, canvas, parent=None):
        super().__init__(canvas, parent)
        self.setToolTip(COLOR_EXPORT_HINT)
        self.set_action_hint("edit_parameters", COLOR_EXPORT_HINT)


class NonlinearFitTab(QWidget):
    """非线性极化率计算与多偏振复数振子联动拟合。"""

    def __init__(self, config_manager, parent=None, *, project_data=None, project_busy=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.project_analysis = None
        self._project_spectral_initials = {}
        if project_data is not None:
            from gui.project_manager.analysis_binding import AnalysisBinding
            self.project_analysis = AnalysisBinding(self, project_data, ("chi2", "fit"), project_busy or (lambda: False))
        self.default_nir = float(self.config_manager.get("nir_wavelength_nm", 800.0))

        self.spectrum_records = []
        self.spectrum_paths: list[Path] = []
        self.reference_widgets: list[dict[str, Any]] = []
        self._reference_spec_cache: dict[int, ReferenceChi2Spec] = {}
        self.chi2_records: list[Chi2ChannelRecord] = []
        self.chi2_valid = False

        self.fit_records: list[Chi2ChannelRecord] = []
        self.fit_paths: list[Path] = []
        self.channel_initials: list[dict[str, Any]] = []
        self.fit_result: FitResult | None = None
        self.fit_config: dict[str, Any] | None = None
        self.fit_valid = False
        self._updating_ui = False
        self._preview_colors: dict[str, dict[str, str]] = {}
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._draw_fit_preview)
        self._analysis_workers = []
        self._professional_job_token=None
        self._spectrum_label_numbering_snapshot: dict[int, str] | None = None

        configure_matplotlib_chinese()
        self._build_ui()
        self._connect_signals()
        if self.project_analysis:
            binding = self.project_analysis
            binding.source_button(self.load_spectra_button, "选择项目处理结果", "spectra", self._add_project_spectra)
            binding.source_button(self.load_chi2_button, "选择项目 χ² 结果", "chi2", self._add_project_chi2)
            binding.export_buttons(self.export_chi2_button, self._export_chi2, kind="chi2", workflow=self.chi2_workflow_layout)
            binding.export_buttons(self.export_fit_button, self._export_fit, self.export_fit_origin_check, kind="fit")
        self._update_action_states()

    @staticmethod
    def _check_item(text="", checked=True, editable=False):
        item = QTableWidgetItem(str(text))
        flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
        if not editable:
            flags &= ~Qt.ItemFlag.ItemIsEditable
        item.setFlags(flags)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    @staticmethod
    def _readonly_item(text=""):
        value = str(text)
        item = QTableWidgetItem(value)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        if value:
            item.setToolTip(value)
        return item

    def _build_ui(self):
        outer = QVBoxLayout(self)
        title = QLabel(SECTIONS["fitting"])
        theme.heading(title)
        description = QLabel(
            "本模块可从不同偏振/通道的处理后光谱计算样品有效二阶非线性极化率模方，"
            "也可直接读取已计算的 χ² Excel，并使用复数多振子模型进行多通道联动拟合。"
        )
        description.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(description)
        self.analysis_tabs = QTabWidget()
        self.analysis_tabs.tabBar().setExpanding(False)
        outer.addWidget(self.analysis_tabs, 1)

        for index, title in enumerate(("① 有效 χ² 计算", "② 非线性峰拟合")):
            scroll = QScrollArea()
            configure_page_scroll_area(scroll)
            content = QWidget()
            layout = QVBoxLayout(content)
            layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            if self.project_analysis:
                self.project_analysis.toolbar(layout, kind=("chi2", "fit")[index])
            if index == 0:
                layout.addWidget(self._build_spectrum_source_group())
                layout.addWidget(self._build_reference_group())
                layout.addWidget(self._build_chi2_group())
                workflow = QGroupBox("D. 本步骤结果与下一步")
                self.chi2_workflow_layout = QVBoxLayout(workflow)
                self.continue_fit_button = QPushButton("保存并继续峰拟合" if self.project_analysis else "继续峰拟合")
                style_primary_action_button(self.continue_fit_button)
                decorate(self.continue_fit_button, "save_result_light")
                self.continue_fit_button.clicked.connect(self._continue_fit)
                if not self.project_analysis:
                    add_output_action_row(self.chi2_workflow_layout, [self.continue_fit_button])
                layout.addWidget(workflow)
                export = QGroupBox("E. 导出设置")
                export_layout = create_export_settings_layout(export)
                self.chi2_image_size = ImageExportSizeWidget(default_width=8.2, default_height=5.2)
                add_labeled_widget_row(export_layout, "导出图片尺寸 / 长宽比：", self.chi2_image_size)
                add_output_action_row(export_layout, [self.export_chi2_button])
                layout.addWidget(export)
            else:
                for build in (self._build_fit_source_group, self._build_fit_range_group,
                              self._build_oscillator_group, self._build_fit_preview_group,
                              self._build_result_group, self._build_export_group):
                    layout.addWidget(build())
            log_group = QGroupBox("日志")
            log_layout = QVBoxLayout(log_group)
            log = LogPanel()
            log_layout.addWidget(log)
            layout.addWidget(log_group)
            if index == 0:
                self.chi2_log_panel = log
            else:
                self.fit_log_panel = log
            layout.addStretch()
            scroll.setWidget(content)
            self.analysis_tabs.addTab(scroll, title)
        self.analysis_tabs.currentChanged.connect(self._select_log)
        self._select_log(0)

        self.progress = QProgressBar()
        self.progress.hide()
        self.progress.setTextVisible(True)
        outer.addWidget(self.progress)

    def _select_log(self, index):
        self.log_panel = self.chi2_log_panel if index == 0 else self.fit_log_panel

    def _build_spectrum_source_group(self):
        group = QGroupBox("A. 选择实验光谱")
        layout = QVBoxLayout(group)
        info = QLabel("选择项目已保存的处理结果，或导入实验光谱（Excel）。" if self.project_analysis
                      else "读取“光谱处理”导出的处理结果 Excel。")
        info.setWordWrap(True)
        layout.addWidget(info)
        row = QHBoxLayout()
        self.load_spectra_button = QPushButton("导入实验光谱（Excel）")
        style_auxiliary_action_button(self.load_spectra_button)
        self.clear_spectra_button = QPushButton("清空本页实验谱")
        self.select_spectra_all_button = QPushButton("全选")
        self.select_spectra_none_button = QPushButton("取消全选")
        self.number_spectrum_labels_button = QPushButton("为选定重复标签添加编号")
        self.undo_spectrum_label_numbering_button = QPushButton("取消添加编号")
        self.number_spectrum_labels_button.setToolTip(
            "对当前勾选光谱中重复的偏振/通道标签按顺序编号，例如 channel-01、channel-02。"
        )
        self.undo_spectrum_label_numbering_button.setToolTip(
            "恢复最近一次自动编号前的标签。手动修改标签后会以手动内容为准。"
        )
        self.undo_spectrum_label_numbering_button.setEnabled(False)
        self.number_spectrum_labels_button.hide()
        self.undo_spectrum_label_numbering_button.hide()
        set_uniform_button_width(self.load_spectra_button, self.clear_spectra_button)
        row.addWidget(self.load_spectra_button)
        row.addWidget(self.clear_spectra_button)
        row.addStretch()
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.select_spectra_all_button)
        row.addWidget(self.select_spectra_none_button)
        row.addSpacing(12)
        row.addWidget(self.number_spectrum_labels_button)
        row.addWidget(self.undo_spectrum_label_numbering_button)
        row.addStretch()
        self.spectrum_status = QLabel("尚未读取实验光谱")
        layout.addLayout(row)
        layout.addWidget(self.spectrum_status)

        self.spectrum_experiment_type_selector = ExperimentTypeQuickSelector()
        layout.addWidget(self.spectrum_experiment_type_selector)

        self.spectrum_table = QTableWidget(0, 5)
        self.spectrum_table.setHorizontalHeaderLabels(["使用", "偏振/通道标签", "完整文件名", "处理阶段", "提示"])
        configure_scrollable_table(
            self.spectrum_table,
            NONLINEAR_TABLE_WIDTHS["spectrum"],
            content_columns=(0,),
            no_elide_columns=(2,),
        )
        configure_table_height_policy(self.spectrum_table, populated_min_height=180)
        self.spectrum_table.setToolTip(
            "双击“偏振/通道标签”可修改名称。相同偏振组合对应多组实验时，可勾选这些光谱后使用“为选定重复标签添加编号”。"
            "将鼠标停在文件名上可查看完整路径，表格可横向滚动查看各列内容。"
        )
        layout.addWidget(self.spectrum_table)
        self.input_warning = QLabel("")
        self.input_warning.setWordWrap(True)
        theme.set_status(self.input_warning, "attention")
        self.input_warning.hide()
        layout.addWidget(self.input_warning)
        return group

    def _build_reference_group(self):
        group = QGroupBox("B. 设置参考样品有效二阶非线性极化率")
        layout = QVBoxLayout(group)
        note = QLabel(
            "每个偏振/通道都可以选择录入参考样品的 |χeff⁽²⁾|（模）或 |χeff⁽²⁾|²（模方）。"
            f"选择模时，数值单位为 {EFFECTIVE_CHI_UNIT}；选择模方时，数值单位为 {EFFECTIVE_CHI2_UNIT}。"
            "使用 Excel 时，前两列应分别为横坐标和所选参考量，并请指定第一列是红外波数还是 SFG 波长。"
            "表格中的“输入数值单位”会显示当前常数或 Excel 第二列即将采用的单位。"
            "常数参考值可直接输入普通小数或 1E-2、2.5e3 等科学计数法。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        self.copy_reference_button = QPushButton("将所选行参考设置应用到全部通道")
        self.copy_reference_button.setToolTip(
            "选择一行后，可将该行的来源、录入量、坐标类型以及参考数值或文件应用到全部通道。"
        )
        external = QPushButton("导入参考样品极化率（Excel）")
        style_primary_action_button(external)
        external.clicked.connect(lambda: self._import_reference_rows(False))
        actions.addWidget(external)
        if self.project_analysis:
            project = QPushButton("选择项目参考极化率")
            style_auxiliary_action_button(project)
            project.clicked.connect(lambda: self._import_reference_rows(True))
            actions.addWidget(project)
        actions.addWidget(self.copy_reference_button)
        actions.addStretch()
        layout.addLayout(actions)
        wrap_action_row(layout, actions)
        self.reference_table = QTableWidget(0, 7)
        self.reference_table.setHorizontalHeaderLabels(
            ["通道", "来源", "录入量", "Excel 第一列", "常数 / Excel 文件", "输入数值单位", "选择文件"]
        )
        configure_scrollable_table(
            self.reference_table,
            NONLINEAR_TABLE_WIDTHS["reference"],
            content_columns=(0, 2, 5),
            no_elide_columns=(4, 6),
        )
        configure_table_height_policy(self.reference_table, populated_min_height=180)
        layout.addWidget(self.reference_table)
        return group

    def _build_chi2_group(self):
        group = QGroupBox("C. 计算与预览样品有效极化率模方")
        layout = QVBoxLayout(group)
        actions = QHBoxLayout()
        self.calculate_chi2_button = QPushButton("计算样品 |χeff⁽²⁾|²")
        style_primary_action_button(self.calculate_chi2_button)
        self.export_chi2_button = QPushButton("导出样品 χ² Excel")
        style_export_button(self.export_chi2_button)
        actions.addWidget(self.calculate_chi2_button)
        actions.addStretch()
        self.chi2_status = QLabel("尚未计算")
        actions.addWidget(self.chi2_status)
        layout.addLayout(actions)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("预览通道："))
        self.chi2_preview_combo = NoWheelComboBox()
        controls.addWidget(self.chi2_preview_combo)
        controls.addWidget(QLabel("横坐标："))
        self.chi2_axis_combo = NoWheelComboBox()
        self.chi2_axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.chi2_axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        controls.addWidget(self.chi2_axis_combo)
        self.chi2_high_left_check = QCheckBox("高波数在左侧")
        controls.addWidget(self.chi2_high_left_check)
        controls.addStretch()
        layout.addLayout(controls)

        self.chi2_figure = Figure(figsize=(8.2, 4.6), dpi=100)
        self.chi2_canvas = FigureCanvas(self.chi2_figure)
        self.chi2_canvas.setMinimumHeight(360)
        self.chi2_toolbar = ColorOnlyToolbar(self.chi2_canvas, self)
        layout.addWidget(self.chi2_toolbar)
        layout.addWidget(self.chi2_canvas)
        return group

    def _build_fit_source_group(self):
        group = QGroupBox("A. 选择拟合数据来源")
        layout = QVBoxLayout(group)
        note = QLabel(
            "可直接使用上一步计算得到的样品 χ²，也可以读取已有的 χ² Excel。"
            "普通两列 Excel 需要在下方指定第一列的坐标类型；第二列数值统一按 "
            f"{EFFECTIVE_CHI2_UNIT} 解释。"
            "标准 χ² Excel 会保存该固定单位信息。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.use_current_chi2_button = QPushButton("载入当前计算的 χ²")
        self.load_chi2_button = QPushButton("导入有效 χ² 数据（Excel）")
        self.clear_fit_data_button = QPushButton("清空拟合数据")
        style_primary_action_button(self.use_current_chi2_button)
        style_auxiliary_action_button(self.load_chi2_button)
        set_uniform_button_width(
            self.use_current_chi2_button,
            self.load_chi2_button,
        )
        self.chi2_source_or_label = create_or_separator()
        row.addWidget(self.use_current_chi2_button)
        row.addWidget(self.chi2_source_or_label)
        row.addWidget(self.load_chi2_button)
        row.addSpacing(12)
        row.addWidget(self.clear_fit_data_button)
        row.addStretch()
        layout.addLayout(row)

        simple_row = QHBoxLayout()
        simple_row.addWidget(QLabel("普通两列 Excel 第一列："))
        self.simple_chi2_axis_combo = NoWheelComboBox()
        self.simple_chi2_axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.simple_chi2_axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.simple_chi2_axis_combo.setToolTip(
            "读取普通两列 χ² Excel 时，请选择第一列表示红外波数还是 SFG 波长。"
            "带有坐标信息的标准 χ² Excel 会直接采用文件记录的坐标类型。"
        )
        simple_row.addWidget(self.simple_chi2_axis_combo)
        simple_row.addStretch()
        layout.addLayout(simple_row)
        self.fit_source_status = QLabel("尚未载入 χ² 通道")
        self.fit_source_status.setWordWrap(True)
        layout.addWidget(self.fit_source_status)

        fit_select_row = QHBoxLayout()
        fit_select_row.addWidget(QLabel("参与拟合的数据："))
        self.select_fit_all_button = QPushButton("全选")
        self.select_fit_none_button = QPushButton("取消全选")
        self.select_fit_all_button.setToolTip("勾选当前已载入的全部 χ² 通道。")
        self.select_fit_none_button.setToolTip("取消当前全部 χ² 通道的拟合选择。")
        fit_select_row.addWidget(self.select_fit_all_button)
        fit_select_row.addWidget(self.select_fit_none_button)
        fit_select_row.addStretch()
        layout.addLayout(fit_select_row)
        self.fit_experiment_type_selector = ExperimentTypeQuickSelector()
        layout.addWidget(self.fit_experiment_type_selector)

        self.fit_data_table = QTableWidget(0, 5)
        self.fit_data_table.setHorizontalHeaderLabels(["参与拟合", "偏振/通道标签", "χ² 单位", "来源", "有效点数"])
        configure_scrollable_table(
            self.fit_data_table,
            NONLINEAR_TABLE_WIDTHS["fit_data"],
            content_columns=(0, 1, 4),
        )
        configure_table_height_policy(self.fit_data_table, populated_min_height=170)
        layout.addWidget(self.fit_data_table)
        return group

    def _build_fit_range_group(self):
        group = QGroupBox("B. 设置拟合范围与全局拟合选项")
        layout = QVBoxLayout(group)
        layout.setSpacing(7)
        self.fit_lower_spin = NoWheelDoubleSpinBox()
        self.fit_upper_spin = NoWheelDoubleSpinBox()
        for spin in (self.fit_lower_spin, self.fit_upper_spin):
            spin.setRange(-1.0e6, 1.0e6)
            spin.setDecimals(2)
            spin.setSingleStep(5.0)
            spin.setSuffix(" cm⁻¹")
        range_row = QHBoxLayout()
        range_row.setSpacing(10)
        range_row.addWidget(QLabel("拟合波数下限："))
        range_row.addWidget(self.fit_lower_spin)
        range_row.addSpacing(12)
        range_row.addWidget(QLabel("拟合波数上限："))
        range_row.addWidget(self.fit_upper_spin)
        self.auto_fit_range_button = QPushButton("使用所选通道共同有效范围")
        range_row.addWidget(self.auto_fit_range_button)
        range_row.addStretch(1)
        layout.addLayout(range_row)
        wrap_action_row(layout, range_row)

        self.equal_weight_check = QCheckBox("各通道残差按自身强度尺度归一化（等权联动）")
        self.equal_weight_check.setChecked(True)
        self.equal_weight_check.setToolTip(
            "勾选后，不同强度量级的通道会获得更接近的拟合权重，适合希望各通道共同影响拟合结果的情况。"
            "取消勾选后，强度较大的通道会对总残差产生更大的影响。"
        )
        layout.addWidget(self.equal_weight_check)

        self.multi_start_check = QCheckBox("多初值搜索")
        self.multi_start_check.setChecked(True)
        self.multi_start_check.setToolTip(
            "启用后，程序会从当前初值和多组自动生成的初值开始拟合，并选择效果最好的一组继续优化。"
            "这通常更容易找到稳定结果，但会增加拟合时间。"
        )
        layout.addWidget(self.multi_start_check)

        self.max_nfev_spin = NoWheelSpinBox()
        self.max_nfev_spin.setRange(100, 100000)
        self.max_nfev_spin.setValue(5000)
        self.max_nfev_spin.setToolTip(
            "设置一次最终联动拟合允许的最大计算次数。模型较复杂或收敛较慢时可以适当增大，"
            "数值越大，允许的拟合时间通常也越长。"
        )
        add_labeled_widget_row(layout, "最大模型计算次数：", self.max_nfev_spin, label_width=170)
        return group

    def _build_oscillator_group(self):
        group = QGroupBox("C. 设置振子、联动约束与当前模型初值")
        layout = QVBoxLayout(group)
        actions = QHBoxLayout()
        self.add_peak_button = QPushButton("添加振子")
        style_auxiliary_action_button(self.add_peak_button)
        self.remove_peak_button = QPushButton("删除所选振子")
        self.link_all_centers_check = QCheckBox("所有偏振共享振子峰位")
        self.link_all_gammas_check = QCheckBox("所有偏振共享振子 HWHM")
        self.link_all_sigmas_check = QCheckBox("所有偏振共享 Voigt Gaussian σ")
        self.link_all_centers_check.setChecked(True)
        self.link_all_gammas_check.setChecked(True)
        self.link_all_sigmas_check.setChecked(True)
        actions.addWidget(self.add_peak_button)
        actions.addWidget(self.remove_peak_button)
        actions.addSpacing(18)
        actions.addWidget(self.link_all_centers_check)
        actions.addWidget(self.link_all_gammas_check)
        actions.addWidget(self.link_all_sigmas_check)
        actions.addStretch()
        layout.addLayout(actions)
        wrap_action_row(layout, actions)

        mode_note = QLabel(
            "峰位、HWHM 和 Gaussian σ 支持 Linked / Free / Fixed（σ 仅用于 Voigt 振子）；"
            "振幅 A 与相位 φ 支持 Free / Fixed。每个振子共用一个 A 初值，由各通道估算值的中位数生成；"
            "Free 模式下各通道独立优化，Fixed 模式下共用固定值。相位初值按通道保存，表中显示均值，"
            "编辑后同步到各通道。"
        )
        mode_note.setWordWrap(True)
        layout.addWidget(mode_note)
        # 公式区使用独立布局组织等式、分式和积分项，使数学元素按视觉中心对齐。
        equation_panel = QWidget()
        equation_panel.setObjectName("fitEquationPanel")
        equation_panel.setStyleSheet(
            "QWidget#fitEquationPanel{background:#eef6ff;border:1px solid #90caf9;}"
            "QWidget#fitEquationPanel QLabel{background:transparent;border:none;}"
        )
        equation_layout = QVBoxLayout(equation_panel)
        equation_layout.setContentsMargins(9, 8, 9, 8)
        equation_layout.setSpacing(4)

        equation_title = QLabel("<b>拟合模型</b>")
        equation_title.setTextFormat(Qt.TextFormat.RichText)
        equation_layout.addWidget(equation_title)

        def formula_label(html: str, point_size: float = 13.0) -> QLabel:
            label = QLabel(html)
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setStyleSheet(
                f"font-family:'Times New Roman';font-size:{point_size:g}pt;"
            )
            label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            return label

        def fraction_label(numerator: str, denominator: str) -> QLabel:
            # 分式使用两行表格绘制，外层水平布局负责与等式其余部分垂直居中。
            return formula_label(
                "<table cellspacing='0' cellpadding='1'>"
                f"<tr><td align='center' style='border-bottom:1px solid #333;padding-left:4px;padding-right:4px;'>{numerator}</td></tr>"
                f"<tr><td align='center' style='padding-left:4px;padding-right:4px;'>{denominator}</td></tr>"
                "</table>"
            )

        def integral_with_limits_widget() -> QWidget:
            # 积分号与上下限使用独立控件，确保不同 DPI 和字体环境下保持稳定间距。
            widget = QWidget()
            grid = QGridLayout(widget)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(1)
            grid.setVerticalSpacing(0)

            sign = formula_label("∫", 20.0)
            sign.setAlignment(Qt.AlignmentFlag.AlignCenter)
            upper = formula_label("+∞", 8.5)
            upper.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
            lower = formula_label("−∞", 8.5)
            lower.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

            grid.addWidget(sign, 0, 0, 2, 1)
            grid.addWidget(upper, 0, 1)
            grid.addWidget(lower, 1, 1)
            return widget

        equation_layout.addWidget(
            formula_label(
                "χ<sub>eff</sub><sup>(2)</sup>(ω) = "
                "χ<sub>NR</sub><sup>(2)</sup> + "
                "Σ<sub>q</sub> χ<sub>q</sub><sup>(2)</sup>(ω)"
            )
        )

        lorentz_title = QLabel("<b>Lorentzian 振子：</b>")
        lorentz_title.setTextFormat(Qt.TextFormat.RichText)
        equation_layout.addWidget(lorentz_title)
        lorentz_line = QHBoxLayout()
        lorentz_line.setContentsMargins(0, 0, 0, 0)
        lorentz_line.setSpacing(3)
        lorentz_line.addWidget(
            formula_label("χ<sub>q,L</sub><sup>(2)</sup>(ω) =")
        )
        lorentz_line.addWidget(
            fraction_label(
                "A<sub>q</sub> e<sup>iφ<sub>q</sub></sup>",
                "ω<sub>q</sub> − ω − iΓ<sub>q</sub>",
            )
        )
        lorentz_line.addStretch()
        equation_layout.addLayout(lorentz_line)

        voigt_title = QLabel("<b>Voigt 振子：</b>")
        voigt_title.setTextFormat(Qt.TextFormat.RichText)
        equation_layout.addWidget(voigt_title)
        voigt_line = QHBoxLayout()
        voigt_line.setContentsMargins(0, 0, 0, 0)
        voigt_line.setSpacing(3)
        voigt_line.addWidget(
            formula_label("χ<sub>q,V</sub><sup>(2)</sup>(ω) =")
        )
        voigt_line.addWidget(integral_with_limits_widget())
        voigt_line.addWidget(formula_label("G<sub>q</sub>(ω′) ·"))
        voigt_line.addWidget(
            fraction_label(
                "A<sub>q</sub> e<sup>iφ<sub>q</sub></sup>",
                "ω′ − ω − iΓ<sub>q</sub>",
            )
        )
        voigt_line.addWidget(formula_label("dω′"))
        voigt_line.addStretch()
        equation_layout.addLayout(voigt_line)

        gaussian_line = QHBoxLayout()
        gaussian_line.setContentsMargins(0, 0, 0, 0)
        gaussian_line.setSpacing(3)
        gaussian_line.addWidget(formula_label("G<sub>q</sub>(ω′) ="))
        gaussian_line.addWidget(
            fraction_label(
                "exp[−(ω′ − ω<sub>q</sub>)<sup>2</sup> / (2σ<sub>q</sub><sup>2</sup>)]",
                "σ<sub>q</sub> (2π)<sup>1/2</sup>",
            )
        )
        gaussian_line.addStretch()
        equation_layout.addLayout(gaussian_line)

        broadening_note = QLabel(
            "其中 Γ 为 Lorentzian HWHM，σ 为 Gaussian 标准差，用于描述额外的非均匀展宽；"
            "σ → 0 时 Voigt 回到 Lorentzian。"
        )
        broadening_note.setWordWrap(True)
        equation_layout.addWidget(broadening_note)

        fit_quantity_line = QHBoxLayout()
        fit_quantity_line.setContentsMargins(0, 0, 0, 0)
        fit_quantity_line.setSpacing(3)
        fit_quantity_line.addWidget(QLabel("拟合量："))
        fit_quantity_line.addWidget(
            formula_label(
                "y<sub>fit</sub>(ω) = "
                "|χ<sub>eff</sub><sup>(2)</sup>(ω)|<sup>2</sup>"
            )
        )
        fit_quantity_line.addStretch()
        equation_layout.addLayout(fit_quantity_line)

        phase_note = QLabel(
            "每个通道的非共振项相位固定为 0° 作为相位参考；振子相位为相对相位。"
        )
        phase_note.setWordWrap(True)
        equation_layout.addWidget(phase_note)
        layout.addWidget(equation_panel)

        unit_note = QLabel(
            "峰位、Lorentzian HWHM Γ 与 Voigt Gaussian σ 始终按 cm^-1 拟合。"
        )
        unit_note.setWordWrap(True)
        layout.addWidget(unit_note)
        nr_parameter_title = QLabel("非共振项参数（只读）")
        nr_parameter_title.setStyleSheet("font-weight:bold;")
        layout.addWidget(nr_parameter_title)
        self.nr_parameter_table = QTableWidget(0, 3)
        self.nr_parameter_table.setHorizontalHeaderLabels(
            ["通道", "非共振振幅初值", "相位 / °"]
        )
        self.nr_parameter_table.setToolTip(
            "只读显示各通道的非共振振幅初值。"
        )
        configure_scrollable_table(
            self.nr_parameter_table,
            {0: 180, 1: 260, 2: 120},
            content_columns=(0, 1, 2),
        )
        configure_table_height_policy(self.nr_parameter_table, populated_min_height=125)
        self.nr_parameter_table.setMaximumHeight(150)
        layout.addWidget(self.nr_parameter_table)

        # 三种单位采用三个等宽单元；每个单元内部固定标签宽度、左对齐数值。
        # 不使用稀疏 QGridLayout，避免最大化窗口时列宽被分散到标签和值之间。
        unit_titles = ["χ² 数值单位：", "非共振 χ 振幅单位：", "振子 A 振幅单位："]
        label_probe = [QLabel(text) for text in unit_titles]
        unit_label_width = max(label.sizeHint().width() for label in label_probe) + 4

        self.fit_chi2_unit_label = QLabel(EFFECTIVE_CHI2_UNIT)
        self.nr_amp_unit_label = QLabel(EFFECTIVE_CHI_UNIT)
        self.osc_amp_unit_label = QLabel(OSCILLATOR_AMPLITUDE_UNIT)
        unit_values = [
            self.fit_chi2_unit_label,
            self.nr_amp_unit_label,
            self.osc_amp_unit_label,
        ]
        for value_label in unit_values:
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            value_label.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )

        fit_unit_row = QHBoxLayout()
        fit_unit_row.setContentsMargins(0, 4, 0, 4)
        fit_unit_row.setSpacing(14)
        for title, value_label in zip(unit_titles, unit_values):
            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(6)
            title_label = QLabel(title)
            title_label.setFixedWidth(unit_label_width)
            title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            title_label.setSizePolicy(
                QSizePolicy.Policy.Fixed,
                QSizePolicy.Policy.Preferred,
            )
            cell_layout.addWidget(title_label)
            cell_layout.addWidget(value_label, 1)
            fit_unit_row.addWidget(cell, 1)
        layout.addLayout(fit_unit_row)
        wrap_action_row(layout, fit_unit_row)

        self.oscillator_table = QTableWidget(0, 22)
        self.oscillator_table.setHorizontalHeaderLabels(
            ["名称", "峰型", "峰位模式", "峰位下限", "峰位初值", "峰位上限",
             "HWHM 模式", "Γ下限", "Γ初值", "Γ上限",
             "Gaussian σ 模式", "σ下限", "σ初值", "σ上限",
             "振幅模式", "A 下限", "A 初值（公共）", "A 上限",
             "相位模式", "φ 下限 / °", "φ 初值（均值） / °", "φ 上限 / °"]
        )
        configure_scrollable_table(
            self.oscillator_table,
            NONLINEAR_TABLE_WIDTHS["oscillator"],
            content_columns=(0,),
        )
        configure_table_height_policy(self.oscillator_table, populated_min_height=190)
        layout.addWidget(self.oscillator_table)

        oscillator_note = QLabel(
            "添加振子时，A 初值根据各通道在猜测峰位附近的 |χeff| 局部对比度估算，仅作为优化起点，"
            "不能唯一确定真实振幅与相位。非共振振幅按通道独立拟合，范围固定为 0 至 1×10¹²。"
        )
        oscillator_note.setWordWrap(True)
        layout.addWidget(oscillator_note)
        return group

    def _build_fit_preview_group(self):
        group = QGroupBox("D. 实时模型预览与执行联动拟合")
        layout = QVBoxLayout(group)
        row = QHBoxLayout()
        row.addWidget(QLabel("预览通道："))
        self.fit_preview_combo = NoWheelComboBox()
        row.addWidget(self.fit_preview_combo)
        row.addWidget(QLabel("横坐标："))
        self.fit_axis_combo = NoWheelComboBox()
        self.fit_axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.fit_axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        row.addWidget(self.fit_axis_combo)
        self.fit_high_left_check = QCheckBox("高波数在左侧")
        row.addWidget(self.fit_high_left_check)
        row.addStretch()
        layout.addLayout(row)
        self.run_fit_button = QPushButton("执行多通道联动拟合")
        style_primary_action_button(self.run_fit_button)
        add_output_action_row(layout, [self.run_fit_button])
        self.fit_state_label = QLabel("当前显示：模型初值预览")
        layout.addWidget(self.fit_state_label)
        self.fit_figure = Figure(figsize=(8.2, 6.0), dpi=100)
        self.fit_canvas = FigureCanvas(self.fit_figure)
        self.fit_canvas.setMinimumHeight(480)
        self.fit_toolbar = ColorOnlyToolbar(self.fit_canvas, self)
        layout.addWidget(self.fit_toolbar)
        layout.addWidget(self.fit_canvas)
        return group

    def _build_result_group(self):
        group = QGroupBox("E. 拟合结果")
        layout = QVBoxLayout(group)
        self.result_summary_label = QLabel("尚未执行拟合")
        self.result_summary_label.setWordWrap(True)
        layout.addWidget(self.result_summary_label)

        output_note = QLabel(
            "拟合结果及导出文件的单位以各列标题为准。"
        )
        output_note.setWordWrap(True)
        layout.addWidget(output_note)

        self.metric_table = QTableWidget(0, 3)
        self.metric_table.setHorizontalHeaderLabels(["通道", "R²", "RMSE"])
        configure_scrollable_table(
            self.metric_table,
            NONLINEAR_TABLE_WIDTHS["metrics"],
            content_columns=(0,),
        )
        configure_table_height_policy(self.metric_table, populated_min_height=145)
        self.metric_table.setMaximumHeight(180)
        layout.addWidget(self.metric_table)
        result_channel_row = QHBoxLayout()
        result_channel_row.addWidget(QLabel("查看拟合通道："))
        self.result_channel_combo = NoWheelComboBox()
        self.result_channel_combo.setMinimumWidth(180)
        result_channel_row.addWidget(self.result_channel_combo)
        result_channel_row.addStretch()
        layout.addLayout(result_channel_row)

        self.result_table = QTableWidget(0, 8)
        self.result_table.setHorizontalHeaderLabels(
            [
                "参数", "峰型", "峰位 / cm⁻¹", "HWHM Γ / cm⁻¹", "Gaussian σ / cm⁻¹",
                f"振幅 / {EFFECTIVE_CHI_UNIT}（非共振）；{OSCILLATOR_AMPLITUDE_UNIT}（振子）",
                "相位 / °", "模式",
            ]
        )
        configure_scrollable_table(
            self.result_table,
            {0: 170, 1: 105, 2: 180, 3: 190, 4: 210, 5: 500, 6: 100, 7: 210},
            content_columns=(0, 1, 5, 7),
        )
        configure_table_height_policy(self.result_table, populated_min_height=240)
        layout.addWidget(self.result_table)

        self.load_fit_as_initial_button = QPushButton("将当前拟合结果作为新初值")
        self.load_fit_as_initial_button.setToolTip(
            "将所有通道的拟合结果写回当前模型初值；峰位、HWHM、Gaussian σ 的通道结果取均值"
            "写入振子表；振幅结果按通道取中位数后作为公共初值，相位仍保留各通道独立结果。"
        )
        style_auxiliary_action_button(self.load_fit_as_initial_button)
        add_output_action_row(layout, [self.load_fit_as_initial_button])
        return group

    def _build_export_group(self):
        group = QGroupBox("F. 输出设置")
        layout = create_export_settings_layout(group)

        self.fit_image_size = ImageExportSizeWidget(default_width=8.2, default_height=5.2 if self.project_analysis else 6.2)
        add_labeled_widget_row(layout, "导出图片尺寸 / 长宽比：", self.fit_image_size)
        self.export_fit_excel_check = QCheckBox("拟合参数与曲线 Excel")
        self.export_fit_excel_check.setChecked(True)
        self.export_fit_images_check = QCheckBox("拟合图片")
        self.export_fit_images_check.setChecked(True)
        self.export_fit_json_check = QCheckBox("拟合设置 JSON")
        self.export_fit_json_check.setChecked(True)
        self.export_fit_origin_check = QCheckBox("优先使用输入文件所在目录")
        self.export_fit_origin_check.setChecked(True)
        self.export_fit_origin_check.setToolTip(
            "勾选后，拟合结果保存到输入 χ² Excel 所在文件夹。"
            "当输入数据来自多个文件夹或没有可确定的输入文件夹时，会请你选择导出位置。"
        )
        add_export_option_rows(
            layout,
            [
                self.export_fit_excel_check, self.export_fit_images_check,
                self.export_fit_json_check,
            ],
            location_checkbox=self.export_fit_origin_check,
        )

        self.export_fit_button = QPushButton("导出结果")
        style_export_button(self.export_fit_button)
        self.export_fit_button.setToolTip(
            "按上方勾选内容导出当前有效拟合结果。"
        )
        add_output_action_row(layout, [self.export_fit_button])
        return group

    def _connect_signals(self):
        self.load_spectra_button.clicked.connect(self._load_spectra)
        self.clear_spectra_button.clicked.connect(self._clear_spectra)
        self.select_spectra_all_button.clicked.connect(lambda: self._set_spectrum_checks(True))
        self.select_spectra_none_button.clicked.connect(lambda: self._set_spectrum_checks(False))
        self.select_spectra_all_button.clicked.connect(self.spectrum_experiment_type_selector.reset_filter)
        self.select_spectra_none_button.clicked.connect(self.spectrum_experiment_type_selector.reset_filter)
        self.spectrum_experiment_type_selector.selection_requested.connect(
            self._set_spectrum_experiment_types
        )
        self.number_spectrum_labels_button.clicked.connect(self._number_selected_spectrum_labels)
        self.undo_spectrum_label_numbering_button.clicked.connect(self._undo_spectrum_label_numbering)
        self.spectrum_table.itemChanged.connect(self._on_spectrum_table_changed)
        self.copy_reference_button.clicked.connect(self._copy_reference_to_all)
        self.calculate_chi2_button.clicked.connect(self._calculate_chi2)
        self.export_chi2_button.clicked.connect(self._export_chi2)
        self.chi2_preview_combo.currentIndexChanged.connect(self._draw_chi2_preview)
        self.chi2_axis_combo.currentIndexChanged.connect(self._draw_chi2_preview)
        self.chi2_axis_combo.currentIndexChanged.connect(self._update_axis_checks)
        self.chi2_high_left_check.toggled.connect(self._draw_chi2_preview)

        self.use_current_chi2_button.clicked.connect(self._use_current_chi2)
        self.load_chi2_button.clicked.connect(self._load_chi2)
        self.clear_fit_data_button.clicked.connect(self._clear_fit_data)
        self.select_fit_all_button.clicked.connect(lambda: self._set_fit_checks(True))
        self.select_fit_none_button.clicked.connect(lambda: self._set_fit_checks(False))
        self.select_fit_all_button.clicked.connect(self.fit_experiment_type_selector.reset_filter)
        self.select_fit_none_button.clicked.connect(self.fit_experiment_type_selector.reset_filter)
        self.fit_experiment_type_selector.selection_requested.connect(
            self._set_fit_experiment_types
        )
        self.fit_data_table.itemChanged.connect(self._on_fit_data_changed)
        self.auto_fit_range_button.clicked.connect(self._set_auto_fit_range)
        self.fit_lower_spin.valueChanged.connect(self._invalidate_fit)
        self.fit_upper_spin.valueChanged.connect(self._invalidate_fit)
        self.equal_weight_check.toggled.connect(self._invalidate_fit)
        self.multi_start_check.toggled.connect(self._invalidate_fit)
        self.max_nfev_spin.valueChanged.connect(self._invalidate_fit)
        self.add_peak_button.clicked.connect(self._add_peak)
        self.remove_peak_button.clicked.connect(self._remove_selected_peak)
        self.link_all_centers_check.toggled.connect(lambda checked: self._set_all_modes(2, checked))
        self.link_all_gammas_check.toggled.connect(lambda checked: self._set_all_modes(6, checked))
        self.link_all_sigmas_check.toggled.connect(lambda checked: self._set_all_modes(10, checked))
        self.oscillator_table.itemChanged.connect(self._on_oscillator_item_changed)
        self.load_fit_as_initial_button.clicked.connect(self._load_fit_as_initial)
        self.result_channel_combo.currentIndexChanged.connect(self._populate_channel_result_table)

        self.fit_preview_combo.currentIndexChanged.connect(self._draw_fit_preview)
        self.fit_axis_combo.currentIndexChanged.connect(self._draw_fit_preview)
        self.fit_axis_combo.currentIndexChanged.connect(self._update_axis_checks)
        self.fit_high_left_check.toggled.connect(self._draw_fit_preview)
        self.run_fit_button.clicked.connect(self._run_fit)
        self.export_fit_button.clicked.connect(self._export_fit)

    @staticmethod
    def _unique_new_paths(paths, existing_paths):
        existing = set()
        for value in existing_paths or []:
            try:
                existing.add(str(Path(value).resolve()).casefold())
            except Exception:
                existing.add(str(Path(value)).casefold())
        output = []
        for value in paths or []:
            path = Path(value)
            try:
                key = str(path.resolve()).casefold()
            except Exception:
                key = str(path).casefold()
            if key in existing:
                continue
            existing.add(key)
            output.append(path)
        return output

    def _selected_spectrum_rows(self):
        rows = []
        for row in range(self.spectrum_table.rowCount()):
            item = self.spectrum_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows

    def _set_spectrum_channel_label(self, row: int, label: str) -> None:
        """同步更新 A 表标签、记录 metadata 与 B 表对应通道名称。"""
        if row < 0 or row >= len(self.spectrum_records):
            return
        text = str(label).strip() or "待填写"
        item = self.spectrum_table.item(row, 1)
        if item is None:
            item = QTableWidgetItem(text)
            self.spectrum_table.setItem(row, 1, item)
        else:
            item.setText(text)
        metadata = self.spectrum_records[row].metadata
        if text == "待填写":
            metadata.pop("channel", None)
        else:
            metadata["channel"] = text
        for table_row, widgets in enumerate(self.reference_widgets):
            if int(widgets.get("source_row", -1)) == row:
                self.reference_table.setItem(table_row, 0, self._readonly_item(text))
                break

    def _number_selected_spectrum_labels(self):
        rows = self._selected_spectrum_rows()
        if not rows:
            QMessageBox.information(self, "没有选定光谱", "请先勾选需要编号的实验光谱。")
            return
        groups: dict[str, list[int]] = {}
        display_labels: dict[str, str] = {}
        for row in rows:
            item = self.spectrum_table.item(row, 1)
            label = item.text().strip() if item else ""
            if not label or label == "待填写":
                QMessageBox.warning(
                    self,
                    "标签尚未填写",
                    "自动编号前，请先为所有已勾选光谱填写有效的偏振/通道标签。",
                )
                return
            key = label.casefold()
            groups.setdefault(key, []).append(row)
            display_labels.setdefault(key, label)
        repeated = {key: group_rows for key, group_rows in groups.items() if len(group_rows) > 1}
        if not repeated:
            QMessageBox.information(
                self,
                "没有重复标签",
                "当前勾选光谱中没有重复的偏振/通道标签，无需添加编号。",
            )
            return

        snapshot: dict[int, str] = {}
        self._updating_ui = True
        try:
            for key, group_rows in repeated.items():
                base = display_labels[key]
                for index, row in enumerate(group_rows, start=1):
                    original = self.spectrum_table.item(row, 1).text().strip()
                    snapshot[row] = original
                    self._set_spectrum_channel_label(row, f"{base}-{index:02d}")
        finally:
            self._updating_ui = False
        self._spectrum_label_numbering_snapshot = snapshot
        self.undo_spectrum_label_numbering_button.setEnabled(True)
        apply_table_column_widths(
            self.spectrum_table,
            NONLINEAR_TABLE_WIDTHS["spectrum"],
            content_columns=(0, 1, 2, 3, 4),
        )
        self._refresh_input_warning()
        self._invalidate_chi2("偏振/通道标签已自动编号")

    def _undo_spectrum_label_numbering(self):
        snapshot = self._spectrum_label_numbering_snapshot
        if not snapshot:
            return
        self._updating_ui = True
        try:
            for row, original in snapshot.items():
                self._set_spectrum_channel_label(row, original)
        finally:
            self._updating_ui = False
        self._spectrum_label_numbering_snapshot = None
        self.undo_spectrum_label_numbering_button.setEnabled(False)
        apply_table_column_widths(
            self.spectrum_table,
            NONLINEAR_TABLE_WIDTHS["spectrum"],
            content_columns=(0, 1, 2, 3, 4),
        )
        self._refresh_input_warning()
        self._invalidate_chi2("已恢复自动编号前的偏振/通道标签")

    @staticmethod
    def _default_channel_label(record):
        metadata = record.metadata or {}
        for key in ("channel", "polarization"):
            raw = metadata.get(key)
            if raw is None:
                continue
            text = str(raw).strip()
            if text and text.casefold() not in {"nan", "none", "unknown", "待填写"}:
                return text
        return "待填写"

    @staticmethod
    def _full_source_filename(record):
        if (record.metadata or {}).get('analysis_source'):
            return record.display_name or '来源信息不完整'
        try:
            name = Path(record.source_path).name.strip()
        except Exception:
            name = ""
        return name or str(record.display_name or "")

    def _refresh_input_warning(self):
        selected_rows = self._selected_spectrum_rows()
        missing_labels = 0
        non_normalized = 0
        unverified = 0
        selected_labels = []
        for row in selected_rows:
            item = self.spectrum_table.item(row, 1)
            label = item.text().strip() if item else ""
            if not label or label == "待填写":
                missing_labels += 1
            else:
                selected_labels.append(label)
            metadata = self.spectrum_records[row].metadata or {}
            stage = str(metadata.get("processing_stage") or "").strip()
            if stage in {"time_normalized", "cosmic_time_normalized", "background_corrected", "smoothed"}:
                non_normalized += 1
            elif stage != "reference_normalized":
                unverified += 1
        self.number_spectrum_labels_button.setVisible(len(selected_labels) != len(set(selected_labels)))
        self.undo_spectrum_label_numbering_button.setVisible(self.undo_spectrum_label_numbering_button.isEnabled())
        messages = []
        if missing_labels:
            messages.append(f"当前选中的 {missing_labels} 张谱尚未填写偏振/通道标签。")
        try:
            validate_unique_channel_labels(selected_labels, "当前选择")
        except ValueError as exc:
            messages.append(str(exc))
        if non_normalized:
            messages.append(
                f"当前选中的 {non_normalized} 张谱尚未进行参考样品归一化。程序仍允许继续计算，"
                "但所得曲线未必具有严格的参考法 |χeff⁽²⁾|² 物理意义。"
            )
        if unverified:
            messages.append(f"当前选中的 {unverified} 张谱无法确认处理阶段，请核对数据来源。")
        if messages:
            self.input_warning.setText("⚠ " + " ".join(messages))
            self.input_warning.show()
        else:
            self.input_warning.hide()

    def _load_spectra(self):
        paths, _ = get_open_file_names(self, "导入实验光谱（Excel）", "", "Excel (*.xlsx *.xls)")
        if not paths:
            return
        new_paths = self._unique_new_paths(paths, self.spectrum_paths)
        if not new_paths:
            QMessageBox.information(self, "无需重复读取", "所选实验谱 Excel 已经在本页载入。")
            return
        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.import_call(new_paths, "spectra")
            if task is None:
                return
        else:
            task = (_load_spectrum_workbooks, new_paths)
        def on_result(records):
            if self.project_analysis:
                records, paths, errors = records
                self._add_project_spectra(records)
                self.spectrum_paths.extend(path for path in paths if path not in self.spectrum_paths)
                if errors:
                    QMessageBox.warning(self, "部分光谱 Excel 读取失败", "\n".join(errors))
                return
            self.spectrum_records.extend(records)
            self.spectrum_paths.extend(new_paths)
            self._populate_spectrum_table()
            self._rebuild_reference_table()
            self._invalidate_chi2("实验光谱已变化，需要重新计算样品 χ²")
            QMessageBox.information(self, "读取完成", f"已读取 {len(records)} 张光谱。")
            self.chi2_log_panel.append(f"读取实验光谱：{len(records)} 张")
        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda msg: QMessageBox.critical(self, "读取失败", msg),
            progress_bar=self.progress,
            busy_widgets=(self.load_spectra_button, self.calculate_chi2_button),
        )

    def _populate_spectrum_table(self):
        self._updating_ui = True
        try:
            self.spectrum_table.setRowCount(len(self.spectrum_records))
            for row, record in enumerate(self.spectrum_records):
                self.spectrum_table.setItem(row, 0, self._check_item("", bool(getattr(record, "selected", True))))
                channel = self._default_channel_label(record)
                channel_item = QTableWidgetItem(channel)
                channel_tip = (
                    "双击可修改偏振/通道标签。每个标签用于唯一标识一组实验数据；"
                    "相同偏振组合对应不同实验条件时，可在标签中加入样品、条件或序号进行区分。"
                )
                if channel == "待填写":
                    channel_tip = "未从数据中读取到有效偏振/通道标签。" + channel_tip
                channel_item.setToolTip(channel_tip)
                self.spectrum_table.setItem(row, 1, channel_item)

                filename = self._full_source_filename(record)
                file_item = self._readonly_item(filename)
                file_item.setToolTip(str(record.source_path))
                self.spectrum_table.setItem(row, 2, file_item)

                metadata = record.metadata or {}
                stage = str(metadata.get("processing_stage") or "unknown")
                self.spectrum_table.setItem(row, 3, self._readonly_item(stage_display_name(stage)))
                warnings = []
                if channel == "待填写":
                    warnings.append("请填写偏振/通道标签")
                if stage == "reference_normalized":
                    if not warnings:
                        warnings.append("✓ 可直接按参考法计算")
                elif stage in {"time_normalized", "cosmic_time_normalized", "background_corrected", "smoothed"}:
                    warnings.append("未参考归一化")
                else:
                    warnings.append("无法确认处理阶段")
                prefix = "⚠ " if any(not value.startswith("✓") for value in warnings) else ""
                self.spectrum_table.setItem(row, 4, self._readonly_item(prefix + "；".join(warnings)))
            self.spectrum_status.setText(f"已载入 {len(self.spectrum_records)} 张谱")
            self.spectrum_experiment_type_selector.set_records(self.spectrum_records)
            apply_table_column_widths(
                self.spectrum_table,
                NONLINEAR_TABLE_WIDTHS["spectrum"],
                content_columns=(0, 1, 2, 3, 4),
            )
        finally:
            self._updating_ui = False
        self._refresh_input_warning()

    @staticmethod
    def _reference_quantity_label(input_quantity):
        return "|χeff⁽²⁾|²（模方）" if input_quantity == REFERENCE_INPUT_CHI2 else "|χeff⁽²⁾|（模）"

    def _reference_spec_from_widgets(self, widgets, silent=False):
        mode = str(widgets["mode"].currentData())
        input_quantity = str(widgets["quantity"].currentData())
        input_unit = reference_input_unit(input_quantity)
        quantity_label = self._reference_quantity_label(input_quantity)
        if mode == "constant":
            try:
                value = parse_engineering_number(widgets["value"].text())
                if value < 0:
                    raise ValueError("参考值不能为负")
            except Exception:
                if silent:
                    value = 1.0
                else:
                    raise ValueError(
                        f"参考 {quantity_label} 常数必须是非负有限数，数值单位为 {input_unit}，并支持 1E-2 等写法"
                    )
            return ReferenceChi2Spec(
                mode="constant",
                input_quantity=input_quantity,
                constant_value=value,
            )
        text = widgets["value"].text().strip()
        if not text and not silent:
            raise ValueError(f"Excel 模式下必须为每个通道选择参考 {quantity_label} 文件")
        return ReferenceChi2Spec(
            mode="excel",
            input_quantity=input_quantity,
            excel_path=Path(text) if text else None,
            coordinate_mode=str(widgets["coord"].currentData()),
        )

    def _cache_reference_specs(self):
        for widgets in self.reference_widgets:
            source_row = widgets.get("source_row")
            if source_row is None:
                continue
            try:
                self._reference_spec_cache[int(source_row)] = self._reference_spec_from_widgets(widgets, silent=True)
            except Exception:
                pass

    def _rebuild_reference_table(self):
        self._cache_reference_specs()
        selected_rows = self._selected_spectrum_rows()
        was_updating = self._updating_ui
        self._updating_ui = True
        try:
            self.reference_widgets = []
            self.reference_table.setRowCount(len(selected_rows))
            for table_row, source_row in enumerate(selected_rows):
                record = self.spectrum_records[source_row]
                channel_item = self.spectrum_table.item(source_row, 1)
                channel = channel_item.text().strip() if channel_item else self._default_channel_label(record)
                self.reference_table.setItem(table_row, 0, self._readonly_item(channel))

                mode = NoWheelComboBox()
                mode.addItem("常数", "constant")
                mode.addItem("Excel", "excel")

                quantity = NoWheelComboBox()
                quantity.addItem("|χeff⁽²⁾|²（模方）", REFERENCE_INPUT_CHI2)
                quantity.addItem("|χeff⁽²⁾|（模）", REFERENCE_INPUT_CHI)
                quantity.setToolTip(
                    f"选择模方时，常数或 Excel 第二列按 {EFFECTIVE_CHI2_UNIT} 读取；"
                    f"选择模时，按 {EFFECTIVE_CHI_UNIT} 读取，并在计算样品模方前自动平方。"
                )

                coord = NoWheelComboBox()
                coord.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
                coord.addItem("SFG 波长 / nm", "wavelength_nm")

                value = QLineEdit("1")
                value.setMinimumWidth(160)
                unit = QLabel(EFFECTIVE_CHI2_UNIT)
                unit.setToolTip("当前常数或 Excel 第二列将使用这里显示的数值单位。")
                browse = QPushButton("选择…")
                self.reference_table.setCellWidget(table_row, 1, mode)
                self.reference_table.setCellWidget(table_row, 2, quantity)
                self.reference_table.setCellWidget(table_row, 3, coord)
                self.reference_table.setCellWidget(table_row, 4, value)
                self.reference_table.setCellWidget(table_row, 5, unit)
                self.reference_table.setCellWidget(table_row, 6, browse)

                widgets = {
                    "source_row": source_row,
                    "mode": mode,
                    "quantity": quantity,
                    "coord": coord,
                    "value": value,
                    "unit": unit,
                    "browse": browse,
                }
                self.reference_widgets.append(widgets)

                spec = self._reference_spec_cache.get(source_row)
                if spec is not None:
                    mode.setCurrentIndex(max(0, mode.findData(spec.mode)))
                    quantity.setCurrentIndex(max(0, quantity.findData(spec.input_quantity)))
                    coord.setCurrentIndex(max(0, coord.findData(spec.coordinate_mode)))
                    if spec.mode == "excel" and spec.excel_path:
                        value.setText(str(spec.excel_path))
                    else:
                        value.setText(f"{spec.constant_value:g}")

                mode.currentIndexChanged.connect(lambda _idx, r=table_row: self._update_reference_row(r))
                quantity.currentIndexChanged.connect(lambda _idx, r=table_row: self._update_reference_quantity(r))
                coord.currentIndexChanged.connect(self._invalidate_chi2)
                value.editingFinished.connect(self._invalidate_chi2)
                browse.clicked.connect(lambda _checked=False, r=table_row: self._browse_reference(r))
                self._update_reference_row(table_row, invalidate=False)

            apply_table_column_widths(
                self.reference_table,
                NONLINEAR_TABLE_WIDTHS["reference"],
                content_columns=(0, 2, 5),
            )
        finally:
            self._updating_ui = was_updating

    def _update_reference_quantity(self, row, invalidate=True):
        if row >= len(self.reference_widgets):
            return
        widgets = self.reference_widgets[row]
        input_quantity = str(widgets["quantity"].currentData())
        unit = reference_input_unit(input_quantity)
        widgets["unit"].setText(unit)
        widgets["unit"].setToolTip(
            f"当前选择为 {self._reference_quantity_label(input_quantity)}；常数或 Excel 第二列按 {unit} 读取。"
        )
        self._update_reference_row(row, invalidate=False)
        apply_table_column_widths(
            self.reference_table,
            NONLINEAR_TABLE_WIDTHS["reference"],
            content_columns=(0, 2, 5),
        )
        if invalidate:
            self._invalidate_chi2("参考样品输入量已变化")

    def _update_reference_row(self, row, invalidate=True):
        if row >= len(self.reference_widgets):
            return
        widgets = self.reference_widgets[row]
        is_excel = widgets["mode"].currentData() == "excel"
        input_quantity = str(widgets["quantity"].currentData())
        input_unit = reference_input_unit(input_quantity)
        quantity_label = self._reference_quantity_label(input_quantity)
        widgets["unit"].setText(input_unit)
        widgets["coord"].setEnabled(is_excel)
        widgets["browse"].setEnabled(is_excel)
        widgets["value"].setReadOnly(is_excel)

        if is_excel and not widgets["value"].text().lower().endswith((".xlsx", ".xls")):
            widgets["value"].clear()
        if is_excel:
            text = widgets["value"].text().strip()
            widgets["value"].setToolTip(
                (text + "\n" if text else "")
                + f"Excel 第二列将按 {quantity_label} 读取，数值单位为 {input_unit}。"
            )
        else:
            widgets["value"].setToolTip(
                f"请输入参考 {quantity_label}；数值单位为 {input_unit}。支持普通小数和 1E-2 等科学计数法。"
            )
            if not widgets["value"].text().strip():
                widgets["value"].setText("1")
        if invalidate:
            self._invalidate_chi2("参考样品设置已变化")

    def _import_reference_rows(self, project):
        rows = sorted({index.row() for index in self.reference_table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "选择通道", "请先选择需要设置参考极化率的通道。")
            return
        if project:
            data = self.project_analysis.data
            books = data.spectra.selectable_workbooks("chi2_reference")
            if not books:
                QMessageBox.information(self, "参考极化率", "项目内尚无已登记参考工作簿。")
                return
            names = [row["relative_path"] for row in books]
            chosen, ok = QInputDialog.getItem(self, "选择项目参考极化率", "工作簿", names, editable=False)
            if not ok:
                return
            path, _ = data.spectra.workbook_path(books[names.index(chosen)]["workbook_id"])
        else:
            path, _ = get_open_file_name(self, "导入参考样品极化率", "", "Excel (*.xlsx *.xls)")
            if not path:
                return
        axis, ok = QInputDialog.getItem(self, "参考极化率横坐标", "第一列", ["红外波数 / cm⁻¹", "SFG 波长 / nm"], editable=False)
        if not ok:
            return
        quantities = [f"模方 · {EFFECTIVE_CHI2_UNIT}", f"模 · {EFFECTIVE_CHI_UNIT}"]
        quantity, ok = QInputDialog.getItem(self, "参考极化率", "第二列及单位", quantities, editable=False)
        if not ok:
            return
        from processing.nonlinear_fit import read_two_column_numeric_excel, reference_input_to_chi2
        try:
            x, y, sheet = read_two_column_numeric_excel(path)
            selected_quantity = REFERENCE_INPUT_CHI2 if quantity == quantities[0] else REFERENCE_INPUT_CHI
            reference_input_to_chi2(y, selected_quantity)
            if not ask_yes_no(self, "确认参考工作簿", f"{Path(path).name} · {sheet} · {len(x)} 点。应用到选中的 {len(rows)} 个通道并替换原设置？"):
                return
            if self.project_analysis and not project:
                data = self.project_analysis.data
                identifier = data.analysis.register_workbook(path, "chi2_reference")
                path, _ = data.spectra.workbook_path(identifier)
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "参考极化率读取失败", str(exc))
            return
        from PySide6.QtCore import QSignalBlocker
        for row in rows:
            widgets = self.reference_widgets[row]
            with QSignalBlocker(widgets["mode"]), QSignalBlocker(widgets["coord"]), QSignalBlocker(widgets["quantity"]):
                widgets["mode"].setCurrentIndex(widgets["mode"].findData("excel"))
                widgets["coord"].setCurrentIndex(0 if axis.startswith("红外") else 1)
                widgets["quantity"].setCurrentIndex(widgets["quantity"].findData(selected_quantity))
                widgets["value"].setText(str(path))
            self._update_reference_row(row, invalidate=False)
            self._update_reference_quantity(row, invalidate=False)
        self._cache_reference_specs()
        self._invalidate_chi2("参考样品 Excel 文件已变化")

    def _browse_reference(self, row):
        if row >= len(self.reference_widgets):
            return
        widgets = self.reference_widgets[row]
        input_quantity = str(widgets["quantity"].currentData())
        input_unit = reference_input_unit(input_quantity)
        quantity_label = self._reference_quantity_label(input_quantity)
        path, _ = get_open_file_name(
            self,
            f"选择参考 {quantity_label} Excel（第二列：{input_unit}）",
            "",
            "Excel (*.xlsx *.xls)",
        )
        if not path:
            return
        widgets["value"].setText(path)
        self._update_reference_row(row, invalidate=False)
        conversion_note = (
            "计算样品 |χeff⁽²⁾|² 时，程序会先将第二列的模平方。"
            if input_quantity == REFERENCE_INPUT_CHI
            else "计算样品 |χeff⁽²⁾|² 时，程序会直接使用第二列的模方数值。"
        )
        QMessageBox.information(
            self,
            "参考 Excel 读取单位",
            f"已选择 {Path(path).name}。\n\n"
            f"第一列：{widgets['coord'].currentText()}\n"
            f"第二列：{quantity_label}\n"
            f"第二列数值单位：{input_unit}\n\n"
            f"{conversion_note}",
        )
        self._invalidate_chi2("参考样品 Excel 文件已变化")

    def _collect_reference_specs(self, silent=False):
        specs = {}
        for widgets in self.reference_widgets:
            source_row = int(widgets["source_row"])
            spec = self._reference_spec_from_widgets(widgets, silent=silent)
            specs[source_row] = spec
            self._reference_spec_cache[source_row] = spec
        return specs

    def _copy_reference_to_all(self):
        row = self.reference_table.currentRow()
        if row < 0 or row >= len(self.reference_widgets):
            QMessageBox.information(self, "请选择一行", "请先在参考设置表中选择要复制的一行。")
            return
        source = self.reference_widgets[row]
        for idx, target in enumerate(self.reference_widgets):
            if idx == row:
                continue
            target["mode"].setCurrentIndex(source["mode"].currentIndex())
            target["quantity"].setCurrentIndex(source["quantity"].currentIndex())
            target["coord"].setCurrentIndex(source["coord"].currentIndex())
            target["value"].setText(source["value"].text())
            self._update_reference_row(idx, invalidate=False)
        self._invalidate_chi2("参考样品设置已批量修改")

    def _on_spectrum_table_changed(self, item):
        if self._updating_ui:
            return
        row = item.row()
        if item.column() == 0:
            self.spectrum_experiment_type_selector.reset_filter()
            if 0 <= row < len(self.spectrum_records):
                self.spectrum_records[row].selected = item.checkState() == Qt.CheckState.Checked
            self._rebuild_reference_table()
            self._refresh_input_warning()
        elif item.column() == 1:
            label = item.text().strip() or "待填写"
            self._spectrum_label_numbering_snapshot = None
            self.undo_spectrum_label_numbering_button.setEnabled(False)
            self._updating_ui = True
            try:
                self._set_spectrum_channel_label(row, label)
            finally:
                self._updating_ui = False
            self._refresh_input_warning()
        apply_table_column_widths(
            self.spectrum_table,
            NONLINEAR_TABLE_WIDTHS["spectrum"],
            content_columns=(0, 1, 2, 3, 4),
        )
        self._invalidate_chi2("实验谱选择或通道标签已变化")

    def _set_spectrum_checks(self, checked):
        self._updating_ui = True
        try:
            for row in range(self.spectrum_table.rowCount()):
                item = self.spectrum_table.item(row, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                if row < len(self.spectrum_records):
                    self.spectrum_records[row].selected = bool(checked)
        finally:
            self._updating_ui = False
        self._rebuild_reference_table()
        self._refresh_input_warning()
        self._invalidate_chi2("实验谱选择已变化")

    def _set_spectrum_experiment_types(self, type_numbers):
        if self._professional_job_token is not None:return
        selected_types = {int(value) for value in (type_numbers or set())}
        self._updating_ui = True
        try:
            for row, record in enumerate(self.spectrum_records):
                checked = record_experiment_type_number(record) in selected_types
                item = self.spectrum_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    )
                record.selected = checked
        finally:
            self._updating_ui = False
        self._rebuild_reference_table()
        self._refresh_input_warning()
        self._invalidate_chi2("实验谱选择已变化")

    def _clear_spectra(self,*,confirmed=False):
        if self._professional_job_token is not None:return
        if not confirmed and not confirm_clear_loaded_data(self, bool(self.spectrum_records or self.chi2_records or self.chi2_valid), "A–C 区已读取实验谱和当前计算的 χ² 结果"):
            return
        self.spectrum_records = []
        self.spectrum_paths = []
        self._reference_spec_cache = {}
        self.spectrum_table.setRowCount(0)
        self.spectrum_experiment_type_selector.set_records([])
        self.reference_table.setRowCount(0)
        self.reference_widgets = []
        self._spectrum_label_numbering_snapshot = None
        self.undo_spectrum_label_numbering_button.setEnabled(False)
        self.spectrum_status.setText("尚未读取实验光谱")
        self.input_warning.hide()
        self._invalidate_chi2("实验谱已清空")

    def _invalidate_chi2(self, *_args):
        if self._updating_ui:
            return
        self.chi2_valid = False
        if self.project_analysis:
            self.project_analysis.changed()
            self.project_analysis.workflow_errors.pop("chi2",None)
            self.project_analysis.versions.pop("chi2", None)
            self.project_analysis.update_result_status()
        self.chi2_records = []
        self.chi2_status.setText("⚠ 输入/参考设置已变化，需要重新计算")
        self.chi2_preview_combo.clear()
        self.chi2_figure.clear()
        self.chi2_canvas.draw_idle()
        self._update_action_states()

    def _professional_request_state(self,kind):
        if kind=="chi2":
            return (self.default_nir, tuple((i,self.spectrum_records[i].metadata.get("analysis_source"),self.spectrum_table.item(i,1).text()) for i in self._selected_spectrum_rows()),
                    tuple((w["source_row"],w["mode"].currentData(),w["quantity"].currentData(),w["coord"].currentData(),w["value"].text()) for w in self.reference_widgets))
        records,config=self._collect_fit_config()
        return (self.project_analysis.initial_version, tuple(r.metadata.get("analysis_source") for r in records), config)

    def _publish_professional_request(self,kind,token,initial,result):
        binding=self.project_analysis
        if self._professional_job_token is not token or binding._closed:return None
        try: unchanged=self._professional_request_state(kind)==initial
        except (TypeError,ValueError,KeyError,IndexError):unchanged=False
        if not unchanged:
            (self._invalidate_chi2 if kind=="chi2" else self._invalidate_fit)()
            binding.workflow_errors[kind]="计算期间输入已变化。本次结果未写入项目，请重新运行。"
            binding.changed();self.log_panel.append(binding.workflow_errors[kind]);return None
        proposal,output=result
        publish=binding.data.analysis.publish_chi2 if kind=="chi2" else binding.data.analysis.publish_fit
        return binding.accept(kind,(publish(proposal),output))

    def _professional_finished(self,token):
        if self._professional_job_token is not token:return
        self._professional_job_token=None
        self._update_action_states()
        if self.project_analysis:self.project_analysis._refresh_graphs()

    def _professional_busy_widgets(self):
        return (self.clear_spectra_button,self.clear_fit_data_button,self.spectrum_experiment_type_selector,self.fit_experiment_type_selector,
                self.number_spectrum_labels_button,self.undo_spectrum_label_numbering_button,
                self.select_fit_all_button,self.select_fit_none_button,self.load_fit_as_initial_button,
                self.calculate_chi2_button,self.run_fit_button,self.use_current_chi2_button,self.continue_fit_button,
                *(self.project_analysis.actions if self.project_analysis else ()))

    def _calculate_chi2(self):
        if self._professional_job_token is not None:return
        rows = self._selected_spectrum_rows()
        if not rows:
            QMessageBox.warning(self, "没有实验谱", "请至少勾选一张实验光谱。")
            return
        try:
            all_specs = self._collect_reference_specs()
            records = [self.spectrum_records[row] for row in rows]
            labels = [self.spectrum_table.item(row, 1).text().strip() for row in rows]
            if any((not label) or label == "待填写" for label in labels):
                raise ValueError("请为所有已勾选实验谱填写有效的偏振/通道标签，再执行计算。")
            validate_unique_channel_labels(labels, "当前选择")
            specs = [all_specs[row] for row in rows]
        except Exception as exc:
            QMessageBox.warning(self, "设置不完整", str(exc))
            return
        non_normalized = [
            record.display_name for record in records
            if str((record.metadata or {}).get("processing_stage") or "") != "reference_normalized"
        ]
        if non_normalized:
            if not ask_yes_no(
                self,
                "输入尚未参考归一化",
                f"当前选择中有 {len(non_normalized)} 张谱尚未进行参考样品归一化。\n\n"
                "程序仍允许继续执行数值乘法，但结果未必具有严格的参考法 "
                "|χeff⁽²⁾|² 物理意义。该警告会写入输出 metadata。\n\n是否继续？",
            ):
                return
        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.run("effective_chi2", records, labels, specs, self.default_nir,
                                             self._project_chi2_plot_settings(),defer_publish=True)
        else:
            task = (calculate_effective_chi2, records, labels, specs, self.default_nir)
        token=object();initial=self._professional_request_state("chi2") if self.project_analysis else None
        self._professional_job_token=token
        def on_result(result):
            if self.project_analysis:
                result=self._publish_professional_request("chi2",token,initial,result)
                if result is None:return
            self._show_chi2_results(result)
            warning_count = sum(bool((r.metadata or {}).get("chi2_calculation_warnings")) for r in result)
            text = f"样品有效极化率模方计算完成，共 {len(result)} 个通道。"
            if warning_count:
                text += f"\n其中 {warning_count} 个通道带有输入处理阶段警告，已写入 metadata。"
            QMessageBox.information(self, "计算完成", text)
            self.chi2_log_panel.append(text.replace("\n", " "))
        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda msg: self.project_analysis.calculation_failed("chi2",msg) if self.project_analysis else QMessageBox.critical(self,"χ² 计算失败",msg),
            on_finished=lambda:self._professional_finished(token),
            progress_bar=self.progress,
            busy_widgets=(
                self.calculate_chi2_button, self.load_spectra_button, self.copy_reference_button,
                self.spectrum_table, self.reference_table, self.select_spectra_all_button,
                self.select_spectra_none_button,*self._professional_busy_widgets(),
            ),
        )

    def _draw_chi2_preview(self, *_args):
        self.chi2_figure.clear()
        if not self.chi2_valid or not self.chi2_records:
            self.chi2_canvas.draw_idle()
            return
        index = max(0, self.chi2_preview_combo.currentIndex())
        if index >= len(self.chi2_records):
            index = 0
        record = self.chi2_records[index]
        mode = str(self.chi2_axis_combo.currentData())
        x = record.ir_wavenumber_cm if mode == "ir_wavenumber_cm" else record.wavelength_nm
        chi2_unit = EFFECTIVE_CHI2_UNIT
        ax = self.chi2_figure.add_subplot(111)
        ax.plot(x, record.chi2, linewidth=1.2, label=record.channel)
        ax.set_xlabel("IR Wavenumber (cm$^{-1}$)" if mode == "ir_wavenumber_cm" else "SFG Wavelength (nm)")
        chi2_plot_unit = EFFECTIVE_CHI2_PLOT_UNIT
        y_label = r"$|\chi_{\mathrm{eff}}^{(2)}|^2$" + (f" ({chi2_plot_unit})" if chi2_plot_unit else "")
        ax.set_ylabel(y_label)
        ax.set_title(record.channel)
        ax.grid(True, alpha=0.25)
        if mode == "ir_wavenumber_cm" and self.chi2_high_left_check.isChecked():
            ax.invert_xaxis()
        self.chi2_figure.subplots_adjust(left=0.09, right=0.985, bottom=0.13, top=0.94)
        self.chi2_canvas.draw_idle()

    def _export_chi2(self, *, mode="default"):
        if not self.chi2_valid:
            return
        if self.project_analysis:
            from functools import partial
            from gui.project_manager.analysis_binding import write_chi2_export
            writer = (partial(write_chi2_export, records=[record.copy() for record in self.chi2_records])
                      if self.export_chi2_excel_check.isChecked() else None)
            if writer is None and not self.project_analysis.extra_output("chi2"):
                self.project_analysis.report("请至少选择一种输出内容。")
                return
            version = self.project_analysis.versions.get("chi2")
            self.project_analysis.export("chi2", [version] if version else [], writer, mode)
            return
        path, _ = get_save_file_name(self, "导出样品 χ² Excel", "sample_effective_chi2.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        if not str(path).lower().endswith(".xlsx"):
            path += ".xlsx"
        def on_result(output):
            QMessageBox.information(self, "导出完成", f"已导出：\n{output}")
            self.chi2_log_panel.append(f"导出样品 χ²：{output}")
        start_analysis_task(
            self,
            export_chi2_workbook,
            [record.copy() for record in self.chi2_records],
            Path(path),
            on_result=on_result,
            on_error=lambda msg: QMessageBox.critical(self, "导出失败", msg),
            progress_bar=self.progress,
            busy_widgets=(self.export_chi2_button,),
        )

    def _continue_fit(self):
        if self._professional_job_token is not None:return
        if self.project_analysis and (not self.project_analysis.idle() or not self.project_analysis.confirm("chi2")):
            return
        if self._use_current_chi2():
            self.analysis_tabs.setCurrentIndex(1)
            from gui.widgets.action_icons import reveal_action
            reveal_action(self.use_current_chi2_button)

    def _use_current_chi2(self):
        if self._professional_job_token is not None:return
        if self.project_analysis and not self.project_analysis.idle():
            return False
        if not self.chi2_valid or not self.chi2_records:
            QMessageBox.warning(self, "没有当前 χ²", "请先完成样品有效极化率模方计算，或读取 χ² Excel。")
            return
        def sources(records):
            return [record.metadata.get("analysis_source") for record in records]

        desired = sources(self.chi2_records)
        if desired and all(desired) and desired == sources(self.fit_records):
            return True
        if self.fit_records and not ask_yes_no(self, "替换拟合数据",
                "载入当前 χ² 将替换原拟合数据、模型初值和当前拟合结果。是否继续？"):
            return False
        self.fit_records = [record.copy() for record in self.chi2_records]
        # 样品 χ² 默认导出到 A 区输入光谱所在目录。
        self.fit_paths = list(self.spectrum_paths)
        self._populate_fit_data_table()
        self._initialize_fit_model()
        self._invalidate_fit("已载入新的当前 χ² 数据")
        self.fit_log_panel.append(f"已载入 {len(self.fit_records)} 个当前 χ² 通道。")
        return True

    def _load_chi2(self):
        paths, _ = get_open_file_names(
            self,
            f"导入有效 χ² 数据（Excel）（普通两列第二列：{EFFECTIVE_CHI2_UNIT}）",
            "",
            "Excel (*.xlsx *.xls)",
        )
        if not paths:
            return
        self.load_project_chi2_paths(paths)

    def load_project_chi2_paths(self, paths, *, coordinate_mode=..., default_nir=None):
        paths = [str(path) for path in paths]
        coord = coordinate_mode
        if coord is ...:
            options = ["标准 χ² Excel（文件内坐标信息）", "普通两列：红外波数 / cm⁻¹", "普通两列：SFG 波长 / nm"]
            selected, ok = QInputDialog.getItem(self, "χ² Excel 数据组织",
                f"普通两列文件的第二列必须为 |χeff⁽²⁾|²，单位 {EFFECTIVE_CHI2_UNIT}。\n请选择第一列坐标：",
                options, editable=False)
            if not ok:
                return
            coord = (None, "ir_wavenumber_cm", "wavelength_nm")[options.index(selected)]
        self.analysis_tabs.setCurrentIndex(1)
        new_paths = self._unique_new_paths(paths, self.fit_paths)
        if not new_paths:
            QMessageBox.information(self, "无需重复读取", "所选 χ² Excel 已经在拟合模块中载入。")
            return
        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            if self.fit_records and not ask_yes_no(self, "载入新拟合数据", "新增通道将重新初始化拟合模型及结果。是否继续？"):
                return
            task = self.project_analysis.import_call(new_paths, "chi2", coordinate_mode=coord,
                                                      default_nir_wavelength_nm=self.default_nir if default_nir is None else default_nir)
            if task is None:
                return
        else:
            task = (_load_chi2_workbooks, new_paths, coord, self.default_nir if default_nir is None else default_nir)
        def on_result(records):
            if self.project_analysis:
                records, paths, errors = records
                if self._add_project_chi2(records, confirmed=True) is not False:
                    self.fit_paths.extend(path for path in paths if path not in self.fit_paths)
                    if coord is not None:
                        self.simple_chi2_axis_combo.setCurrentIndex(self.simple_chi2_axis_combo.findData(coord))
                if errors:
                    QMessageBox.warning(self, "部分 χ² Excel 读取失败", "\n".join(errors))
                return
            if not records or (self.fit_records and not ask_yes_no(self, "载入新拟合数据",
                    "新增通道将重新初始化拟合模型及结果。是否继续？")):
                return
            if coord is not None:
                self.simple_chi2_axis_combo.setCurrentIndex(self.simple_chi2_axis_combo.findData(coord))
            self.fit_records.extend(records)
            self.fit_paths.extend(new_paths)
            self._populate_fit_data_table()
            self._initialize_fit_model()
            self._invalidate_fit("已读取新的 χ² 拟合数据")
            QMessageBox.information(self, "读取完成", f"已读取 {len(records)} 个 χ² 通道。")
            self.fit_log_panel.append(f"读取拟合 χ² 数据：{len(records)} 个通道")
        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda msg: QMessageBox.critical(self, "χ² Excel 读取失败", msg),
            progress_bar=self.progress,
            busy_widgets=(self.load_chi2_button, self.use_current_chi2_button),
        )

    def _populate_fit_data_table(self):
        versions = {(record.metadata.get("analysis_source") or {}).get("professional")
                    for record in self.fit_records}
        versions.discard(None)
        status = f"已载入 {len(self.fit_records)} 个 χ² 通道"
        if versions:
            status += f" · 来自 {len(versions)} 个计算结果版本"
        self.fit_source_status.setText(status if self.fit_records else "尚未载入 χ² 通道")
        self._updating_ui = True
        try:
            self.fit_data_table.setRowCount(len(self.fit_records))
            for row, record in enumerate(self.fit_records):
                self.fit_data_table.setItem(row, 0, self._check_item("", True))
                channel_item = QTableWidgetItem(record.channel)
                channel_item.setToolTip(
                    "双击可修改拟合通道标签。每个参与拟合的标签需要唯一对应一组实验数据；"
                    "相同偏振组合来自不同实验条件时，可在标签中加入样品、条件或序号进行区分。"
                )
                self.fit_data_table.setItem(row, 1, channel_item)
                metadata = dict(record.metadata or {})
                stored_unit = str(metadata.get("chi2_unit") or "").strip()
                if stored_unit and stored_unit != EFFECTIVE_CHI2_UNIT:
                    raise ValueError(
                        f"通道 {record.channel} 的 χ² 单位为“{stored_unit}”，当前拟合单位为 {EFFECTIVE_CHI2_UNIT}。"
                    )
                metadata["chi2_unit"] = EFFECTIVE_CHI2_UNIT
                record.metadata = metadata
                unit_item = self._readonly_item(EFFECTIVE_CHI2_UNIT)
                unit_item.setToolTip("该通道的 |χeff^(2)|^2 数值统一使用固定单位。")
                self.fit_data_table.setItem(row, 2, unit_item)
                from application.analysis_display import describe
                source = (describe(record,self.project_analysis.data.catalog)[0] if self.project_analysis else
                          (record.metadata or {}).get("imported_chi2_file") or str(record.source_path))
                self.fit_data_table.setItem(row, 3, self._readonly_item(source))
                count = int(np.count_nonzero(np.isfinite(record.ir_wavenumber_cm) & np.isfinite(record.chi2)))
                self.fit_data_table.setItem(row, 4, self._readonly_item(str(count)))
            self.fit_experiment_type_selector.set_records(self.fit_records)
            apply_table_column_widths(
                self.fit_data_table,
                NONLINEAR_TABLE_WIDTHS["fit_data"],
                content_columns=(0, 1, 2, 3, 4),
            )
        finally:
            self._updating_ui = False
        self._refresh_fit_channel_combos()
        self._sync_fixed_fit_units()
        self._set_auto_fit_range()

    def _clear_fit_data(self,*,confirmed=False):
        if self._professional_job_token is not None:return
        if not confirmed and not confirm_clear_loaded_data(self, bool(self.fit_records or self.fit_result or self.fit_valid), "拟合页的数据、模型和未导出结果"):
            return
        self.fit_records = []
        self.fit_paths = []
        self.channel_initials = []
        self.fit_result = None
        self.fit_config = None
        self.fit_data_table.setRowCount(0)
        self.fit_source_status.setText("尚未载入 χ² 通道")
        self.fit_experiment_type_selector.set_records([])
        self.fit_preview_combo.clear()
        self.result_channel_combo.clear()
        self.nr_parameter_table.setRowCount(0)
        self.result_table.setRowCount(0)
        self.fit_chi2_unit_label.setText(EFFECTIVE_CHI2_UNIT)
        self.nr_amp_unit_label.setText(EFFECTIVE_CHI_UNIT)
        self.osc_amp_unit_label.setText(OSCILLATOR_AMPLITUDE_UNIT)
        self.nr_parameter_table.setHorizontalHeaderLabels(
            ["通道", "非共振振幅初值", "相位 / °"]
        )
        self._invalidate_fit("拟合数据已清空")

    def _on_fit_data_changed(self, item):
        if self._updating_ui:
            return
        if item.column() == 0:
            self.fit_experiment_type_selector.reset_filter()
        if item.column() in {0, 1}:
            self._refresh_fit_channel_combos()
        if item.column() in {1, 3}:
            apply_table_column_widths(
                self.fit_data_table,
                NONLINEAR_TABLE_WIDTHS["fit_data"],
                content_columns=(0, 1, 2, 3, 4),
            )
        self._invalidate_fit("参与拟合的数据选择或通道标签已变化")

    def _set_fit_checks(self, checked):
        self._updating_ui = True
        try:
            for row in range(self.fit_data_table.rowCount()):
                item = self.fit_data_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    )
        finally:
            self._updating_ui = False
        self._refresh_fit_channel_combos()
        self._set_auto_fit_range()
        self._invalidate_fit("参与拟合的数据选择已变化")

    def _set_fit_experiment_types(self, type_numbers):
        if self._professional_job_token is not None:return
        selected_types = {int(value) for value in (type_numbers or set())}
        self._updating_ui = True
        try:
            for row, record in enumerate(self.fit_records):
                checked = record_experiment_type_number(record) in selected_types
                item = self.fit_data_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    )
        finally:
            self._updating_ui = False
        self._refresh_fit_channel_combos()
        self._set_auto_fit_range()
        self._invalidate_fit("参与拟合的数据选择已变化")

    def _selected_fit_rows(self):
        return [
            row for row in range(self.fit_data_table.rowCount())
            if self.fit_data_table.item(row, 0) is not None
            and self.fit_data_table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]

    def _selected_fit_records(self):
        rows = self._selected_fit_rows()
        records = []
        labels = []
        for row in rows:
            label = self.fit_data_table.item(row, 1).text().strip()
            if not label:
                raise ValueError("请为每个参与拟合的通道填写标签")
            record = self.fit_records[row].copy()
            record.channel = label
            metadata = dict(record.metadata or {})
            stored_unit = str(metadata.get("chi2_unit") or "").strip()
            if stored_unit and stored_unit != EFFECTIVE_CHI2_UNIT:
                raise ValueError(
                    f"通道 {label} 的 χ² 单位为“{stored_unit}”，当前拟合单位为 {EFFECTIVE_CHI2_UNIT}。"
                )
            metadata["chi2_unit"] = EFFECTIVE_CHI2_UNIT
            record.metadata = metadata
            records.append(record)
            labels.append(label)
        validate_unique_channel_labels(labels, "参与拟合的数据")
        return records, rows

    def _refresh_fit_channel_combos(self):
        current_preview_text = self.fit_preview_combo.currentText().strip()
        current_result_text = self.result_channel_combo.currentText().strip()
        labels = []
        selected_labels = []
        for row in range(self.fit_data_table.rowCount()):
            item = self.fit_data_table.item(row, 1)
            label = item.text().strip() if item else f"Channel {row+1}"
            labels.append(label)
            check_item = self.fit_data_table.item(row, 0)
            if check_item is not None and check_item.checkState() == Qt.CheckState.Checked:
                selected_labels.append(label)
        self._updating_ui = True
        try:
            self.fit_preview_combo.clear()
            self.result_channel_combo.clear()
            self.fit_preview_combo.addItems(selected_labels)
            result_labels = (
                list(self.fit_result.channels)
                if self.fit_valid and self.fit_result is not None
                else []
            )
            self.result_channel_combo.addItems(result_labels)
            if current_preview_text in selected_labels:
                self.fit_preview_combo.setCurrentIndex(selected_labels.index(current_preview_text))
            elif selected_labels:
                self.fit_preview_combo.setCurrentIndex(0)
            if current_result_text in result_labels:
                self.result_channel_combo.setCurrentIndex(result_labels.index(current_result_text))
            elif result_labels:
                self.result_channel_combo.setCurrentIndex(0)
        finally:
            self._updating_ui = False
        self._refresh_nonres_parameter_table()

    def _refresh_nonres_parameter_table(self):
        """只读展示各通道非共振项振幅初值及固定相位。"""
        self.nr_parameter_table.setRowCount(len(self.fit_records))
        for row, record in enumerate(self.fit_records):
            item = self.fit_data_table.item(row, 1)
            channel = item.text().strip() if item else record.channel
            values = self.channel_initials[row] if row < len(self.channel_initials) else {}
            amplitude = float(values.get("nr_amplitude", 0.0))
            self.nr_parameter_table.setItem(row, 0, self._readonly_item(channel))
            self.nr_parameter_table.setItem(row, 1, self._readonly_item(f"{amplitude:.8g}"))
            self.nr_parameter_table.setItem(row, 2, self._readonly_item("0（固定）"))
        apply_table_column_widths(
            self.nr_parameter_table,
            {0: 180, 1: 260, 2: 120},
            content_columns=(0, 1, 2),
        )

    def _set_auto_fit_range(self):
        try:
            records, _ = self._selected_fit_records()
        except Exception:
            return
        if not records:
            return
        lowers, uppers = [], []
        for record in records:
            x = np.asarray(record.ir_wavenumber_cm, dtype=float)
            y = np.asarray(record.chi2, dtype=float)
            valid = np.isfinite(x) & np.isfinite(y)
            if np.count_nonzero(valid) < 2:
                continue
            lowers.append(float(np.nanmin(x[valid])))
            uppers.append(float(np.nanmax(x[valid])))
        if not lowers:
            return
        lower = max(lowers)
        upper = min(uppers)
        if lower >= upper:
            lower = min(lowers)
            upper = max(uppers)
        self._updating_ui = True
        self.fit_lower_spin.setValue(lower)
        self.fit_upper_spin.setValue(upper)
        self._updating_ui = False
        self._invalidate_fit("拟合范围已更新")
        self._schedule_preview()

    def _sync_fixed_fit_units(self):
        self.fit_chi2_unit_label.setText(EFFECTIVE_CHI2_UNIT)
        self.nr_amp_unit_label.setText(EFFECTIVE_CHI_UNIT)
        self.osc_amp_unit_label.setText(OSCILLATOR_AMPLITUDE_UNIT)
        self.nr_parameter_table.setHorizontalHeaderLabels(
            ["通道", "非共振振幅初值", "相位 / °"]
        )

    def _normalized_chi2_for_row(self, row):
        return np.asarray(self.fit_records[row].chi2, dtype=float)

    def _initialize_fit_model(self):
        old = self.channel_initials
        self._sync_fixed_fit_units()
        self.channel_initials = []
        peak_count = self.oscillator_table.rowCount()
        for index, record in enumerate(self.fit_records):
            if index < len(old):
                values = old[index]
            else:
                y = self._normalized_chi2_for_row(index)
                finite = y[np.isfinite(y)]
                positive = finite[finite >= 0]
                scale = float(np.sqrt(np.nanmax(positive))) if positive.size else 1.0
                nr = float(np.sqrt(max(np.nanmedian(positive), 0))) if positive.size else 0.0
                values = {"nr_amplitude": nr, "nr_phase_deg": 0.0, "peaks": []}
                for _ in range(peak_count):
                    amplitude = max(scale * 10.0 / max(peak_count, 1), 1e-6)
                    values["peaks"].append({"amplitude": amplitude, "phase_deg": 0.0})
            self.channel_initials.append(values)
        self._ensure_peak_initial_count()
        self._sync_oscillator_initial_cells_from_channels()
        self._refresh_fit_channel_combos()
        self._refresh_nonres_parameter_table()
        if self.oscillator_table.rowCount() == 0 and self.fit_records:
            self._add_peak()

    def _ensure_peak_initial_count(self):
        count = self.oscillator_table.rowCount()
        for idx, record in enumerate(self.fit_records):
            if idx >= len(self.channel_initials):
                self.channel_initials.append({"nr_amplitude": 0.0, "nr_phase_deg": 0.0, "peaks": []})
            values = self.channel_initials[idx]
            peaks = list(values.get("peaks") or [])
            y = self._normalized_chi2_for_row(idx)
            osc_factor = 1.0
            finite = y[np.isfinite(y)]
            scale = float(np.sqrt(max(np.nanmax(finite), 0))) if finite.size else 1.0
            while len(peaks) < count:
                amplitude = max(scale * 10.0 / max(count, 1), 1e-6)
                peaks.append({"amplitude": amplitude, "phase_deg": 0.0})
            values["peaks"] = peaks[:count]

    def _add_peak(self):
        row = self.oscillator_table.rowCount()
        lower = float(self.fit_lower_spin.value())
        upper = float(self.fit_upper_spin.value())
        if lower >= upper:
            lower, upper = 2500.0, 3500.0

        existing_centers = []
        for old_row in range(row):
            item = self.oscillator_table.item(old_row, 4)
            if item is None:
                continue
            try:
                existing_centers.append(float(item.text()))
            except Exception:
                pass
        # 振幅对所有已载入通道分别估算，即使部分通道暂时未勾选，
        # 也保留它们自己的初值猜测。峰位优先使用勾选通道；若全部取消勾选，
        # 则退回所有已载入通道，避免失去数据驱动的峰位猜测。
        amplitude_records = []
        for data_row, record in enumerate(self.fit_records):
            labeled_record = record.copy()
            label_item = self.fit_data_table.item(data_row, 1)
            if label_item is not None and label_item.text().strip():
                labeled_record.channel = label_item.text().strip()
            amplitude_records.append(labeled_record)
        try:
            selected_records, _ = self._selected_fit_records()
        except Exception:
            selected_records = []
        if not selected_records:
            selected_records = amplitude_records
        center, amplitude_guesses = suggest_peak_initials(
            selected_records,
            lower,
            upper,
            existing_centers,
            gamma_initial=DEFAULT_PEAK_GAMMA_CM,
            amplitude_records=amplitude_records,
        )
        span = max(upper - lower, 1.0)
        half_window = max(25.0, min(100.0, 0.12 * span))
        center_lower = max(lower, center - half_window)
        center_upper = min(upper, center + half_window)
        if center_lower >= center:
            center_lower = max(lower, center - max(5.0, 0.02 * span))
        if center_upper <= center:
            center_upper = min(upper, center + max(5.0, 0.02 * span))

        self.oscillator_table.insertRow(row)
        values = {
            0: f"Peak {row+1}",
            3: f"{center_lower:.2f}", 4: f"{center:.2f}", 5: f"{center_upper:.2f}",
            7: "1.0", 8: f"{DEFAULT_PEAK_GAMMA_CM:g}", 9: "100.0",
            11: "0.1", 12: "5.0", 13: "100.0",
            15: "0",
            16: "1.0",
            17: "1E12",
            19: "-180",
            20: "0.0",
            21: "180",
        }
        for col, value in values.items():
            self.oscillator_table.setItem(row, col, QTableWidgetItem(value))

        shape_combo = NoWheelComboBox()
        shape_combo.addItem("Lorentzian", "lorentzian")
        shape_combo.addItem("Voigt", "voigt")
        shape_combo.currentIndexChanged.connect(
            lambda _idx, combo=shape_combo: self._on_line_shape_changed(combo)
        )
        self.oscillator_table.setCellWidget(row, 1, shape_combo)

        for col, checked in ((2, self.link_all_centers_check.isChecked()),
                             (6, self.link_all_gammas_check.isChecked()),
                             (10, self.link_all_sigmas_check.isChecked())):
            combo = NoWheelComboBox()
            combo.addItem("联动（Linked）", "linked")
            combo.addItem("自由（Free）", "free")
            combo.addItem("固定（Fixed）", "fixed")
            combo.setCurrentIndex(0 if checked else 1)
            combo.currentIndexChanged.connect(lambda _idx, c=col: self._on_mode_combo_changed(c))
            self.oscillator_table.setCellWidget(row, col, combo)

        # 振幅与相位不参与通道间 Linked：仅允许逐通道 Free 或 Fixed，默认 Free。
        for col, tooltip in (
            (14, "Free：各通道分别拟合振幅；Fixed：使用该通道当前振幅初值固定。"),
            (18, "Free：各通道分别拟合相位；Fixed：使用该通道当前相位初值固定。"),
        ):
            combo = NoWheelComboBox()
            combo.addItem("自由（Free）", "free")
            combo.addItem("固定（Fixed）", "fixed")
            combo.setCurrentIndex(0)
            combo.setToolTip(tooltip)
            combo.currentIndexChanged.connect(self._on_model_changed)
            self.oscillator_table.setCellWidget(row, col, combo)

        for col, tooltip in (
            (15, "该振子的振幅优化下限；仅 Free 模式使用。"),
            (16, "每个振子只有一个公共 A 初值。添加时先按各通道局部谱形估算，再取有效估算值的中位数；编辑后同步写入所有通道。"),
            (17, "该振子的振幅优化上限；仅 Free 模式使用。"),
            (19, "该振子的相位优化下限；仅 Free 模式使用，单位为度。"),
            (20, "相位初值（均值）：编辑后将该初值同步写入所有参与拟合通道。"),
            (21, "该振子的相位优化上限；仅 Free 模式使用，单位为度。"),
        ):
            item = self.oscillator_table.item(row, col)
            if item is not None:
                item.setToolTip(tooltip)

        self._update_sigma_cells_for_row(row)
        apply_table_column_widths(
            self.oscillator_table,
            NONLINEAR_TABLE_WIDTHS["oscillator"],
            content_columns=(0,),
        )
        self._ensure_peak_initial_count()
        valid_guesses = [
            float(value) for value in amplitude_guesses
            if np.isfinite(value) and float(value) > 0
        ]
        # 单一公共初值采用稳健中位数；无效/非正估算不参与统计。
        # 若估算列表没有有效值，则回退到已有通道初值的稳健中位数。
        fallback_values = []
        for channel_values in self.channel_initials:
            peaks = list(channel_values.get("peaks") or [])
            if row < len(peaks):
                fallback_values.append(peaks[row].get("amplitude", np.nan))
        common_amplitude_guess = summarize_amplitude_initials(
            valid_guesses,
            fallback=summarize_amplitude_initials(fallback_values, fallback=1.0),
        )
        for channel_values in self.channel_initials:
            peaks = list(channel_values.get("peaks") or [])
            if row < len(peaks):
                peaks[row]["amplitude"] = common_amplitude_guess
                channel_values["peaks"] = peaks
        self._sync_oscillator_initial_cells_from_channels()
        self._refresh_nonres_parameter_table()
        self._invalidate_fit("振子数量已变化")
        self._schedule_preview()

    def _line_shape_for_row(self, row: int) -> str:
        combo = self.oscillator_table.cellWidget(row, 1)
        return str(combo.currentData() if combo is not None else "lorentzian")

    def _update_sigma_cells_for_row(self, row: int) -> None:
        enabled = self._line_shape_for_row(row) == "voigt"
        combo = self.oscillator_table.cellWidget(row, 10)
        if combo is not None:
            combo.setEnabled(enabled)
            combo.setToolTip("Gaussian σ 仅用于 Voigt 振子。" if not enabled else "选择 Gaussian σ 在各通道之间共享、独立拟合或固定。")
        for col in (11, 12, 13):
            item = self.oscillator_table.item(row, col)
            if item is None:
                continue
            flags = item.flags()
            if enabled:
                item.setFlags(flags | Qt.ItemFlag.ItemIsEditable)
                item.setToolTip("设置 Voigt Gaussian 标准差 σ，单位固定为波数 cm^-1。")
            else:
                item.setFlags(flags & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip("当前峰型不使用 Gaussian σ；选择 Voigt 后即可设置。")

    def _on_line_shape_changed(self, combo):
        if self._updating_ui:
            return
        row = -1
        for candidate in range(self.oscillator_table.rowCount()):
            if self.oscillator_table.cellWidget(candidate, 1) is combo:
                row = candidate
                break
        if row >= 0:
            self._update_sigma_cells_for_row(row)
        self._invalidate_fit("振子峰型已变化")
        self._schedule_preview()

    def _remove_selected_peak(self):
        self._project_spectral_initials.clear()
        row = self.oscillator_table.currentRow()
        if row < 0:
            return
        self.oscillator_table.removeRow(row)
        for values in self.channel_initials:
            peaks = list(values.get("peaks") or [])
            if row < len(peaks):
                peaks.pop(row)
            values["peaks"] = peaks
        self._sync_oscillator_initial_cells_from_channels()
        self._refresh_nonres_parameter_table()
        self._invalidate_fit("振子数量已变化")
        self._schedule_preview()

    def _set_all_modes(self, column, checked):
        target = "linked" if checked else "free"
        self._updating_ui = True
        try:
            for row in range(self.oscillator_table.rowCount()):
                if column == 10 and self._line_shape_for_row(row) != "voigt":
                    continue
                combo = self.oscillator_table.cellWidget(row, column)
                if combo and combo.currentData() != "fixed":
                    combo.setCurrentIndex(max(0, combo.findData(target)))
        finally:
            self._updating_ui = False
        self._invalidate_fit("振子联动模式已变化")

    def _on_mode_combo_changed(self, column):
        if self._updating_ui:
            return
        check_map = {
            2: self.link_all_centers_check,
            6: self.link_all_gammas_check,
            10: self.link_all_sigmas_check,
        }
        check = check_map.get(column)
        if check is not None:
            all_shared = True
            relevant_rows = 0
            for row in range(self.oscillator_table.rowCount()):
                if column == 10 and self._line_shape_for_row(row) != "voigt":
                    continue
                relevant_rows += 1
                combo = self.oscillator_table.cellWidget(row, column)
                if combo is not None and combo.currentData() == "free":
                    all_shared = False
                    break
            check.blockSignals(True)
            check.setChecked(all_shared if relevant_rows else True)
            check.blockSignals(False)
        self._on_model_changed()

    def _normalize_common_amplitude_initials(self):
        """Migrate/normalize each oscillator to one robust shared amplitude seed."""
        if not self.channel_initials:
            return
        peak_count = self.oscillator_table.rowCount()
        for peak_index in range(peak_count):
            candidates = []
            for channel_values in self.channel_initials:
                peaks = list(channel_values.get("peaks") or [])
                if peak_index >= len(peaks):
                    continue
                try:
                    value = float(peaks[peak_index].get("amplitude", np.nan))
                except (TypeError, ValueError):
                    continue
                if np.isfinite(value) and value > 0:
                    candidates.append(value)
            common_value = summarize_amplitude_initials(candidates, fallback=1.0)
            for channel_values in self.channel_initials:
                peaks = list(channel_values.get("peaks") or [])
                while len(peaks) <= peak_index:
                    peaks.append({"amplitude": common_value, "phase_deg": 0.0})
                peaks[peak_index]["amplitude"] = common_value
                channel_values["peaks"] = peaks

    def _sync_oscillator_initial_cells_from_channels(self):
        if not self.channel_initials or self.oscillator_table.rowCount() == 0:
            return
        was_updating = self._updating_ui
        self._updating_ui = True
        try:
            self._normalize_common_amplitude_initials()
            for peak_index in range(self.oscillator_table.rowCount()):
                amplitudes = []
                phases = []
                for channel_values in self.channel_initials:
                    peaks = list(channel_values.get("peaks") or [])
                    if peak_index >= len(peaks):
                        continue
                    peak = peaks[peak_index]
                    amplitude = float(peak.get("amplitude", 1.0))
                    phase = float(peak.get("phase_deg", 0.0))
                    if np.isfinite(amplitude) and amplitude > 0:
                        amplitudes.append(amplitude)
                    if np.isfinite(phase):
                        phases.append(phase)
                if amplitudes:
                    item = self.oscillator_table.item(peak_index, 16)
                    if item is not None:
                        item.setText(f"{summarize_amplitude_initials(amplitudes):.8g}")
                if phases:
                    item = self.oscillator_table.item(peak_index, 20)
                    if item is not None:
                        item.setText(f"{float(np.mean(phases)):.8g}")
        finally:
            self._updating_ui = was_updating

    def _on_oscillator_item_changed(self, item):
        if not self._updating_ui and item.column() in {4, 8, 12}:
            key = {4: "center", 8: "gamma", 12: "sigma"}[item.column()]
            self._project_spectral_initials.pop((item.row(), key), None)
        if self._updating_ui:
            return
        if item is not None and item.column() in {16, 20}:
            peak_index = int(item.row())
            parameter_name = "振幅初值" if item.column() == 16 else "相位初值"
            try:
                if item.column() == 16:
                    value = parse_engineering_number(item.text())
                    value_key = "amplitude"
                else:
                    value = float(item.text())
                    value_key = "phase_deg"
                if not np.isfinite(value):
                    raise ValueError("必须是有限数")
                if value_key == "amplitude" and value < 0:
                    raise ValueError("必须大于或等于 0")
            except (TypeError, ValueError) as exc:
                # 不允许界面显示一个未写入模型的无效初值；恢复为当前公共振幅初值。
                self._sync_oscillator_initial_cells_from_channels()
                peak_name_item = self.oscillator_table.item(peak_index, 0)
                peak_name = peak_name_item.text() if peak_name_item else f"Peak {peak_index + 1}"
                QMessageBox.warning(
                    self,
                    "振子参数输入无效",
                    f"{peak_name} 的{parameter_name}无效：{exc}\n"
                    "输入未被采用，已恢复为当前公共振幅初值。",
                )
                return
            self._ensure_peak_initial_count()
            for channel_values in self.channel_initials:
                peaks = list(channel_values.get("peaks") or [])
                if peak_index < len(peaks):
                    peaks[peak_index][value_key] = float(value)
            if value_key == "amplitude":
                self._normalize_common_amplitude_initials()
            self._refresh_nonres_parameter_table()
        self._on_model_changed(item)

    def _on_model_changed(self, *args):
        if self._updating_ui:
            return
        if args and isinstance(args[0], QTableWidgetItem) and args[0].column() == 0:
            apply_table_column_widths(
                self.oscillator_table,
                NONLINEAR_TABLE_WIDTHS["oscillator"],
                content_columns=(0,),
            )
        self._invalidate_fit("模型参数或约束已变化")
        self._schedule_preview()

    def _collect_fit_config(self):
        records, rows = self._selected_fit_records()
        if not records:
            raise ValueError("请至少勾选一个参与拟合的 χ² 通道")
        oscillators = []
        selected_labels = [record.channel for record in records]
        for row in range(self.oscillator_table.rowCount()):
            name_item = self.oscillator_table.item(row, 0)
            name = name_item.text().strip() if name_item else f"Peak {row+1}"

            def read_numeric_cell(column, label, parser=float):
                item = self.oscillator_table.item(row, column)
                if item is None:
                    raise ValueError(f"{name} 的{label}输入单元格缺失。")
                try:
                    value = parser(item.text())
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name} 的{label}输入无效：{exc}") from exc
                if not np.isfinite(value):
                    raise ValueError(f"{name} 的{label}必须是有限数。")
                return float(value)

            line_shape = self._line_shape_for_row(row)
            center_mode = self.oscillator_table.cellWidget(row, 2).currentData()
            center_lower = read_numeric_cell(3, "峰位下限")
            center_initial = read_numeric_cell(4, "峰位初值")
            center_upper = read_numeric_cell(5, "峰位上限")
            gamma_mode = self.oscillator_table.cellWidget(row, 6).currentData()
            gamma_lower = read_numeric_cell(7, "HWHM 下限")
            gamma_initial = read_numeric_cell(8, "HWHM 初值")
            gamma_upper = read_numeric_cell(9, "HWHM 上限")
            sigma_mode = self.oscillator_table.cellWidget(row, 10).currentData()
            amplitude_mode = self.oscillator_table.cellWidget(row, 14).currentData()
            amplitude_lower = read_numeric_cell(15, "振幅下限", parse_engineering_number)
            amplitude_initial = read_numeric_cell(16, "振幅初值", parse_engineering_number)
            amplitude_upper = read_numeric_cell(17, "振幅上限", parse_engineering_number)
            phase_mode = self.oscillator_table.cellWidget(row, 18).currentData()
            phase_lower_deg = read_numeric_cell(19, "相位下限")
            phase_initial_deg = read_numeric_cell(20, "相位初值")
            phase_upper_deg = read_numeric_cell(21, "相位上限")
            sigma_lower = read_numeric_cell(11, "Gaussian σ 下限")
            sigma_initial = read_numeric_cell(12, "Gaussian σ 初值")
            sigma_upper = read_numeric_cell(13, "Gaussian σ 上限")
            oscillators.append(
                {
                    "name": name,
                    "line_shape": line_shape,
                    "center_mode": center_mode,
                    "center_lower": center_lower,
                    "center_initial": center_initial,
                    "center_upper": center_upper,
                    "center_initials": {label: center_initial for label in selected_labels},
                    "gamma_mode": gamma_mode,
                    "gamma_lower": gamma_lower,
                    "gamma_initial": gamma_initial,
                    "gamma_upper": gamma_upper,
                    "gamma_initials": {label: gamma_initial for label in selected_labels},
                    "sigma_mode": sigma_mode,
                    "sigma_lower": sigma_lower,
                    "sigma_initial": sigma_initial,
                    "sigma_upper": sigma_upper,
                    "sigma_initials": {label: sigma_initial for label in selected_labels},
                    "amplitude_mode": amplitude_mode,
                    "amplitude_lower": amplitude_lower,
                    "amplitude_initial": amplitude_initial,
                    "amplitude_upper": amplitude_upper,
                    "phase_mode": phase_mode,
                    "phase_lower_deg": phase_lower_deg,
                    "phase_initial_deg": phase_initial_deg,
                    "phase_upper_deg": phase_upper_deg,
                }
            )
        if self.project_analysis:
            for index, oscillator in enumerate(oscillators):
                for key in ("center", "gamma", "sigma"):
                    saved = self._project_spectral_initials.get((index, key), {})
                    if oscillator[f"{key}_mode"] == "free":
                        initials = oscillator[f"{key}_initials"]
                        lower_value, upper_value = oscillator[f"{key}_lower"], oscillator[f"{key}_upper"]
                        for label in initials.keys() & saved.keys():
                            initials[label] = float(np.clip(saved[label], lower_value, upper_value))
        channel_initials = {}
        for record, original_row in zip(records, rows):
            values = json.loads(json.dumps(self.channel_initials[original_row]))
            values["nr_amplitude"] = float(values.get("nr_amplitude", 0.0))
            for peak_values in values.get("peaks", []):
                peak_values["amplitude"] = float(peak_values.get("amplitude", 0.0))
                peak_values["phase_deg"] = float(peak_values.get("phase_deg", 0.0))
            channel_initials[record.channel] = values
        # 非共振项不提供可调 Bounds 控件；采用固定的非负振幅搜索区间。
        nr_lower, nr_upper = 0.0, 1.0e12
        fit_lower = float(self.fit_lower_spin.value())
        fit_upper = float(self.fit_upper_spin.value())
        if not fit_lower < fit_upper:
            raise ValueError("拟合范围需要满足：下限 < 上限")
        for peak_index, osc in enumerate(oscillators, start=1):
            if not 0 <= osc["amplitude_lower"] < osc["amplitude_upper"]:
                raise ValueError(f"Peak {peak_index} 的振幅 Bounds 必须满足 0 ≤ 下限 < 上限")
            if not osc["phase_lower_deg"] < osc["phase_upper_deg"]:
                raise ValueError(f"Peak {peak_index} 的相位 Bounds 必须满足下限 < 上限")
            if not np.isfinite(osc["amplitude_initial"]) or osc["amplitude_initial"] < 0:
                raise ValueError(f"Peak {peak_index} 的振幅初值必须是大于或等于 0 的有限数")
            if not np.isfinite(osc["phase_initial_deg"]):
                raise ValueError(f"Peak {peak_index} 的相位初值必须是有限数")
            if osc["center_mode"] != "fixed" and not osc["center_lower"] <= osc["center_initial"] <= osc["center_upper"]:
                raise ValueError(f"Peak {peak_index} 的峰位初值不在 Bounds 内")
            if osc["gamma_initial"] <= 0:
                raise ValueError(f"Peak {peak_index} 的 HWHM 初值必须大于 0")
            if osc["gamma_mode"] != "fixed" and not osc["gamma_lower"] <= osc["gamma_initial"] <= osc["gamma_upper"]:
                raise ValueError(f"Peak {peak_index} 的 HWHM 初值不在 Bounds 内")
            if osc["line_shape"] == "voigt":
                if osc["sigma_initial"] < 0:
                    raise ValueError(f"Peak {peak_index} 的 Gaussian σ 初值需要满足 σ ≥ 0")
                if osc["sigma_mode"] != "fixed" and not osc["sigma_lower"] <= osc["sigma_initial"] <= osc["sigma_upper"]:
                    raise ValueError(f"Peak {peak_index} 的 Gaussian σ 初值不在 Bounds 内")
        for channel, values in channel_initials.items():
            nr_amp = float(values.get("nr_amplitude", 0.0))
            if not nr_lower <= nr_amp <= nr_upper:
                raise ValueError(f"通道 {channel} 的非共振振幅初值不在 Bounds 内")
            for peak_index, peak_values in enumerate(values.get("peaks", []), start=1):
                if peak_index > len(oscillators):
                    break
                osc = oscillators[peak_index - 1]
                amplitude = float(peak_values.get("amplitude", 0.0))
                phase = float(peak_values.get("phase_deg", 0.0))
                if not np.isfinite(amplitude) or amplitude < 0:
                    raise ValueError(f"通道 {channel} 的 Peak {peak_index} 振幅初值必须是大于或等于 0 的有限数")
                if not np.isfinite(phase):
                    raise ValueError(f"通道 {channel} 的 Peak {peak_index} 相位初值必须是有限数")
                if osc["amplitude_mode"] == "free" and not osc["amplitude_lower"] <= amplitude <= osc["amplitude_upper"]:
                    raise ValueError(f"通道 {channel} 的 Peak {peak_index} 振幅初值不在该振子的 Bounds 内")
                if osc["phase_mode"] == "free" and not osc["phase_lower_deg"] <= phase <= osc["phase_upper_deg"]:
                    raise ValueError(f"通道 {channel} 的 Peak {peak_index} 相位初值不在该振子的 Bounds 内")
        return records, {
            "fit_lower": fit_lower,
            "fit_upper": fit_upper,
            "equal_channel_weight": bool(self.equal_weight_check.isChecked()),
            "multi_start": bool(self.multi_start_check.isChecked()),
            "max_nfev": int(self.max_nfev_spin.value()),
            "oscillators": oscillators,
            "channel_initials": channel_initials,
            # 仅作为旧版配置的安全回退值；当前界面每个振子都有独立 Bounds。
            "amplitude_lower": 0.0,
            "amplitude_upper": 1.0e12,
            "nr_amplitude_lower": nr_lower,
            "nr_amplitude_upper": nr_upper,
            "phase_lower_deg": -180.0,
            "phase_upper_deg": 180.0,
            "fit_units": {
                "chi2_unit": EFFECTIVE_CHI2_UNIT,
                "nr_amplitude_unit": EFFECTIVE_CHI_UNIT,
                "oscillator_amplitude_unit": OSCILLATOR_AMPLITUDE_UNIT,
                "spectral_unit": SPECTRAL_UNIT,
            },
            "fix_nr_phase": True,
        }

    def _schedule_preview(self):
        self._preview_timer.start()

    def _capture_preview_colors(self):
        if not self.fit_figure.axes:
            return
        channel = self.fit_preview_combo.currentText().strip()
        if not channel:
            return
        colors = self._preview_colors.setdefault(channel, {})
        for ax in self.fit_figure.axes:
            for line in ax.get_lines():
                label = str(line.get_label())
                if label == "Experimental χ²":
                    colors["observed"] = to_hex(line.get_color())
                elif label in {"Model preview", "Global fit"}:
                    colors["fitted"] = to_hex(line.get_color())
                elif label == "Residual":
                    colors["residual"] = to_hex(line.get_color())

    def _draw_fit_preview(self, *_args):
        self._capture_preview_colors()
        self.fit_figure.clear()
        try:
            records, rows = self._selected_fit_records()
        except Exception:
            self.fit_canvas.draw_idle()
            return
        if not records:
            self.fit_canvas.draw_idle()
            return
        preview_label = self.fit_preview_combo.currentText().strip()
        target_index = next((i for i, record in enumerate(records) if record.channel == preview_label), 0)
        record = records[target_index]
        x = np.asarray(record.ir_wavenumber_cm, dtype=float)
        y = np.asarray(record.chi2, dtype=float)
        lo, hi = sorted((float(self.fit_lower_spin.value()), float(self.fit_upper_spin.value())))
        valid = np.isfinite(x) & np.isfinite(y) & (x >= lo) & (x <= hi)
        x, y = x[valid], y[valid]
        if x.size < 2:
            self.fit_canvas.draw_idle()
            return
        mode = str(self.fit_axis_combo.currentData())
        if mode == "wavelength_nm":
            nir = float((record.metadata or {}).get("nir_wavelength_nm") or self.default_nir)
            display_x = ir_wavenumber_to_sfg_wavelength(x, nir)
            xlabel = "SFG Wavelength (nm)"
        else:
            display_x = x
            xlabel = "IR Wavenumber (cm$^{-1}$)"
        chi2_unit = EFFECTIVE_CHI2_UNIT
        colors = self._preview_colors.get(record.channel, {})
        grid = self.fit_figure.add_gridspec(2, 1, height_ratios=[3.2, 1.0], hspace=0.08)
        ax = self.fit_figure.add_subplot(grid[0])
        residual_ax = self.fit_figure.add_subplot(grid[1], sharex=ax)
        obs_kwargs = {"marker": "o", "markersize": 2.8, "linestyle": "none", "label": "Experimental χ²"}
        if colors.get("observed"):
            obs_kwargs["color"] = colors["observed"]
        ax.plot(display_x, y, **obs_kwargs)

        model = None
        residual = None
        fit_label = "Model preview"
        if self.fit_valid and self.fit_result and record.channel in self.fit_result.curves:
            curve = self.fit_result.curves[record.channel]
            fit_x_ir = curve["x_ir"]
            if mode == "wavelength_nm":
                nir = float((record.metadata or {}).get("nir_wavelength_nm") or self.default_nir)
                fit_x = ir_wavenumber_to_sfg_wavelength(fit_x_ir, nir)
            else:
                fit_x = fit_x_ir
            model = curve["fitted"]
            residual = curve["residual"]
            fit_label = "Global fit"
        else:
            try:
                config_records, config = self._collect_fit_config()
                config_record_index = next((i for i, r in enumerate(config_records) if r.channel == record.channel), 0)
                channel_cfg = config["channel_initials"][record.channel]
                oscillators = []
                for peak_index, osc in enumerate(config["oscillators"]):
                    peak_init = channel_cfg["peaks"][peak_index]
                    oscillators.append(
                        {
                            "center": osc["center_initial"],
                            "gamma": osc["gamma_initial"],
                            "sigma": osc.get("sigma_initial", 0.0),
                            "line_shape": osc.get("line_shape", "lorentzian"),
                            "amplitude": peak_init["amplitude"],
                            "phase_deg": peak_init["phase_deg"],
                        }
                    )
                model = chi_model(x, channel_cfg["nr_amplitude"], channel_cfg["nr_phase_deg"], oscillators)
                residual = model - y
                fit_x = display_x
            except Exception:
                model = residual = None
        if model is not None:
            model = np.asarray(model, dtype=float)
            residual = np.asarray(residual, dtype=float)
            fit_kwargs = {"linewidth": 1.5, "label": fit_label}
            if colors.get("fitted"):
                fit_kwargs["color"] = colors["fitted"]
            ax.plot(fit_x, model, **fit_kwargs)
            res_kwargs = {"linewidth": 1.0, "label": "Residual"}
            if colors.get("residual"):
                res_kwargs["color"] = colors["residual"]
            residual_ax.plot(fit_x, residual, **res_kwargs)
            residual_ax.axhline(0, linewidth=0.8)
        chi2_plot_unit = EFFECTIVE_CHI2_PLOT_UNIT
        y_label = r"$|\chi_{\mathrm{eff}}^{(2)}|^2$" + f" ({chi2_plot_unit})"
        residual_label = "Residual" + f" ({chi2_plot_unit})"
        ax.set_ylabel(y_label)
        residual_ax.set_ylabel(residual_label)
        residual_ax.set_xlabel(xlabel)
        ax.grid(True, alpha=0.25)
        residual_ax.grid(True, alpha=0.25)
        ax.legend()
        if mode == "ir_wavenumber_cm" and self.fit_high_left_check.isChecked():
            ax.invert_xaxis()
        # 共享 x 轴的 GridSpec 使用固定边距，使主图与残差图保持稳定对齐。
        self.fit_figure.subplots_adjust(left=0.075, right=0.985, bottom=0.10, top=0.98, hspace=0.08)
        self.fit_canvas.draw_idle()
        self.fit_state_label.setText("当前显示：联动拟合结果" if self.fit_valid else "当前显示：模型初值预览")

    def _run_fit(self):
        if self._professional_job_token is not None:return
        try:
            records, config = self._collect_fit_config()
        except Exception as exc:
            QMessageBox.warning(self, "拟合设置不完整", str(exc))
            return
        negative_channels = [
            record.channel for record in records
            if np.any(np.isfinite(record.chi2) & (np.asarray(record.chi2, dtype=float) < 0))
        ]
        if negative_channels:
            if not ask_yes_no(
                self,
                "χ² 数据包含负值",
                "以下通道包含负的待拟合数值：\n" + ", ".join(negative_channels) +
                "\n\n复数 χ 模型的 |χ|² 本身非负，因此负值通常来自背景扣除、噪声或自定义数据，"
                "可能显著降低拟合质量。程序仍允许继续。\n\n是否继续拟合？",
            ):
                return
        if self.project_analysis:
            if not self.project_analysis.idle():
                return
            task = self.project_analysis.run("fit", records, config, self._project_fit_plot_settings(),
                                             self.project_analysis.initial_version,defer_publish=True)
        else:
            task = (fit_global_chi2, records, config)
        token=object();initial=self._professional_request_state("fit") if self.project_analysis else None
        self._professional_job_token=token
        def on_result(result):
            if self.project_analysis:
                result=self._publish_professional_request("fit",token,initial,result)
                if result is None:return
            self.fit_result = result
            self.fit_config = json.loads(json.dumps(config, ensure_ascii=False, default=str))
            self.fit_valid = True
            self._populate_fit_results()
            self._draw_fit_preview()
            self._update_action_states()
            search_text = (
                f"多初值搜索：已启用（{result.multi_start_runs} 组，最佳第 {result.best_start_index} 组）"
                if result.multi_start_used
                else "多初值搜索：未启用"
            )
            QMessageBox.information(
                self,
                "拟合完成",
                f"联动拟合完成。\n"
                f"终止原因：{result.termination_reason}\n"
                f"Global R² = {result.global_r2:.6g}\n"
                f"Global RMSE = {result.global_rmse:.6g}\n"
                f"最终精修函数评估次数 = {result.nfev}\n"
                f"总函数评估次数 = {result.total_nfev}\n"
                f"{search_text}",
            )
            self.fit_log_panel.append(
                f"联动拟合完成：{result.termination_reason}；Global R²={result.global_r2:.6g}, "
                f"RMSE={result.global_rmse:.6g}；总函数评估={result.total_nfev}"
            )
        start_analysis_task(
            self,
            *task,
            on_result=on_result,
            on_error=lambda msg: self.project_analysis.calculation_failed("fit",msg) if self.project_analysis else QMessageBox.critical(self,"联动拟合失败",msg),
            on_finished=lambda:self._professional_finished(token),
            progress_bar=self.progress,
            busy_widgets=(
                self.run_fit_button, self.add_peak_button, self.remove_peak_button,
                self.load_chi2_button, self.use_current_chi2_button, self.fit_data_table,
                self.fit_lower_spin, self.fit_upper_spin, self.auto_fit_range_button,
                self.equal_weight_check, self.multi_start_check, self.max_nfev_spin,
                self.oscillator_table,
                self.link_all_centers_check, self.link_all_gammas_check, self.link_all_sigmas_check,
                *self._professional_busy_widgets(),
            ),
        )

    def _populate_fit_results(self):
        result = self.fit_result
        if result is None:
            return

        search_text = (
            f"多初值搜索：{result.multi_start_runs} 组，最佳第 {result.best_start_index} 组"
            if result.multi_start_used
            else "多初值搜索：未启用"
        )
        rmse_text = f"{result.global_rmse:.6g} {EFFECTIVE_CHI2_UNIT}"
        self.result_summary_label.setText(
            f"拟合状态：{'成功' if result.success else '优化器已结束'}；"
            f"终止原因：{result.termination_reason}；"
            f"最终精修函数评估：{result.nfev}；总函数评估：{result.total_nfev}；"
            f"{search_text}；Global R²={result.global_r2:.6g}，Global RMSE={rmse_text}"
        )

        self.metric_table.setHorizontalHeaderLabels(["通道", "R²", f"RMSE / {EFFECTIVE_CHI2_UNIT}"])
        self.metric_table.setRowCount(len(result.channels))
        for row, channel in enumerate(result.channels):
            self.metric_table.setItem(row, 0, self._readonly_item(channel))
            self.metric_table.setItem(row, 1, self._readonly_item(f"{result.metrics[channel]['r2']:.8g}"))
            self.metric_table.setItem(row, 2, self._readonly_item(f"{result.metrics[channel]['rmse']:.8g}"))
        apply_table_column_widths(
            self.metric_table,
            NONLINEAR_TABLE_WIDTHS["metrics"],
            content_columns=(0, 2),
        )

        current = self.result_channel_combo.currentText().strip()
        self._updating_ui = True
        try:
            self.result_channel_combo.clear()
            self.result_channel_combo.addItems(result.channels)
            if current in result.channels:
                self.result_channel_combo.setCurrentIndex(result.channels.index(current))
            elif result.channels:
                self.result_channel_combo.setCurrentIndex(0)
        finally:
            self._updating_ui = False
        self._populate_channel_result_table()

    def _populate_channel_result_table(self, *_args):
        result = self.fit_result
        channel = self.result_channel_combo.currentText().strip()
        if result is None or not channel or channel not in result.channel_results:
            self.result_table.setRowCount(0)
            return

        channel_result = result.channel_results[channel]
        rows = [[
            "Non-resonant", "固定背景项", "", "", "",
            channel_result["nr_amplitude"], channel_result["nr_phase_deg"], "A：自由；φ：固定 0°",
        ]]
        for peak_index, peak in enumerate(channel_result["peaks"]):
            osc = result.oscillator_results[peak_index]
            shape = str(peak.get("line_shape", "lorentzian")).capitalize()
            sigma_mode = osc.get("sigma_mode", "n/a")
            mode = f"center:{osc['center_mode']}, Γ:{osc['gamma_mode']}"
            if str(peak.get("line_shape", "lorentzian")).lower() == "voigt":
                mode += f", σ:{sigma_mode}"
            mode += f", A:{osc.get('amplitude_mode', 'free')}, φ:{osc.get('phase_mode', 'free')}"
            rows.append([
                peak["name"], shape, peak["center"], peak["gamma"],
                peak.get("sigma", 0.0) if shape == "Voigt" else "",
                peak["amplitude"], peak["phase_deg"], mode,
            ])

        self.result_table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                text = f"{value:.8g}" if isinstance(value, (float, np.floating)) else str(value)
                self.result_table.setItem(row, column, self._readonly_item(text))
        apply_table_column_widths(
            self.result_table,
            {0: 170, 1: 105, 2: 180, 3: 190, 4: 210, 5: 500, 6: 100, 7: 210},
            content_columns=(0, 1, 5, 7),
        )

    def _load_fit_as_initial(self):
        if self._professional_job_token is not None:return
        if not self.fit_valid or self.fit_result is None:
            return
        result = self.fit_result
        if self.project_analysis and self.project_analysis.versions.get("fit"):
            version = self.project_analysis.versions["fit"]
            service = self.project_analysis.data.analysis
            self.restore_analysis(dict(service.result(version)), service.snapshot(version),
                                  service.load(version), service.inputs(version), mode="initial")
            return

        # 保持通道数据顺序与 fit_records / channel_initials 一一对应。
        label_to_row = {}
        for row in range(self.fit_data_table.rowCount()):
            label_item = self.fit_data_table.item(row, 1)
            label = label_item.text().strip() if label_item else self.fit_records[row].channel
            if label in result.channel_results:
                label_to_row[label] = row

        for channel, row in label_to_row.items():
            channel_result = result.channel_results[channel]
            self.channel_initials[row]["nr_amplitude"] = float(channel_result["nr_amplitude"])
            self.channel_initials[row]["nr_phase_deg"] = 0.0
            self._ensure_peak_initial_count()
            for peak_index, peak in enumerate(channel_result["peaks"]):
                self.channel_initials[row]["peaks"][peak_index]["amplitude"] = float(peak["amplitude"])
                self.channel_initials[row]["peaks"][peak_index]["phase_deg"] = float(peak["phase_deg"])

        self._updating_ui = True
        try:
            for peak_index, osc_result in enumerate(result.oscillator_results):
                if peak_index >= self.oscillator_table.rowCount():
                    continue
                centers = list(osc_result["center_by_channel"].values())
                gammas = list(osc_result["gamma_by_channel"].values())
                if centers:
                    self.oscillator_table.item(peak_index, 4).setText(f"{float(np.mean(centers)):.8g}")
                if gammas:
                    self.oscillator_table.item(peak_index, 8).setText(f"{float(np.mean(gammas)):.8g}")
                sigmas = list(osc_result.get("sigma_by_channel", {}).values())
                if str(osc_result.get("line_shape", "lorentzian")).lower() == "voigt" and sigmas:
                    self.oscillator_table.item(peak_index, 12).setText(f"{float(np.mean(sigmas)):.8g}")
        finally:
            self._updating_ui = False

        self._sync_oscillator_initial_cells_from_channels()
        self._refresh_nonres_parameter_table()
        self._invalidate_fit("拟合结果已载入为新的模型初值")
        self._draw_fit_preview()
        QMessageBox.information(
            self, "已载入初值",
            "所有通道的拟合结果已写回当前模型初值。"
            "峰位、HWHM 和 Gaussian σ 已更新为通道结果均值；"
            "振幅已按通道拟合结果的中位数更新为公共初值；相位仍保留各通道独立结果。",
        )

    def _invalidate_fit(self, *_args):
        if self._updating_ui:
            return
        had_result = self.fit_valid
        self.fit_valid = False
        if self.project_analysis:
            self.project_analysis.changed()
            self.project_analysis.workflow_errors.pop("fit",None)
            self.project_analysis.versions.pop("fit", None)
            self.project_analysis.update_result_status()
        if had_result:
            self.result_summary_label.setText("⚠ 模型或数据设置已更新，请重新执行联动拟合以生成与当前设置一致的结果。")
        self._update_action_states()
        self._schedule_preview()

    def _update_axis_checks(self, *_args):
        self.chi2_high_left_check.setEnabled(self.chi2_axis_combo.currentData() == "ir_wavenumber_cm")
        self.fit_high_left_check.setEnabled(self.fit_axis_combo.currentData() == "ir_wavenumber_cm")

    def _update_action_states(self):
        if self._professional_job_token is not None:return
        self.calculate_chi2_button.setEnabled(bool(self.spectrum_records))
        self.export_chi2_button.setEnabled(bool(self.chi2_valid and self.chi2_records))
        self.use_current_chi2_button.setEnabled(bool(self.chi2_valid and self.chi2_records))
        self.continue_fit_button.setEnabled(bool(self.chi2_valid and self.chi2_records))
        can_fit = bool(self.fit_records and self.oscillator_table.rowCount() > 0)
        self.run_fit_button.setEnabled(can_fit)
        self.load_fit_as_initial_button.setEnabled(bool(self.fit_valid and self.fit_result))
        can_export = bool(self.fit_valid and self.fit_result)
        self.export_fit_button.setEnabled(can_export)
        self._update_axis_checks()

    @staticmethod
    def _fit_input_excel_paths(records, additional_paths=None):
        """返回当前拟合数据对应的 Excel 来源路径。"""

        paths = []
        seen = set()
        for record in records or []:
            metadata = dict(getattr(record, "metadata", {}) or {})
            value = metadata.get("imported_chi2_file") or metadata.get("imported_processing_excel")
            if not value:
                continue
            try:
                path = Path(value)
                key = str(path.resolve()).casefold()
            except Exception:
                path = Path(value)
                key = str(path).casefold()
            if key not in seen:
                seen.add(key)
                paths.append(path)
        if paths:
            return paths
        for value in additional_paths or []:
            try:
                path = Path(value)
                key = str(path.resolve()).casefold()
            except Exception:
                path = Path(value)
                key = str(path).casefold()
            if key not in seen:
                seen.add(key)
                paths.append(path)
        return paths

    def _export_fit(self, *, mode="default"):
        if not self.fit_valid or self.fit_result is None:
            return
        if self.project_analysis:
            self._export_saved_fit(mode)
            return
        try:
            records, config = self._collect_fit_config()
        except Exception as exc:
            QMessageBox.warning(self, "导出设置错误", str(exc))
            return
        if self.export_fit_origin_check.isChecked():
            # 拟合结果的“原目录”由当前拟合数据对应的输入 Excel 文件夹确定。
            input_excel_paths = self._fit_input_excel_paths(records, self.fit_paths)
            parents = distinct_parent_directories(input_excel_paths)
            if len(parents) == 1:
                parent = parents[0]
            else:
                if len(parents) > 1:
                    QMessageBox.information(
                        self,
                        "原目录不唯一",
                        "当前拟合数据来自多个不同的输入 Excel 文件夹，无法确定唯一原目录。\n"
                        "请选择本次拟合结果的导出位置。",
                    )
                    start = parents[0]
                else:
                    QMessageBox.information(
                        self,
                        "无法确定原目录",
                        "当前拟合数据没有可确认的输入 Excel 文件夹。\n"
                        "请为本次导出手动选择保存位置。",
                    )
                    start = Path.cwd()
                folder = get_existing_directory(
                    self, "选择拟合结果导出位置", str(start)
                )
                parent = Path(folder) if folder else None
        else:
            folder = get_existing_directory(self, "选择拟合结果导出位置", "")
            parent = Path(folder) if folder else None
        if parent is None:
            return
        output_dir = unique_timestamped_output_dir(parent, "nonlinear_fit")
        figure_size = self.fit_image_size.value()
        axis_mode = str(self.fit_axis_combo.currentData())
        high_on_left = bool(self.fit_high_left_check.isChecked())
        export_images = bool(self.export_fit_images_check.isChecked())
        export_json = bool(self.export_fit_json_check.isChecked())
        export_excel = bool(self.export_fit_excel_check.isChecked())
        if not (export_excel or export_images or export_json):
            QMessageBox.information(self, "没有选择输出内容", "请至少勾选一种拟合输出内容。")
            return
        self._capture_preview_colors()
        colors = json.loads(json.dumps(self._preview_colors))
        fit_result_snapshot = self.fit_result
        def task(progress=None):
            result_paths = export_fit_package(
                fit_result_snapshot,
                records,
                config,
                output_dir,
                figure_size=figure_size,
                x_axis_mode=axis_mode,
                high_wavenumber_on_left=high_on_left,
                export_excel=export_excel,
                export_images=export_images,
                export_json=export_json,
                line_colors=colors,
                progress=progress,
            )
            return result_paths
        def on_result(_paths):
            QMessageBox.information(self, "导出完成", f"拟合结果已导出到：\n{output_dir}")
            self.fit_log_panel.append(f"导出拟合结果：{output_dir}")
        start_analysis_task(
            self,
            task,
            on_result=on_result,
            on_error=lambda msg: QMessageBox.critical(self, "拟合结果导出失败", msg),
            progress_bar=self.progress,
            busy_widgets=(self.export_fit_button,),
        )

    def _add_project_spectra(self, records):
        from application.project_processing import dumps

        known = {dumps(record.metadata["analysis_source"]) for record in self.spectrum_records
                 if record.metadata.get("analysis_source")}
        labels = [self.spectrum_table.item(row, 1).text() for row in range(self.spectrum_table.rowCount())]
        checks = [self.spectrum_table.item(row, 0).checkState() for row in range(self.spectrum_table.rowCount())]
        for record in records:
            token = dumps(record.metadata["analysis_source"])
            if token not in known:
                self.spectrum_records.append(record)
                known.add(token)
        if len(self.spectrum_records) == len(labels):
            return
        self._populate_spectrum_table()
        self._updating_ui = True
        try:
            for row, (label, checked) in enumerate(zip(labels, checks)):
                self.spectrum_table.item(row, 0).setCheckState(checked)
                self._set_spectrum_channel_label(row, label)
        finally:
            self._updating_ui = False
        self._rebuild_reference_table()
        self._invalidate_chi2("已载入项目实验光谱")

    def _add_project_chi2(self, records, *, confirmed=False):
        from application.project_processing import dumps

        known = {dumps(record.metadata["analysis_source"]) for record in self.fit_records
                 if record.metadata.get("analysis_source")}
        new_records = [record for record in records if dumps(record.metadata["analysis_source"]) not in known]
        if not new_records:
            return True
        if self.fit_records and not confirmed and not ask_yes_no(self, "载入新拟合数据",
                "新增通道将重新初始化模型初值、范围和当前拟合结果。是否继续？"):
            return False
        old = [(self.fit_data_table.item(row, 1).text(), self.fit_data_table.item(row, 0).checkState())
               for row in range(self.fit_data_table.rowCount())]
        for record in records:
            token = dumps(record.metadata["analysis_source"])
            if token not in known:
                self.fit_records.append(record)
                known.add(token)
        if len(self.fit_records) == len(old):
            return
        self._populate_fit_data_table()
        self._updating_ui = True
        try:
            for row, (label, checked) in enumerate(old):
                self.fit_data_table.item(row, 1).setText(label)
                self.fit_data_table.item(row, 0).setCheckState(checked)
        finally:
            self._updating_ui = False
        self._initialize_fit_model()
        self._invalidate_fit("已载入项目 χ² 数据")
        return True

    def _show_chi2_results(self, result):
        self.chi2_records = list(result)
        self.chi2_valid = bool(result)
        self.chi2_preview_combo.clear()
        self.chi2_preview_combo.addItems([record.channel for record in result])
        self.chi2_status.setText(f"已计算 {len(result)} 个通道")
        self._draw_chi2_preview()
        self._update_action_states()

    def _project_chi2_plot_settings(self):
        return {"axis": self.chi2_axis_combo.currentData(), "high_left": self.chi2_high_left_check.isChecked(),
                "image_size": self.chi2_image_size.value()}

    def _project_fit_plot_settings(self):
        self._capture_preview_colors()
        return {"axis": self.fit_axis_combo.currentData(), "high_left": self.fit_high_left_check.isChecked(),
                "image_size": self.fit_image_size.value() or (8.2, 5.2),
                "colors": {channel: dict(colors) for channel, colors in self._preview_colors.items()}}

    def _restore_chi2_configuration(self, records, settings):
        self.spectrum_records = list(records)
        self.spectrum_paths = [Path(record.metadata["imported_processing_excel"]) for record in records
                               if record.metadata.get("imported_processing_excel")]
        self._reference_spec_cache = dict(enumerate(settings["reference_specs"]))
        self.reference_widgets = []
        self._populate_spectrum_table()
        self._updating_ui = True
        try:
            for row, label in enumerate(settings["labels"]):
                self._set_spectrum_channel_label(row, label)
        finally:
            self._updating_ui = False
        self._rebuild_reference_table()
        self.default_nir = settings["default_nir"]
        plot = settings.get("plot", {})
        self.chi2_axis_combo.setCurrentIndex(max(0, self.chi2_axis_combo.findData(plot.get("axis"))))
        self.chi2_high_left_check.setChecked(plot.get("high_left", False))
        if plot.get("image_size"):
            width, height = plot["image_size"]
            self.chi2_image_size.use_default_check.setChecked(False)
            self.chi2_image_size.width_spin.setValue(width)
            self.chi2_image_size.height_spin.setValue(height)
        self._invalidate_chi2("已载入样品 χ² 设置")

    @staticmethod
    def _optimized_initials(config, result):
        config = json.loads(json.dumps(config))
        for index, oscillator in enumerate(config["oscillators"]):
            optimized = result.oscillator_results[index]
            for key in ("center", "gamma", "sigma"):
                if key == "sigma" and oscillator["line_shape"] != "voigt":
                    continue
                by_channel = optimized.get(f"{key}_by_channel", {})
                if by_channel:
                    oscillator[f"{key}_initial"] = float(np.mean(list(by_channel.values())))
                    oscillator[f"{key}_initials"] = dict(by_channel)
            peaks = [result.channel_results[channel]["peaks"][index] for channel in result.channels]
            common = summarize_amplitude_initials(
                [peak["amplitude"] for peak in peaks], fallback=oscillator["amplitude_initial"],
            )
            if oscillator["amplitude_mode"] == "free":
                common = float(np.clip(common, oscillator["amplitude_lower"], oscillator["amplitude_upper"]))
            oscillator["amplitude_initial"] = common
            oscillator["phase_initial_deg"] = float(np.mean([peak["phase_deg"] for peak in peaks]))
            for channel, peak in zip(result.channels, peaks):
                values = config["channel_initials"][channel]
                values["nr_amplitude"] = float(result.channel_results[channel]["nr_amplitude"])
                values["nr_phase_deg"] = 0.0
                values["peaks"][index].update(amplitude=common, phase_deg=float(peak["phase_deg"]))
        return config

    def _restore_fit_configuration(self, records, config, plot):
        self._project_spectral_initials = {}
        self.fit_records = [record.copy() for record in records]
        self.fit_paths = list(dict.fromkeys(Path(record.metadata["imported_chi2_file"]) for record in records
                                           if record.metadata.get("imported_chi2_file")))
        self.oscillator_table.setRowCount(0)
        self.channel_initials = []
        self._populate_fit_data_table()
        self._initialize_fit_model()
        self.fit_lower_spin.setValue(config["fit_lower"])
        self.fit_upper_spin.setValue(config["fit_upper"])
        self.equal_weight_check.setChecked(config["equal_channel_weight"])
        self.multi_start_check.setChecked(config["multi_start"])
        self.max_nfev_spin.setValue(config["max_nfev"])
        oscillators = config["oscillators"]
        while self.oscillator_table.rowCount() < len(oscillators):
            self._add_peak()
        self.oscillator_table.setRowCount(len(oscillators))
        self._updating_ui = True
        try:
            for row, osc in enumerate(oscillators):
                for column, field in ((1, "line_shape"), (2, "center_mode"), (6, "gamma_mode"),
                                      (10, "sigma_mode"), (14, "amplitude_mode"), (18, "phase_mode")):
                    combo = self.oscillator_table.cellWidget(row, column)
                    combo.setCurrentIndex(combo.findData(osc[field]))
                for column, field in (
                    (0, "name"), (3, "center_lower"), (4, "center_initial"), (5, "center_upper"),
                    (7, "gamma_lower"), (8, "gamma_initial"), (9, "gamma_upper"),
                    (11, "sigma_lower"), (12, "sigma_initial"), (13, "sigma_upper"),
                    (15, "amplitude_lower"), (16, "amplitude_initial"), (17, "amplitude_upper"),
                    (19, "phase_lower_deg"), (20, "phase_initial_deg"), (21, "phase_upper_deg"),
                ):
                    self.oscillator_table.item(row, column).setText(str(osc[field]))
                for key in ("center", "gamma", "sigma"):
                    self._project_spectral_initials[row, key] = osc.get(f"{key}_initials", {})
                self._update_sigma_cells_for_row(row)
            self.channel_initials = [json.loads(json.dumps(config["channel_initials"][record.channel]))
                                     for record in self.fit_records]
            self.fit_axis_combo.setCurrentIndex(max(0, self.fit_axis_combo.findData(plot.get("axis"))))
            self.fit_high_left_check.setChecked(plot.get("high_left", False))
            if plot.get("image_size"):
                width, height = plot["image_size"]
                self.fit_image_size.use_default_check.setChecked(False)
                self.fit_image_size.width_spin.setValue(width)
                self.fit_image_size.height_spin.setValue(height)
            self._preview_colors = plot.get("colors", {})
        finally:
            self._updating_ui = False
        self._refresh_nonres_parameter_table()
        self._invalidate_fit("已载入项目拟合设置")
        self._update_action_states()

    def _export_saved_fit(self, mode):
        from functools import partial
        from gui.project_manager.analysis_binding import write_fit_export

        binding = self.project_analysis
        version = binding.versions.get("fit")
        if not version:
            binding.report("请先生成拟合结果或打开历史版本。")
            return
        export_excel = self.export_fit_excel_check.isChecked()
        export_images = self.export_fit_images_check.isChecked() or binding.output_settings["fit"][0].isChecked()
        export_json = self.export_fit_json_check.isChecked()
        if not any((export_excel, export_images, export_json)) and not binding.extra_output("fit"):
            binding.report("请至少勾选一种拟合输出内容。")
            return
        service = binding.data.analysis
        payload = service.load(version)
        settings = service.snapshot(version)
        plot = self._project_fit_plot_settings()
        writer = partial(write_fit_export, result=payload["result"], records=payload["records"], config=settings["config"],
                         options={"figure_size": plot["image_size"], "x_axis_mode": plot["axis"],
                                  "high_wavenumber_on_left": plot["high_left"], "line_colors": plot["colors"],
                                  "export_excel": export_excel, "export_images": export_images, "export_json": export_json})
        binding.export("fit", [version], writer if any((export_excel, export_images, export_json)) else None, mode)

    def restore_analysis(self, row, settings, payload, sources, *, mode):
        binding = self.project_analysis
        if row["kind"] == "chi2":
            self._restore_chi2_configuration(payload["inputs"], settings)
            if mode == "view":
                version = row["version_id"]
                binding.versions["chi2"] = version
                for index, record in enumerate(payload["records"]):
                    record.metadata["analysis_source"] = {"professional": version,
                                                          "locator": {"index": index, "channel": record.channel}}
                self._show_chi2_results(payload["records"])
        else:
            result = payload["result"]
            config = settings["config"]
            if mode == "initial":
                config = self._optimized_initials(config, result)
            self._restore_fit_configuration(payload["records"], config, settings.get("plot", {}))
            base = next((source["professional"] for source in sources if source["role"] == "initial_model"), None)
            binding.initial_version = row["version_id"] if mode == "initial" else base
            if mode == "view":
                binding.versions["fit"] = row["version_id"]
                self.fit_result = result
                self.fit_config = config
                self.fit_valid = True
                self._populate_fit_results()
                self._draw_fit_preview()
                self._update_action_states()
        self.log_panel.append(f"已载入项目分析记录 · {row['version_id']}")

    def capture_analysis_draft(self, *, prepare=True):
        service = self.project_analysis.data.analysis
        draft = {}
        selected = self._selected_spectrum_rows()
        if selected:
            specs = self._collect_reference_specs(silent=True)
            references = []
            for index in selected:
                spec = specs[index]
                if prepare and spec.mode == "excel" and spec.excel_path is not None:
                    from dataclasses import replace
                    identifier = service.register_workbook(spec.excel_path, "chi2_reference")
                    path, _ = service.data.spectra.workbook_path(identifier)
                    spec = replace(spec, excel_path=path)
                references.append(spec)
            draft["chi2"] = {
                "sources": [service._source(self.spectrum_records[index], "spectrum") for index in selected],
                "settings": {"labels": [self.spectrum_table.item(index, 1).text() for index in selected],
                             "default_nir": self.default_nir, "reference_specs": references,
                             "plot": self._project_chi2_plot_settings()},
            }
        from gui.project_manager.analysis_forms import capture
        draft.update(capture(self,service._source))
        try: snapshot=self._collect_fit_config() if self._selected_fit_rows() else None
        except (ValueError,IndexError,TypeError):snapshot=None # partial or invalid user text is preserved above
        if snapshot:
            records, config = snapshot
            draft["fit"] = {"sources": [service._source(record, "chi2_channel") for record in records],
                            "labels": [record.channel for record in records], "config": config,
                            "initial_version": self.project_analysis.initial_version,
                            "plot": self._project_fit_plot_settings()}
        if prepare and not draft:
            raise ValueError("请先载入实验光谱或拟合数据。")
        draft["workflow_errors"]=dict(self.project_analysis.workflow_errors)
        draft["versions"]=dict(self.project_analysis.versions)
        return draft

    def restore_analysis_draft(self, draft):
        service = self.project_analysis.data.analysis
        from gui.project_manager.analysis_forms import restore_chi,restore_fit
        if "raw_chi2" in draft:restore_chi(self,service,draft["raw_chi2"])
        elif "chi2" in draft:
            data = draft["chi2"]
            self._restore_chi2_configuration(service.resolve_sources(data["sources"], "spectra"), data["settings"])
        else:self._clear_spectra(confirmed=True)
        if "raw_fit" in draft:restore_fit(self,service,draft["raw_fit"])
        elif "fit" in draft:
            data = draft["fit"]
            records = service.resolve_sources(data["sources"], "chi2")
            for record, label in zip(records, data["labels"], strict=True):
                record.channel = label
            self._restore_fit_configuration(records, data["config"], data["plot"])
            self.project_analysis.initial_version = data["initial_version"]
        else:self._clear_fit_data(confirmed=True);self.project_analysis.initial_version=None
        self.project_analysis.workflow_errors=dict(draft.get("workflow_errors",{}))
        for kind,version in draft.get("versions",{}).items():
            payload=service.load(version)
            if kind=="chi2":
                records=payload["records"]
                for i,r in enumerate(records):r.metadata["analysis_source"]={"professional":version,"locator":{"index":i,"channel":r.channel}}
                self._show_chi2_results(records)
            elif kind=="fit":
                self.fit_result=payload["result"];self.fit_config=service.snapshot(version)["config"];self.fit_valid=True;self._populate_fit_results();self._draw_fit_preview()
            self.project_analysis.versions[kind]=version
