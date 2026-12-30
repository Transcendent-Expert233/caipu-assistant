# -*- coding: utf-8 -*-

from pathlib import Path

import numpy as np

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.widgets import theme
from gui.widgets.table_layout import configure_scrollable_table, configure_table_scrollbars
from gui.widgets.button_styles import (
    style_workflow_export_button,
    style_workflow_skip_button,
)

from gui.widgets.file_dialogs import get_existing_directory

from gui.widgets.plot_canvas import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from gui.widgets.matplotlib_toolbar import SvgPreferredNavigationToolbar
from processing.plot_style import configure_matplotlib_chinese

from gui.widgets.message_boxes import ask_yes_no
from processing.experiment_type import record_experiment_type_number, experiment_selection_key, verified_experiment
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
)


# Backward-compatible name; primary actions and exports now share one style source.


STAGE_DISPLAY_NAMES = {
    "imported": "SPE 已载入",
    "imported_excel": "Excel · 处理阶段未知",
    "cosmic_cleaned": "宇宙射线去除",
    "cosmic_time_normalized": "宇宙射线去除、时间归一化与帧平均",
    "excluded_no_valid_frames": "无有效帧（已排除）",
    "unknown": "未知",
    "time_normalized": "时间归一化与帧平均",
    "background_corrected": "背景扣除",
    "smoothed": "光谱平滑与缩放",
    "reference_normalized": "参考样品归一化",
}


def stage_display_name(stage):
    value = str(stage or "").strip()
    return STAGE_DISPLAY_NAMES.get(value, value or "未知")


_METADATA_DISPLAY_NAMES = {
    "nir_wavelength_source": {"SPE": "SPE 文件", "JSON": "JSON 元数据", "Manifest": "采集清单", "acquisition_setting": "采集时配置", "manual_override": "手动覆盖", "configured_default": "程序默认配置", "unavailable_in_spe": "SPE 未提供", "SPE XML:WavelengthMapping@laserLine": "SPE 波长映射", "": "未知来源"},
    "frame_combination": {"average": "平均", "sum": "求和", "none": "不合并"},
    "field": {"nir_wavelength_nm": "NIR 波长", "exposure_seconds": "曝光时间", "exposures_per_frame": "每帧曝光次数", "frame_combination": "帧合并方式", "background_type": "背景类型", "round_number": "实验轮数编号", "experiment_type_number": "实验类型编号", "sidecar_identity": "JSON 文件身份"},
}


def metadata_display_value(field, value):
    text = str(value if value is not None else "")
    return _METADATA_DISPLAY_NAMES.get(field, {}).get(text, text)


def records_stage(records, default=""):
    """返回一批记录中最高的已知处理阶段。"""
    stages = [processing_stage(record) for record in (records or []) if processing_stage(record)]
    if not stages:
        return str(default or "")
    return max(stages, key=stage_rank)


def workflow_source_text(records, source_mode=None, input_stage=""):
    """统一显示当前页的数据来源、阶段和可用谱数量。"""
    valid = [
        record for record in (records or [])
        if getattr(record, "is_valid", False) and record.spectrum_for_stage() is not None
    ]
    if not valid:
        return "尚未载入数据"
    source_name = "当前流程结果" if source_mode == "session" else "处理结果 Excel" if source_mode == "excel" else "当前数据"
    stage = records_stage(valid, default=input_stage)
    return f"数据来源：{source_name}｜当前阶段：{stage_display_name(stage)}｜可用光谱：{len(valid)} 张"


def set_skip_button_state(button, step_name, processed=False, next_name="下一步"):
    """统一可选处理步骤的跳过按钮文案、说明和橙色样式。"""
    if processed:
        button.setText("放弃并跳过")
        button.setToolTip(
            f"放弃本次已经生成的{step_name}结果，改用处理前数据进入{next_name}。"
        )
    else:
        button.setText("跳过本步骤")
        button.setToolTip(
            f"不执行{step_name}，直接使用当前输入数据进入{next_name}。"
        )
    style_workflow_skip_button(button)

PROCESSING_STAGE_ORDER = {
    "imported": 0,
    "imported_excel": 0,
    "cosmic_cleaned": 1,
    "time_normalized": 2,
    "cosmic_time_normalized": 2,
    "background_corrected": 3,
    "smoothed": 4,
    "reference_normalized": 5,
}


def style_export_button(button):
    style_workflow_export_button(button)


def processing_stage(record):
    try:
        return str(record.metadata.get("processing_stage", "") or "").strip()
    except Exception:
        return ""


def stage_rank(stage):
    return PROCESSING_STAGE_ORDER.get(str(stage or "").strip(), -1)


def split_records_before_stage(records, output_stage):
    """按处理阶段筛选当前步骤的有效输入记录。

    ``output_stage`` 表示当前页面输出阶段。处于该阶段或更晚阶段的记录归入
    ``rejected``；未知阶段归入 ``accepted`` 供用户继续处理。
    """

    limit = stage_rank(output_stage)
    accepted, rejected = [], []
    for record in records or []:
        rank = stage_rank(processing_stage(record))
        if limit >= 0 and rank >= limit:
            rejected.append(record)
        else:
            accepted.append(record)
    return accepted, rejected


def session_revision(session):
    """返回当前分析流程修订号。"""

    return int(
        getattr(session, "revision", session.settings.get("current_revision", 0)) or 0
    )


def explicit_project_input(page):
    binding = getattr(page.session, "project_processing", None)
    return binding is not None and binding.explicit_page is page


def session_stage_is_ready(
    parent_widget,
    session,
    *,
    step_name,
    minimum_stage="time_normalized",
    output_stage=None,
    input_hint="可读取合适的处理结果 Excel 作为输入。",
):
    """检查当前流程阶段是否适合作为指定分析步骤的输入。"""

    if explicit_project_input(parent_widget):
        return True
    current_stage = str(session.settings.get("current_stage", "") or "")
    if session.current_records and stage_rank(current_stage) < stage_rank(minimum_stage):
        QMessageBox.warning(
            parent_widget,
            "当前流程阶段尚未到达本步骤",
            f"{step_name}需要使用“{stage_display_name(minimum_stage)}”或其后续阶段的数据。\n"
            f"当前流程阶段：{stage_display_name(current_stage)}。\n"
            f"请先完成前面的处理步骤，或{input_hint}",
        )
        return False

    if output_stage and stage_rank(current_stage) >= stage_rank(output_stage):
        QMessageBox.warning(
            parent_widget,
            "请选择本步骤处理前的数据",
            f"当前流程已经到达“{stage_display_name(current_stage)}”。\n"
            f"{step_name}的输入应来自“{stage_display_name(output_stage)}”之前的处理阶段。\n"
            f"如需重新执行{step_name}，请载入相应的上游结果，或{input_hint}",
        )
        return False
    return True


def accept_analysis_result_for_revision(
    parent_widget,
    log_panel,
    session,
    expected_revision,
    step_name,
):
    """确认后台结果对应当前分析流程；输入更新后请用户按当前设置重新执行。"""

    if session_revision(session) == int(expected_revision):
        return True
    message = (
        f"{step_name}执行期间，当前流程输入已经更新。"
        f"本次后台结果没有写入当前流程，请按最新输入重新执行{step_name}。"
    )
    log_panel.append(message)
    QMessageBox.warning(parent_widget, "当前输入已更新", message)
    return False



def distinct_parent_directories(paths):
    """返回输入文件路径对应的唯一父目录列表，用于解析“原目录”导出位置。"""

    unique = []
    seen = set()
    for value in paths or []:
        try:
            parent = Path(value).expanduser().resolve().parent
        except Exception:
            try:
                parent = Path(value).expanduser().absolute().parent
            except Exception:
                continue
        key = str(parent).casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(parent)
    return unique



def record_parent_directories(records):
    """返回记录 ``source_path`` 对应的唯一父目录列表。"""

    paths = []
    for record in records or []:
        try:
            paths.append(Path(record.source_path))
        except Exception:
            continue
    return distinct_parent_directories(paths)


def choose_original_export_parent(
    parent_widget,
    *,
    imported_paths=None,
    records=None,
    dialog_title="选择导出位置",
    source_description="当前输入数据",
):
    """解析“在原目录导出当前结果”的目标目录。

    页面优先采用当前读取 Excel 的父目录，其次采用记录 ``source_path`` 的父目录。
    唯一来源目录可直接用于导出；多来源目录交由用户明确选择。
    """

    imported_parents = distinct_parent_directories(imported_paths or [])
    candidate_parents = imported_parents or record_parent_directories(records or [])
    if len(candidate_parents) == 1:
        return candidate_parents[0]
    if not candidate_parents:
        start = Path.cwd()
    else:
        start = candidate_parents[0]
        QMessageBox.information(
            parent_widget,
            "请选择导出位置",
            f"{source_description}来自多个文件夹。\n"
            "请选择本次结果的导出位置。",
        )
    folder = get_existing_directory(
        parent_widget, dialog_title, str(start)
    )
    return Path(folder) if folder else None


class ImageExportSizeWidget(QWidget):
    """统一管理导出图片的默认尺寸与自定义宽高。"""

    def __init__(self, default_width=8.2, default_height=5.2, parent=None):
        super().__init__(parent)
        self.default_width = float(default_width)
        self.default_height = float(default_height)
        self.use_default_check = QCheckBox("使用现有默认图片尺寸")
        self.use_default_check.setChecked(True)
        self.use_default_check.setToolTip(
            "勾选时使用各类图片的默认宽高；取消后可统一设置本次导出图片的宽度和高度。"
        )
        self.width_spin = NoWheelDoubleSpinBox()
        self.height_spin = NoWheelDoubleSpinBox()
        for spin in (self.width_spin, self.height_spin):
            spin.setRange(2.0, 30.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.2)
            spin.setSuffix(" in")
        self.width_spin.setValue(self.default_width)
        self.height_spin.setValue(self.default_height)
        self.width_spin.setToolTip("设置导出图片宽度；与高度共同决定图片长宽比。")
        self.height_spin.setToolTip("设置导出图片高度；与宽度共同决定图片长宽比。")
        self.ratio_label = QLabel()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.use_default_check)
        dimensions_row = QHBoxLayout()
        dimensions_row.addWidget(QLabel("宽度："))
        dimensions_row.addWidget(self.width_spin)
        dimensions_row.addSpacing(12)
        dimensions_row.addWidget(QLabel("高度："))
        dimensions_row.addWidget(self.height_spin)
        dimensions_row.addStretch(1)
        layout.addLayout(dimensions_row)
        ratio_row = QHBoxLayout()
        ratio_row.addWidget(QLabel("宽高比："))
        ratio_row.addWidget(self.ratio_label)
        ratio_row.addStretch(1)
        layout.addLayout(ratio_row)

        self.use_default_check.toggled.connect(self._update_state)
        self.width_spin.valueChanged.connect(self._update_ratio)
        self.height_spin.valueChanged.connect(self._update_ratio)
        self._update_state()

    def _update_state(self):
        custom = not self.use_default_check.isChecked()
        self.width_spin.setEnabled(custom)
        self.height_spin.setEnabled(custom)
        self._update_ratio()

    def _update_ratio(self, *_args):
        width = float(self.width_spin.value())
        height = max(float(self.height_spin.value()), 1e-12)
        ratio = width / height
        if self.use_default_check.isChecked():
            self.ratio_label.setText("保持当前各图片默认值")
        else:
            self.ratio_label.setText(f"{ratio:.3f} : 1")

    def value(self):
        if self.use_default_check.isChecked():
            return None
        return (float(self.width_spin.value()), float(self.height_spin.value()))



def confirm_clear_loaded_data(parent_widget, has_data, target_name="本页数据和未导出结果"):
    """在清空已有数据前取得用户确认。"""

    if not bool(has_data):
        return True
    workflow = getattr(getattr(parent_widget, "session", None), "project_processing", None)
    if workflow is not None:
        scope = ("当前光谱处理工作区及后续步骤状态" if parent_widget is workflow.tab.import_page
                 else f"{target_name}，并重置受影响的下游工作区状态")
        return ask_yes_no(parent_widget, "确认清空", f"清空将重置{scope}，未保存的工作可能丢失。\n"
                          "项目中的原始光谱、已保存的历史处理结果及来源关系将继续保留。是否继续？")
    return ask_yes_no(
        parent_widget,
        "确认清空",
        f"清空会丢弃{target_name}，且无法从程序内撤销。\n是否继续？",
    )

def confirm_replace_loaded_data(parent_widget, records, imported_paths, target_name="当前分析结果"):
    """页面已有手动载入数据时，切换数据来源前进行确认。"""

    if not records:
        return True
    if imported_paths:
        return ask_yes_no(
            parent_widget,
            "确认更换数据来源",
            f"本页已经读取了 Excel 数据。继续载入{target_name}会清空本页当前数据和选择状态。\n"
            "是否继续？",
        )
    return True


def confirm_switch_to_excel_mode(parent_widget, records, imported_paths):
    """从“当前分析结果”切换到手动 Excel 数据源时进行确认。

    返回 (是否继续, 是否在成功读取后替换现有记录)。多个 Excel 之间仍允许追加，
    确认后建立独立的手动 Excel 数据分支，与内存中的上游结果保持分离。
    """

    if not records or imported_paths:
        return True, False
    confirmed = ask_yes_no(
        parent_widget,
        "确认切换数据来源",
        "本页当前使用的是上游‘当前分析结果’。读取 Excel 将切换到手动 Excel 数据源，"
        "成功读取后会替换本页现有记录和选择状态。\n是否继续？",
    )
    return confirmed, confirmed


def filter_new_import_paths(paths, existing_paths):
    """过滤同一页面已经读取过的 Excel，使每个输入文件只追加一次。"""

    existing = set()
    for value in existing_paths or []:
        try:
            existing.add(str(Path(value).resolve()).casefold())
        except Exception:
            existing.add(str(Path(value)).casefold())
    new_paths, duplicates = [], []
    for value in paths or []:
        path = Path(value)
        try:
            key = str(path.resolve()).casefold()
        except Exception:
            key = str(path).casefold()
        if key in existing:
            duplicates.append(path)
            continue
        existing.add(key)
        new_paths.append(path)
    return new_paths, duplicates


def set_uniform_button_width(*buttons, width=None):
    """让同组按钮等宽，并确保完整文字及样式内边距均有足够空间。

    默认宽度按控件实际 sizeHint 和文字宽度计算；显式 width 只作为最小
    宽度，不允许它把较长的按钮文字裁切。
    """
    valid_buttons = [button for button in buttons if button is not None]
    if not valid_buttons:
        return

    required_widths = []
    for button in valid_buttons:
        button.ensurePolished()
        margins = button.contentsMargins()
        text_width = button.fontMetrics().horizontalAdvance(button.text())
        text_width += margins.left() + margins.right() + 40
        required_widths.append(max(button.sizeHint().width() + 8, text_width))

    target_width = max(required_widths)
    if width is not None:
        target_width = max(target_width, int(width))

    for button in valid_buttons:
        button.setFixedWidth(target_width)


def create_or_separator(text="OR", parent=None):
    """Create the shared, visually prominent separator for alternative actions."""
    label = QLabel(str(text), parent)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setFixedSize(38, 28)
    label.setStyleSheet(
        "font-size:9.5pt;font-weight:bold;color:#1b5e20;"
        "background-color:#e8f5e9;border:1px solid #81c784;"
        "border-radius:10px;padding:2px 6px;"
    )
    return label


class PlotRangeWidget(QWidget):
    """管理导出图的横坐标类型、显示方向及可选的横纵坐标范围。"""

    range_changed = Signal()

    def __init__(self, parent=None, *, include_y_range=False):
        super().__init__(parent)
        self._axis_syncing = False
        self._last_unit_index = 0
        self.include_y_range = bool(include_y_range)

        self.unit_combo = NoWheelComboBox()
        self.unit_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.unit_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.unit_combo.setToolTip(
            "选择导出图使用红外波数或 SFG 波长作为横坐标。"
        )
        self.high_on_left_check = QCheckBox("高波数显示在左侧")
        self.high_on_left_check.setToolTip(
            "红外波数模式下可选择高波数显示在左侧。该选项只调整图像方向。"
        )

        self.full_range_check = QCheckBox("使用文件完整横坐标范围")
        self.full_range_check.setChecked(True)
        self.full_range_check.setToolTip(
            "勾选时使用文件的完整横坐标范围；取消勾选后可填写 X 下限和 X 上限。"
        )

        self.lower_spin = NoWheelDoubleSpinBox()
        self.upper_spin = NoWheelDoubleSpinBox()
        for spin in (self.lower_spin, self.upper_spin):
            spin.setRange(-1000000.0, 1000000.0)
            spin.setDecimals(2)
            spin.setSingleStep(10.0)
            spin.setFixedWidth(145)
        self.lower_spin.setValue(800.0)
        self.upper_spin.setValue(1800.0)
        if self.include_y_range:
            # 坐标范围只控制绘图视窗，不需要以六位小数显示。
            self.lower_spin.setDecimals(2)
            self.upper_spin.setDecimals(2)
        self.lower_spin.setToolTip("取消“使用文件完整横坐标范围”后，可设置正式导出图的 X 下限。")
        self.upper_spin.setToolTip("取消“使用文件完整横坐标范围”后，可设置正式导出图的 X 上限。")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        axis_row = QHBoxLayout()
        axis_row.addWidget(QLabel("横坐标类型："))
        axis_row.addWidget(self.unit_combo)
        axis_row.addSpacing(12)
        axis_row.addWidget(self.high_on_left_check)
        axis_row.addStretch(1)
        layout.addLayout(axis_row)
        layout.addWidget(self.full_range_check)
        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("X 下限："))
        range_row.addWidget(self.lower_spin)
        range_row.addSpacing(12)
        range_row.addWidget(QLabel("X 上限："))
        range_row.addWidget(self.upper_spin)
        range_row.addStretch(1)
        layout.addLayout(range_row)

        self.y_lower_spin = None
        self.y_upper_spin = None
        if self.include_y_range:
            self.y_lower_spin = NoWheelDoubleSpinBox()
            self.y_upper_spin = NoWheelDoubleSpinBox()
            for spin in (self.y_lower_spin, self.y_upper_spin):
                spin.setRange(-1.0e100, 1.0e100)
                spin.setDecimals(3)
                spin.setSingleStep(0.1)
                spin.setFixedWidth(145)
            self.y_lower_spin.setValue(0.0)
            self.y_upper_spin.setValue(1.0)
            self.y_lower_spin.setToolTip("设置正式导出图的 Y 轴下限；只影响图像显示，不改变光谱数据。")
            self.y_upper_spin.setToolTip("设置正式导出图的 Y 轴上限；只影响图像显示，不改变光谱数据。")
            y_range_row = QHBoxLayout()
            y_range_row.addWidget(QLabel("Y 下限："))
            y_range_row.addWidget(self.y_lower_spin)
            y_range_row.addSpacing(12)
            y_range_row.addWidget(QLabel("Y 上限："))
            y_range_row.addWidget(self.y_upper_spin)
            y_range_row.addStretch(1)
            layout.addLayout(y_range_row)

        self._last_unit_index = self.unit_combo.currentIndex()
        self.full_range_check.toggled.connect(self._update_state)
        self.lower_spin.valueChanged.connect(self.range_changed)
        self.upper_spin.valueChanged.connect(self.range_changed)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.high_on_left_check.toggled.connect(self.range_changed)
        if self.include_y_range:
            self.y_lower_spin.valueChanged.connect(self.range_changed)
            self.y_upper_spin.valueChanged.connect(self.range_changed)
        self._update_state()
        self._update_axis_state()

    def _update_state(self):
        """根据完整范围选项更新手动范围输入状态。"""
        manual = not self.full_range_check.isChecked()
        self.lower_spin.setEnabled(manual)
        self.upper_spin.setEnabled(manual)
        self.range_changed.emit()

    def _update_axis_state(self):
        unit = str(self.unit_combo.currentData() or "ir_wavenumber_cm")
        self.high_on_left_check.setEnabled(unit == "ir_wavenumber_cm")

    def _on_unit_changed(self, index):
        old_index = int(self._last_unit_index)
        new_index = int(index)
        if old_index == new_index:
            self._update_axis_state()
            self.range_changed.emit()
            return

        # 由页面同步显示设置时直接更新；用户手动切换导出横坐标时进行确认。
        if not self._axis_syncing:
            old_text = self.unit_combo.itemText(old_index) if old_index >= 0 else "原横坐标"
            new_text = self.unit_combo.itemText(new_index) if new_index >= 0 else "新横坐标"
            if not ask_yes_no(
                self,
                "确认更改横坐标类型",
                f"正式导出图的横坐标类型将由“{old_text}”切换为“{new_text}”。\n"
                "这一设置与“使用文件完整横坐标范围”是否勾选无关。\n"
                "是否继续？",
            ):
                self._axis_syncing = True
                try:
                    self.unit_combo.setCurrentIndex(old_index)
                finally:
                    self._axis_syncing = False
                self._update_axis_state()
                return

        self._last_unit_index = new_index
        self._update_axis_state()
        self.range_changed.emit()

    def set_axis_display(self, unit, high_left=False):
        """同步预览使用的横坐标类型和显示方向。"""
        unit = str(unit or "ir_wavenumber_cm")
        index = self.unit_combo.findData(unit)
        self._axis_syncing = True
        try:
            if index >= 0:
                self.unit_combo.setCurrentIndex(index)
                self._last_unit_index = index
            self.high_on_left_check.setChecked(
                unit == "ir_wavenumber_cm" and bool(high_left)
            )
        finally:
            self._axis_syncing = False
        self._update_axis_state()
        self.range_changed.emit()

    def values(self):
        unit = str(self.unit_combo.currentData() or "ir_wavenumber_cm")
        high_left = bool(self.high_on_left_check.isChecked()) if unit == "ir_wavenumber_cm" else False
        if self.full_range_check.isChecked():
            return None, None, unit, high_left
        return (
            float(self.lower_spin.value()),
            float(self.upper_spin.value()),
            unit,
            high_left,
        )

    def y_values(self):
        """返回导出图纵坐标范围；未启用纵坐标设置时返回 None。"""
        if not self.include_y_range:
            return None
        return float(self.y_lower_spin.value()), float(self.y_upper_spin.value())


class SpectrumPreviewToolbar(SvgPreferredNavigationToolbar):
    """统一光谱预览工具栏；移除可修改曲线颜色的 Customize 功能。"""

    def __init__(self, canvas, parent, reset_callback):
        self._reset_callback = reset_callback
        super().__init__(canvas, parent)
        action = self._actions.pop("edit_parameters", None)
        if action is not None:
            self.removeAction(action)

    def home(self, *args):
        if callable(self._reset_callback):
            self._reset_callback()
            return
        super().home(*args)


class SpectrumPreviewWidget(QWidget):
    """跨处理阶段复用的光谱预览组件。

    组件只绘制调用方提供的完整 x/y 数组，并通过 Matplotlib 坐标轴设置
    显示范围。坐标范围绝不用于切片、筛选或改写输入数组。
    """

    axis_display_changed = Signal(str, bool)
    ranges_changed = Signal(float, float, float, float)

    def __init__(self, parent=None, *, default_aspect_ratio=10.0 / 4.4):
        super().__init__(parent)
        configure_matplotlib_chinese()
        self._theme = False
        self._data_key = None
        self._full_ranges = None
        self._setting_controls = False
        self._applying_axis_limits = False
        self._bound_plot_range = None
        self._bound_refresh_callback = None
        self._syncing_bound_range = False
        self._scroll_area = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        axis_row = QHBoxLayout()
        axis_row.addWidget(QLabel("预览横坐标："))
        self.axis_combo = NoWheelComboBox()
        self.axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.axis_combo.setToolTip("选择预览横坐标；该选择会同步到当前页面的导出设置。")
        axis_row.addWidget(self.axis_combo)
        self.high_left_check = QCheckBox("高波数在左侧")
        self.high_left_check.setToolTip("仅在红外波数横坐标下生效；只改变显示方向。")
        axis_row.addWidget(self.high_left_check)
        self.reset_range_button = QPushButton("恢复当前谱完整范围")
        self.reset_range_button.setToolTip("将预览 X/Y 范围恢复为当前预览数据的完整有限值范围。")
        axis_row.addWidget(self.reset_range_button)
        aspect_row = QHBoxLayout()
        aspect_row.addWidget(QLabel("绘图宽高比："))
        self.aspect_spin = NoWheelDoubleSpinBox()
        self.aspect_spin.setRange(0.7, 4.0)
        self.aspect_spin.setDecimals(3)
        self.aspect_spin.setSingleStep(0.1)
        self.aspect_spin.setValue(float(default_aspect_ratio))
        self.aspect_spin.setToolTip(
            "调整实时预览画布的宽/高比例；只改变预览布局，不影响数据和导出图尺寸。"
        )
        aspect_row.addWidget(self.aspect_spin)
        aspect_row.addStretch(1)
        self._preview_axis_row = theme.ResponsiveRows(axis_row, aspect_row, wrap=False, spacing=12)
        layout.addWidget(self._preview_axis_row)

        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("X 下限："))
        self.x_lower_spin = self._make_range_spin(800.0, decimals=2, width=145)
        range_row.addWidget(self.x_lower_spin)
        range_row.addWidget(QLabel("X 上限："))
        self.x_upper_spin = self._make_range_spin(1800.0, decimals=2, width=145)
        range_row.addWidget(self.x_upper_spin)
        y_range_row = QHBoxLayout()
        y_range_row.addWidget(QLabel("Y 下限："))
        self.y_lower_spin = self._make_range_spin(0.0, decimals=3, width=145, single_step=0.1)
        y_range_row.addWidget(self.y_lower_spin)
        y_range_row.addWidget(QLabel("Y 上限："))
        self.y_upper_spin = self._make_range_spin(1.0, decimals=3, width=145, single_step=0.1)
        y_range_row.addWidget(self.y_upper_spin)
        y_range_row.addStretch(1)
        self._preview_range_row = theme.ResponsiveRows(range_row, y_range_row, wrap=False, spacing=12)
        layout.addWidget(self._preview_range_row)

        self.status_label = QLabel("载入数据后可实时预览。")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:6px;}"
        )
        layout.addWidget(self.status_label)

        self.figure = Figure(figsize=(10, 4.4), dpi=100)
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.canvas.setAutoFillBackground(True)
        self.toolbar = SpectrumPreviewToolbar(self.canvas, self, self.reset_ranges)
        self.toolbar.setToolTip("使用放大、平移和复位工具观察光谱局部细节；曲线颜色采用程序统一配色。")
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        self.axis_combo.currentIndexChanged.connect(self._on_axis_display_changed)
        self.high_left_check.toggled.connect(self._on_axis_display_changed)
        for spin in (self.x_lower_spin, self.x_upper_spin, self.y_lower_spin, self.y_upper_spin):
            spin.valueChanged.connect(self._on_ranges_changed)
        self.reset_range_button.clicked.connect(self.reset_ranges)
        self.aspect_spin.valueChanged.connect(self.update_canvas_size)
        self.update_canvas_size()

    @staticmethod
    def _make_range_spin(value, *, decimals=2, width=145, single_step=10.0):
        spin = NoWheelDoubleSpinBox()
        spin.setRange(-1.0e100, 1.0e100)
        spin.setDecimals(int(decimals))
        spin.setSingleStep(float(single_step))
        spin.setFixedWidth(int(width))
        spin.setValue(float(value))
        return spin

    def set_scroll_area(self, scroll_area):
        self._scroll_area = scroll_area
        QTimer.singleShot(0, self, self.update_canvas_size)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self, self.update_canvas_size)

    def update_canvas_size(self, *_args):
        viewport_width = 0
        if self._scroll_area is not None:
            try:
                viewport_width = int(self._scroll_area.viewport().width())
            except Exception:
                viewport_width = 0
        minimum_width = 420 if self._theme else 560
        available_width = max(
            minimum_width,
            viewport_width - 70 if viewport_width > 0 else int(self.width()) - 40,
        )
        canvas_width = min(1000, available_width)
        ratio = max(0.7, float(self.aspect_spin.value()))
        canvas_height = max(180, min(1000, int(round(canvas_width / ratio))))
        self.canvas.setFixedSize(canvas_width, canvas_height)
        self.canvas.updateGeometry()
        QTimer.singleShot(0, self, self._sync_figure_size)

    def _sync_figure_size(self):
        width = max(1, int(self.canvas.width()))
        height = max(1, int(self.canvas.height()))
        dpi = float(self.figure.get_dpi() or 100.0)
        # Qt reports logical pixels. The Matplotlib renderer uses physical
        # pixels once the canvas belongs to a scaled screen.
        pixel_ratio = self.canvas.device_pixel_ratio if self._theme else 1
        target = (width * pixel_ratio / dpi, height * pixel_ratio / dpi)
        current = tuple(float(value) for value in self.figure.get_size_inches())
        if abs(current[0] - target[0]) > 1e-6 or abs(current[1] - target[1]) > 1e-6:
            self.figure.set_size_inches(*target, forward=False)
        self.canvas.draw_idle()

    def axis_display(self):
        unit = str(self.axis_combo.currentData() or "ir_wavenumber_cm")
        return unit, bool(unit == "ir_wavenumber_cm" and self.high_left_check.isChecked())

    def set_axis_display(self, unit, high_left=False):
        unit = str(unit or "ir_wavenumber_cm")
        self._setting_controls = True
        try:
            index = self.axis_combo.findData(unit)
            if index >= 0:
                self.axis_combo.setCurrentIndex(index)
            self.high_left_check.setChecked(
                unit == "ir_wavenumber_cm" and bool(high_left)
            )
        finally:
            self._setting_controls = False
        self._update_axis_control_state()

    def _update_axis_control_state(self):
        self.high_left_check.setEnabled(
            str(self.axis_combo.currentData() or "ir_wavenumber_cm") == "ir_wavenumber_cm"
        )

    def set_ranges(self, x_lower, x_upper, y_lower, y_upper):
        self._setting_controls = True
        try:
            self.x_lower_spin.setValue(float(x_lower))
            self.x_upper_spin.setValue(float(x_upper))
            self.y_lower_spin.setValue(float(y_lower))
            self.y_upper_spin.setValue(float(y_upper))
        finally:
            self._setting_controls = False
        self._apply_axis_limits()

    def ranges(self):
        return (
            float(self.x_lower_spin.value()),
            float(self.x_upper_spin.value()),
            float(self.y_lower_spin.value()),
            float(self.y_upper_spin.value()),
        )

    @staticmethod
    def _finite_range(values, margin_fraction=0.03):
        array = np.asarray(values, dtype=float)
        finite = array[np.isfinite(array)]
        if finite.size == 0:
            return 0.0, 1.0
        lower = float(np.min(finite))
        upper = float(np.max(finite))
        span = upper - lower
        margin = max(abs(upper) * 0.02, 1.0) if span <= 0 else span * margin_fraction
        return lower - margin, upper + margin

    def _apply_axis_limits(self):
        if not self.figure.axes:
            return
        x_lower, x_upper, y_lower, y_upper = self.ranges()
        if x_lower >= x_upper or y_lower >= y_upper:
            self.status_label.setText("预览范围无效：请保证 X/Y 下限分别小于上限。")
            return
        axis = self.figure.axes[0]
        _unit, high_left = self.axis_display()
        self._applying_axis_limits = True
        try:
            axis.set_xlim(x_upper, x_lower) if high_left else axis.set_xlim(x_lower, x_upper)
            axis.set_ylim(y_lower, y_upper)
        finally:
            self._applying_axis_limits = False
        self.canvas.draw_idle()

    def _on_axes_limits_changed(self, axis):
        """将工具栏缩放/平移得到的坐标范围同步回输入框和导出设置。"""
        if self._setting_controls or self._applying_axis_limits:
            return
        x_lower, x_upper = sorted(float(value) for value in axis.get_xlim())
        y_lower, y_upper = sorted(float(value) for value in axis.get_ylim())
        if x_lower >= x_upper or y_lower >= y_upper:
            return
        self._setting_controls = True
        try:
            self.x_lower_spin.setValue(x_lower)
            self.x_upper_spin.setValue(x_upper)
            self.y_lower_spin.setValue(y_lower)
            self.y_upper_spin.setValue(y_upper)
        finally:
            self._setting_controls = False
        self.ranges_changed.emit(*self.ranges())

    def _on_ranges_changed(self, *_args):
        if self._setting_controls:
            return
        self._apply_axis_limits()
        self.ranges_changed.emit(*self.ranges())

    def _on_axis_display_changed(self, *_args):
        if self._setting_controls:
            return
        self._update_axis_control_state()
        unit, high_left = self.axis_display()
        self.axis_display_changed.emit(unit, high_left)

    def reset_ranges(self, *_args):
        if self._full_ranges is None:
            return
        self.set_ranges(*self._full_ranges)
        self.ranges_changed.emit(*self.ranges())

    def clear(self, message="载入数据后可实时预览。"):
        self._data_key = None
        self._full_ranges = None
        self.figure.clear()
        self.status_label.setText(str(message))
        self.toolbar.update()
        self.canvas.draw_idle()

    def apply_theme(self):
        self._theme = True
        self._preview_axis_row.enable_wrapping()
        self._preview_range_row.enable_wrapping()
        self.update_canvas_size()
        self.status_label.setStyleSheet("")
        theme.set_status(self.status_label, "info")
        self.figure.set_facecolor(theme.color("surface"))

    def set_plot_data(
        self,
        x,
        series,
        *,
        xlabel="IR Wavenumber / cm$^{-1}$",
        ylabel="Intensity",
        status="",
        data_key=None,
        force_reset_range=False,
        draw_annotations=None,
    ):
        """绘制完整数组；x/y 范围只设置 Axes limits，不筛选任何数据点。"""
        x_values = np.asarray(x, dtype=float).reshape(-1)
        prepared_series = []
        y_arrays = []
        for item in series or []:
            if not isinstance(item, dict) or "y" not in item:
                continue
            y_values = np.asarray(item["y"], dtype=float).reshape(-1)
            if y_values.shape != x_values.shape:
                raise ValueError("预览曲线的 X/Y 数据点数量不一致。")
            prepared = dict(item)
            prepared["y"] = y_values
            prepared_series.append(prepared)
            y_arrays.append(y_values)

        if not prepared_series or x_values.size == 0:
            self.clear("当前光谱没有可用于预览的数据。")
            return

        if force_reset_range or data_key != self._data_key or self._full_ranges is None:
            # Matplotlib 默认自动缩放留出约 5% 边距；统一采用相同边距，
            # 使“完整范围”预览与不限制 X 轴的正式导出保持一致。
            x_lower, x_upper = self._finite_range(x_values, 0.05)
            finite_y = [values[np.isfinite(values)] for values in y_arrays]
            finite_y = [values for values in finite_y if values.size]
            y_lower, y_upper = self._finite_range(
                np.concatenate(finite_y) if finite_y else np.asarray([], dtype=float),
                0.05,
            )
            self._full_ranges = (x_lower, x_upper, y_lower, y_upper)
            self.set_ranges(*self._full_ranges)
            self._data_key = data_key

        self.figure.clear()
        axis = self.figure.add_subplot(111)
        for item in prepared_series:
            plot_kwargs = {
                key: value for key, value in item.items()
                if key not in {"y"}
            }
            axis.plot(x_values, item["y"], **plot_kwargs)
        if draw_annotations is not None:
            draw_annotations(axis)
        axis.set_xlabel(str(xlabel))
        axis.set_ylabel(str(ylabel))
        if self._theme:
            axis_color = theme.color("plot_axis")
            axis.set_facecolor(theme.color("surface"))
            axis.tick_params(colors=axis_color)
            axis.xaxis.label.set_color(axis_color)
            axis.yaxis.label.set_color(axis_color)
            for spine in axis.spines.values():
                spine.set_color(theme.color("control_border"))
            axis.grid(True, color=theme.color("plot_grid"), linewidth=0.75)
        else:
            axis.grid(True, alpha=0.22)
        if any(item.get("label") for item in prepared_series):
            axis.legend(loc="best")
        self._apply_axis_limits()
        axis.callbacks.connect("xlim_changed", self._on_axes_limits_changed)
        axis.callbacks.connect("ylim_changed", self._on_axes_limits_changed)
        self.figure.set_layout_engine("tight")
        self.toolbar.update()
        self.canvas.draw_idle()
        self.status_label.setText(str(status or "实时预览。"))
        if self._bound_plot_range is not None:
            self._sync_bound_output_from_preview()

    def bind_plot_range(self, plot_range, refresh_callback=None):
        """建立预览与本页导出坐标设置的双向同步。"""
        if self._bound_plot_range is not None:
            try:
                self._bound_plot_range.range_changed.disconnect(self._sync_preview_from_output)
                self._bound_plot_range.full_range_check.toggled.disconnect(self._sync_preview_from_output)
            except (RuntimeError, TypeError):
                pass
        self._bound_plot_range = plot_range
        self._bound_refresh_callback = refresh_callback
        self.axis_display_changed.connect(self._sync_output_axis_from_preview)
        self.ranges_changed.connect(self._sync_output_ranges_from_preview)
        plot_range.range_changed.connect(self._sync_preview_from_output)
        plot_range.full_range_check.toggled.connect(self._sync_preview_from_output)
        self._sync_preview_from_output()

    def _sync_output_axis_from_preview(self, unit, high_left):
        if self._bound_plot_range is None:
            return
        self._syncing_bound_range = True
        try:
            self._bound_plot_range.set_axis_display(unit, high_left)
        finally:
            self._syncing_bound_range = False
        if callable(self._bound_refresh_callback):
            self._bound_refresh_callback()

    def _sync_output_ranges_from_preview(self, x_lower, x_upper, y_lower, y_upper):
        plot_range = self._bound_plot_range
        if plot_range is None or self._syncing_bound_range:
            return
        self._syncing_bound_range = True
        try:
            current_x = (float(plot_range.lower_spin.value()), float(plot_range.upper_spin.value()))
            if plot_range.full_range_check.isChecked() and (
                abs(current_x[0] - x_lower) > 1e-9 or abs(current_x[1] - x_upper) > 1e-9
            ):
                plot_range.full_range_check.setChecked(False)
            plot_range.lower_spin.setValue(float(x_lower))
            plot_range.upper_spin.setValue(float(x_upper))
            if plot_range.include_y_range:
                plot_range.y_lower_spin.setValue(float(y_lower))
                plot_range.y_upper_spin.setValue(float(y_upper))
        finally:
            self._syncing_bound_range = False

    def _sync_bound_output_from_preview(self):
        plot_range = self._bound_plot_range
        if plot_range is None:
            return
        self._syncing_bound_range = True
        try:
            unit, high_left = self.axis_display()
            plot_range.set_axis_display(unit, high_left)
            x_lower, x_upper, y_lower, y_upper = self.ranges()
            plot_range.lower_spin.setValue(x_lower)
            plot_range.upper_spin.setValue(x_upper)
            if plot_range.include_y_range:
                plot_range.y_lower_spin.setValue(y_lower)
                plot_range.y_upper_spin.setValue(y_upper)
        finally:
            self._syncing_bound_range = False

    def _sync_preview_from_output(self, *_args):
        if self._syncing_bound_range or self._bound_plot_range is None:
            return
        plot_range = self._bound_plot_range
        old_unit, _old_high_left = self.axis_display()
        lower, upper, unit, high_left = plot_range.values()
        axis_changed = str(unit or "ir_wavenumber_cm") != old_unit
        self._syncing_bound_range = True
        try:
            self.set_axis_display(unit, high_left)
            if axis_changed:
                # 单位改变后旧数值不再具有相同物理含义；刷新后按新坐标自动确定完整范围。
                pass
            elif plot_range.full_range_check.isChecked():
                if self._full_ranges is not None:
                    self.set_ranges(
                        self._full_ranges[0], self._full_ranges[1],
                        float(plot_range.y_lower_spin.value()) if plot_range.include_y_range else self._full_ranges[2],
                        float(plot_range.y_upper_spin.value()) if plot_range.include_y_range else self._full_ranges[3],
                    )
            elif lower is not None:
                y_lower, y_upper = self.ranges()[2:]
                if plot_range.include_y_range:
                    y_lower, y_upper = plot_range.y_values()
                self.set_ranges(float(lower), float(upper), y_lower, y_upper)
            if plot_range.include_y_range:
                y_lower, y_upper = plot_range.y_values()
                if y_lower < y_upper:
                    x_lower, x_upper = self.ranges()[:2]
                    self.set_ranges(x_lower, x_upper, y_lower, y_upper)
        finally:
            self._syncing_bound_range = False
        if axis_changed and callable(self._bound_refresh_callback):
            self._bound_refresh_callback()



class ExperimentTypeQuickSelector(QWidget):
    """按实验类型编号快速建立一组数据选择。"""

    selection_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._buttons = {}
        self._filter_active = False
        self._updating = False

        self.title_label = QLabel("按实验类型快速选择：")
        self.hint_label = QLabel(
            "首次点击某个实验类型时只选择该类型；继续点击其他类型可组合选择。"
        )
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color:#555555;")

        self.button_container = QWidget()
        self.button_layout = QGridLayout(self.button_container)
        self.button_layout.setContentsMargins(0, 0, 0, 0)
        self.button_layout.setHorizontalSpacing(6)
        self.button_layout.setVerticalSpacing(4)
        self.button_layout.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        self.unrecognized_label = QLabel("")
        self.unrecognized_label.setStyleSheet("color:#777777;")
        self.unrecognized_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        heading_row = QHBoxLayout()
        heading_row.addWidget(self.title_label)
        heading_row.addWidget(self.hint_label, 1)
        layout.addLayout(heading_row)
        layout.addWidget(self.button_container)
        layout.addWidget(self.unrecognized_label)
        self.setVisible(False)

    def _clear_buttons(self):
        while self.button_layout.count():
            item = self.button_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._buttons = {}

    def set_records(self, records):
        """根据当前记录生成可用的实验类型按钮。"""

        self._clear_buttons()
        labels = {}
        unrecognized = 0
        usable_records = [
            record for record in (records or [])
            if bool(getattr(record, "is_valid", True))
        ]
        for record in usable_records:
            number = record_experiment_type_number(record)
            if number is None:
                unrecognized += 1
            else:
                key=experiment_selection_key(record)
                identity=verified_experiment(record)
                labels[key]=(int(number), identity.name if identity else "")
        unique_types=sorted(labels,key=lambda k:(labels[k],str(k)))
        self._filter_active = False

        for position, number in enumerate(unique_types):
            n,name=labels[number]
            button = QPushButton(f"实验类型{n:02d}"+(f" · {name}" if name else ""))
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            text_width = button.fontMetrics().horizontalAdvance(button.text())
            button.setFixedWidth(max(96, text_width + 28))
            button.setToolTip(
                f"快速选择实验类型 {n:02d}。首次点击会只保留该类型；"
                "随后可继续点击其他实验类型组成组合。"
            )
            button.toggled.connect(
                lambda checked, current=number: self._on_type_toggled(current, checked)
            )
            row, column = divmod(position, 6)
            self.button_layout.addWidget(button, row, column)
            self._buttons[number] = button

        if unrecognized and unique_types:
            self.unrecognized_label.setText(
                f"另有 {unrecognized} 张可用数据未识别到实验类型编号，可在数据列表中单独勾选。"
            )
        elif unrecognized:
            self.unrecognized_label.setText(
                "当前可用数据未识别到实验类型编号，可继续在数据列表中逐项勾选。"
            )
        else:
            self.unrecognized_label.clear()
        self.button_container.setVisible(bool(unique_types))
        self.hint_label.setVisible(bool(unique_types))
        self.setVisible(bool(usable_records))

    def reset_filter(self):
        """清除快速选择按钮状态，不改变当前数据勾选结果。"""

        self._updating = True
        try:
            for button in self._buttons.values():
                button.setChecked(False)
        finally:
            self._updating = False
        self._filter_active = False

    def _on_type_toggled(self, type_number, _checked):
        if self._updating:
            return
        if not self._filter_active:
            self._updating = True
            try:
                for number, button in self._buttons.items():
                    button.setChecked(number == type_number)
            finally:
                self._updating = False
            self._filter_active = True
        selected = {
            number for number, button in self._buttons.items() if button.isChecked()
        }
        self.selection_requested.emit(selected)


class RecordListWidget(QTableWidget):
    """Shared source table. Each checkbox retains its actual SpectrumRecord."""

    def __init__(self, parent=None):
        super().__init__(0, 5, parent)
        self.setHorizontalHeaderLabels(["使用", "名称", "实验类型", "处理阶段", "状态"])
        configure_scrollable_table(self, {0: 58, 1: 300, 2: 150, 3: 190, 4: 90}, no_elide_columns=(1,))
        self._input_order = {}
        self._sort_column = None
        self._sort_ascending = True
        self.horizontalHeader().setSectionsClickable(True)
        self.horizontalHeader().sectionClicked.connect(self._sort_source_rows)

    def _sort_source_rows(self, column):
        if column == 0:
            return
        self._sort_ascending = not self._sort_ascending if self._sort_column == column else True
        self._sort_column = column
        order = Qt.SortOrder.AscendingOrder if self._sort_ascending else Qt.SortOrder.DescendingOrder
        self.sortItems(column, order)
        self.horizontalHeader().setSortIndicator(column, order)

    def clear(self):
        self.setRowCount(0)
        self._input_order = {}

    def set_records(self, records, checkable=False):
        from application.project_catalog import category_label
        from gui.widgets.action_icons import icon
        records = list(records)
        self._input_order = {id(record): index for index, record in enumerate(records)}
        previous = self.blockSignals(True)
        sorting = self.isSortingEnabled()
        self.setSortingEnabled(False)
        try:
            self.setRowCount(len(records))
            for row, record in enumerate(records):
                stage = processing_stage(record)
                category = category_label({"kind": "spectrum" if stage in {"raw", "imported"} else "processing", "stage": stage})
                if stage in {"unknown", "imported_excel", ""}:
                    category = "导入光谱（处理阶段未知）"
                number = record_experiment_type_number(record)
                for column, value in enumerate(("", record.display_name, str((record.metadata or {}).get("experiment_type_name") or number) if number is not None else "未归属", category, "可用" if record.is_valid else "需核查")):
                    item = QTableWidgetItem(value)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, record)
                        if checkable:
                            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                            item.setCheckState(Qt.CheckState.Checked)
                    if column == 1:
                        item.setIcon(icon("file_spe" if stage in {"raw", "imported"} else "processing_result"))
                    self.setItem(row, column, item)
            if self._sort_column is not None:
                order = Qt.SortOrder.AscendingOrder if self._sort_ascending else Qt.SortOrder.DescendingOrder
                self.sortItems(self._sort_column, order)
        finally:
            self.setSortingEnabled(sorting)
            self.blockSignals(previous)

    def selected_records(self):
        return [self.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in sorted({item.row() for item in self.selectedItems()})]

    def checked_records(self):
        records = [self.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in range(self.rowCount())
                   if self.item(row, 0).checkState() == Qt.CheckState.Checked]
        return sorted(records, key=lambda record: self._input_order.get(id(record), len(self._input_order)))

    def set_all_checked(self, checked=True):
        previous = self.blockSignals(True)
        changed = None
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for row in range(self.rowCount()):
                item = self.item(row, 0)
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable and item.checkState() != state:
                    item.setCheckState(state)
                    changed = item
        finally:
            self.blockSignals(previous)
        if changed is not None and not previous:
            self.itemChanged.emit(changed)

    def set_checked_experiment_types(self, type_numbers):
        selected_types = set(type_numbers or ())
        previous = self.blockSignals(True)
        total = 0
        try:
            for row in range(self.rowCount()):
                item = self.item(row, 0)
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    checked = experiment_selection_key(item.data(Qt.ItemDataRole.UserRole)) in selected_types
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                    total += int(checked)
        finally:
            self.blockSignals(previous)
        return total


class MetadataConflictDialogTable(QTableWidget):
    HEADERS = ["文件", "参数", "SPE", "JSON", "Manifest", "文件名", "最终采用", "说明"]

    def __init__(self, parent=None):
        super().__init__(0, len(self.HEADERS), parent)
        configure_scrollable_table(
            self,
            {0: 260, 1: 150, 2: 105, 3: 105, 4: 105, 5: 150, 6: 110, 7: 360},
            no_elide_columns=(0, 5),
        )
        self.setToolTip(
            "灰色细滚动条用于浏览冲突表格的其他行和列；"
            "文件名列保留完整文本；其他较长单元格可通过悬停查看完整内容。"
        )

    def set_records(self, records, *, conflicts_only=True):
        rows = []
        records = list(records)
        conflict_files = 0
        conflict_items = 0
        for record in records:
            start = len(rows)
            count = len(record.conflicts)
            for conflict in record.conflicts:
                rows.append((record, conflict))
            metadata = record.metadata or {}
            has_nir_conflict_row = any(conflict.field == "nir_wavelength_nm" for conflict in record.conflicts)
            if not has_nir_conflict_row and (metadata.get("nir_wavelength_conflict") or any(metadata.get(key) is not None for key in (
                "nir_wavelength_spe_nm", "nir_wavelength_json_nm", "nir_wavelength_manifest_nm", "nir_wavelength_nm"
            ))):
                from processing.spectrum_models import MetadataConflict
                if metadata.get("nir_wavelength_conflict"):
                    status = "Laser Line 来源不一致"
                elif (
                    metadata.get("nir_wavelength_spe_nm") is None
                    and metadata.get("nir_wavelength_source") == "acquisition_setting"
                ):
                    status = "SPE 未记录；使用采集时配置"
                else:
                    status = "Laser Line 来源一致"
                if metadata.get("nir_wavelength_manual_override"):
                    status += "；当前分析已手动覆盖"
                if metadata.get("nir_wavelength_conflict"):
                    count += 1
                if not conflicts_only or metadata.get("nir_wavelength_conflict"):
                    rows.append((record, MetadataConflict(
                    field="nir_wavelength_nm",
                    spe_value=metadata.get("nir_wavelength_spe_nm"),
                    json_value=metadata.get("nir_wavelength_json_nm"),
                    manifest_value=metadata.get("nir_wavelength_manifest_nm"),
                    chosen_value=metadata.get("nir_wavelength_nm"),
                    message=f"{status}；采用来源：{metadata_display_value('nir_wavelength_source', metadata.get('nir_wavelength_source', ''))}"
                )))
            if not conflicts_only and len(rows) == start:
                from processing.spectrum_models import MetadataConflict
                rows.append((record, MetadataConflict(field="", message="无额外检查记录")))
            conflict_files += int(count > 0)
            conflict_items += count
        self.summary = (len(records), conflict_files, conflict_items)
        self.setColumnCount(len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.clearContents()
        self.setRowCount(len(rows) or 1)
        self.clearSpans()
        if not rows:
            self.setSpan(0, 0, 1, self.columnCount())
            self.setItem(0, 0, QTableWidgetItem("未发现元数据冲突" if conflicts_only else "无检查记录"))
        for row, (record, conflict) in enumerate(rows):
            values = [
                record.display_name,
                metadata_display_value("field", conflict.field),
                conflict.spe_value,
                conflict.json_value,
                conflict.manifest_value,
                conflict.filename_value,
                conflict.chosen_value,
                conflict.message,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                item.setToolTip("" if value is None else str(value))
                self.setItem(row, column, item)


def confirm_processing_input_compatibility(parent, records, operation_name):
    """Warn before combining imported/unknown-stage Excel spectra.

    Legacy v1.0.4 workbooks remain readable; the user explicitly confirms when
    processing-stage or normalization provenance is incomplete.
    """
    records = list(records or [])
    unknown = []
    target_times = []
    for record in records:
        metadata = record.metadata or {}
        stage = processing_stage(record)
        if stage in {"", "imported_excel", "unknown"} or stage_rank(stage) < stage_rank("time_normalized"):
            unknown.append(record.display_name)
        value = metadata.get("target_normalization_seconds")
        if stage_rank(stage) >= stage_rank("time_normalized") and value in (None, ""):
            unknown.append(record.display_name)
        try:
            if value not in (None, ""):
                target_times.append(float(value))
        except (TypeError, ValueError):
            unknown.append(record.display_name)
    inconsistent = bool(target_times) and any(
        abs(value - target_times[0]) > max(1e-9, abs(target_times[0]) * 1e-6)
        for value in target_times[1:]
    )
    if not unknown and not inconsistent:
        return True
    details = []
    if unknown:
        details.append(
            f"有 {len(set(unknown))} 张光谱缺少可确认的处理阶段/归一化来源信息（可能来自旧版 Excel 或普通两列 Excel）。"
        )
    if inconsistent:
        details.append("所选光谱的目标时间归一化秒数不一致。")
    details.append(
        "程序无法仅凭光谱曲线判断原始计数是否已经按曝光时间归一化。"
        "如果混合原始计数与归一化结果，可能造成背景扣除或参考归一化结果错误。"
    )
    details.append("请确认所选数据在物理量纲和时间归一化状态上兼容后再继续。")
    answer = QMessageBox.question(
        parent, f"确认{operation_name}输入数据", "\n\n".join(details),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes
