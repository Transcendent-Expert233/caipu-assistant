# -*- coding: utf-8 -*-

from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path
import shutil
import tempfile

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gui.widgets import theme
from gui.widgets.action_icons import decorate
from utils.acquisition_naming import ACQUISITION_PATH_LIMIT
from gui.widgets.device_status_badge import DeviceStatusBadge
from gui.widgets.button_styles import (
    style_primary_action_button,
)

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.file_dialogs import get_existing_directory

from gui.acquisition_thread import (
    NumberedAcquisitionThread,
    StopAcquisitionThread,
)
from gui.widgets.ui_layouts import (
    add_labeled_widget_row,
    add_left_aligned_action_row,
)
from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    NoWheelSpinBox,
)
from utils.acquisition_metadata import (
    create_safe_backups,
    restore_backups,
)
from utils.acquisition_naming import (
    build_acquisition_summary,
    build_numbered_base_name,
    build_structured_tokens,
    extract_experiment_folder_custom_name,
    extract_free_naming_metadata,
    list_experiment_folders,
    normalize_free_suffix,
    resolve_experiment_folder,
    sanitize_filename_component,
    scan_next_round_number,
    structured_naming_metadata,
    simplify_grating_name,
    suggest_repeat_base_name,
    validate_output_path,
)
from utils.tag_manager import TagManager
from utils.safety_checks import acquisition_preflight_warnings


class PaddedSpinBox(NoWheelSpinBox):
    """两位起始显示：1 -> 01，10 -> 10，100 -> 100。"""

    def textFromValue(self, value):
        return f"{int(value):02d}"


class NumberedAcquisitionTab(QWidget):
    """普通采谱页面。"""

    acquisition_state_changed = Signal(bool)
    hardware_settings_requested = Signal()

    POLARIZATION_OPTIONS = [
        "PPP", "PPS", "PSP", "PSS",
        "SPP", "SPS", "SSP", "SSS",
    ]

    def __init__(
        self,
        config_manager,
        lightfield_controller,
        parent=None,
        *,
        project=None,
        project_tags=None,
    ):
        super().__init__(parent)

        self.config_manager = config_manager
        self.lightfield_controller = lightfield_controller
        self._external_busy_provider = None
        self.device_status_source = None
        self.project = project
        self.tag_manager = project_tags if project_tags is not None else TagManager()

        stored_type_names = self.config_manager.get(
            "experiment_type_names",
            {},
        )
        if not isinstance(stored_type_names, dict):
            stored_type_names = {}
        self._experiment_type_names = {
            str(key): str(value)
            for key, value in stored_type_names.items()
            if str(value).strip()
        }
        self._active_experiment_type_number = int(
            self.config_manager.get("default_experiment_type_number", 1)
        )

        self.acquisition_thread = None
        self.stop_thread = None
        self._is_acquiring = False
        self._preview_folder = None
        self._preview_base_name = ""

        self._create_widgets()
        self._build_ui()
        self._connect_signals()
        self._load_defaults()
        if self.project is not None:
            self.root_path_edit.setReadOnly(True)
            self.browse_root_button.hide()
            self.root_path_edit.setToolTip("采集保存到当前项目的 Experiments 目录。")
            self._attach_project_records()
        self._update_combination_state()
        self._update_round_mode_state()
        self._rebuild_quick_tag_buttons()
        self.update_preview()

        self.connection_timer = QTimer(self)
        self.connection_timer.setInterval(500)
        self.connection_timer.timeout.connect(self._refresh_connection_status)
        self.connection_timer.start()
        self._refresh_connection_status()
        if getattr(self.tag_manager, "last_warning", ""):
            self.log_panel.append("命名标签配置警告：" + self.tag_manager.last_warning)

    def _attach_project_records(self):
        from gui.project_manager.acquisition import CaptureRecords
        self.project_records = CaptureRecords(self.project, self.project_mode)
        layout = self.scroll_content.layout()
        layout.insertWidget(layout.indexOf(self.preview_group) + 1, self.project_records)

    def _lock_form(self, acquiring):
        """Acquisition inputs lock as before; archived preview controls stay live."""
        if self.project is None:
            self.scroll_content.setEnabled(not acquiring)
            return
        if acquiring:
            if getattr(self, "_locked_form", None) is not None:return
            layout=self.scroll_content.layout()
            self._locked_form=[]
            for i in range(layout.count()):
                widget=layout.itemAt(i).widget()
                if widget is not None and widget is not self.project_records and widget.isEnabled():
                    widget.setEnabled(False)
                    self._locked_form.append(widget)
        else:
            for widget in getattr(self, "_locked_form", None) or []:widget.setEnabled(True)
            self._locked_form=None

    project_mode = "numbered"
    def _configure_request(self,request):pass
    def _make_thread(self, request, plan):
        return NumberedAcquisitionThread(self.lightfield_controller,request,parent=self,project_plan=plan)

    def _add_hardware_notice(self, layout):
        if self.project is None:
            return
        self.hardware_notice = QWidget(self)
        self.hardware_notice.setObjectName("acquisitionHardwareNotice")
        theme.mark(self.hardware_notice, "caipuNotice", "attention")
        notice_layout = QHBoxLayout(self.hardware_notice)
        notice_layout.setContentsMargins(10, 6, 10, 6)
        self.hardware_notice_text = QLabel()
        self.hardware_notice_text.setWordWrap(True)
        notice_layout.addWidget(self.hardware_notice_text, 1)
        self.hardware_settings_button = QPushButton("前往硬件与设备")
        self.hardware_settings_button.clicked.connect(self.hardware_settings_requested)
        notice_layout.addWidget(self.hardware_settings_button)
        layout.addWidget(self.hardware_notice)

    def _project_setup_blocker(self):
        if self.project is None:
            return ""
        return self.project.setup.capture_blocker(self.project_mode)

    def _refresh_hardware_notice(self):
        blocker = self._project_setup_blocker()
        if self.project is not None:
            if blocker:
                self.hardware_notice_text.setText(blocker)
            self.hardware_notice.setVisible(bool(blocker))
        return not blocker

    def _check_project_setup(self):
        blocker = self._project_setup_blocker()
        if blocker:
            QMessageBox.warning(self, "采谱前需要设置硬件", f"请前往「硬件与设备」。{blocker}")
            return False
        return True

    @property
    def is_acquiring(self):
        acquisition_thread_running = bool(
            self.acquisition_thread is not None
            and self.acquisition_thread.isRunning()
        )
        stop_thread_running = bool(
            self.stop_thread is not None
            and self.stop_thread.isRunning()
        )
        return bool(
            self._is_acquiring
            or acquisition_thread_running
            or stop_thread_running
        )

    # ================================================================
    # 控件
    # ================================================================

    def _create_widgets(self):
        self.connection_status = DeviceStatusBadge("LightField")
        self.current_experiment_label = QLabel("当前实验：未读取")

        self.stop_button = QPushButton("STOP")
        decorate(self.stop_button, "stop_light")
        self.stop_button.setEnabled(False)
        theme.style_button(self.stop_button, "danger")

        # 采谱参数
        self.shutter_combo = NoWheelComboBox()
        self.shutter_combo.addItem("Normal", "normal")
        self.shutter_combo.addItem("Always Closed", "alwaysclosed")
        self.shutter_combo.addItem("Always Open", "alwaysopen")

        self.exposure_spin = NoWheelDoubleSpinBox()
        self.exposure_spin.setRange(0.001, 86400.0)
        self.exposure_spin.setDecimals(3)
        self.exposure_spin.setSingleStep(0.1)
        self.exposure_spin.setSuffix(" s")

        self.exposures_per_frame_spin = NoWheelSpinBox()
        self.exposures_per_frame_spin.setRange(1, 100000)

        self.combination_combo = NoWheelComboBox()
        self.combination_combo.addItem("Average（多次曝光求平均）", "average")
        self.combination_combo.addItem("Sum（多次曝光求和）", "sum")

        self.frames_spin = NoWheelSpinBox()
        self.frames_spin.setRange(1, 100000)

        self.acquisition_summary_label = QLabel()
        self.acquisition_summary_label.setStyleSheet(
            "color: #333333; font-weight: bold;"
        )

        # 保存与编号
        self.root_path_edit = QLineEdit()
        self.browse_root_button = QPushButton("浏览...")
        self.browse_root_button.setFixedWidth(76)
        self.browse_root_button.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )

        self.experiment_type_spin = PaddedSpinBox()
        self.experiment_type_spin.setRange(1, 99)
        self.experiment_type_spin.setPrefix("")

        self.experiment_type_name_edit = QLineEdit()
        self.experiment_type_name_edit.setPlaceholderText(
            "填写该实验类型文件夹的自定义名称"
        )

        self.auto_round_radio = QRadioButton("自动编号")
        self.manual_round_radio = QRadioButton("手动编号")
        self.round_mode_group = QButtonGroup(self)
        self.round_mode_group.addButton(self.auto_round_radio)
        self.round_mode_group.addButton(self.manual_round_radio)

        self.auto_round_start_spin = PaddedSpinBox()
        self.auto_round_start_spin.setRange(1, 999)
        self.auto_round_start_spin.setValue(1)
        self.auto_round_start_spin.setToolTip(
            "自动编号会从该数字开始，向后寻找第一个尚未使用的实验轮数。"
        )

        self.manual_round_spin = PaddedSpinBox()
        self.manual_round_spin.setRange(1, 999)
        self.auto_round_start_spin.setFixedWidth(84)
        self.manual_round_spin.setFixedWidth(84)
        self.auto_round_label = QLabel("下一轮编号：01")

        # 结构化命名
        self.include_background_check = QCheckBox("包含")
        self.include_background_check.setChecked(False)
        self.background_combo = NoWheelComboBox()
        self.background_combo.addItems(["NIR BG", "IR BG"])
        self.background_combo.setFixedWidth(140)

        self.include_polarization_check = QCheckBox("包含")
        self.include_polarization_check.setChecked(True)
        self.polarization_combo = NoWheelComboBox()
        self.polarization_combo.setEditable(True)
        self.polarization_combo.addItems(self.POLARIZATION_OPTIONS)
        self.polarization_combo.setFixedWidth(150)

        self.include_sample_check = QCheckBox("包含")
        self.include_sample_check.setChecked(True)
        self.sample_edit = QLineEdit("")
        # 实验对象名称允许适度偏长，但不随窗口最大化而无限扩展。
        self.sample_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.include_grating_check = QCheckBox("包含")
        self.include_grating_check.setChecked(True)
        self.grating_edit = QLineEdit()
        self.grating_edit.setFixedWidth(220)
        self.sync_grating_button = QPushButton("从第一页同步")
        self.sync_grating_button.setFixedWidth(112)

        self.include_ir_power_check = QCheckBox("包含")
        self.include_ir_power_check.setChecked(True)
        self.ir_power_spin = NoWheelDoubleSpinBox()
        self.ir_power_spin.setDecimals(1)
        self.ir_power_spin.setRange(-0.1, 1000000.0)
        self.ir_power_spin.setSpecialValueText("未填写")
        self.ir_power_spin.setSingleStep(0.1)
        self.ir_power_spin.setSuffix(" mW")
        self.ir_power_spin.setFixedWidth(150)
        self.ir_power_location_edit = QLineEdit("")
        self.ir_power_location_edit.setFixedWidth(180)

        self.include_ir_wavenumber_check = QCheckBox("包含")
        self.include_ir_wavenumber_check.setChecked(True)
        self.ir_wavenumber_spin = NoWheelSpinBox()
        self.ir_wavenumber_spin.setRange(1, 100000)
        self.ir_wavenumber_spin.setSingleStep(10)
        self.ir_wavenumber_spin.setSuffix(" cm⁻¹")
        self.ir_wavenumber_spin.setFixedWidth(180)
        self.sync_ir_wavenumber_button = QPushButton("从第一页同步")
        self.sync_ir_wavenumber_button.setFixedWidth(112)

        self.include_nir_power_check = QCheckBox("包含")
        self.include_nir_power_check.setChecked(True)
        self.nir_power_spin = NoWheelDoubleSpinBox()
        self.nir_power_spin.setDecimals(1)
        self.nir_power_spin.setRange(-0.1, 1000000.0)
        self.nir_power_spin.setSpecialValueText("未填写")
        self.nir_power_spin.setSingleStep(0.1)
        self.nir_power_spin.setSuffix(" mW")
        self.nir_power_spin.setFixedWidth(150)
        self.nir_power_location_edit = QLineEdit("")
        self.nir_power_location_edit.setFixedWidth(180)

        self.include_od_check = QCheckBox("包含")
        self.include_od_check.setChecked(False)
        self.od_value_edit = QLineEdit()
        self.od_value_edit.setFixedWidth(140)
        self.od_value_edit.setPlaceholderText("例如 10")

        self.include_filter_check = QCheckBox("包含")
        self.include_filter_check.setChecked(False)
        self.filter_value_edit = QLineEdit()
        self.filter_value_edit.setFixedWidth(180)
        self.filter_value_edit.setPlaceholderText("例如 型号 A")

        self.include_delay_check = QCheckBox("包含")
        self.include_delay_check.setChecked(True)
        self.delay_spin = NoWheelDoubleSpinBox()
        self.delay_spin.setDecimals(3)
        self.delay_spin.setRange(-1000000.001, 1000000.0)
        self.delay_spin.setSpecialValueText("未填写")
        self.delay_spin.setFixedWidth(150)

        self.include_summary_check = QCheckBox("包含")
        self.include_summary_check.setChecked(True)
        self.summary_preview = QLineEdit()
        self.summary_preview.setReadOnly(True)
        self.summary_preview.setFixedWidth(280)

        # 自由命名
        self.free_suffix_edit = QLineEdit()
        self.quick_tags_widget = QWidget()
        self.quick_tags_layout = QGridLayout(self.quick_tags_widget)
        self.quick_tags_layout.setContentsMargins(0, 0, 0, 0)
        self.quick_tags_layout.setSpacing(6)

        self.custom_tag_edit = QLineEdit()
        self.add_custom_tag_button = QPushButton("保存自定义标签")
        self.delete_tag_combo = NoWheelComboBox()
        self.delete_tag_button = QPushButton("删除所选标签")
        self.restore_preset_tags_button = QPushButton("恢复全部预设标签")

        self.naming_tabs = QTabWidget()

        # 预览与执行
        self.filename_preview = QLabel()
        self.filename_preview.setWordWrap(True)
        self.filename_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        self.folder_preview = QLabel()
        self.folder_preview.setWordWrap(True)
        self.folder_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        self.preview_warning = QLabel()
        self.preview_warning.setWordWrap(True)
        self.preview_warning.setStyleSheet("color: " + theme.color("warning_ink"))

        self.start_button = QPushButton("开始采谱")
        style_primary_action_button(self.start_button)
        decorate(self.start_button, "record")
        # Match the actual acquisition action row, not unrelated red exit buttons.
        action_height = max(self.start_button.minimumHeight(), self.stop_button.minimumHeight())
        self.start_button.setFixedHeight(action_height)
        self.stop_button.setFixedHeight(action_height)


        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()

        self.log_panel = LogPanel()

    # ================================================================
    # 布局
    # ================================================================

    def _add_acquisition_header(self, outer_layout, title_text, description):
        title = QLabel(title_text)
        theme.heading(title)
        subtitle = QLabel(description)
        subtitle.setWordWrap(True)
        titles = QVBoxLayout()
        titles.addWidget(title)
        titles.addWidget(subtitle)
        outer_layout.addLayout(titles)
        add_left_aligned_action_row(
            outer_layout, [self.start_button, self.stop_button], spacing=8, top_margin=0
        )
        self._add_hardware_notice(outer_layout)

    page_title = "普通采谱"
    page_description = "设置 LightField 采谱参数、双编号和文件名后执行一次采谱。"

    def _build_ui(self):
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(8, 8, 8, 8)
        outer_layout.setSpacing(8)

        self._add_acquisition_header(outer_layout, self.page_title, self.page_description)

        status_layout = QHBoxLayout()
        status_layout.addWidget(self.connection_status)
        status_layout.addSpacing(20)
        status_layout.addWidget(self.current_experiment_label)
        status_layout.addStretch()
        outer_layout.addLayout(status_layout)

        scroll = QScrollArea(self)
        configure_page_scroll_area(scroll)

        self.scroll_content = QWidget()
        content_layout = QVBoxLayout(self.scroll_content)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        content_layout.setSpacing(10)

        content_layout.addWidget(self._build_acquisition_group())
        content_layout.addWidget(self._build_numbering_group())
        content_layout.addWidget(self._build_naming_group())
        self.preview_group = self._build_preview_group()
        content_layout.addWidget(self.preview_group)

        content_layout.addWidget(self.progress_bar)
        content_layout.addWidget(QLabel("日志："))
        content_layout.addWidget(self.log_panel)

        scroll.setWidget(self.scroll_content)
        outer_layout.addWidget(scroll, 1)



    def _build_acquisition_group(self):
        group = QGroupBox("LightField 采谱参数")
        layout = QVBoxLayout(group)
        layout.setSpacing(7)

        shutter_row = QHBoxLayout()
        shutter_row.addWidget(QLabel("Shutter 模式："))
        shutter_row.addWidget(self.shutter_combo)
        shutter_row.addStretch(1)
        layout.addLayout(shutter_row)

        exposure_row = QHBoxLayout()
        exposure_row.addWidget(QLabel("单次曝光时间："))
        exposure_row.addWidget(self.exposure_spin)
        exposure_note = QLabel(
            "这里始终表示 LightField 中每一次曝光的时间，"
            "不是一个最终 frame 的累计曝光时间。"
        )
        exposure_note.setWordWrap(True)
        exposure_row.addWidget(exposure_note, 1)
        layout.addLayout(exposure_row)

        frame_row = QHBoxLayout()
        frame_row.addWidget(QLabel("每帧曝光次数："))
        frame_row.addWidget(self.exposures_per_frame_spin)
        frame_row.addSpacing(12)
        frame_row.addWidget(QLabel("组合方式："))
        frame_row.addWidget(self.combination_combo)
        frame_row.addSpacing(12)
        frame_row.addWidget(QLabel("最终保存帧数："))
        frame_row.addWidget(self.frames_spin)
        frame_row.addStretch(1)
        layout.addLayout(frame_row)

        combination_note = QLabel(
            "Average 表示将多次曝光的对应像素求平均后保存为一个 frame；"
            "Sum 表示将多次曝光的对应像素求和后保存为一个 frame。"
        )
        combination_note.setWordWrap(True)
        combination_note.setMinimumWidth(0)
        combination_note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(combination_note)

        cosmic_warning = QLabel(
            "* 数据处理提示：Average 会降低宇宙射线尖峰的显著程度，单个 frame 也更容易出现误判。"
            "如需可靠识别和去除宇宙射线，建议每帧曝光次数设为 1，并保存多个独立 frame。"
        )
        cosmic_warning.setWordWrap(True)
        cosmic_warning.setMinimumWidth(0)
        cosmic_warning.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        theme.mark(cosmic_warning, "caipuText", "error")
        layout.addWidget(cosmic_warning)

        add_labeled_widget_row(layout, "命名中的采谱摘要：", self.acquisition_summary_label)

        return group

    def _build_numbering_group(self):
        group = QGroupBox("保存路径与双编号")
        layout = QGridLayout(group)

        # ============================================================
        # 第 1 行：实验数据根目录
        # ============================================================

        layout.addWidget(
            QLabel("实验数据根目录："),
            0,
            0,
        )

        layout.addWidget(
            self.root_path_edit,
            0,
            1,
            1,
            4,
        )

        layout.addWidget(
            self.browse_root_button,
            0,
            5,
        )
        copy_root = QPushButton("复制路径")
        copy_root.clicked.connect(lambda: self._copy_path(self.root_path_edit.text()))
        layout.addWidget(copy_root, 0, 6)

        # ============================================================
        # 第 2 行：实验类型编号
        # ============================================================

        layout.addWidget(
            QLabel("实验类型编号："),
            1,
            0,
        )

        layout.addWidget(
            self.experiment_type_spin,
            1,
            1,
        )

        type_note = QLabel(
            "编号以两位数字显示，例如 01、02。"
            "每个编号可以保存自己的自定义文件夹名称。"
        )
        type_note.setWordWrap(True)

        layout.addWidget(
            type_note,
            1,
            2,
            1,
            4,
        )

        # ============================================================
        # 第 3 行：实验类型名称输入框
        # ============================================================

        layout.addWidget(
            QLabel("实验类型名称："),
            2,
            0,
        )

        layout.addWidget(
            self.experiment_type_name_edit,
            2,
            1,
            1,
            5,
        )

        # ============================================================
        # 第 4 行：实验类型名称说明
        # 与输入框左边缘对齐，并占据后面的全部宽度
        # ============================================================

        folder_name_note = QLabel(
            "文件夹格式：实验类型01-自定义名称。"
            "若同一编号已有其他名称，开始采谱前会询问"
            "使用已有文件夹、仍要新建或取消。"
        )

        folder_name_note.setWordWrap(True)
        folder_name_note.setStyleSheet(
            """
            QLabel {
                color: #666666;
                font-size: 9pt;
            }
            """
        )

        layout.addWidget(
            folder_name_note,
            3,
            1,
            1,
            5,
        )

        # ============================================================
        # 第 5 行：实验轮数编号
        # ============================================================

        layout.addWidget(
            QLabel("实验轮数编号："),
            4,
            0,
        )

        # 编号输入采用独立的紧凑水平行，避免 Grid 的弹性列把 SpinBox 拉宽。
        auto_round_row = QHBoxLayout()
        auto_round_row.setSpacing(8)
        auto_round_row.addWidget(self.auto_round_radio)
        auto_round_row.addSpacing(12)
        auto_round_row.addWidget(QLabel("起始编号："))
        auto_round_row.addWidget(self.auto_round_start_spin)
        auto_round_row.addWidget(self.auto_round_label)
        auto_round_row.addStretch(1)
        layout.addLayout(auto_round_row, 4, 1, 1, 5)

        manual_round_row = QHBoxLayout()
        manual_round_row.setSpacing(8)
        manual_round_row.addWidget(self.manual_round_radio)
        manual_round_row.addSpacing(12)
        manual_round_row.addWidget(self.manual_round_spin)
        manual_round_row.addStretch(1)
        layout.addLayout(manual_round_row, 5, 1, 1, 5)

        # 让主要内容区域占据多余宽度
        layout.setColumnStretch(2, 1)

        # 增大行间距，为说明文字与下一行控件保留清晰间隔。
        layout.setVerticalSpacing(8)

        return group

    def _build_naming_group(self):
        group = QGroupBox("文件名命名方式")
        layout = QVBoxLayout(group)

        structured_tab = QWidget()
        structured_layout = QGridLayout(structured_tab)
        # 内容列保持由控件尺寸决定；将剩余宽度交给说明列。
        # 避免窗口最大化时把测量位置等控件推到最右侧。
        structured_layout.setColumnStretch(2, 0)
        structured_layout.setColumnStretch(3, 1)

        headers = ["是否填写", "词组", "内容", "说明"]
        for column, text in enumerate(headers):
            label = QLabel(text)
            label.setStyleSheet("font-weight: bold;")
            structured_layout.addWidget(label, 0, column)

        structured_layout.addWidget(self.include_background_check, 1, 0)
        structured_layout.addWidget(QLabel("背景类型"), 1, 1)
        structured_layout.addWidget(self.background_combo, 1, 2)
        bg_note = QLabel(
            "规范使用 NIR BG 或 IR BG，有助于后续自动识别背景文件。"
        )
        bg_note.setWordWrap(True)
        structured_layout.addWidget(bg_note, 1, 3)

        structured_layout.addWidget(self.include_polarization_check, 2, 0)
        structured_layout.addWidget(QLabel("SFG 偏振组合"), 2, 1)
        structured_layout.addWidget(self.polarization_combo, 2, 2)
        structured_layout.addWidget(
            QLabel("顺序固定为：SFG 输出光 - NIR - IR；共八种组合。"),
            2, 3,
        )

        structured_layout.addWidget(self.include_sample_check, 3, 0)
        structured_layout.addWidget(QLabel("实验对象"), 3, 1)
        structured_layout.addWidget(self.sample_edit, 3, 2)
        structured_layout.addWidget(
            QLabel("填写这次测量的样品名称。"), 3, 3
        )

        structured_layout.addWidget(self.include_grating_check, 4, 0)
        structured_layout.addWidget(QLabel("Grating"), 4, 1)
        grating_box = QHBoxLayout()
        grating_box.setContentsMargins(0, 0, 0, 0)
        grating_box.setSpacing(6)
        grating_box.addWidget(self.grating_edit, 0, Qt.AlignmentFlag.AlignLeft)
        grating_box.addWidget(self.sync_grating_button, 0, Qt.AlignmentFlag.AlignLeft)
        grating_box.addStretch(1)
        structured_layout.addLayout(grating_box, 4, 2)
        structured_layout.addWidget(
            QLabel("可从第一页最近设置的 Grating 自动填入，也可手动修改。"),
            4, 3,
        )

        structured_layout.addWidget(self.include_ir_power_check, 5, 0)
        structured_layout.addWidget(QLabel("红外功率"), 5, 1)
        ir_power_box = QHBoxLayout()
        ir_power_box.setContentsMargins(0, 0, 0, 0)
        ir_power_box.setSpacing(6)
        ir_power_box.addWidget(self.ir_power_spin)
        ir_power_box.addWidget(QLabel("测量位置："))
        ir_power_box.addWidget(self.ir_power_location_edit)
        ir_power_box.addStretch(1)
        structured_layout.addLayout(ir_power_box, 5, 2)
        structured_layout.addWidget(
            QLabel("按实际测量填写 IR 功率和位置。"), 5, 3
        )

        structured_layout.addWidget(self.include_ir_wavenumber_check, 6, 0)
        structured_layout.addWidget(QLabel("红外中心波数"), 6, 1)
        ir_wavenumber_box = QHBoxLayout()
        ir_wavenumber_box.setContentsMargins(0, 0, 0, 0)
        ir_wavenumber_box.setSpacing(6)
        ir_wavenumber_box.addWidget(self.ir_wavenumber_spin)
        ir_wavenumber_box.addWidget(self.sync_ir_wavenumber_button)
        ir_wavenumber_box.addStretch(1)
        structured_layout.addLayout(ir_wavenumber_box, 6, 2)
        structured_layout.addWidget(
            QLabel("可从第一页最近输入的红外中心波数自动填入。"), 6, 3
        )

        structured_layout.addWidget(self.include_nir_power_check, 7, 0)
        structured_layout.addWidget(QLabel("近红外功率"), 7, 1)
        nir_power_box = QHBoxLayout()
        nir_power_box.setContentsMargins(0, 0, 0, 0)
        nir_power_box.setSpacing(6)
        nir_power_box.addWidget(self.nir_power_spin)
        nir_power_box.addWidget(QLabel("测量位置："))
        nir_power_box.addWidget(self.nir_power_location_edit)
        nir_power_box.addStretch(1)
        structured_layout.addLayout(nir_power_box, 7, 2)
        structured_layout.addWidget(
            QLabel("按实际测量填写 NIR 功率和位置。"), 7, 3
        )

        structured_layout.addWidget(self.include_od_check, 8, 0)
        structured_layout.addWidget(QLabel("光强滤光片"), 8, 1)
        structured_layout.addWidget(self.od_value_edit, 8, 2)
        structured_layout.addWidget(
            QLabel("命名为 od 数值，例如 od 10。"), 8, 3
        )

        structured_layout.addWidget(self.include_filter_check, 9, 0)
        structured_layout.addWidget(QLabel("光谱滤光片"), 9, 1)
        structured_layout.addWidget(self.filter_value_edit, 9, 2)
        structured_layout.addWidget(
            QLabel("命名为 filter 型号，例如 filter 型号 A。"), 9, 3
        )

        structured_layout.addWidget(self.include_delay_check, 10, 0)
        structured_layout.addWidget(QLabel("Delay"), 10, 1)
        structured_layout.addWidget(self.delay_spin, 10, 2)
        structured_layout.addWidget(
            QLabel("填写实际延迟；未测量时可留空。"), 10, 3
        )

        structured_layout.addWidget(self.include_summary_check, 11, 0)
        structured_layout.addWidget(QLabel("采谱参数摘要"), 11, 1)
        structured_layout.addWidget(self.summary_preview, 11, 2)
        summary_note = QLabel(
            "自动生成。最前面的时间始终是单次曝光时间；"
            "建议保留，以便缺少元数据时自动识别。"
        )
        summary_note.setWordWrap(True)
        structured_layout.addWidget(summary_note, 11, 3)

        free_tab = QWidget()
        free_layout = QVBoxLayout(free_tab)
        free_layout.addWidget(
            QLabel(
                "前面的实验类型编号和轮数编号由程序自动添加。"
                "下面只编辑编号后的词组，可自由输入，也可点击快捷词组。"
            )
        )
        free_layout.addWidget(QLabel("自由文件名内容："))
        free_layout.addWidget(self.free_suffix_edit)
        free_layout.addWidget(QLabel("快捷词组："))
        free_layout.addWidget(self.quick_tags_widget)

        custom_layout = QHBoxLayout()
        custom_layout.addWidget(QLabel("新建自定义标签："))
        custom_layout.addWidget(self.custom_tag_edit)
        custom_layout.addWidget(self.add_custom_tag_button)
        free_layout.addLayout(custom_layout)

        delete_layout = QHBoxLayout()
        delete_layout.addWidget(QLabel("可删除标签："))
        delete_layout.addWidget(self.delete_tag_combo)
        delete_layout.addWidget(self.delete_tag_button)
        delete_layout.addWidget(self.restore_preset_tags_button)
        delete_layout.addStretch()
        free_layout.addLayout(delete_layout)
        free_layout.addStretch()

        self.naming_tabs.addTab(structured_tab, "预设格式命名")
        self.naming_tabs.addTab(free_tab, "自由词组命名")
        layout.addWidget(self.naming_tabs)

        naming_note = QLabel(
            "* 采集信息会保存到同名 JSON 和 acquisition_manifest.csv。"
            "建议按规范填写 NIR BG、IR BG、1s(5 exp per frame, avg)×3 等关键词，便于后续识别。"
        )
        naming_note.setWordWrap(True)
        naming_note.setStyleSheet("color: " + theme.color("muted"))
        layout.addWidget(naming_note)

        for row in range(1, structured_layout.rowCount()):
            item = structured_layout.itemAtPosition(row, 3)
            if item is not None and isinstance(item.widget(), QLabel):
                item.widget().setWordWrap(True)
        return group

    def _build_preview_group(self):
        group = QGroupBox("即时预览")
        layout = QVBoxLayout(group)

        layout.addWidget(QLabel("完整文件名预览："))
        layout.addWidget(self.filename_preview)
        layout.addWidget(QLabel("保存文件夹预览："))
        layout.addWidget(self.folder_preview)
        self.path_status = QLabel()
        self.path_status.setWordWrap(True)
        self.path_status.hide()
        layout.addWidget(self.path_status)
        self._path_ready = False
        self._planned_path = ""
        layout.addWidget(self.preview_warning)

        return group

    # ================================================================
    # 信号与默认值
    # ================================================================

    def _connect_signals(self):
        self.browse_root_button.clicked.connect(self._browse_root)
        self.sync_grating_button.clicked.connect(
            self.sync_grating_from_home_settings
        )
        self.sync_ir_wavenumber_button.clicked.connect(
            self.sync_ir_wavenumber_from_home_settings
        )
        self.start_button.clicked.connect(self.start_acquisition)
        self.stop_button.clicked.connect(self.request_stop)

        self.exposures_per_frame_spin.valueChanged.connect(
            self._update_combination_state
        )
        self.auto_round_radio.toggled.connect(self._update_round_mode_state)
        self.manual_round_radio.toggled.connect(self._update_round_mode_state)
        self.experiment_type_spin.valueChanged.connect(
            self._on_experiment_type_changed
        )
        self.experiment_type_name_edit.editingFinished.connect(
            self._remember_current_experiment_type_name
        )

        self.naming_tabs.currentChanged.connect(self._on_naming_changed)
        self.add_custom_tag_button.clicked.connect(self._add_custom_tag)
        self.delete_tag_button.clicked.connect(self._delete_selected_tag)
        self.restore_preset_tags_button.clicked.connect(
            self._restore_all_preset_tags
        )

        value_widgets = [
            self.exposure_spin,
            self.exposures_per_frame_spin,
            self.frames_spin,
            self.auto_round_start_spin,
            self.manual_round_spin,
            self.ir_power_spin,
            self.ir_wavenumber_spin,
            self.nir_power_spin,
            self.delay_spin,
        ]
        for widget in value_widgets:
            widget.valueChanged.connect(self._on_naming_changed)

        index_widgets = [
            self.shutter_combo,
            self.combination_combo,
            self.background_combo,
            self.polarization_combo,
        ]
        for widget in index_widgets:
            widget.currentIndexChanged.connect(self._on_naming_changed)

        if self.polarization_combo.lineEdit() is not None:
            self.polarization_combo.lineEdit().textChanged.connect(
                self._on_naming_changed
            )

        text_widgets = [
            self.root_path_edit,
            self.experiment_type_name_edit,
            self.sample_edit,
            self.grating_edit,
            self.ir_power_location_edit,
            self.nir_power_location_edit,
            self.od_value_edit,
            self.filter_value_edit,
            self.free_suffix_edit,
        ]
        for widget in text_widgets:
            widget.textChanged.connect(self._on_naming_changed)

        checks = [
            self.include_background_check,
            self.include_polarization_check,
            self.include_sample_check,
            self.include_grating_check,
            self.include_ir_power_check,
            self.include_ir_wavenumber_check,
            self.include_nir_power_check,
            self.include_od_check,
            self.include_filter_check,
            self.include_delay_check,
            self.include_summary_check,
        ]
        for widget in checks:
            widget.toggled.connect(self._on_naming_changed)

    def _load_defaults(self):
        default_root = str(self.config_manager.get("default_data_root") or "")
        self.root_path_edit.setText(default_root)

        shutter = str(
            self.config_manager.get("default_shutter_mode", "normal")
        )
        shutter_index = self.shutter_combo.findData(shutter)
        self.shutter_combo.setCurrentIndex(max(0, shutter_index))

        self.exposure_spin.setValue(
            float(self.config_manager.get("default_exposure_seconds", 1.0))
        )
        self.exposures_per_frame_spin.setValue(
            int(self.config_manager.get("default_exposures_per_frame", 1))
        )
        combination = str(
            self.config_manager.get("default_frame_combination", "average")
        )
        combination_index = self.combination_combo.findData(combination)
        self.combination_combo.setCurrentIndex(max(0, combination_index))
        self.frames_spin.setValue(
            int(self.config_manager.get("default_frames_to_store", 1))
        )

        default_type_number = int(
            self.config_manager.get("default_experiment_type_number", 1)
        )
        self.experiment_type_spin.blockSignals(True)
        self.experiment_type_spin.setValue(default_type_number)
        self.experiment_type_spin.blockSignals(False)
        self._active_experiment_type_number = default_type_number
        default_type_name = self._experiment_type_names.get(
            str(default_type_number),
            str(self.config_manager.get("default_experiment_type_name", "")),
        )
        if not default_type_name and default_root:
            matches = list_experiment_folders(default_root, default_type_number)
            if len(matches) == 1:
                default_type_name = extract_experiment_folder_custom_name(
                    matches[0].name,
                    default_type_number,
                )
        self.experiment_type_name_edit.setText(default_type_name)

        self.auto_round_start_spin.setValue(
            int(self.config_manager.get("default_auto_round_start_number", 1))
        )
        self.manual_round_spin.setValue(
            int(self.config_manager.get("default_manual_round_number", 1))
        )
        if self.config_manager.get("default_round_mode", "auto") == "manual":
            self.manual_round_radio.setChecked(True)
        else:
            self.auto_round_radio.setChecked(True)

        polarization = str(
            self.config_manager.get("default_polarization", "")
        )
        polarization_index = self.polarization_combo.findText(polarization)
        if polarization_index >= 0:
            self.polarization_combo.setCurrentIndex(polarization_index)
        else:
            self.polarization_combo.setCurrentText(polarization)

        self.sample_edit.setText(
            str(self.config_manager.get("default_sample", ""))
        )
        ir_power_value = self.config_manager.get("default_ir_power_mw")
        self.ir_power_spin.setValue(self.ir_power_spin.minimum() if ir_power_value is None else float(ir_power_value))
        self.include_ir_power_check.setChecked(ir_power_value is not None)
        self.ir_power_location_edit.setText(
            str(self.config_manager.get("default_ir_power_location", ""))
        )
        nir_power_value = self.config_manager.get("default_nir_power_mw")
        self.nir_power_spin.setValue(self.nir_power_spin.minimum() if nir_power_value is None else float(nir_power_value))
        self.include_nir_power_check.setChecked(nir_power_value is not None)
        self.nir_power_location_edit.setText(
            str(
                self.config_manager.get(
                    "default_nir_power_location",
                    "",
                )
            )
        )
        self.od_value_edit.setText(
            str(self.config_manager.get("default_od_value", ""))
        )
        self.filter_value_edit.setText(
            str(self.config_manager.get("default_filter_value", ""))
        )
        delay_value = self.config_manager.get("default_delay")
        self.delay_spin.setValue(self.delay_spin.minimum() if delay_value is None else float(delay_value))
        self.include_delay_check.setChecked(delay_value is not None)

        self.sync_from_home_settings(log=False)
        self._refresh_deletable_tag_combo()

    def _remember_current_experiment_type_name(self):
        """保存当前编号对应的自定义文件夹名称。"""

        number = int(self.experiment_type_spin.value())
        name = self.experiment_type_name_edit.text().strip()
        key = str(number)
        if name:
            self._experiment_type_names[key] = name
        else:
            self._experiment_type_names.pop(key, None)
        self.config_manager.set(
            "experiment_type_names",
            dict(self._experiment_type_names),
        )

    def _on_experiment_type_changed(self, value):
        """切换编号时保存当前编号名称，并载入目标编号对应的名称。"""

        old_number = int(self._active_experiment_type_number)
        old_name = self.experiment_type_name_edit.text().strip()
        if old_name:
            self._experiment_type_names[str(old_number)] = old_name
        else:
            self._experiment_type_names.pop(str(old_number), None)

        new_number = int(value)
        self._active_experiment_type_number = new_number
        new_name = self._experiment_type_names.get(str(new_number), "")

        # 配置缺少实验类型名称时，从该编号唯一对应的现有文件夹恢复名称。
        if not new_name:
            root_text = self.root_path_edit.text().strip()
            if root_text:
                matches = list_experiment_folders(root_text, new_number)
                if len(matches) == 1:
                    new_name = extract_experiment_folder_custom_name(
                        matches[0].name,
                        new_number,
                    )

        self.experiment_type_name_edit.blockSignals(True)
        self.experiment_type_name_edit.setText(new_name)
        self.experiment_type_name_edit.blockSignals(False)
        self.config_manager.set(
            "experiment_type_names",
            dict(self._experiment_type_names),
        )
        self._on_naming_changed()

    def _set_experiment_type_name_from_folder(self, folder):
        """使用已有文件夹时，同步更新输入框和编号名称映射。"""

        number = int(self.experiment_type_spin.value())
        name = extract_experiment_folder_custom_name(
            Path(folder).name,
            number,
        )
        self.experiment_type_name_edit.setText(name)
        if name:
            self._experiment_type_names[str(number)] = name
        else:
            self._experiment_type_names.pop(str(number), None)
        self.config_manager.set(
            "experiment_type_names",
            dict(self._experiment_type_names),
        )

    def _resolve_experiment_folder_with_confirmation(
        self,
        root,
        experiment_type,
        custom_name,
    ):
        """处理同一编号下不同自定义文件夹名称的冲突。"""

        if self.project is not None:
            return self.project.select_folder(self, int(experiment_type), custom_name)

        target_folder, warnings = resolve_experiment_folder(
            root,
            experiment_type,
            custom_name,
            create=False,
        )

        if target_folder.exists():
            return target_folder, warnings

        same_number_folders = list_experiment_folders(
            root,
            experiment_type,
        )
        conflicting = [
            folder for folder in same_number_folders
            if folder != target_folder
        ]

        if not conflicting:
            target_folder.mkdir(parents=True, exist_ok=True)
            return target_folder, warnings

        existing_text = "\n".join(
            f"• {folder.name}" for folder in conflicting
        )
        message_box = QMessageBox(self)
        message_box.setIcon(QMessageBox.Icon.Warning)
        message_box.setWindowTitle("实验类型编号已存在其他名称")
        message_box.setText(
            f"实验类型编号 {int(experiment_type):02d} 已存在其他名称的文件夹。"
        )
        message_box.setInformativeText(
            f"已有文件夹：\n{existing_text}\n\n"
            f"当前准备新建：\n{target_folder.name}\n\n"
            "请选择使用已有文件夹，或仍要新建同编号但名称不同的文件夹。"
        )
        use_existing_button = message_box.addButton(
            "使用已有文件夹",
            QMessageBox.ButtonRole.AcceptRole,
        )
        create_new_button = message_box.addButton(
            "仍要新建",
            QMessageBox.ButtonRole.DestructiveRole,
        )
        cancel_button = message_box.addButton(
            "取消",
            QMessageBox.ButtonRole.RejectRole,
        )
        message_box.setDefaultButton(use_existing_button)
        message_box.exec()

        clicked = message_box.clickedButton()
        if clicked is cancel_button:
            return None, warnings

        if clicked is create_new_button:
            target_folder.mkdir(parents=True, exist_ok=True)
            return target_folder, warnings

        if clicked is use_existing_button:
            if len(conflicting) == 1:
                selected_folder = conflicting[0]
            else:
                names = [folder.name for folder in conflicting]
                selected_name, accepted = QInputDialog.getItem(
                    self,
                    "选择已有实验类型文件夹",
                    "请选择本次采谱使用的文件夹：",
                    names,
                    0,
                    False,
                )
                if not accepted:
                    return None, warnings
                selected_folder = next(
                    folder for folder in conflicting
                    if folder.name == selected_name
                )

            self._set_experiment_type_name_from_folder(selected_folder)
            return selected_folder, warnings

        return None, warnings

    # ================================================================
    # 同步与状态
    # ================================================================

    def sync_from_home_settings(self, log=True):
        self.sync_grating_from_home_settings(log=False)
        self.sync_ir_wavenumber_from_home_settings(log=False)
        if log:
            self.log_panel.append(
                "已从第一页保存的设置同步 Grating 和红外中心波数。"
            )

    def sync_grating_from_home_settings(self, log=True):
        grating_display = str(
            self.config_manager.get("current_grating_display", "")
        ).strip()
        if grating_display:
            self.grating_edit.setText(simplify_grating_name(grating_display))
            if log:
                self.log_panel.append("已从第一页同步 Grating。")
        elif log:
            self.log_panel.append(
                "第一页尚未记录 Grating，请先连接 LightField 并读取或设置 Grating。"
            )

    @staticmethod
    def _round_wavenumber_to_integer(value):
        """按常用四舍五入规则把正波数转换为整数。"""

        return int(
            Decimal(str(value)).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )

    def sync_ir_wavenumber_from_home_settings(self, log=True):
        value = float(
            self.config_manager.get(
                "default_center_ir_wavenumber_cm",
                3000.0,
            )
        )
        rounded_value = self._round_wavenumber_to_integer(value)
        self.ir_wavenumber_spin.setValue(rounded_value)
        if log:
            self.log_panel.append(
                f"已从第一页同步红外中心波数：{rounded_value} cm⁻¹。"
            )

    def set_grating_from_home(self, grating_display):
        self.grating_edit.setText(simplify_grating_name(grating_display))

    def set_ir_center_from_home(self, ir_wavenumber_cm):
        rounded_value = self._round_wavenumber_to_integer(ir_wavenumber_cm)
        self.ir_wavenumber_spin.setValue(rounded_value)

    def set_external_busy_provider(self, provider):
        """设置其他采谱页面的运行状态查询函数，用于协调共享设备控制权。"""
        self._external_busy_provider = provider

    def _external_busy(self):
        if self._external_busy_provider is None:
            return False
        try:
            return bool(self._external_busy_provider())
        except Exception:
            return True

    def _refresh_lightfield_badge(self):
        source = self.device_status_source
        return self.connection_status.refresh_from_controller(
            self.lightfield_controller, source.lightfield_status if source is not None else None,
        )

    def _refresh_connection_status(self):
        connected = self._refresh_lightfield_badge()
        if connected:
            experiment_name = str(
                self.config_manager.get("default_lightfield_experiment", "")
            ).strip()
            if self.project is not None:
                experiment_name = self.project.setup.runtime.last_experiment or ""
            self.current_experiment_label.setText(
                f"当前实验：{experiment_name or '已连接，未记录实验名'}"
            )
        else:
            self.current_experiment_label.setText("当前实验：未读取")

        hardware_ready = self._refresh_hardware_notice()
        self.start_button.setEnabled(
            connected and hardware_ready and self._path_ready and not self._is_acquiring and not self._external_busy()
        )

    def _update_combination_state(self, value=None):
        multiple = self.exposures_per_frame_spin.value() > 1
        self.combination_combo.setEnabled(multiple)
        self._on_naming_changed()

    def _update_round_mode_state(self, checked=None):
        manual = self.manual_round_radio.isChecked()
        self.manual_round_spin.setEnabled(manual)
        self.auto_round_start_spin.setEnabled(not manual)
        self.auto_round_label.setEnabled(not manual)
        self.update_preview()

    # ================================================================
    # 命名与预览
    # ================================================================

    def _structured_values(self):
        summary = build_acquisition_summary(
            self.exposure_spin.value(),
            self.exposures_per_frame_spin.value(),
            self.combination_combo.currentData(),
            self.frames_spin.value(),
        )

        return {
            "include_background": self.include_background_check.isChecked(),
            "background": (
                self.background_combo.currentText().strip()
                if self.include_background_check.isChecked()
                else ""
            ),
            "include_polarization": self.include_polarization_check.isChecked(),
            "polarization": self.polarization_combo.currentText().strip(),
            "include_sample": self.include_sample_check.isChecked(),
            "sample": self.sample_edit.text().strip(),
            "include_grating": self.include_grating_check.isChecked(),
            "grating": self.grating_edit.text().strip(),
            "include_ir_power": self.include_ir_power_check.isChecked(),
            "ir_power_mw": None if self.ir_power_spin.value() == self.ir_power_spin.minimum() else self.ir_power_spin.value(),
            "ir_power_location": self.ir_power_location_edit.text().strip(),
            "include_ir_wavenumber": self.include_ir_wavenumber_check.isChecked(),
            "ir_wavenumber_cm": self.ir_wavenumber_spin.value(),
            "include_nir_power": self.include_nir_power_check.isChecked(),
            "nir_power_mw": None if self.nir_power_spin.value() == self.nir_power_spin.minimum() else self.nir_power_spin.value(),
            "nir_power_location": self.nir_power_location_edit.text().strip(),
            "include_od": self.include_od_check.isChecked(),
            "od_value": self.od_value_edit.text().strip(),
            "include_filter": self.include_filter_check.isChecked(),
            "filter_value": self.filter_value_edit.text().strip(),
            "include_delay": self.include_delay_check.isChecked(),
            "delay": None if self.delay_spin.value() == self.delay_spin.minimum() else self.delay_spin.value(),
            "include_acquisition_summary": self.include_summary_check.isChecked(),
            "acquisition_summary": summary,
        }

    def _current_suffix(self):
        if self.naming_tabs.currentIndex() == 0:
            return "-".join(build_structured_tokens(self._structured_values()))
        return normalize_free_suffix(self.free_suffix_edit.text())

    def _current_round_number(self, folder, *, refresh=False):
        if self.manual_round_radio.isChecked():
            return int(self.manual_round_spin.value())
        if self.project is not None:
            return self.project.next_round(folder, int(self.auto_round_start_spin.value()), refresh=refresh)
        return int(
            scan_next_round_number(
                folder,
                self.experiment_type_spin.value(),
                start_number=self.auto_round_start_spin.value(),
            )
        )

    def _on_naming_changed(self, _value=None):
        summary = build_acquisition_summary(
            self.exposure_spin.value(),
            self.exposures_per_frame_spin.value(),
            self.combination_combo.currentData(),
            self.frames_spin.value(),
        )
        self.summary_preview.setText(summary)
        self.acquisition_summary_label.setText(summary)
        self._rebuild_quick_tag_buttons()
        self.update_preview()

    @staticmethod
    def _copy_path(path):
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(path)

    def _planned_names(self, experiment_type, round_number):
        yield build_numbered_base_name(experiment_type, round_number, self._current_suffix())

    def _check_planned_paths(self, folder, experiment_type, round_number):
        longest = ""
        problems = []
        for name in self._planned_names(experiment_type, round_number):
            path = str(folder / f"{name}.spe")
            if len(path) > len(longest):
                longest = path
            if not problems:
                problems = validate_output_path(folder, name)
        return longest, problems

    def _show_path_summary(self, folder=None, round_number=None):
        self._planned_path = ""
        self._path_ready = False
        message = ""
        state = "attention"
        if folder is not None:
            try:
                self._planned_path, problems = self._check_planned_paths(folder, self.experiment_type_spin.value(), round_number)
            except (ValueError, OSError) as exc:
                problems = [str(exc)]
            length = len(self._planned_path)
            self._path_ready = bool(self._planned_path) and not problems
            if length > ACQUISITION_PATH_LIMIT:
                state = "error"
                message = f"完整文件路径过长（{length}/{ACQUISITION_PATH_LIMIT} 字符），请缩短文件名或保存位置。"
            elif problems:
                state = "error"
                message = "无法开始采谱。" + " ".join(problems)
            elif length >= ACQUISITION_PATH_LIMIT - 15:
                message = f"完整文件路径已接近长度上限（{length}/{ACQUISITION_PATH_LIMIT} 字符）。"
        self.path_status.setText(message)
        self.path_status.setToolTip(self._planned_path)
        theme.set_status(self.path_status, state)
        self.path_status.setVisible(bool(message))
        if hasattr(self, "connection_timer"):
            self._refresh_connection_status()

    def update_preview(self):
        root_text = self.root_path_edit.text().strip()
        experiment_type = self.experiment_type_spin.value()
        custom_folder_name = self.experiment_type_name_edit.text().strip()
        suffix = self._current_suffix()

        round_number = (
            self.manual_round_spin.value()
            if self.manual_round_radio.isChecked()
            else self.auto_round_start_spin.value()
        )
        base_name = build_numbered_base_name(
            experiment_type,
            round_number,
            suffix,
        )

        if not custom_folder_name:
            self.auto_round_label.setText(f"下一轮编号：{round_number:02d}")
            self.filename_preview.setText(f"{base_name}.spe")
            if root_text:
                self.folder_preview.setText(
                    str(
                        Path(root_text)
                        / f"实验类型{int(experiment_type):02d}-<请填写自定义名称>"
                    )
                )
            else:
                self.folder_preview.setText(
                    f"实验类型{int(experiment_type):02d}-<请填写自定义名称>"
                )
            self.preview_warning.show()
            self.preview_warning.setText(
                "请填写实验类型名称。正式采谱时文件夹将按“实验类型01-自定义名称”创建。"
            )
            self._preview_folder = None
            self._preview_base_name = base_name
            self._show_path_summary()
            return

        if not root_text:
            cleaned_name = sanitize_filename_component(
                custom_folder_name,
                default="未命名实验",
            )
            self.auto_round_label.setText(f"下一轮编号：{round_number:02d}")
            self.filename_preview.setText(f"{base_name}.spe")
            self.folder_preview.setText(
                f"实验类型{int(experiment_type):02d}-{cleaned_name}"
            )
            self.preview_warning.show()
            self.preview_warning.setText("请先选择实验数据根目录")
            self._preview_folder = None
            self._preview_base_name = base_name
            self._show_path_summary()
            return

        root = Path(root_text).absolute()
        if self.project is not None:
            folder, warnings = self.project.preview_folder(experiment_type, custom_folder_name)
        else:
            folder, warnings = resolve_experiment_folder(
                root, experiment_type, custom_folder_name, create=False,
            )
        try:
            round_number = self._current_round_number(folder)
        except (ValueError, OSError, RuntimeError) as exc:
            warnings.append(str(exc))
        base_name = build_numbered_base_name(
            experiment_type,
            round_number,
            suffix,
        )

        self.auto_round_label.setText(f"下一轮编号：{round_number:02d}")
        self.filename_preview.setText(f"{base_name}.spe")
        self.folder_preview.setText(str(folder))

        self.preview_warning.setText("\n".join(warnings))
        self.preview_warning.setVisible(bool(warnings))

        self._preview_folder = folder
        self._preview_base_name = base_name
        self._show_path_summary(folder, round_number)

    def _preset_quick_tags(self):
        values = dict(self._structured_values())
        values.update(
            {
                "include_background": False,
                "include_polarization": True,
                "include_sample": True,
                "include_grating": True,
                "include_ir_power": True,
                "include_ir_wavenumber": True,
                "include_nir_power": True,
                "include_delay": True,
                "include_acquisition_summary": True,
            }
        )

        tags = ["NIR BG", "IR BG", "od", "filter"]
        tags.extend(self.POLARIZATION_OPTIONS)
        tags.extend(build_structured_tokens(values))

        unique = []
        for tag in tags:
            tag = str(tag).strip()
            if tag and tag not in unique:
                unique.append(tag)
        return unique

    def _visible_quick_tags(self):
        preset_tags = self._preset_quick_tags()
        hidden = set(self.tag_manager.hidden_preset_tags)
        tags = [tag for tag in preset_tags if tag not in hidden]

        for tag in self.tag_manager.tags:
            tag = str(tag).strip()
            if tag and tag not in tags:
                tags.append(tag)
        return tags

    def _rebuild_quick_tag_buttons(self):
        while self.quick_tags_layout.count():
            item = self.quick_tags_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        tags = self._visible_quick_tags()
        for index, tag in enumerate(tags):
            button = QPushButton(tag)
            if tag.lower() in {"od", "filter"}:
                button.setToolTip("点击后输入对应参数，并添加完整词组")
            else:
                button.setToolTip("点击后添加到自由文件名末尾")
            button.setStyleSheet(
                """
                QPushButton {
                    border: 2px solid #666666;
                    border-radius: 5px;
                    background-color: #f5f5f5;
                    padding: 5px 9px;
                }
                QPushButton:hover {
                    border-color: #333333;
                    background-color: #e9e9e9;
                }
                QPushButton:pressed {
                    background-color: #dcdcdc;
                }
                """
            )
            button.clicked.connect(
                lambda checked=False, value=tag: self._append_free_tag(value)
            )
            row = index // 4
            column = index % 4
            self.quick_tags_layout.addWidget(button, row, column)

        self._refresh_deletable_tag_combo()

    def _append_free_tag(self, tag):
        current = self.free_suffix_edit.text().strip().strip("-")
        tag = str(tag).strip().strip("-")
        if not tag:
            return

        if tag.lower() == "od":
            value, accepted = QInputDialog.getText(
                self, "光强滤光片", "请输入 OD 数值（例如 10）："
            )
            if not accepted or not value.strip():
                return
            tag = f"od {value.strip()}"
        elif tag.lower() == "filter":
            value, accepted = QInputDialog.getText(
                self, "光谱滤光片", "请输入滤光片型号（例如 型号 A）："
            )
            if not accepted or not value.strip():
                return
            tag = f"filter {value.strip()}"

        if current:
            self.free_suffix_edit.setText(f"{current}-{tag}")
        else:
            self.free_suffix_edit.setText(tag)

    def _add_custom_tag(self):
        tag = self.custom_tag_edit.text().strip()
        if not tag:
            QMessageBox.warning(self, "标签为空", "请输入需要保存的自定义标签。")
            return

        if self.tag_manager.add(tag):
            self.custom_tag_edit.clear()
            self._rebuild_quick_tag_buttons()
            self.log_panel.append(f"已保存自定义标签：{tag}")

    def _delete_selected_tag(self):
        tag = self.delete_tag_combo.currentText().strip()
        if not tag:
            return

        if not ask_yes_no(
            self,
            "删除标签",
            f"确定从快捷词组中删除标签“{tag}”吗？",
        ):
            return

        preset_tags = set(self._preset_quick_tags())
        removed = False
        if tag in self.tag_manager.tags:
            removed = self.tag_manager.remove(tag) or removed
        if tag in preset_tags:
            removed = self.tag_manager.hide_preset(tag) or removed

        if removed:
            self._rebuild_quick_tag_buttons()
            self.log_panel.append(f"已从快捷词组中删除标签：{tag}")

    def _restore_all_preset_tags(self):
        if not self.tag_manager.hidden_preset_tags:
            self.log_panel.append("当前没有被删除的预设标签。")
            return

        if not ask_yes_no(
            self,
            "恢复预设标签",
            "确定恢复全部被删除的程序预设标签吗？",
            default_yes=True,
        ):
            return

        self.tag_manager.restore_all_presets()
        self._rebuild_quick_tag_buttons()
        self.log_panel.append("已恢复全部程序预设标签。")

    def _refresh_deletable_tag_combo(self):
        current = self.delete_tag_combo.currentText().strip()
        self.delete_tag_combo.blockSignals(True)
        self.delete_tag_combo.clear()
        self.delete_tag_combo.addItems(self._visible_quick_tags())
        index = self.delete_tag_combo.findText(current)
        if index >= 0:
            self.delete_tag_combo.setCurrentIndex(index)
        self.delete_tag_combo.blockSignals(False)

    # ================================================================
    # 保存路径与冲突处理
    # ================================================================

    def _browse_root(self):
        folder = get_existing_directory(
            self,
            "选择实验数据根目录",
            self.root_path_edit.text().strip(),
        )
        if folder:
            self.root_path_edit.setText(folder)
            self.config_manager.set("default_data_root", folder)

    @staticmethod
    def _check_folder_writable(folder):
        """实际创建一个临时文件，确认保存文件夹可写。"""

        folder = Path(folder)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=".lightfield_write_test_",
                suffix=".tmp",
                dir=folder,
                delete=True,
            ) as handle:
                handle.write("write test")
                handle.flush()
            return True, ""
        except Exception as exc:
            return (
                False,
                f"保存文件夹不可写：{type(exc).__name__}: {exc}",
            )

    def _resolve_duplicate(self, folder, base_name):
        if self.project is not None:
            return self.project.rename_if_needed(self, folder, base_name), {}
        target_spe = Path(folder) / f"{base_name}.spe"
        target_json = Path(folder) / f"{base_name}.json"

        if not target_spe.exists() and not target_json.exists():
            return base_name, {}

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("目标光谱已存在")
        existing_names = [
            path.name for path in (target_spe, target_json) if path.exists()
        ]
        box.setText(
            "目标文件已经存在：\n" + "\n".join(existing_names)
        )
        box.setInformativeText(
            "安全覆盖会先把原文件移出当前 LightField 保存目录并临时改名，"
            "再使用原名称采谱；只有新采谱成功后才删除旧文件。"
            "若采谱失败或按 STOP，原文件会自动恢复。"
        )
        overwrite_button = box.addButton(
            "安全覆盖",
            QMessageBox.ButtonRole.DestructiveRole,
        )
        box.addButton(
            "重命名后采集",
            QMessageBox.ButtonRole.ActionRole,
        )
        cancel_button = box.addButton(
            "取消",
            QMessageBox.ButtonRole.RejectRole,
        )
        box.setDefaultButton(cancel_button)
        box.exec()

        clicked = box.clickedButton()
        if clicked is cancel_button:
            return None, {}

        if clicked is overwrite_button:
            try:
                backup_map = create_safe_backups([target_spe, target_json])
                for original_text, backup_text in backup_map.items():
                    self.log_panel.append(
                        "安全覆盖：已临时移走旧文件 "
                        f"{Path(original_text).name} → {Path(backup_text)}"
                    )
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "无法创建覆盖备份",
                    "为保护原始数据，本次采谱已取消。\n"
                    f"{type(exc).__name__}: {exc}",
                )
                return None, {}
            return base_name, backup_map

        suggestion = suggest_repeat_base_name(base_name, folder)
        while True:
            new_name, accepted = QInputDialog.getText(
                self,
                "重命名后采集",
                "请输入新的完整文件基础名（不含 .spe）：",
                text=suggestion,
            )
            if not accepted:
                return None, {}

            new_name = sanitize_filename_component(
                new_name,
                default=suggestion,
                max_length=210,
            )
            if self.naming_tabs.currentIndex() == 0 and not (
                new_name == base_name or new_name.startswith(base_name + "-repeat")
            ):
                QMessageBox.warning(
                    self,
                    "结构化名称不允许修改实验语义字段",
                    "当前使用结构化命名。为避免文件名与 JSON 中的偏振、样品等实验元数据不一致，"
                    "重命名后采集只允许保留原完整名称，并在末尾追加 -repeat 标记。"
                    "如需修改实验语义字段，请返回结构化命名设置后重新生成文件名。",
                )
                suggestion = suggest_repeat_base_name(base_name, folder)
                continue
            rename_problems = validate_output_path(folder, new_name)
            if rename_problems:
                QMessageBox.warning(
                    self,
                    "新名称不可用",
                    "\n".join(rename_problems),
                )
                suggestion = suggest_repeat_base_name(base_name, folder)
                continue

            candidate_spe = Path(folder) / f"{new_name}.spe"
            candidate_json = Path(folder) / f"{new_name}.json"
            if not candidate_spe.exists() and not candidate_json.exists():
                return new_name, {}

            QMessageBox.warning(
                self,
                "名称仍然重复",
                "同名 SPE 或 JSON 仍然存在，请再次修改。",
            )
            suggestion = suggest_repeat_base_name(new_name, folder)


    def _confirm_acquisition_preflight(self, folder, suffix, scan_count=1, settle_seconds=0.0, angles=None, angle_in_filename=True):
        """Confirm only unusual settings that commonly come from accidental edits."""

        free_bytes = None
        try:
            free_bytes = shutil.disk_usage(Path(folder)).free
        except Exception:
            pass

        warnings = acquisition_preflight_warnings(
            shutter_mode=self.shutter_combo.currentData(),
            exposure_seconds=self.exposure_spin.value(),
            exposures_per_frame=self.exposures_per_frame_spin.value(),
            frames_to_store=self.frames_spin.value(),
            suffix=suffix,
            scan_count=scan_count,
            settle_seconds=settle_seconds,
            angles=angles,
            free_bytes=free_bytes,
            angle_in_filename=angle_in_filename,
        )

        # 采谱前检查安全覆盖事务目录。残留备份文件会作为恢复提示展示给用户，
        # 使新数据写入前可以先确认上一事务的数据完整性。
        backup_root = Path(folder).parent / "_LightField_safe_overwrite_backup"
        try:
            residual_backup_files = [path for path in backup_root.rglob("*") if path.is_file()]
        except Exception:
            residual_backup_files = []
        if residual_backup_files:
            warnings.append(
                "发现上一次“安全覆盖”留下的备份文件。正常完成/终止采谱后这些文件应被自动清理；"
                "请先确认旧数据是否已经恢复，再继续新的采谱。备份目录：" + str(backup_root)
            )

        if not warnings:
            return True

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("请确认采谱设置")
        box.setText("检测到可能由误操作造成的异常设置：")
        box.setInformativeText("\n".join(f"• {item}" for item in warnings) + "\n\n确认无误后再继续采谱。")
        continue_button = box.addButton("确认并继续", QMessageBox.ButtonRole.AcceptRole)
        cancel_button = box.addButton("返回检查", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        return box.clickedButton() is continue_button

    # ================================================================
    # 采谱执行
    # ================================================================

    def _form_values(self):
        experiment_type_number = int(self.experiment_type_spin.value())
        experiment_type_name = self.experiment_type_name_edit.text().strip()
        if experiment_type_name:
            self._experiment_type_names[str(experiment_type_number)] = (
                experiment_type_name
            )
        else:
            self._experiment_type_names.pop(str(experiment_type_number), None)

        return {
            "default_data_root": self.root_path_edit.text().strip(),
            "default_shutter_mode": self.shutter_combo.currentData(),
            "default_exposure_seconds": self.exposure_spin.value(),
            "default_exposures_per_frame": self.exposures_per_frame_spin.value(),
            "default_frame_combination": self.combination_combo.currentData(),
            "default_frames_to_store": self.frames_spin.value(),
            "default_experiment_type_number": experiment_type_number,
            "default_experiment_type_name": experiment_type_name,
            "experiment_type_names": dict(self._experiment_type_names),
            "default_round_mode": (
                "manual" if self.manual_round_radio.isChecked() else "auto"
            ),
            "default_auto_round_start_number": self.auto_round_start_spin.value(),
            "default_manual_round_number": self.manual_round_spin.value(),
            "default_polarization": self.polarization_combo.currentText().strip(),
            "default_sample": self.sample_edit.text().strip(),
            "default_ir_power_mw": None if self.ir_power_spin.value() == self.ir_power_spin.minimum() else self.ir_power_spin.value(),
            "default_ir_power_location": self.ir_power_location_edit.text().strip(),
            "default_nir_power_mw": None if self.nir_power_spin.value() == self.nir_power_spin.minimum() else self.nir_power_spin.value(),
            "default_nir_power_location": self.nir_power_location_edit.text().strip(),
            "default_od_value": self.od_value_edit.text().strip(),
            "default_filter_value": self.filter_value_edit.text().strip(),
            "default_delay": None if self.delay_spin.value() == self.delay_spin.minimum() else self.delay_spin.value(),
        }

    def _save_defaults(self):
        self.config_manager.update_many(self._form_values())

    def _build_metadata(self, base_name, folder, round_number):
        values = self._structured_values()
        naming_mode = "structured" if self.naming_tabs.currentIndex() == 0 else "free"
        base_parts = str(base_name or "").split("-", 2)
        naming_suffix = base_parts[2].strip() if len(base_parts) >= 3 else ""
        if naming_mode == "structured":
            naming_metadata = structured_naming_metadata(values)
        else:
            # 自由命名从本次实际提交的保存文件名解析 metadata，
            # 因此手工修改 SSP/PPP 等标签会同步进入采集元数据。
            naming_metadata = extract_free_naming_metadata(
                naming_suffix,
                structured_values=values,
            )

        # 在采集开始前保存当前已应用的 NIR 设置，避免 LightField 未将
        # WavelengthMapping@laserLine 写入 SPE 时丢失本次采集的已知波长。
        try:
            acquisition_nir_wavelength_nm = float(
                self.config_manager.get("nir_wavelength_nm", 800.0)
            )
            if (
                not math.isfinite(acquisition_nir_wavelength_nm)
                or acquisition_nir_wavelength_nm <= 0
            ):
                acquisition_nir_wavelength_nm = None
        except (TypeError, ValueError):
            acquisition_nir_wavelength_nm = None

        return {
            "experiment_type_number": self.experiment_type_spin.value(),
            "experiment_type_name": self.experiment_type_name_edit.text().strip(),
            "experiment_folder_name": Path(folder).name,
            "round_number": int(round_number),
            "base_name": base_name,
            "output_directory": str(folder),
            "naming_mode": naming_mode,
            "naming_suffix": naming_suffix,
            "naming_metadata_source": (
                "enabled_structured_fields" if naming_mode == "structured" else "parsed_free_filename"
            ),
            "background_type": naming_metadata["background_type"],
            "polarization": naming_metadata["polarization"],
            "sample": naming_metadata["sample"],
            "grating": naming_metadata["grating"],
            "ir_power_mw": naming_metadata["ir_power_mw"],
            "ir_power_location": naming_metadata["ir_power_location"],
            "ir_center_wavenumber_cm": naming_metadata["ir_center_wavenumber_cm"],
            "nir_wavelength_nm": acquisition_nir_wavelength_nm,
            "nir_wavelength_source": (
                "acquisition_setting"
                if acquisition_nir_wavelength_nm is not None
                else ""
            ),
            "nir_power_mw": naming_metadata["nir_power_mw"],
            "nir_power_location": naming_metadata["nir_power_location"],
            "od_value": naming_metadata["od_value"],
            "filter_value": naming_metadata["filter_value"],
            "delay": naming_metadata["delay"],
            "shutter_mode": self.shutter_combo.currentText(),
            "exposure_seconds": self.exposure_spin.value(),
            "exposure_time_meaning": "single LightField exposure time",
            "exposures_per_frame": self.exposures_per_frame_spin.value(),
            "frame_combination": (
                self.combination_combo.currentData()
                if self.exposures_per_frame_spin.value() > 1
                else "none"
            ),
            "frames_to_store": self.frames_spin.value(),
            "acquisition_summary": naming_metadata["acquisition_summary"],
            "lightfield_experiment": self.config_manager.get(
                "default_lightfield_experiment",
                "",
            ),
        }

    def _initial_target_name(self,experiment,round_number,suffix):
        return build_numbered_base_name(experiment,round_number,suffix)

    def start_acquisition(self):
        # is_acquiring 综合 UI 与线程运行状态，确保一次采谱事务完整结束后再启动下一次。
        if self.is_acquiring:
            self.log_panel.append("已有采谱正在进行，请勿重复点击。")
            return

        if self._external_busy():
            QMessageBox.warning(
                self,
                "其他采谱任务正在运行",
                "其他硬件任务正在运行，不能同时开始采谱。",
            )
            return

        if not self.lightfield_controller.is_connected:
            QMessageBox.warning(
                self,
                "LightField 未连接",
                "请先在「硬件与设备」连接 LightField。",
            )
            return

        if not self._check_project_setup():
            return

        root_text = self.root_path_edit.text().strip()
        if not root_text:
            QMessageBox.warning(self, "保存路径为空", "请选择实验数据根目录。")
            return

        root = self.project.root if self.project is not None else Path(root_text).absolute()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            QMessageBox.critical(
                self,
                "无法创建保存目录",
                f"{type(exc).__name__}: {exc}",
            )
            return

        suffix = self._current_suffix()
        experiment_type = self.experiment_type_spin.value()
        experiment_type_name = self.experiment_type_name_edit.text().strip()
        if not experiment_type_name:
            QMessageBox.warning(
                self,
                "实验类型名称为空",
                "请填写实验类型的自定义文件夹名称。\n"
                "文件夹将按“实验类型01-自定义名称”的格式创建。",
            )
            return

        try:
            folder, warnings = self._resolve_experiment_folder_with_confirmation(
                root,
                experiment_type,
                experiment_type_name,
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                "无法创建实验类型文件夹",
                f"{type(exc).__name__}: {exc}",
            )
            return

        if folder is None:
            self.log_panel.append("用户取消了实验类型文件夹选择。")
            return

        for warning in warnings:
            self.log_panel.append(warning)

        try:
            round_number = self._current_round_number(folder, refresh=True)
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "无法计算采集编号", str(exc))
            return
        base_name = self._initial_target_name(experiment_type,round_number,suffix)

        path_problems = validate_output_path(folder, base_name)
        if path_problems:
            QMessageBox.warning(
                self,
                "保存路径过长或不合法",
                "\n".join(path_problems),
            )
            return

        writable, writable_message = self._check_folder_writable(folder)
        if not writable:
            QMessageBox.critical(
                self,
                "保存文件夹不可写",
                writable_message,
            )
            return

        if not self._confirm_acquisition_preflight(folder, suffix):
            self.log_panel.append("用户返回检查采谱设置，本次未开始采谱。")
            return

        try:
            resolved_name, backup_map = self._resolve_duplicate(folder, base_name)
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "采集文件名不可用", str(exc))
            return
        if resolved_name is None:
            self.log_panel.append("用户取消了本次采谱。")
            return
        base_name = resolved_name

        self._save_defaults()
        metadata = self._build_metadata(base_name, folder, round_number)

        request = {
            "output_directory": str(folder),
            "base_name": base_name,
            "shutter_mode": self.shutter_combo.currentData(),
            "exposure_seconds": self.exposure_spin.value(),
            "exposures_per_frame": self.exposures_per_frame_spin.value(),
            "combination_mode": self.combination_combo.currentData(),
            "frames_to_store": self.frames_spin.value(),
            "backup_map": backup_map,
            "metadata": metadata,
        }

        self.log_panel.append(f"目标文件：{folder / (base_name + '.spe')}")
        self.log_panel.append(
            "单次曝光时间 = "
            f"{self.exposure_spin.value():.3f} s；"
            f"每帧曝光次数 = {self.exposures_per_frame_spin.value()}；"
            f"最终保存帧数 = {self.frames_spin.value()}。"
        )

        plan = None
        try:
            self._configure_request(request)
            if self.project is not None:
                plan = self.project.prepare(folder, request, self.project_mode)
            self.acquisition_thread = self._make_thread(request,plan)
            if plan is not None:
                self.acquisition_thread.project_record.connect(self.project_records.update_record)
            self.acquisition_thread.log_message.connect(self.log_panel.append)
            self.acquisition_thread.result_ready.connect(
                self._on_acquisition_result
            )
            self.acquisition_thread.finished.connect(
                self._on_acquisition_thread_finished
            )

            self._set_acquiring_state(True)
            self.acquisition_thread.start()

        except Exception as exc:
            self._set_acquiring_state(False)
            if self.project is not None:
                self.project.launch_failed(plan, exc)
            for restore_message in restore_backups(backup_map):
                self.log_panel.append(restore_message)
            self.acquisition_thread = None
            QMessageBox.critical(
                self,
                "无法启动采谱任务",
                f"{type(exc).__name__}: {exc}",
            )

    def _set_acquiring_state(self, acquiring):
        self._is_acquiring = bool(acquiring)
        self._lock_form(acquiring)
        self.progress_bar.setVisible(acquiring)
        self.stop_button.setEnabled(acquiring)
        self.start_button.setEnabled(
            not acquiring
            and self._path_ready
            and self.lightfield_controller.is_connected
            and not self._project_setup_blocker()
            and not self._external_busy()
        )
        self.acquisition_state_changed.emit(bool(acquiring))

    def _on_acquisition_result(self, result):
        status = str(result.get("status", "error"))
        message = str(result.get("message", ""))
        self.log_panel.append(message)

        if status == "success" and result.get("output_restored") is False:
            QMessageBox.warning(self, "采谱已保存，手动保存设置待恢复", message)
        elif status == "success":
            QMessageBox.information(self, "采谱完成", message)
        elif status == "aborted":
            QMessageBox.warning(
                self,
                "采谱已终止",
                (message if self.project is not None else
                 "当前采谱已停止。实验轮数不会推进，修复异常后可以使用相同名称重新采集。"),
            )
        else:
            QMessageBox.critical(self, "采谱失败", message)

        # 采谱任务完整结束后再恢复控件，保证线程生命周期与界面操作状态一致。

    def _on_acquisition_thread_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.acquisition_thread is finished_thread:
            self.acquisition_thread = None
        stop_running = bool(self.stop_thread is not None and self.stop_thread.isRunning())
        self._set_acquiring_state(stop_running)
        self.update_preview()

    # ================================================================
    # STOP
    # ================================================================

    def request_stop(self):
        if not self._is_acquiring:
            return

        if not ask_yes_no(
            self,
            "终止当前采谱",
            "确定要终止当前采谱吗？\n"
            "停止后，本轮不会被计为成功采谱。",
            warning=True,
        ):
            return

        if self.stop_thread is not None and self.stop_thread.isRunning():
            return

        if self.acquisition_thread is not None and self.project is not None:
            self.acquisition_thread.request_project_stop()
            if not self.lightfield_controller.is_acquiring:
                self.stop_button.setEnabled(False)
                self.log_panel.append("已请求停止，正在等待当前采集流程结束。")
                return
        self.stop_button.setEnabled(False)
        self.log_panel.append("正在向 LightField 发送 STOP 命令...")

        self.stop_thread = StopAcquisitionThread(
            self.lightfield_controller,
            parent=self,
        )
        self.stop_thread.result_ready.connect(self._on_stop_result)
        self.stop_thread.finished.connect(self._on_stop_thread_finished)
        self.stop_thread.start()

    def _on_stop_result(self, ok, message):
        self.log_panel.append(message)
        if not ok and (self.project is None or self.lightfield_controller.is_acquiring):
            QMessageBox.critical(self, "STOP 失败", message)
            if self._is_acquiring:
                self.stop_button.setEnabled(True)

    def _on_stop_thread_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.stop_thread is finished_thread:
            self.stop_thread = None
        # STOP 后由采谱任务结束回调统一恢复空闲状态。
        acquisition_running = bool(
            self.acquisition_thread is not None and self.acquisition_thread.isRunning()
        )
        self._set_acquiring_state(acquisition_running)
