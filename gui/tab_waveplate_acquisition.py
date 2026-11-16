# -*- coding: utf-8 -*-

"""LightField + Kinesis 电动波片架联动采谱页面。"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import Qt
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
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gui.tab_numbered_acquisition import NumberedAcquisitionTab
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
)
from gui.waveplate_thread import (
    KinesisActionThread,
    StopLinkedAcquisitionThread,
    WaveplateScanThread,
)
from utils.acquisition_naming import (
    build_numbered_base_name,
    build_structured_tokens,
    format_angle_token,
    format_waveplate_angle_token,
    normalize_free_suffix,
    sanitize_filename_component,
    scan_next_round_number,
    suggest_repeat_base_name,
    validate_output_path,
)


class WaveplateAcquisitionTab(NumberedAcquisitionTab):
    """电动波片架联动采谱。"""

    def __init__(
        self,
        config_manager,
        lightfield_controller,
        kinesis_controller,
        parent=None,
    ):
        self.kinesis_controller = kinesis_controller
        self.scan_thread = None
        self.kinesis_action_thread = None
        self.linked_stop_thread = None
        self._last_position = None
        super().__init__(
            config_manager=config_manager,
            lightfield_controller=lightfield_controller,
            parent=parent,
        )

    @property
    def is_acquiring(self):
        scan_running = bool(
            self.scan_thread is not None and self.scan_thread.isRunning()
        )
        stop_running = bool(
            self.linked_stop_thread is not None
            and self.linked_stop_thread.isRunning()
        )
        action_running = bool(
            self.kinesis_action_thread is not None
            and self.kinesis_action_thread.isRunning()
        )
        return bool(self._is_acquiring or scan_running or stop_running or action_running)

    # ------------------------------------------------------------------
    # 控件和布局
    # ------------------------------------------------------------------

    def _create_widgets(self):
        super()._create_widgets()
        self.start_button.setText("开始联动采谱")

        self.kinesis_connection_status = QLabel("Kinesis：未连接")
        self.waveplate_serial_label = QLabel("当前设备序列号：未读取")
        self.waveplate_position_label = QLabel("当前位置：未读取")
        self.scan_phase_label = QLabel("联动状态：空闲")
        self.scan_phase_label.setWordWrap(True)

        self.home_button = QPushButton("执行 Homing")
        self.home_button.setStyleSheet(
            """
            QPushButton {
                background-color: #2e7d32;
                color: white;
                font-size: 10.5pt;
                font-weight: bold;
                padding: 7px 16px;
                border-radius: 6px;
            }
            QPushButton:hover { background-color: #1b5e20; }
            QPushButton:disabled {
                background-color: #bdbdbd;
                color: #eeeeee;
            }
            """
        )

        self.manual_move_angle_spin = NoWheelDoubleSpinBox()
        self.manual_move_angle_spin.setRange(-3600.0, 3600.0)
        self.manual_move_angle_spin.setDecimals(3)
        self.manual_move_angle_spin.setSingleStep(1.0)
        self.manual_move_angle_spin.setSuffix(" deg")
        self.manual_move_angle_spin.setFixedWidth(120)
        self.manual_move_angle_spin.setToolTip("手动移动按 Kinesis 当前 Quickest 策略转到等效物理角；跨整圈的连续逻辑角由联动采谱在 Homing 后自动处理。")

        self.manual_move_button = QPushButton("转动到指定角度")
        self.manual_move_button.setToolTip("手动移动使用等效物理角和 Kinesis Quickest 路径；联动采谱才会保留跨 360° 的连续逻辑路径。")

        self.range_mode_radio = QRadioButton("起始点、终点与步长")
        self.sequence_mode_radio = QRadioButton("自定义角度序列")
        self.angle_mode_group = QButtonGroup(self)
        self.angle_mode_group.addButton(self.range_mode_radio)
        self.angle_mode_group.addButton(self.sequence_mode_radio)
        self.range_mode_radio.setChecked(True)

        self.start_angle_spin = NoWheelDoubleSpinBox()
        self.start_angle_spin.setRange(-3600.0, 3600.0)
        self.start_angle_spin.setDecimals(3)
        self.start_angle_spin.setSingleStep(1.0)
        self.start_angle_spin.setSuffix(" deg")

        self.end_angle_spin = NoWheelDoubleSpinBox()
        self.end_angle_spin.setRange(-3600.0, 3600.0)
        self.end_angle_spin.setDecimals(3)
        self.end_angle_spin.setSingleStep(1.0)
        self.end_angle_spin.setSuffix(" deg")

        self.angle_step_spin = NoWheelDoubleSpinBox()
        self.angle_step_spin.setRange(-3600.0, 3600.0)
        self.angle_step_spin.setDecimals(3)
        self.angle_step_spin.setSingleStep(1.0)
        self.angle_step_spin.setSuffix(" deg")

        # 三个角度输入框使用相同宽度
        angle_spin_width = 145

        self.start_angle_spin.setFixedWidth(angle_spin_width)
        self.end_angle_spin.setFixedWidth(angle_spin_width)
        self.angle_step_spin.setFixedWidth(angle_spin_width)

        self.angle_sequence_edit = QLineEdit()
        self.angle_sequence_edit.setPlaceholderText("例如：0, 5, 10, 15, 30")

        self.settle_time_spin = NoWheelDoubleSpinBox()
        self.settle_time_spin.setRange(0.0, 3600.0)
        self.settle_time_spin.setDecimals(3)
        self.settle_time_spin.setSingleStep(0.1)
        self.settle_time_spin.setSuffix(" s")
        self.settle_time_spin.setFixedWidth(130)

        self.angle_sequence_preview = QLabel()
        self.angle_sequence_preview.setWordWrap(True)
        self.angle_sequence_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        # 动态角度词组只在运行时按每个目标角度生成，不加入静态快捷标签。
        self.include_dynamic_angle_check = QCheckBox(
            "预设格式命名中包含每次采谱的动态波片架角度"
        )
        self.include_dynamic_angle_check.setChecked(True)
        self.auto_append_angle_free_check = QCheckBox(
            "自由词组命名中自动追加每次采谱的动态波片架角度"
        )
        self.auto_append_angle_free_check.setChecked(True)

        self.waveplate_type_combo = NoWheelComboBox()
        self.waveplate_type_combo.addItem(
            "不填写（仅显示角度）",
            "",
        )
        self.waveplate_type_combo.addItem(
            "polarizer",
            "polarizer",
        )
        self.waveplate_type_combo.addItem(
            "hwp",
            "hwp",
        )
        self.waveplate_type_combo.addItem(
            "自定义名称",
            "__custom__",
        )
        self.waveplate_type_combo.setToolTip(
            "选择动态角度词组中的波片类型。可生成 15deg、"
            "polarizer 15deg、hwp 15deg，或使用自定义名称。"
        )

        self.waveplate_custom_type_edit = QLineEdit()
        self.waveplate_custom_type_edit.setPlaceholderText(
            "填写自定义名称，例如 qwp"
        )
        self.waveplate_custom_type_edit.setEnabled(False)
        self.waveplate_custom_type_edit.setToolTip(
            "仅在波片类型选择“自定义名称”时启用。"
        )

    def _build_ui(self):
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(8, 8, 8, 8)

        header_layout = QHBoxLayout()
        title_layout = QVBoxLayout()
        title = QLabel("电动波片架联动采谱")
        title.setStyleSheet("font-size: 14.25pt; font-weight: bold;")
        subtitle = QLabel(
            "每次联动开始先执行 Homing，再依次移动到目标角度并等待每次采谱完成。"
        )
        subtitle.setWordWrap(True)
        title_layout.addWidget(title)
        title_layout.addWidget(subtitle)
        header_layout.addLayout(title_layout)
        header_layout.addStretch()
        header_layout.addWidget(self.start_button)
        header_layout.addSpacing(8)
        header_layout.addWidget(self.stop_button)
        outer_layout.addLayout(header_layout)

        status_layout = QHBoxLayout()
        status_layout.addWidget(self.connection_status)
        status_layout.addSpacing(18)
        status_layout.addWidget(self.kinesis_connection_status)
        status_layout.addSpacing(18)
        status_layout.addWidget(self.current_experiment_label)
        status_layout.addStretch()
        outer_layout.addLayout(status_layout)

        device_status_layout = QHBoxLayout()
        device_status_layout.addWidget(self.waveplate_serial_label)
        device_status_layout.addSpacing(18)
        device_status_layout.addWidget(self.waveplate_position_label)
        device_status_layout.addStretch()
        outer_layout.addLayout(device_status_layout)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        scroll.setStyleSheet("QScrollArea { border: none; }")

        self.scroll_content = QWidget()
        content_layout = QVBoxLayout(self.scroll_content)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        content_layout.setSpacing(10)

        content_layout.addWidget(self._build_acquisition_group())
        content_layout.addWidget(self._build_waveplate_group())
        content_layout.addWidget(self._build_numbering_group())
        content_layout.addWidget(self._build_waveplate_naming_group())
        content_layout.addWidget(self._build_preview_group())
        content_layout.addWidget(self.scan_phase_label)
        content_layout.addWidget(self.progress_bar)
        content_layout.addWidget(QLabel("日志："))
        content_layout.addWidget(self.log_panel)

        scroll.setWidget(self.scroll_content)
        outer_layout.addWidget(scroll, 1)

        safe_exit_layout = QHBoxLayout()
        safe_exit_layout.setContentsMargins(4, 0, 4, 0)
        safe_exit_layout.addWidget(self.safe_exit_button)
        outer_layout.addLayout(safe_exit_layout)

    def _build_waveplate_group(self):
        group = QGroupBox("电动波片架设置")
        self._apply_group_title_style(group)
        layout = QGridLayout(group)

        layout.addWidget(QLabel("设备序列号："), 0, 0)
        layout.addWidget(self.waveplate_serial_label, 0, 1, 1, 3)
        layout.addWidget(self.home_button, 0, 4)

        manual_move_layout = QHBoxLayout()
        manual_move_layout.setContentsMargins(0, 0, 0, 0)
        manual_move_layout.setSpacing(6)
        manual_move_layout.addWidget(QLabel("目标角度："))
        manual_move_layout.addWidget(self.manual_move_angle_spin)
        manual_move_layout.addWidget(self.manual_move_button)
        layout.addLayout(manual_move_layout, 0, 5)

        layout.addWidget(
            self.range_mode_radio,
            1,
            0,
            alignment=Qt.AlignmentFlag.AlignLeft,
        )

        angle_range_layout = QHBoxLayout()
        angle_range_layout.setContentsMargins(0, 0, 0, 0)
        angle_range_layout.setSpacing(8)

        start_angle_label = QLabel("起始角度：")
        end_angle_label = QLabel("终止角度：")
        angle_step_label = QLabel("步长：")

        angle_range_layout.addWidget(start_angle_label)
        angle_range_layout.addWidget(self.start_angle_spin)

        angle_range_layout.addSpacing(18)

        angle_range_layout.addWidget(end_angle_label)
        angle_range_layout.addWidget(self.end_angle_spin)

        angle_range_layout.addSpacing(18)

        angle_range_layout.addWidget(angle_step_label)
        angle_range_layout.addWidget(self.angle_step_spin)

        multi_turn_note = QLabel(
            "跨一整圈可将终止角写成起始角 + 360°，例如 150° → 510°；"
            "联动采谱会保留连续逻辑角，并把 360° 映射为等效物理角 0°，"
            "同时自动分段保证跨圈方向。"
        )
        multi_turn_note.setWordWrap(True)
        multi_turn_note.setStyleSheet("color:#8a4b08;")
        multi_turn_note.setToolTip(
            "诊断确认当前 KDC101 + PRM1-Z8 使用 RotationalRange + Quickest。"
            "联动采谱在 Homing 后维护连续逻辑角；硬件目标会映射到 0~360°，"
            "跨圈时自动拆成小于 180° 的中间段，避免 0° 与 360° 被误判。"
            "文件名、元数据和后续分析仍保留原始连续逻辑角。"
        )
        angle_range_layout.addSpacing(18)
        angle_range_layout.addWidget(multi_turn_note, 1)

        # 所有控件保持靠左，剩余空间留在最右侧
        angle_range_layout.addStretch()

        layout.addLayout(
            angle_range_layout,
            1,
            1,
            1,
            6,
        )

        layout.addWidget(self.sequence_mode_radio, 2, 0)
        layout.addWidget(self.angle_sequence_edit, 2, 1, 1, 6)

        layout.addWidget(
            QLabel("到位后稳定等待："),
            3,
            0,
        )

        settle_row_layout = QHBoxLayout()
        settle_row_layout.setContentsMargins(0, 0, 0, 0)
        settle_row_layout.setSpacing(10)

        settle_row_layout.addWidget(
            self.settle_time_spin
        )

        settle_note = QLabel(
            "波片架移动完成并等待该时间后，才开始 LightField 采谱。"
        )
        settle_note.setWordWrap(False)

        settle_row_layout.addWidget(
            settle_note
        )

        # 多余空间全部留在最右侧，输入框和说明文字保持靠左
        settle_row_layout.addStretch()

        layout.addLayout(
            settle_row_layout,
            3,
            1,
            1,
            6,
        )

        layout.addWidget(QLabel("角度序列预览："), 4, 0)
        layout.addWidget(self.angle_sequence_preview, 4, 1, 1, 6)
        layout.setColumnStretch(1, 1)
        return group

    def _build_waveplate_naming_group(self):
        group = super()._build_naming_group()
        layout = group.layout()

        dynamic_box = QGroupBox("波片架角度动态命名")
        dynamic_layout = QGridLayout(dynamic_box)
        dynamic_layout.addWidget(self.include_dynamic_angle_check, 0, 0, 1, 2)
        dynamic_layout.addWidget(self.auto_append_angle_free_check, 1, 0, 1, 2)
        dynamic_layout.addWidget(QLabel("波片类型："), 2, 0)

        waveplate_type_layout = QHBoxLayout()
        waveplate_type_layout.addWidget(self.waveplate_type_combo)
        waveplate_type_layout.addWidget(
            self.waveplate_custom_type_edit,
            1,
        )
        dynamic_layout.addLayout(waveplate_type_layout, 2, 1)
        dynamic_layout.setColumnStretch(1, 1)

        dynamic_note = QLabel(
            "角度词组由程序按当前目标位置自动生成。不填写时显示 15deg；"
            "选择 polarizer 或 hwp 时分别显示 polarizer 15deg 或 hwp 15deg；"
            "选择自定义名称后，可生成例如 qwp 15deg。该设置同时作用于"
            "预设格式命名和自由词组动态命名。 "
        )
        dynamic_note.setWordWrap(True)
        dynamic_layout.addWidget(dynamic_note, 3, 0, 1, 2)

        angle_metadata_note = QLabel(
            "* 同名 JSON 和 acquisition_manifest.csv 还会记录目标角度、"
            "实际到位角度、波片架序列号以及当前角度在联动序列中的位置，"
            "便于后续数据分析自动识别。"
        )
        angle_metadata_note.setWordWrap(True)
        angle_metadata_note.setStyleSheet("color: #c62828;")

        layout.addWidget(dynamic_box)
        layout.addWidget(angle_metadata_note)
        return group

    # ------------------------------------------------------------------
    # 默认值和信号
    # ------------------------------------------------------------------

    def _connect_signals(self):
        super()._connect_signals()
        self.home_button.clicked.connect(self._start_manual_homing)
        self.manual_move_button.clicked.connect(self._start_manual_move)
        self.range_mode_radio.toggled.connect(self._update_angle_mode_state)
        self.sequence_mode_radio.toggled.connect(self._update_angle_mode_state)
        self.include_dynamic_angle_check.toggled.connect(self._on_naming_changed)
        self.auto_append_angle_free_check.toggled.connect(self._on_naming_changed)
        self.waveplate_type_combo.currentIndexChanged.connect(
            self._update_waveplate_type_state
        )
        self.waveplate_custom_type_edit.textChanged.connect(
            self._on_naming_changed
        )

        for widget in (
            self.start_angle_spin,
            self.end_angle_spin,
            self.angle_step_spin,
            self.settle_time_spin,
        ):
            widget.valueChanged.connect(self._on_angle_settings_changed)
        self.angle_sequence_edit.textChanged.connect(self._on_angle_settings_changed)

    def _load_defaults(self):
        super()._load_defaults()
        self.start_angle_spin.setValue(
            float(self.config_manager.get("waveplate_default_start_angle_deg", 0.0))
        )
        self.end_angle_spin.setValue(
            float(self.config_manager.get("waveplate_default_end_angle_deg", 0.0))
        )
        self.angle_step_spin.setValue(
            float(self.config_manager.get("waveplate_default_step_angle_deg", 1.0))
        )
        self.angle_sequence_edit.setText(
            str(
                self.config_manager.get(
                    "waveplate_default_custom_angles", ""
                )
            )
        )
        self.manual_move_angle_spin.setValue(
            float(self.config_manager.get("waveplate_manual_target_angle_deg", 0.0))
        )
        self.settle_time_spin.setValue(
            float(self.config_manager.get("waveplate_settle_seconds", 1.0))
        )
        if self.config_manager.get("waveplate_angle_mode", "range") == "sequence":
            self.sequence_mode_radio.setChecked(True)
        else:
            self.range_mode_radio.setChecked(True)
        self.include_dynamic_angle_check.setChecked(
            bool(self.config_manager.get("waveplate_include_angle_structured", True))
        )
        self.auto_append_angle_free_check.setChecked(
            bool(self.config_manager.get("waveplate_append_angle_free", True))
        )
        waveplate_type = str(
            self.config_manager.get("waveplate_type_token", "")
        ).strip()
        type_index = self.waveplate_type_combo.findData(waveplate_type)

        if type_index >= 0:
            self.waveplate_type_combo.setCurrentIndex(type_index)
            self.waveplate_custom_type_edit.clear()
        else:
            custom_index = self.waveplate_type_combo.findData("__custom__")
            self.waveplate_type_combo.setCurrentIndex(custom_index)
            self.waveplate_custom_type_edit.setText(waveplate_type)

        self._update_waveplate_type_state()
        self._update_angle_mode_state()
        self._update_angle_preview()

    def _update_waveplate_type_state(self, index=None):
        """根据选项启用或禁用自定义波片名称输入框。"""

        use_custom = (
            self.waveplate_type_combo.currentData()
            == "__custom__"
        )
        self.waveplate_custom_type_edit.setEnabled(use_custom)
        self._on_naming_changed()

    def _current_waveplate_type_token(self):
        """返回实际用于文件名、JSON 和 CSV 的波片类型词组。"""

        selected_data = str(
            self.waveplate_type_combo.currentData() or ""
        )
        if selected_data != "__custom__":
            return selected_data

        return sanitize_filename_component(
            self.waveplate_custom_type_edit.text().strip(),
            default="",
            max_length=50,
        )

    def _update_angle_mode_state(self, checked=None):
        use_range = self.range_mode_radio.isChecked()
        self.start_angle_spin.setEnabled(use_range)
        self.end_angle_spin.setEnabled(use_range)
        self.angle_step_spin.setEnabled(use_range)
        self.angle_sequence_edit.setEnabled(not use_range)
        self._on_angle_settings_changed()

    def _on_angle_settings_changed(self, _value=None):
        self._update_angle_preview()
        self.update_preview()

    def _preset_quick_tags(self):
        """在自由词组快捷标签中加入波片类型，不加入固定角度。"""

        tags = list(super()._preset_quick_tags())
        for tag in ("polarizer", "hwp"):
            if tag not in tags:
                tags.append(tag)
        return tags

    # ------------------------------------------------------------------
    # 角度解析和命名
    # ------------------------------------------------------------------

    def _angles_from_range(self):
        start = Decimal(str(self.start_angle_spin.value()))
        end = Decimal(str(self.end_angle_spin.value()))
        step = Decimal(str(self.angle_step_spin.value()))

        if step == 0:
            raise ValueError("角度步长不能为 0")
        if start < end and step < 0:
            raise ValueError("起始角度小于终止角度时，步长必须为正数")
        if start > end and step > 0:
            raise ValueError("起始角度大于终止角度时，步长必须为负数")

        values = []
        current = start
        maximum_count = 10000
        if step > 0:
            while current <= end:
                values.append(float(current))
                current += step
                if len(values) > maximum_count:
                    raise ValueError("角度数量超过 10000，请增大步长")
        else:
            while current >= end:
                values.append(float(current))
                current += step
                if len(values) > maximum_count:
                    raise ValueError("角度数量超过 10000，请增大步长绝对值")
        return values

    def _angles_from_text(self):
        text = self.angle_sequence_edit.text().strip()
        if not text:
            raise ValueError("自定义角度序列为空")
        pieces = [
            piece.strip()
            for piece in re.split(r"[,，;；]+", text)
            if piece.strip()
        ]
        if not pieces:
            raise ValueError("没有读取到有效角度")

        values = []
        for piece in pieces:
            try:
                values.append(float(Decimal(piece)))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(f"无法识别角度：{piece}") from exc
        return values

    def current_angles(self, strict=True):
        try:
            values = (
                self._angles_from_range()
                if self.range_mode_radio.isChecked()
                else self._angles_from_text()
            )
            if not values:
                raise ValueError("角度序列为空")
            if len(values) > 10000:
                raise ValueError("角度数量超过 10000，请检查步长或自定义角度序列")
            non_finite = [value for value in values if not math.isfinite(float(value))]
            if non_finite:
                raise ValueError("角度序列中存在 NaN 或无穷大，无法发送给 Kinesis")
            return values
        except Exception:
            if strict:
                raise
            return []

    def _update_angle_preview(self):
        try:
            angles = self.current_angles(strict=True)
            preview = ", ".join(format_angle_token(value) for value in angles)
            self.angle_sequence_preview.setText(
                f"{preview}\n共 {len(angles)} 个角度；正式开始时会先执行一次 Homing。"
            )
            self.angle_sequence_preview.setStyleSheet("color: #333333;")
        except Exception as exc:
            self.angle_sequence_preview.setText(f"角度设置错误：{exc}")
            self.angle_sequence_preview.setStyleSheet("color: #c62828;")

    def _dynamic_angle_token(self, angle_deg):
        return format_waveplate_angle_token(
            angle_deg,
            self._current_waveplate_type_token(),
        )

    def _suffix_for_angle(self, angle_deg):
        angle_token = self._dynamic_angle_token(angle_deg)

        if self.naming_tabs.currentIndex() == 0:
            tokens = build_structured_tokens(self._structured_values())
            if self.include_dynamic_angle_check.isChecked():
                tokens.append(angle_token)
            return "-".join(token for token in tokens if token)

        suffix = normalize_free_suffix(self.free_suffix_edit.text())
        if self.auto_append_angle_free_check.isChecked():
            suffix = f"{suffix}-{angle_token}" if suffix else angle_token
        return normalize_free_suffix(suffix)

    def _current_suffix(self):
        angles = self.current_angles(strict=False)
        if not angles:
            return super()._current_suffix()
        return self._suffix_for_angle(angles[0])

    def update_preview(self):
        super().update_preview()
        try:
            angles = self.current_angles(strict=True)
            first = self._dynamic_angle_token(angles[0])
            existing = self.preview_warning.text().strip()
            note = (
                f"当前预览对应第一个目标角度 {first}；联动运行时会按每个角度动态生成文件名。"
            )
            self.preview_warning.setText(
                f"{existing}\n{note}" if existing else note
            )
        except Exception as exc:
            existing = self.preview_warning.text().strip()
            message = f"角度设置错误：{exc}"
            self.preview_warning.setText(
                f"{existing}\n{message}" if existing else message
            )

    # ------------------------------------------------------------------
    # 状态和 Homing
    # ------------------------------------------------------------------

    def _refresh_connection_status(self):
        lf_connected = bool(
            self.lightfield_controller is not None
            and self.lightfield_controller.is_connected
        )
        kin_connected = bool(
            self.kinesis_controller is not None
            and self.kinesis_controller.is_connected
        )

        self.connection_status.setText(
            "LightField：已连接" if lf_connected else "LightField：未连接"
        )
        self.kinesis_connection_status.setText(
            "Kinesis：已连接" if kin_connected else "Kinesis：未连接"
        )
        serial = (
            self.kinesis_controller.serial_number
            if self.kinesis_controller is not None
            else "未读取"
        )
        self.waveplate_serial_label.setText(f"当前设备序列号：{serial}")

        experiment_name = str(
            self.config_manager.get("default_lightfield_experiment", "")
        ).strip()
        self.current_experiment_label.setText(
            f"当前实验：{experiment_name or ('已连接，未记录实验名' if lf_connected else '未读取')}"
        )

        idle = not self.is_acquiring and not self._external_busy()
        self.start_button.setEnabled(lf_connected and kin_connected and idle)
        self.home_button.setEnabled(kin_connected and idle)
        self.manual_move_button.setEnabled(kin_connected and idle)
        self.manual_move_angle_spin.setEnabled(kin_connected and idle)

    def _verify_kinesis_connection(self, show_dialog=True):
        """校验 Kinesis 实时通信状态，并同步界面连接状态。"""

        if self.kinesis_controller is None:
            message = "Kinesis 控制器未初始化。"
            self.kinesis_connection_status.setText("Kinesis：未连接")
            if show_dialog:
                QMessageBox.warning(self, "Kinesis 未连接", message)
            return False

        try:
            ok, message = self.kinesis_controller.verify_connection()
        except Exception as exc:
            ok = False
            message = f"Kinesis 连接检查失败：{type(exc).__name__}: {exc}"

        self.log_panel.append(str(message))
        if ok:
            self.kinesis_connection_status.setText("Kinesis：已连接")
            return True

        self.kinesis_connection_status.setText("Kinesis：未连接")
        self.start_button.setEnabled(False)
        self.home_button.setEnabled(False)
        self.manual_move_button.setEnabled(False)
        self.manual_move_angle_spin.setEnabled(False)
        if show_dialog:
            QMessageBox.warning(
                self,
                "Kinesis 未连接",
                "Kinesis 控制器当前不可通信。请检查控制器电源和 USB 连接，"
                "然后返回第一页重新点击“连接 Kinesis”。\n\n"
                f"详细信息：{message}",
            )
        return False

    def _start_manual_homing(self):
        if self.is_acquiring:
            return
        if self._external_busy():
            QMessageBox.warning(
                self,
                "其他采谱任务正在运行",
                "普通编号采谱正在运行。请在本次采谱结束后再执行 Homing。",
            )
            return
        if not self._verify_kinesis_connection(show_dialog=True):
            return

        self.home_button.setEnabled(False)
        self.manual_move_button.setEnabled(False)
        self.manual_move_angle_spin.setEnabled(False)
        self.start_button.setEnabled(False)
        self.scan_phase_label.setText("联动状态：正在手动 Homing...")
        self.log_panel.append("正在执行手动 Homing...")
        self.kinesis_action_thread = KinesisActionThread(
            self.kinesis_controller,
            "home",
            parent=self,
            timeout_seconds=120.0,
        )
        self.kinesis_action_thread.result_ready.connect(
            self._on_manual_homing_result
        )
        self.kinesis_action_thread.finished.connect(
            self._on_kinesis_action_finished
        )
        self.kinesis_action_thread.start()

    def _on_manual_homing_result(self, ok, message, position):
        self.log_panel.append(message)
        if position is not None:
            self._update_position(float(position))
        self.scan_phase_label.setText(
            "联动状态：Homing 完成" if ok else "联动状态：Homing 失败"
        )
        if not ok:
            QMessageBox.critical(self, "Homing 失败", message)

    def _start_manual_move(self):
        if self.is_acquiring:
            return
        if self._external_busy():
            QMessageBox.warning(
                self,
                "其他采谱任务正在运行",
                "普通编号采谱正在运行。请在本次采谱结束后再转动波片架。",
            )
            return
        if not self._verify_kinesis_connection(show_dialog=True):
            return

        target_angle = float(self.manual_move_angle_spin.value())
        self._save_defaults()
        self.home_button.setEnabled(False)
        self.manual_move_button.setEnabled(False)
        self.manual_move_angle_spin.setEnabled(False)
        self.start_button.setEnabled(False)
        self.scan_phase_label.setText(
            f"联动状态：正在转动到 {target_angle:.3f}°..."
        )
        self.log_panel.append(f"正在将波片架转动到 {target_angle:.3f}°...")
        self.kinesis_action_thread = KinesisActionThread(
            self.kinesis_controller,
            "move",
            parent=self,
            angle_deg=target_angle,
            timeout_seconds=120.0,
        )
        self.kinesis_action_thread.result_ready.connect(
            self._on_manual_move_result
        )
        self.kinesis_action_thread.finished.connect(
            self._on_kinesis_action_finished
        )
        self.kinesis_action_thread.start()

    def _on_manual_move_result(self, ok, message, position):
        self.log_panel.append(message)
        if position is not None:
            self._update_position(float(position))
        self.scan_phase_label.setText(
            "联动状态：指定角度移动完成"
            if ok
            else "联动状态：指定角度移动未完成"
        )
        if not ok:
            QMessageBox.warning(self, "波片架移动未完成", message)

    def _on_kinesis_action_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.kinesis_action_thread is finished_thread:
            self.kinesis_action_thread = None
        self._refresh_connection_status()

    def _update_position(self, position):
        self._last_position = float(position)
        self.waveplate_position_label.setText(
            f"当前位置：{self._last_position:.3f}°"
        )

    # ------------------------------------------------------------------
    # 默认值与元数据
    # ------------------------------------------------------------------

    def _save_defaults(self):
        super()._save_defaults()
        settings = {
            "waveplate_angle_mode": (
                "range" if self.range_mode_radio.isChecked() else "sequence"
            ),
            "waveplate_default_start_angle_deg": self.start_angle_spin.value(),
            "waveplate_default_end_angle_deg": self.end_angle_spin.value(),
            "waveplate_default_step_angle_deg": self.angle_step_spin.value(),
            "waveplate_default_custom_angles": self.angle_sequence_edit.text().strip(),
            "waveplate_manual_target_angle_deg": self.manual_move_angle_spin.value(),
            "waveplate_settle_seconds": self.settle_time_spin.value(),
            "waveplate_include_angle_structured": self.include_dynamic_angle_check.isChecked(),
            "waveplate_append_angle_free": self.auto_append_angle_free_check.isChecked(),
            "waveplate_type_token": self._current_waveplate_type_token(),
        }
        self.config_manager.update_many(settings)

    # ------------------------------------------------------------------
    # 联动执行
    # ------------------------------------------------------------------

    def start_acquisition(self):
        if self.is_acquiring:
            self.log_panel.append("已有联动任务正在运行，请勿重复点击。")
            return
        if self._external_busy():
            QMessageBox.warning(
                self,
                "其他采谱任务正在运行",
                "普通编号采谱正在运行，不能同时开始波片架联动采谱。",
            )
            return
        if not self.lightfield_controller.is_connected:
            QMessageBox.warning(self, "LightField 未连接", "请先在第一页连接 LightField。")
            return
        if not self._verify_kinesis_connection(show_dialog=True):
            return

        if (
            self.waveplate_type_combo.currentData() == "__custom__"
            and not self.waveplate_custom_type_edit.text().strip()
        ):
            QMessageBox.warning(
                self,
                "自定义波片名称为空",
                "当前选择了“自定义名称”，请填写波片类型名称后再开始联动采谱。",
            )
            return

        try:
            angles = self.current_angles(strict=True)
        except Exception as exc:
            QMessageBox.warning(self, "角度设置错误", str(exc))
            return

        root_text = self.root_path_edit.text().strip()
        if not root_text:
            QMessageBox.warning(self, "保存路径为空", "请选择实验数据根目录。")
            return
        root = Path(root_text)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            QMessageBox.critical(self, "无法创建保存目录", f"{type(exc).__name__}: {exc}")
            return

        experiment_type = self.experiment_type_spin.value()
        experiment_type_name = self.experiment_type_name_edit.text().strip()
        if not experiment_type_name:
            QMessageBox.warning(
                self,
                "实验类型名称为空",
                "请填写实验类型的自定义文件夹名称。",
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
            return
        for warning in warnings:
            self.log_panel.append(warning)

        writable, writable_message = self._check_folder_writable(folder)
        if not writable:
            QMessageBox.critical(self, "保存文件夹不可写", writable_message)
            return

        angle_in_filename = (
            self.include_dynamic_angle_check.isChecked()
            if self.naming_tabs.currentIndex() == 0
            else self.auto_append_angle_free_check.isChecked()
        )
        if not self._confirm_acquisition_preflight(
            folder,
            self._suffix_for_angle(angles[0]),
            scan_count=len(angles),
            settle_seconds=self.settle_time_spin.value(),
            angles=angles,
            angle_in_filename=angle_in_filename,
        ):
            self.log_panel.append("用户返回检查联动采谱设置，本次任务未开始。")
            return

        if self.manual_round_radio.isChecked():
            first_round = int(self.manual_round_spin.value())
        else:
            first_round = scan_next_round_number(
                folder,
                experiment_type,
                start_number=self.auto_round_start_spin.value(),
            )
        first_base = build_numbered_base_name(
            experiment_type,
            first_round,
            self._suffix_for_angle(angles[0]),
        )
        problems = validate_output_path(folder, first_base)
        if problems:
            QMessageBox.warning(self, "保存路径过长或不合法", "\n".join(problems))
            return

        self._save_defaults()
        metadata_base = self._build_metadata(first_base, folder, first_round)
        metadata_base.update(
            {
                "naming_mode": (
                    "structured" if self.naming_tabs.currentIndex() == 0 else "free"
                ),
                "waveplate_serial_number": self.kinesis_controller.serial_number,
                "waveplate_type": self._current_waveplate_type_token(),
            }
        )

        request = {
            "output_directory": str(folder),
            "experiment_type_number": int(experiment_type),
            "round_mode": (
                "manual" if self.manual_round_radio.isChecked() else "auto"
            ),
            "auto_round_start": int(self.auto_round_start_spin.value()),
            "manual_round_start": int(self.manual_round_spin.value()),
            "angles": angles,
            "angle_selection_mode": (
                "range" if self.range_mode_radio.isChecked() else "sequence"
            ),
            "settle_seconds": self.settle_time_spin.value(),
            "home_timeout_seconds": 120.0,
            "move_timeout_seconds": 120.0,
            "naming_mode": (
                "structured" if self.naming_tabs.currentIndex() == 0 else "free"
            ),
            "structured_values": self._structured_values(),
            "free_suffix": self.free_suffix_edit.text().strip(),
            "include_dynamic_angle": self.include_dynamic_angle_check.isChecked(),
            "auto_append_angle_free": self.auto_append_angle_free_check.isChecked(),
            "waveplate_type_token": self._current_waveplate_type_token(),
            "shutter_mode": self.shutter_combo.currentData(),
            "exposure_seconds": self.exposure_spin.value(),
            "exposures_per_frame": self.exposures_per_frame_spin.value(),
            "combination_mode": self.combination_combo.currentData(),
            "frames_to_store": self.frames_spin.value(),
            "metadata_base": metadata_base,
        }

        self.log_panel.append(
            f"准备开始联动采谱：共 {len(angles)} 个角度，保存到 {folder}"
        )
        self.scan_thread = WaveplateScanThread(
            self.lightfield_controller,
            self.kinesis_controller,
            request,
            parent=self,
        )
        self.scan_thread.log_message.connect(self.log_panel.append)
        self.scan_thread.phase_changed.connect(self._on_scan_phase_changed)
        self.scan_thread.progress_changed.connect(self._on_scan_progress_changed)
        self.scan_thread.position_changed.connect(self._update_position)
        self.scan_thread.duplicate_requested.connect(self._on_duplicate_requested)
        self.scan_thread.result_ready.connect(self._on_scan_result)
        self.scan_thread.finished.connect(self._on_scan_thread_finished)

        self.progress_bar.setRange(0, len(angles))
        self.progress_bar.setValue(0)
        self._set_acquiring_state(True)
        self.scan_thread.start()

    def _set_acquiring_state(self, acquiring):
        self._is_acquiring = bool(acquiring)
        self.scroll_content.setEnabled(not acquiring)
        self.progress_bar.setVisible(acquiring)
        self.stop_button.setEnabled(acquiring)
        kinesis_idle = not acquiring and self.kinesis_controller.is_connected
        self.home_button.setEnabled(kinesis_idle)
        self.manual_move_button.setEnabled(kinesis_idle)
        self.manual_move_angle_spin.setEnabled(kinesis_idle)
        self.start_button.setEnabled(
            not acquiring
            and self.lightfield_controller.is_connected
            and self.kinesis_controller.is_connected
            and not self._external_busy()
        )
        self.acquisition_state_changed.emit(bool(acquiring))

    def _on_scan_phase_changed(self, message):
        self.scan_phase_label.setText(f"联动状态：{message}")

    def _on_scan_progress_changed(self, index, total, angle, round_number):
        self.progress_bar.setRange(0, int(total))
        self.progress_bar.setValue(max(0, int(index) - 1))
        self.scan_phase_label.setText(
            f"联动状态：第 {index}/{total} 个角度，目标 {angle:.3f}°，"
            f"实验轮数 {round_number:02d}"
        )

    def _on_duplicate_requested(self, payload):
        if self.scan_thread is None:
            return

        folder = Path(payload["folder"])
        base_name = str(payload["base_name"])
        angle = float(payload["angle_deg"])
        index = int(payload["index"])
        total = int(payload["total"])

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("联动采谱目标文件已存在")
        box.setText(
            f"第 {index}/{total} 个角度（{angle:.3f}°）的目标文件已经存在：\n"
            f"{base_name}.spe"
        )
        box.setInformativeText(
            "波片架将保持停止，LightField 不会开始本次采谱。"
            "请选择安全覆盖、重命名后继续，或终止整个联动任务。"
        )
        overwrite_button = box.addButton(
            "安全覆盖", QMessageBox.ButtonRole.DestructiveRole
        )
        box.addButton(
            "重命名后继续", QMessageBox.ButtonRole.ActionRole
        )
        cancel_button = box.addButton(
            "终止整个联动", QMessageBox.ButtonRole.RejectRole
        )
        box.setDefaultButton(cancel_button)
        box.exec()

        clicked = box.clickedButton()
        if clicked is overwrite_button:
            self.scan_thread.provide_duplicate_resolution({"action": "overwrite"})
            return
        if clicked is cancel_button:
            self.scan_thread.provide_duplicate_resolution({"action": "cancel"})
            return

        suggestion = suggest_repeat_base_name(base_name, folder)
        while True:
            new_name, accepted = QInputDialog.getText(
                self,
                "重命名后继续联动采谱",
                "请输入新的完整文件基础名（不含 .spe）：",
                text=suggestion,
            )
            if not accepted:
                self.scan_thread.provide_duplicate_resolution({"action": "cancel"})
                return
            new_name = sanitize_filename_component(
                new_name,
                default=suggestion,
                max_length=210,
            )
            problems = validate_output_path(folder, new_name)
            if problems:
                QMessageBox.warning(self, "新名称不可用", "\n".join(problems))
                continue
            if (folder / f"{new_name}.spe").exists() or (
                folder / f"{new_name}.json"
            ).exists():
                QMessageBox.warning(self, "名称仍然重复", "请再次修改文件名。")
                suggestion = suggest_repeat_base_name(new_name, folder)
                continue
            self.scan_thread.provide_duplicate_resolution(
                {"action": "rename", "base_name": new_name}
            )
            return

    def _on_scan_result(self, result):
        status = str(result.get("status", "error"))
        message = str(result.get("message", ""))
        completed = int(result.get("completed_count", 0))
        total = int(result.get("planned_count", 0))
        failed = int(result.get("failed_count", 0))

        self.log_panel.append(message)
        self.progress_bar.setValue(completed)
        # 联动任务完整结束后再恢复采谱控件，保证一次操作对应一个完整任务周期。

        detail = (
            f"计划角度：{total}\n成功采集：{completed}\n失败：{failed}\n\n{message}"
        )
        if status == "success":
            QMessageBox.information(self, "联动采谱完成", detail)
        elif status == "aborted":
            QMessageBox.warning(self, "联动采谱已终止", detail)
        else:
            QMessageBox.critical(self, "联动采谱失败", detail)

    def _on_scan_thread_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.scan_thread is finished_thread:
            self.scan_thread = None
        other_running = bool(
            (self.linked_stop_thread is not None and self.linked_stop_thread.isRunning())
            or (self.kinesis_action_thread is not None and self.kinesis_action_thread.isRunning())
        )
        self._set_acquiring_state(other_running)
        self.update_preview()
        self._refresh_connection_status()

    # ------------------------------------------------------------------
    # STOP
    # ------------------------------------------------------------------

    def request_stop(self):
        if not self._is_acquiring:
            return

        if not ask_yes_no(
            self,
            "终止当前联动采谱",
            "确定要终止当前联动采谱吗？\n"
            "程序将停止当前 LightField 采谱、停止波片架运动，"
            "并且不再执行后续角度。",
            warning=True,
        ):
            return

        if self.scan_thread is not None:
            self.scan_thread.request_stop()

        if self.linked_stop_thread is not None and self.linked_stop_thread.isRunning():
            return

        self.stop_button.setEnabled(False)
        self.log_panel.append("正在同时停止 LightField 采谱和 Kinesis 运动...")
        self.linked_stop_thread = StopLinkedAcquisitionThread(
            self.lightfield_controller,
            self.kinesis_controller,
            parent=self,
        )
        self.linked_stop_thread.result_ready.connect(self._on_linked_stop_result)
        self.linked_stop_thread.finished.connect(self._on_linked_stop_finished)
        self.linked_stop_thread.start()

    def _on_linked_stop_result(self, ok, message):
        self.log_panel.append(message)
        if not ok:
            QMessageBox.critical(self, "STOP 未完全成功", message)
            if self._is_acquiring:
                self.stop_button.setEnabled(True)

    def _on_linked_stop_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.linked_stop_thread is finished_thread:
            self.linked_stop_thread = None
        # STOP 请求提交后由联动任务结束回调统一恢复空闲状态。
        scan_running = bool(self.scan_thread is not None and self.scan_thread.isRunning())
        self._set_acquiring_state(scan_running)
