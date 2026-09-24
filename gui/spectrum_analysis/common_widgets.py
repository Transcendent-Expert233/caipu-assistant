# -*- coding: utf-8 -*-

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QLabel,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QFileDialog,
    QSizePolicy,
    QWidget,
)

from gui.widgets.message_boxes import ask_yes_no
from processing.experiment_type import record_experiment_type_number
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
)


STANDARD_SOURCE_BUTTON_WIDTH = 170
EXPORT_BUTTON_STYLE = (
    "QPushButton {background:#2e7d32;color:white;font-size:11.25pt;"
    "font-weight:bold;padding:8px 22px;border-radius:5px;}"
)


STAGE_DISPLAY_NAMES = {
    "imported": "SPE 已载入",
    "imported_excel": "Excel 原始数据",
    "cosmic_cleaned": "宇宙射线去除",
    "cosmic_time_normalized": "时间归一化与帧平均",
    "time_normalized": "时间归一化与帧平均",
    "background_corrected": "背景扣除",
    "smoothed": "光谱平滑",
    "reference_normalized": "参考样品归一化",
}


def stage_display_name(stage):
    value = str(stage or "").strip()
    return STAGE_DISPLAY_NAMES.get(value, value or "未知")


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
    """统一可选处理步骤的跳过按钮文案。"""
    if processed:
        button.setText(f"放弃{step_name}结果并跳过")
        button.setToolTip(f"放弃本次已经生成的{step_name}结果，改用处理前数据进入{next_name}。")
        button.setStyleSheet(
            "QPushButton{background:#ef6c00;color:white;font-weight:bold;padding:7px 12px;}"
        )
    else:
        button.setText("跳过本步骤")
        button.setToolTip(f"不执行{step_name}，直接使用当前输入数据进入{next_name}。")
        button.setStyleSheet("")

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
    """让各分析阶段的导出按钮与第一阶段保持一致的绿色样式。"""

    button.setStyleSheet(EXPORT_BUTTON_STYLE)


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
    folder = QFileDialog.getExistingDirectory(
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

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.use_default_check, 0, 0, 1, 4)
        layout.addWidget(QLabel("宽度："), 1, 0)
        layout.addWidget(self.width_spin, 1, 1)
        layout.addWidget(QLabel("高度："), 1, 2)
        layout.addWidget(self.height_spin, 1, 3)
        layout.addWidget(QLabel("宽高比："), 2, 0)
        layout.addWidget(self.ratio_label, 2, 1, 1, 3)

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


def set_uniform_button_width(*buttons, width=STANDARD_SOURCE_BUTTON_WIDTH):
    """让各分析阶段的数据来源按钮保持一致宽度。"""

    for button in buttons:
        button.setFixedWidth(int(width))


class PlotRangeWidget(QWidget):
    """管理导出图的横坐标类型、显示方向和横坐标范围。"""

    range_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._axis_syncing = False
        self._last_unit_index = 0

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
            spin.setDecimals(3)
            spin.setSingleStep(10.0)
        self.lower_spin.setValue(800.0)
        self.upper_spin.setValue(1800.0)
        self.lower_spin.setToolTip("取消“使用文件完整横坐标范围”后，可设置正式导出图的 X 下限。")
        self.upper_spin.setToolTip("取消“使用文件完整横坐标范围”后，可设置正式导出图的 X 上限。")

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("横坐标类型："), 0, 0)
        layout.addWidget(self.unit_combo, 0, 1)
        layout.addWidget(self.high_on_left_check, 0, 2, 1, 2)
        layout.addWidget(self.full_range_check, 1, 0, 1, 4)
        layout.addWidget(QLabel("X 下限："), 2, 0)
        layout.addWidget(self.lower_spin, 2, 1)
        layout.addWidget(QLabel("X 上限："), 2, 2)
        layout.addWidget(self.upper_spin, 2, 3)
        layout.setColumnStretch(3, 1)

        self._last_unit_index = self.unit_combo.currentIndex()
        self.full_range_check.toggled.connect(self._update_state)
        self.lower_spin.valueChanged.connect(self.range_changed)
        self.upper_spin.valueChanged.connect(self.range_changed)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.high_on_left_check.toggled.connect(self.range_changed)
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

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.title_label, 0, 0)
        layout.addWidget(self.hint_label, 0, 1)
        layout.addWidget(self.button_container, 1, 0, 1, 2)
        layout.addWidget(self.unrecognized_label, 2, 0, 1, 2)
        layout.setColumnStretch(1, 1)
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
        type_numbers = []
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
                type_numbers.append(int(number))
        unique_types = sorted(set(type_numbers))
        self._filter_active = False

        for position, number in enumerate(unique_types):
            button = QPushButton(f"实验类型{number:02d}")
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            text_width = button.fontMetrics().horizontalAdvance(button.text())
            button.setFixedWidth(max(96, text_width + 28))
            button.setToolTip(
                f"快速选择实验类型 {number:02d}。首次点击会只保留该类型；"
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


class RecordListWidget(QListWidget):
    """用 SpectrumRecord 作为 UserRole 数据的选择列表。"""

    def set_records(self, records, checkable=False):
        self.clear()
        for record in records:
            item = QListWidgetItem(record.display_name)
            item.setData(Qt.ItemDataRole.UserRole, record)
            if checkable:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
            self.addItem(item)

    def selected_records(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.selectedItems()]

    def checked_records(self):
        records = []
        for index in range(self.count()):
            item = self.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                records.append(item.data(Qt.ItemDataRole.UserRole))
        return records

    def set_all_checked(self, checked=True):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for index in range(self.count()):
            item = self.item(index)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(state)

    def set_checked_experiment_types(self, type_numbers):
        """只勾选属于指定实验类型的记录，并返回勾选数量。"""

        selected_types = {int(value) for value in (type_numbers or set())}
        previous = self.blockSignals(True)
        selected_count = 0
        try:
            for index in range(self.count()):
                item = self.item(index)
                if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    continue
                record = item.data(Qt.ItemDataRole.UserRole)
                checked = record_experiment_type_number(record) in selected_types
                item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                if checked:
                    selected_count += 1
        finally:
            self.blockSignals(previous)
        return selected_count


class MetadataConflictDialogTable(QTableWidget):
    HEADERS = ["文件", "参数", "SPE", "JSON", "Manifest", "文件名", "最终采用", "说明"]

    def set_records(self, records):
        rows = []
        for record in records:
            for conflict in record.conflicts:
                rows.append((record, conflict))
        self.setColumnCount(len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setRowCount(len(rows))
        for row, (record, conflict) in enumerate(rows):
            values = [
                record.display_name,
                conflict.field,
                conflict.spe_value,
                conflict.json_value,
                conflict.manifest_value,
                conflict.filename_value,
                conflict.chosen_value,
                conflict.message,
            ]
            for column, value in enumerate(values):
                self.setItem(row, column, QTableWidgetItem("" if value is None else str(value)))
        self.resizeColumnsToContents()
