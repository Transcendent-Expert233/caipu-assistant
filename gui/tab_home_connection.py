# -*- coding: utf-8 -*-

from sqlite3 import Error as SQLiteError
from hardware.lightfield_service import pending_release_details

from infrastructure.project.files import ProjectError
from app_info import APP_NAME, APP_VERSION
from utils.app_paths import resource_path

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QPixmap, QDesktopServices
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QGroupBox,
    QRadioButton,
    QButtonGroup,
    QScrollArea,
    QSizePolicy,
    QProgressBar,
    QMessageBox,
)

from gui.project_manager.sections import SECTIONS
from gui.widgets import theme
from gui.widgets.action_icons import decorate
from gui.widgets.device_status_badge import DeviceStatusBadge
from gui.widgets.exit_confirmation import device_status
from gui.widgets.button_styles import (
    style_primary_action_button,
)

from gui.widgets.scroll_layout import configure_page_scroll_area

from gui.widgets.file_dialogs import get_existing_directory

from gui.widgets.log_panel import LogPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
)
from gui.device_connect_thread import DeviceConnectThread
from gui.widgets.ui_layouts import add_left_aligned_action_row


class HomeConnectionTab(QWidget):
    # 安全释放完成后通知主窗口
    safe_exit_completed = Signal()

    # 开始重新连接硬件后，通知主窗口取消“已安全退出”状态
    resources_activated = Signal()

    # 第一页光谱仪设置同步到普通采谱页
    grating_changed = Signal(str)
    ir_center_changed = Signal(float)
    project_setup_changed = Signal()

    def __init__(
        self,
        config_manager,
        lightfield_controller=None,
        kinesis_controller=None,
        parent=None,
        *,
        project_setup=None,
    ):
        # 必须首先初始化 QWidget 基类
        super().__init__(parent)

        self.config_manager = config_manager
        self.project_setup = project_setup
        self.stage_panel = None
        self.ell_panel = None
        self.lightfield_controller = lightfield_controller
        self.kinesis_controller = kinesis_controller
        self._acquisition_state_provider = None

        # ============================================================
        # 连接状态
        # ============================================================

        self.lightfield_status = DeviceStatusBadge("LightField")

        self.kinesis_status = DeviceStatusBadge("Kinesis")

        # 持有连接线程引用，直到线程完成并由回调统一释放。
        self.lightfield_connect_thread = None
        self.kinesis_connect_thread = None
        self._last_lightfield_connect_ok = False
        self._last_kinesis_connect_ok = False

        # LightField 连接进度条
        self.lightfield_connect_progress = QProgressBar()
        self.lightfield_connect_progress.setRange(0, 0)
        self.lightfield_connect_progress.setTextVisible(False)
        self.lightfield_connect_progress.setFixedHeight(8)
        self.lightfield_connect_progress.hide()

        # Kinesis 连接进度条
        self.kinesis_connect_progress = QProgressBar()
        self.kinesis_connect_progress.setRange(0, 0)
        self.kinesis_connect_progress.setTextVisible(False)
        self.kinesis_connect_progress.setFixedHeight(8)
        self.kinesis_connect_progress.hide()

        # ============================================================
        # 路径设置控件
        # ============================================================

        self.lightfield_path_edit = QLineEdit(
            self.config_manager.get("lightfield_root", "")
        )

        self.kinesis_path_edit = QLineEdit(
            self.config_manager.get("kinesis_root", "")
        )

        self.kinesis_serial_edit = QLineEdit(
            str(self.config_manager.get("kinesis_serial_number", ""))
        )
        self.kinesis_serial_edit.setMaximumWidth(220)

        self.lightfield_browse_button = QPushButton("浏览...")
        self.kinesis_browse_button = QPushButton("浏览...")
        for browse_button in (
            self.lightfield_browse_button,
            self.kinesis_browse_button,
        ):
            theme.style_button(browse_button, "auxiliary")
            browse_button.setFixedWidth(76)
            browse_button.setSizePolicy(
                QSizePolicy.Policy.Fixed,
                QSizePolicy.Policy.Fixed,
            )

        self.lightfield_connect_button = QPushButton("连接 LightField")
        self.kinesis_connect_button = QPushButton("连接 Kinesis")
        style_primary_action_button(self.lightfield_connect_button)
        style_primary_action_button(self.kinesis_connect_button)

        # ============================================================
        # LightField 实验管理控件
        # ============================================================

        self.experiment_combo = NoWheelComboBox()
        self.refresh_experiment_button = QPushButton("刷新实验列表")
        self.load_experiment_button = QPushButton("加载所选实验")
        style_primary_action_button(self.load_experiment_button)

        # ============================================================
        # LightField 光谱仪设置控件
        # ============================================================

        self.grating_combo = NoWheelComboBox()
        # Grating 选项只需容纳型号文本，不应占据整行剩余宽度。
        self.grating_combo.setFixedWidth(320)
        self.refresh_grating_button = QPushButton("刷新光栅")
        self.set_grating_button = QPushButton("设置光栅")
        style_primary_action_button(self.set_grating_button)

        # 当前近红外波长
        self.nir_wavelength_spin = NoWheelDoubleSpinBox()
        self.nir_wavelength_spin.setRange(1.0, 10000.0)
        self.nir_wavelength_spin.setDecimals(3)
        self.nir_wavelength_spin.setSingleStep(0.001)
        self.nir_wavelength_spin.setValue(
            float(
                self.config_manager.get(
                    "nir_wavelength_nm",
                    800.0,
                )
            )
        )
        self.nir_wavelength_spin.setSuffix(" nm")
        self.nir_wavelength_spin.setFixedWidth(150)

        # 光谱中心位置的设置方式
        self.center_wavelength_radio = QRadioButton(
            "按 SFG 中心波长设置"
        )

        self.center_ir_radio = QRadioButton(
            "按红外中心波数设置"
        )

        self.center_wavelength_radio.setChecked(True)

        self.center_mode_group = QButtonGroup(self)
        self.center_mode_group.addButton(
            self.center_wavelength_radio
        )
        self.center_mode_group.addButton(
            self.center_ir_radio
        )

        # SFG 中心波长输入框
        self.sfg_center_wavelength_spin = NoWheelDoubleSpinBox()
        self.sfg_center_wavelength_spin.setRange(1.0, 10000.0)
        self.sfg_center_wavelength_spin.setDecimals(3)
        self.sfg_center_wavelength_spin.setSingleStep(1.0)
        self.sfg_center_wavelength_spin.setValue(
            float(
                self.config_manager.get(
                    "default_center_wavelength_nm",
                    650.0,
                )
            )
        )
        self.sfg_center_wavelength_spin.setSuffix(" nm")
        self.sfg_center_wavelength_spin.setFixedWidth(220)

        # 红外中心波数输入框
        self.ir_center_wavenumber_spin = NoWheelDoubleSpinBox()
        self.ir_center_wavenumber_spin.setRange(1.0, 100000.0)
        self.ir_center_wavenumber_spin.setDecimals(3)
        self.ir_center_wavenumber_spin.setSingleStep(10.0)
        self.ir_center_wavenumber_spin.setValue(
            float(
                self.config_manager.get(
                    "default_center_ir_wavenumber_cm",
                    3000.0,
                )
            )
        )
        self.ir_center_wavenumber_spin.setSuffix(" cm⁻¹")
        self.ir_center_wavenumber_spin.setFixedWidth(220)

        self.apply_center_button = QPushButton("设置光谱中心位置")
        style_primary_action_button(self.apply_center_button)



        # ============================================================
        # 安全退出按钮
        # ============================================================


        # ============================================================
        # 日志
        # ============================================================

        self.log_panel = LogPanel()

        self.project_form = {}
        self._experiment_feedback = None
        self._grating_feedback = self._center_feedback = None
        self.experiment_badge = DeviceStatusBadge("")
        self.grating_badge = DeviceStatusBadge("")
        self.center_badge = DeviceStatusBadge("")
        self._refresh_group_badges()
        self._build_ui()
        self._connect_signals()
        self._set_tooltips()
        # 初始未连接时禁止 LightField 实验/光谱仪操作。
        self._set_lightfield_action_controls(False)
        self._update_center_input_state()
        for widget in (self.nir_wavelength_spin, self.sfg_center_wavelength_spin, self.ir_center_wavenumber_spin):
            widget.valueChanged.connect(self._clear_project_center)
        self.center_wavelength_radio.toggled.connect(self._clear_project_center)
        self.experiment_combo.currentTextChanged.connect(self._select_project_experiment)
        self.grating_combo.currentTextChanged.connect(self._select_project_grating)
        if self.project_setup is not None:
            self._sync_shared_device_state()

    # ================================================================
    # 构建界面
    # ================================================================

    def _build_ui(self):
        # 整个标签页的最外层布局
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(8, 8, 8, 8)
        outer_layout.setSpacing(8)

        # 标题和说明直接放入页面主布局，与普通采谱等页面保持一致。
        title = QLabel(SECTIONS["hardware"])
        theme.heading(title)
        description = QLabel(
            "配置 LightField、实验与光谱仪参数，并按需管理 PRM1Z8、ELL14K 和 ESP301 连接。"
        )
        description.setWordWrap(True)
        outer_layout.addWidget(title)
        outer_layout.addWidget(description)
        if self.project_setup is not None:
            self.project_setup_summary = QLabel()
            self.project_setup_summary.setWordWrap(True)
            outer_layout.addWidget(self.project_setup_summary)

        # 可上下滚动的区域
        scroll_area = QScrollArea(self)
        configure_page_scroll_area(scroll_area)

        # 页面内容统一放入滚动区域的内容容器。
        scroll_content = QWidget()

        # 后面的 layout.addWidget(...) 全部继续使用这个 layout
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # ============================================================
        # LightField 连接设置
        # ============================================================

        lf_group = QGroupBox("LightField 设置")

        lf_layout = QVBoxLayout(lf_group)

        lf_note = QLabel(
            '<span style="color:red;">*</span> '
            "默认地址一般正确，不需要修改。"
            "只有路径检查失败时才需要手动选择。"
        )
        lf_note.setWordWrap(True)

        lf_layout.addWidget(lf_note)

        lf_path_layout = QHBoxLayout()
        lf_path_layout.setSpacing(8)
        lf_path_layout.addWidget(QLabel("LightField 路径："))
        lf_path_layout.addWidget(self.lightfield_path_edit, 1)
        lf_path_layout.addWidget(self.lightfield_browse_button)
        lf_layout.addLayout(lf_path_layout)
        self.lightfield_feedback = QLabel()
        self.lightfield_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.lightfield_feedback.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lightfield_feedback.setWordWrap(True)
        theme.mark(self.lightfield_feedback, "caipuText", "error")
        self.lightfield_feedback.hide()
        lf_layout.addWidget(self.lightfield_feedback)
        self.lightfield_path_edit.textChanged.connect(self.lightfield_feedback.hide)
        add_left_aligned_action_row(
            lf_layout, [self.lightfield_connect_button],
            spacing=8, top_margin=0,
        )
        lf_layout.addWidget(self.lightfield_status)
        lf_layout.addWidget(
            self.lightfield_connect_progress
        )

        layout.addWidget(lf_group)

        # ============================================================
        # LightField 实验管理
        # ============================================================

        experiment_group = QGroupBox("LightField 实验管理")

        experiment_layout = QVBoxLayout(experiment_group)

        experiment_note = QLabel(
            '<span style="color:red;">*</span> '
            "连接 LightField 后，可以刷新已保存实验列表并加载指定实验。"
        )
        experiment_note.setWordWrap(True)

        experiment_layout.addWidget(experiment_note)

        # 使用网格明确分配列宽，避免窗口尺寸变化时实验选择控件挤压换行。
        experiment_row = QGridLayout()
        experiment_label = QLabel("已保存实验：")
        experiment_label.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Preferred,
        )
        if self.project_setup is None:
            self.experiment_combo.setFixedWidth(420)
        else:
            self.experiment_combo.setMaximumWidth(420)
            self.experiment_combo.setMinimumContentsLength(15)
            self.experiment_combo.setSizeAdjustPolicy(
                self.experiment_combo.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
        self.experiment_combo.setSizePolicy(
            QSizePolicy.Policy.Fixed if self.project_setup is None else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        experiment_row.addWidget(experiment_label, 0, 0)
        experiment_row.addWidget(self.experiment_combo, 0, 1)
        experiment_row.addWidget(self.refresh_experiment_button, 0, 2)
        experiment_row.setColumnStretch(3, 1)
        experiment_layout.addLayout(experiment_row)
        add_left_aligned_action_row(
            experiment_layout,
            [self.load_experiment_button, self.experiment_badge],
            spacing=8, top_margin=0,
        )

        layout.addWidget(experiment_group)

        # ============================================================
        # LightField 光谱仪设置
        # ============================================================

        spectrometer_group = QGroupBox(
            "LightField 光谱仪设置"
        )


        spectrometer_layout = QVBoxLayout(
            spectrometer_group
        )

        spectrometer_note = QLabel(
            '<span style="color:red;">*</span> '
            "连接 LightField 并加载实验后，可以设置当前实验使用的 "
            "Grating 和光谱中心位置。"
        )
        spectrometer_note.setWordWrap(True)

        spectrometer_layout.addWidget(
            spectrometer_note
        )

        # ------------------------------------------------------------
        # 第一行：Grating
        # ------------------------------------------------------------

        grating_row = QHBoxLayout()
        grating_row.addWidget(
            QLabel("Grating：")
        )
        grating_row.addWidget(
            self.grating_combo
        )
        grating_row.addWidget(self.refresh_grating_button)
        grating_row.addStretch(1)

        spectrometer_layout.addLayout(
            grating_row
        )
        add_left_aligned_action_row(
            spectrometer_layout,
            [self.set_grating_button, self.grating_badge],
            spacing=8, top_margin=0,
        )

        # ------------------------------------------------------------
        # 第二行：近红外波长
        # ------------------------------------------------------------

        nir_row = QHBoxLayout()

        nir_row.addWidget(
            QLabel("近红外波长：")
        )

        nir_row.addWidget(
            self.nir_wavelength_spin
        )

        nir_explanation = QLabel(
            "用于将红外中心波数换算为实际需要设置的 SFG 中心波长。"
        )
        nir_explanation.setWordWrap(False)
        nir_note_row = QHBoxLayout()
        nir_note_row.addWidget(nir_explanation)
        spectrometer_layout.addWidget(theme.ResponsiveRows(nir_row, nir_note_row))

        # ------------------------------------------------------------
        # 第三行：小标题
        # ------------------------------------------------------------

        center_title = QLabel(
            "光谱中心波长："
        )

        center_title.setStyleSheet(
            """
            QLabel {
                font-size: 10.5pt;
                font-weight: bold;
            }
            """
        )

        spectrometer_layout.addWidget(
            center_title
        )

        # ------------------------------------------------------------
        # 第四行：两种设置方式及各自输入框
        # ------------------------------------------------------------

        center_choice_row = QHBoxLayout()
        center_choice_row.addWidget(self.center_wavelength_radio)
        center_choice_row.addWidget(self.sfg_center_wavelength_spin)
        if self.project_setup is not None:
            center_choice_row.addStretch(1)
            ir_choice_row = QHBoxLayout()
            ir_choice_row.addWidget(self.center_ir_radio)
            ir_choice_row.addWidget(self.ir_center_wavenumber_spin)
            ir_choice_row.addStretch(1)
            spectrometer_layout.addWidget(theme.ResponsiveRows(center_choice_row, ir_choice_row))
        else:
            center_choice_row.addSpacing(20)
            center_choice_row.addWidget(self.center_ir_radio)
            center_choice_row.addWidget(self.ir_center_wavenumber_spin)
            center_choice_row.addSpacing(20)
            center_choice_row.addStretch(1)
            spectrometer_layout.addLayout(center_choice_row)
        add_left_aligned_action_row(
            spectrometer_layout, [self.apply_center_button, self.center_badge], spacing=8, top_margin=0
        )

        # ------------------------------------------------------------
        # 第五行：LightField 显示单位提示
        # ------------------------------------------------------------

        lightfield_axis_note = QLabel(
            '<span style="color:red;">*</span> '
            "LightField 窗口中的横坐标显示格式需要自行在软件中设置。"
        )

        lightfield_axis_note.setWordWrap(True)

        spectrometer_layout.addWidget(
            lightfield_axis_note
        )

        layout.addWidget(
            spectrometer_group
        )



        # ============================================================
        # Kinesis 连接设置
        # ============================================================

        kin_group = QGroupBox("Kinesis 设置（使用 PRM1Z8 电动波片架时进行设置）")

        kin_layout = QVBoxLayout(kin_group)

        kin_note = QLabel(
            '<span style="color:red;">*</span> '
            "默认地址一般正确，不需要修改。"
            "只有路径检查失败时才需要手动选择。"
        )
        kin_note.setWordWrap(True)

        kin_layout.addWidget(kin_note)

        kin_path_layout = QHBoxLayout()
        kin_path_layout.setSpacing(8)
        kin_path_layout.addWidget(QLabel("Kinesis 路径："))
        kin_path_layout.addWidget(self.kinesis_path_edit, 1)
        kin_path_layout.addWidget(self.kinesis_browse_button)
        kin_layout.addLayout(kin_path_layout)
        kin_serial_layout = QHBoxLayout()
        kin_serial_layout.addWidget(QLabel("电动波片架序列号："))
        kin_serial_layout.addWidget(self.kinesis_serial_edit)
        kin_serial_note = QLabel(
            '<span style="color:red;">*</span> '
            "请填写当前控制器铭牌上的序列号。"
        )
        kin_serial_note.setWordWrap(False)
        kin_serial_note.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Preferred,
        )
        kin_serial_layout.addWidget(kin_serial_note)
        kin_serial_layout.addStretch()
        kin_layout.addLayout(kin_serial_layout)
        add_left_aligned_action_row(
            kin_layout, [self.kinesis_connect_button],
            spacing=8, top_margin=0,
        )

        kin_layout.addWidget(self.kinesis_status)
        kin_layout.addWidget(
            self.kinesis_connect_progress
        )

        from gui.widgets.device_section import DeviceSection
        self.device_sections = {}
        def add_device(key, panel):
            section = DeviceSection(panel)
            self.device_sections[key] = section
            layout.addWidget(section)
        add_device("kinesis", kin_group)
        if self.project_setup is not None and getattr(self.project_setup.runtime,"elliptec",None) is not None:
            from gui.elliptec_panel import ElliptecPanel
            self.ell_panel = ElliptecPanel(self)
            add_device("elliptec", self.ell_panel)
        if self.project_setup is not None and getattr(self.project_setup.runtime,"esp301",None) is not None:
            from gui.esp301_panel import Esp301Panel
            self.stage_panel=Esp301Panel(self)
            add_device("esp301", self.stage_panel)
        if self.project_setup is not None:
            note = QLabel("采谱小助手管理 LightField 的部分设置。采集前请在 LightField 窗口检查横坐标格式和其他实验参数。")
            note.setWordWrap(True)
            layout.addWidget(note)
            self.project_setup_status = QLabel()
            self.project_setup_status.setWordWrap(True)
            layout.addWidget(self.project_setup_status)
            self.confirm_setup_button = QPushButton("确认硬件设置")
            style_primary_action_button(self.confirm_setup_button)
            self.confirm_setup_button.clicked.connect(self.confirm_project_setup)
            disconnect_lf = self.lightfield_disconnect_button = QPushButton("断开 LightField")
            disconnect_lf.clicked.connect(lambda: self._disconnect_project_device("lightfield"))
            disconnect_kin = self.kinesis_disconnect_button = QPushButton("断开 Kinesis")
            disconnect_kin.clicked.connect(lambda: self._disconnect_project_device("kinesis"))
            actions = [self.confirm_setup_button, disconnect_lf, disconnect_kin]
            if self.ell_panel is not None:
                actions.append(self.ell_panel.buttons["disconnect"])
            if self.stage_panel:actions.append(self.stage_panel.buttons["disconnect"])
            for control in actions[1:]:
                theme.style_button(control, "auxiliary")
            height = max(theme.metric("control_height"), *(btn.fontMetrics().height()+10 for btn in actions[1:]))
            for control in actions[1:]:
                control.setFixedHeight(height)
            add_left_aligned_action_row(layout, actions)
            locate = QPushButton("定位下一项硬件设置")
            decorate(locate, "locate_action")
            theme.mark(locate, "caipuLocate")
            locate.clicked.connect(lambda: self._locate_setup(scroll_area))
            outer_layout.insertWidget(3, locate, alignment=Qt.AlignmentFlag.AlignLeft)

        # ============================================================
        # 安全退出和日志
        # ============================================================

        # ============================================================
        # 日志区域：放在滚动页面内
        # ============================================================

        log_title = QLabel("日志：")
        log_title.setWordWrap(False)
        log_title.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        layout.addWidget(log_title)

        # 与普通采谱、联动采谱页面一致，不额外限制日志框最大高度。
        layout.addWidget(self.log_panel)

        # 把全部页面内容放入滚动区域
        scroll_area.setWidget(scroll_content)

        # 滚动区域占据窗口的主要空间
        outer_layout.addWidget(scroll_area, 1)

        # ============================================================
        # 安全退出按钮：固定在窗口底部，不随页面滚动
        # ============================================================

        if self.project_setup is not None:
            theme.apply_page(self, groups=(lf_group, experiment_group, spectrometer_group, kin_group))
            theme.mark(description, "caipuText", "secondary")
            theme.heading(center_title, "compact")

    # ================================================================
    # 信号连接
    # ================================================================

    def _connect_signals(self):
        self.lightfield_browse_button.clicked.connect(
            self.browse_lightfield_path
        )

        self.kinesis_browse_button.clicked.connect(
            self.browse_kinesis_path
        )

        self.lightfield_connect_button.clicked.connect(
            self.check_lightfield_path
        )

        self.kinesis_connect_button.clicked.connect(
            self.check_kinesis_path
        )

        self.refresh_experiment_button.clicked.connect(
            self.refresh_saved_experiments
        )

        self.load_experiment_button.clicked.connect(
            self.load_selected_experiment
        )

        self.refresh_grating_button.clicked.connect(
            self.refresh_grating_options
        )

        self.set_grating_button.clicked.connect(
            self.set_selected_grating
        )

        self.apply_center_button.clicked.connect(
            self.apply_center_setting
        )

        self.center_wavelength_radio.toggled.connect(
            self._update_center_input_state
        )

        self.center_ir_radio.toggled.connect(
            self._update_center_input_state
        )


    # ================================================================
    # 鼠标悬停说明
    # ================================================================

    def _set_tooltips(self):
        self.lightfield_path_edit.setToolTip(
            "LightField 安装目录，例如：\n"
            "C:\\Program Files\\Princeton Instruments\\LightField\n"
            "默认地址通常正确，一般不需要修改。"
        )

        self.kinesis_path_edit.setToolTip(
            "Thorlabs Kinesis 安装目录，例如：\n"
            "C:\\Program Files\\Thorlabs\\Kinesis\n"
            "默认地址通常正确，一般不需要修改。"
        )

        self.lightfield_browse_button.setToolTip(
            "选择 LightField 安装文件夹。"
            "只有默认路径不正确时才需要修改。"
        )

        self.kinesis_serial_edit.setToolTip(
            "电动波片架控制器序列号。"
            "未填写时不会连接设备；更换控制器时请重新核对。"
        )

        self.kinesis_browse_button.setToolTip(
            "选择 Kinesis 安装文件夹。"
            "只有默认路径不正确时才需要修改。"
        )

        self.lightfield_connect_button.setToolTip(
            "加载 LightField Automation SDK，"
            "并启动由本程序控制的 LightField 实例。"
            "连接成功后，可以刷新实验列表并设置光谱仪参数。"
        )

        self.kinesis_connect_button.setToolTip(
            "加载 Thorlabs Kinesis DLL，"
            "并连接配置文件中指定序列号的波片控制器。"
            "请确认控制器已通电并通过 USB 连接。"
        )

        self.refresh_experiment_button.setToolTip(
            "从当前连接的 LightField 中读取所有已保存实验。"
        )

        self.load_experiment_button.setToolTip(
            "加载下拉列表中选中的 LightField 实验。"
        )

        self.refresh_grating_button.setToolTip(
            "读取当前 LightField 实验可用的 Grating 列表。"
        )

        self.set_grating_button.setToolTip(
            "把下拉列表中选中的 Grating 写入当前 LightField 实验。"
        )

        self.apply_center_button.setToolTip(
            "按照当前选择的模式设置光谱仪中心位置。"
            "选择红外波数模式时，会使用当前近红外波长换算为 SFG 波长。"
        )


        self.nir_wavelength_spin.setToolTip(
            "填写当前实验所用的近红外光波长。"
            "800.0 nm 是通用占位值，使用前请核对。"
            "该值用于把红外中心波数换算成 SFG 中心波长。"
        )

        self.sfg_center_wavelength_spin.setToolTip(
            "直接输入需要写入 LightField 的 SFG 光谱中心波长，单位为 nm。"
        )

        self.ir_center_wavenumber_spin.setToolTip(
            "输入希望测量的红外中心波数。"
            "程序会结合当前近红外波长，自动换算成 SFG 中心波长。"
        )

        self.center_wavelength_radio.setToolTip(
            "选择后，直接按 SFG 中心波长设置 LightField 光谱仪。"
        )

        self.center_ir_radio.setToolTip(
            "选择后，程序会根据当前近红外波长和输入的红外中心波数，"
            "计算对应的 SFG 中心波长并写入 LightField。"
        )

        self.lightfield_connect_button.setToolTipDuration(10000)
        self.kinesis_connect_button.setToolTipDuration(10000)

    # ================================================================
    # 打开说明书
    # ================================================================

    def open_user_manual(self):
        from gui.widgets.user_manual import open_manual
        ok, title, message = open_manual()
        self.log_panel.append(message)

    # ================================================================
    # 浏览路径
    # ================================================================


    def _set_lightfield_action_controls(self, enabled):
        enabled = bool(enabled)
        for widget in (
            self.refresh_experiment_button,
            self.load_experiment_button,
            self.refresh_grating_button,
            self.set_grating_button,
            self.apply_center_button,
        ):
            widget.setEnabled(enabled)

    def browse_lightfield_path(self):
        folder = get_existing_directory(
            self,
            "选择 LightField 安装目录",
            self.lightfield_path_edit.text(),
        )

        if folder:
            self.lightfield_path_edit.setText(folder)
            self.config_manager.set(
                "lightfield_root",
                folder,
            )
            self.log_panel.append(
                f"已选择 LightField 路径：{folder}"
            )

    def browse_kinesis_path(self):
        folder = get_existing_directory(
            self,
            "选择 Kinesis 安装目录",
            self.kinesis_path_edit.text(),
        )

        if folder:
            self.kinesis_path_edit.setText(folder)
            self.config_manager.set(
                "kinesis_root",
                folder,
            )
            self.log_panel.append(
                f"已选择 Kinesis 路径：{folder}"
            )

    # ================================================================
    # 连接 LightField
    # ================================================================

    @staticmethod
    def _connect_failure_text(message):
        if "路径不存在" in message or "缺少关键 DLL" in message:
            return "路径异常"
        return "连接失败"

    @staticmethod
    def _show_device_connection(badge, controller, *, expected=False):
        if controller is None:
            badge.set_status("error", "控制器不可用")
            return None
        connected = device_status(lambda: controller.is_connected)
        if connected is True:
            badge.set_status("connected")
        elif connected is False and not expected:
            badge.set_status("disconnected")
        else:
            badge.set_status("error")
        return connected

    def _locate_setup(self, scroll):
        setup = self.project_setup
        target = self.confirm_setup_button
        for needed, control in (
            (pending_release_details(setup.runtime.lightfield), self.lightfield_disconnect_button),
            (not setup.runtime.lightfield.is_connected, self.lightfield_connect_button),
            (not setup.list_refreshed, self.refresh_experiment_button),
            (not setup.experiment or setup.experiment_pending, self.load_experiment_button),
            (not setup.grating_list_refreshed, self.refresh_grating_button),
            (not setup.grating or setup.grating_pending, self.set_grating_button),
            (setup.center is None, self.apply_center_button),
        ):
            if needed:
                target = control
                break
        scroll.ensureWidgetVisible(target, 0, 32)
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def _show_pending_lightfield_release(self):
        message = pending_release_details(self.lightfield_controller)
        if message:
            self.lightfield_status.set_status("error", "释放失败")
            self.lightfield_feedback.setText(message)
            self.lightfield_feedback.show()
            self._showing_release_issue = True
        elif getattr(self, "_showing_release_issue", False):
            self.lightfield_feedback.clear()
            self.lightfield_feedback.hide()
            self._showing_release_issue = False
        return message

    def _sync_shared_device_state(self, *, release_failed=None):
        if self._show_pending_lightfield_release():
            connected = False
        elif release_failed != "lightfield":
            connected = self._show_device_connection(self.lightfield_status, self.lightfield_controller)
        else:
            connected = device_status(lambda: self.lightfield_controller.is_connected)
            self.lightfield_status.set_status("error", "释放失败")
        self._set_lightfield_action_controls(bool(connected))
        if release_failed != "kinesis":
            kinesis = self._show_device_connection(self.kinesis_status, self.kinesis_controller)
        else:
            kinesis = device_status(lambda: self.kinesis_controller.is_connected)
            self.kinesis_status.set_status("error", "释放失败")
        self.kinesis_serial_edit.setEnabled(not kinesis)
        self._refresh_project_setup()

    def show_incomplete_release(self, runtime, outcomes=None):
        if self.ell_panel is not None:
            self.ell_panel.sync()
        if self.stage_panel:self.stage_panel.sync()
        for name, badge in (("lightfield", self.lightfield_status), ("kinesis", self.kinesis_status)):
            if outcomes is not None and name in outcomes and outcomes[name][0]:
                badge.set_status("disconnected")
                continue
            if name == "lightfield" and self._show_pending_lightfield_release():
                continue
            active = device_status(lambda: runtime._device_active(name))
            if active is True:
                badge.set_status("error", "释放未完成")
            elif active is None or badge.text().endswith("：已连接"):
                # A failed aggregate release cannot confirm a per-device success.
                badge.set_status("error", "释放状态待确认")

    def _refresh_group_badges(self):
        connected = bool(self.lightfield_controller and self.lightfield_controller.is_connected)
        setup = self.project_setup
        experiment = ("disconnected", "未加载实验")
        grating = ("disconnected", "Grating 待设置")
        center = ("disconnected", "中心位置待应用")
        if connected:
            if setup is not None:
                if setup.experiment_pending:
                    experiment = ("disconnected", "实验待加载")
                elif setup.experiment:
                    experiment = ("connected", "已加载实验")
                    if setup.grating_list_refreshed and setup.grating and not setup.grating_pending:
                        grating = ("connected", "Grating 已设置")
                        if setup.center is not None:
                            center = ("connected", "中心位置已设置")
            experiment = self._experiment_feedback or experiment
            grating = self._grating_feedback or grating
            center = self._center_feedback or center
        self.experiment_badge.set_status(*experiment)
        self.grating_badge.set_status(*grating)
        self.center_badge.set_status(*center)

    def _refresh_project_setup(self):
        self._refresh_group_badges()
        setup = self.project_setup
        if setup is None:
            return
        text = setup.capture_blocker("numbered")
        needs_confirmation = bool(text)
        if not text:
            text = f"当前 LightField 设置已确认  {setup.experiment} · {setup.grating}"
            if self.kinesis_controller.is_connected:
                waveplate_status = setup.capture_blocker("waveplate")
                if waveplate_status:
                    text += "\n" + waveplate_status
        if self.ell_panel:
            self.ell_panel.sync()
            if self.ell_panel.service.is_connected and (msg:=setup.capture_blocker("waveplate_ell14")) and msg not in text:
                text += "\n" + msg
        if self.stage_panel:
            self.stage_panel.sync()
        idle = not self._acquisition_is_active() and not self.is_connecting and not setup.runtime.busy
        for device, btn in (("lightfield", self.lightfield_disconnect_button), ("kinesis", self.kinesis_disconnect_button)):
            active = device_status(lambda: setup.runtime._device_active(device))
            pending = pending_release_details(self.lightfield_controller) if device == "lightfield" else False
            btn.setEnabled(bool(idle and (active is not False or pending)))
        self.project_setup_status.setText(text)
        state = "attention" if needs_confirmation or "\n" in text else "ready"
        self.project_setup_summary.setText(
            text + "\n请在设备设置区下方确认。" if needs_confirmation else text
        )
        theme.set_status(self.project_setup_summary, state)
        theme.set_status(self.project_setup_status, state)
        self.confirm_setup_button.setEnabled(setup.can_confirm and not self._acquisition_is_active()
                                              and not self.is_connecting)
        self.project_setup_changed.emit()

    def _select_project_experiment(self, name):
        self._experiment_feedback = None
        self._grating_feedback = self._center_feedback = None
        if self.project_setup is not None:
            self.project_setup.select_experiment(name)
        self._refresh_project_setup()

    def _select_project_grating(self, name):
        self._grating_feedback = self._center_feedback = None
        if self.project_setup is not None:
            self.project_setup.select_grating(name)
        self._refresh_project_setup()

    def _clear_project_center(self, *_):
        self._center_feedback = None
        if self.project_setup is not None:
            self.project_setup.clear_center()
        self._refresh_project_setup()

    def confirm_project_setup(self):
        if self._acquisition_is_active() or self.is_connecting:
            return
        if not self.project_setup.can_confirm:
            return
        setup = self.project_setup
        center = setup.center
        unit = "nm（SFG）" if center["mode"] == "wavelength_nm" else "cm⁻¹（红外）"
        scope = "联动采谱" if setup.runtime.kinesis.is_connected else "普通采谱"
        devices = (f"\nKinesis 序列号：{setup.runtime.kinesis.serial_number}"
                   if setup.runtime.kinesis.is_connected else "")
        if self.ell_panel and self.ell_panel.service.is_connected:
            scope = "联动采谱"
            devices += f"\nELL14K 实测序列号：{self.ell_panel.service.serial_number}"
        if not ask_yes_no(
            self, "确认硬件设置",
            f"确认用于{scope}的设置。\nLightField Experiment：{setup.experiment}"
            f"\nGrating：{setup.grating}\n中心位置：{center['value']:g} {unit}"
            f"\n近红外波长：{center['nir_nm']:g} nm{devices}"
            "\n更改设备设置后须重新确认。"
            "\n同时请在 LightField 中检查横坐标显示格式与其他实验参数。",
        ):
            return
        self.project_setup.confirm()
        self._project_device_log("confirm", "已人工确认当前硬件设置")
        self.log_panel.append("已确认当前采谱的硬件设置。")
        self._refresh_project_setup()

    def load_project_experiment(self, name):
        self.refresh_saved_experiments()
        index = self.experiment_combo.findText(name)
        if index < 0:
            self.log_panel.append(f"未在 LightField 的实验列表中找到项目记录：{name}")
            return
        self.experiment_combo.setCurrentIndex(index)
        self.load_selected_experiment()

    def _project_device_log(self, action, summary, ok=True):
        if self.project_setup is not None:
            self.config_manager.log_device(action, summary, ok=ok)

    def _disconnect_project_device(self, name):
        runtime = self.project_setup.runtime
        if self._acquisition_is_active() or self.is_connecting or runtime.busy:
            QMessageBox.warning(self, "设备正在使用", "请等待当前连接、运动或采集完成。")
            return
        try:
            self.config_manager.data.release_boundary()
            ok, message = runtime.disconnect_device(name)
        except ProjectError as exc:
            # The shared gate refused admission; no controller method ran. Keep setup intact.
            self.log_panel.append(f"{name} 未开始断开：{exc}")
            QMessageBox.warning(self, "设备正在使用", str(exc))
            return
        except Exception as exc:
            # A worker/transport failure has an uncertain outcome. Retain the actual message.
            ok, message = False, f"{name} 断开请求未成功：{type(exc).__name__}: {exc}"
        from application.project_devices import release_journal
        saved, diagnostic = release_journal("硬件页主动断开", {name: (ok, message)}, runtime.release_info(),
                                            "正常释放" if ok else "断开未完成；保留实际连接状态", "采集与项目归档检查已通过")
        if not saved:
            self.log_panel.append("设备释放诊断未能写入本地日志。")
        self.log_panel.append(message)
        if name == "lightfield":
            self._experiment_feedback = self._grating_feedback = self._center_feedback = None
            self.remember_project_selections()
            self.project_setup.reset()
            self.experiment_combo.clear()
            self.grating_combo.clear()
        else:
            self.project_setup.clear_waveplate_confirmation()
        self._sync_shared_device_state(release_failed=None if ok else name)
        # 设备释放与项目日志是两件事。日志介质不可写不能回滚 Dispose 或使徽章保持已连接。
        summary = f"{name} 断开连接" if ok else f"{name} 断开失败：{message}"
        try:
            self._project_device_log("disconnect", summary, ok)
        except (OSError, SQLiteError, ValueError, ProjectError) as exc:
            detail = f"设备断开结果：{message}\n项目设备日志未能写入：{type(exc).__name__}: {exc}"
            self.log_panel.append(detail)
            QMessageBox.warning(self, "项目日志写入失败" if ok else "设备释放未完成", detail)
            return
        if not ok:
            if name == "lightfield" and runtime.release_info().get("error") and (
                    runtime.release_info().get("state") == "exited_unconfirmed" or
                    runtime.release_info().get("stage") == "Shutdown/IPC" or "\n" in runtime.release_info()["error"]):
                box = QMessageBox(QMessageBox.Icon.Warning, "设备释放未完成", message, parent=self)
                box.setDetailedText(diagnostic)
                box.exec()
            else:
                QMessageBox.warning(self, "设备释放未完成", message)

    def check_lightfield_path(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能重新连接 LightField。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        # An unfinished release cannot be repaired by changing paths or opening a second instance.
        pending = self._show_pending_lightfield_release()
        if pending:
            self._set_lightfield_action_controls(False)
            self.log_panel.append(pending)
            return
        path = self.lightfield_path_edit.text().strip()

        if not path:
            self.lightfield_status.set_status("error", "路径异常")
            self.lightfield_feedback.setText("未填写 LightField 安装路径。请点击「浏览」选择安装目录。")
            self.lightfield_feedback.show()
            self.log_panel.append(
                "LightField 连接失败：路径为空。"
            )
            return

        if self.lightfield_controller is None:
            self.lightfield_status.set_status("error", "控制器不可用")
            self.log_panel.append(
                "LightField 连接失败：控制器未初始化。"
            )
            return

        if (
            self.lightfield_connect_thread is not None
            and self.lightfield_connect_thread.isRunning()
        ):
            self.log_panel.append(
                "LightField 正在连接，请勿重复点击。"
            )
            return

        # 开始新的硬件连接流程时，将退出状态切换为活动状态
        if self.project_setup is not None:
            self.remember_project_selections()
            self.project_setup.reset()
            if not self.lightfield_controller.is_connected:
                self.project_setup.runtime.last_experiment = None
            self.experiment_combo.clear()
            self.grating_combo.clear()
            self._refresh_project_setup()
        self.resources_activated.emit()

        self.config_manager.set(
            "lightfield_root",
            path,
        )

        self.log_panel.append(
            f"准备连接 LightField，路径：{path}"
        )
        self.log_panel.append(
            "LightField 正在启动并连接仪器，"
            "该过程可能需要一段时间，请勿关闭程序。"
        )

        self._experiment_feedback = self._grating_feedback = self._center_feedback = None
        self._refresh_group_badges()
        self.lightfield_status.set_status("connecting")
        self.lightfield_feedback.hide()

        self.lightfield_connect_progress.show()
        self._set_lightfield_action_controls(False)

        # 连接期间锁定对应操作控件，保持单一连接事务。
        self.lightfield_connect_button.setEnabled(False)
        self.lightfield_browse_button.setEnabled(False)
        self.lightfield_path_edit.setEnabled(False)

        self.lightfield_connect_thread = (
            DeviceConnectThread(
                connect_function=(
                    self.lightfield_controller.connect
                ),
                device_path=path,
                parent=self,
            )
        )

        self.lightfield_connect_thread.result_ready.connect(
            self._on_lightfield_connect_result
        )

        self.lightfield_connect_thread.finished.connect(
            self._on_lightfield_connect_thread_finished
        )

        self.lightfield_connect_thread.start()

    def _on_lightfield_connect_result(
        self,
        ok,
        message,
    ):
        self.lightfield_connect_progress.hide()

        self._last_lightfield_connect_ok = bool(ok)
        if ok:
            self._show_device_connection(self.lightfield_status, self.lightfield_controller, expected=True)
            self.log_panel.append(message)
        else:
            failure = "释放失败" if self._show_pending_lightfield_release() else self._connect_failure_text(message)
            self.lightfield_status.set_status("error", failure)
            action = ("请点击「浏览」重新选择 LightField 安装目录。"
                      if failure == "路径异常" else "请查看下方设备日志，核查 LightField 状态后重试。")
            self.lightfield_feedback.setText(f"{message}\n检测路径：{self.lightfield_path_edit.text()}\n{action}")
            self.lightfield_feedback.show()
            self.log_panel.append(message)

        # A project journal failure cannot invalidate a successful SDK connection, nor mask a failed one.
        summary = "LightField 连接成功" if ok else f"LightField 连接失败：{message}"
        try:
            self._project_device_log("connect", summary, ok)
        except (OSError, SQLiteError, ValueError, ProjectError) as exc:
            detail = f"设备连接结果：{message}\n项目设备日志未能写入：{type(exc).__name__}: {exc}"
            self.log_panel.append(detail)
            QMessageBox.warning(self, "项目日志写入失败", detail)

        # 连接任务完整结束后再恢复连接控件，确保同一设备始终只有一个连接任务。

    def _on_lightfield_connect_thread_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.lightfield_connect_thread is finished_thread:
            self.lightfield_connect_thread = None
        self._set_lightfield_action_controls(bool(self._last_lightfield_connect_ok))
        self.lightfield_connect_button.setEnabled(True)
        self.lightfield_browse_button.setEnabled(True)
        self.lightfield_path_edit.setEnabled(True)
        self._refresh_project_setup()

    # ================================================================
    # 连接 Kinesis
    # ================================================================

    def check_kinesis_path(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能重新连接 Kinesis。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        path = self.kinesis_path_edit.text().strip()

        if not path:
            self.kinesis_status.set_status("error", "路径异常")
            self.log_panel.append(
                "Kinesis 连接失败：路径为空。"
            )
            return

        if self.kinesis_controller is None:
            self.kinesis_status.set_status("error", "控制器不可用")
            self.log_panel.append(
                "Kinesis 连接失败：控制器未初始化。"
            )
            return

        if (
            self.kinesis_connect_thread is not None
            and self.kinesis_connect_thread.isRunning()
        ):
            self.log_panel.append(
                "Kinesis 正在连接，请勿重复点击。"
            )
            return

        serial_number = self.kinesis_serial_edit.text().strip()
        if not serial_number:
            self.kinesis_status.set_status("error", "序列号未设置")
            self.log_panel.append("Kinesis 连接失败：序列号不能为空。")
            return

        ok, serial_message = self.kinesis_controller.set_serial_number(
            serial_number
        )
        if not ok:
            self.kinesis_status.set_status("error", "配置异常")
            self.log_panel.append(serial_message)
            return

        # 开始新的硬件连接流程时，将退出状态切换为活动状态
        self.resources_activated.emit()

        self.config_manager.set("kinesis_root", path)
        self.config_manager.set("kinesis_serial_number", serial_number)

        self.kinesis_status.set_status("connecting")

        self.kinesis_connect_progress.show()

        self.kinesis_connect_button.setEnabled(False)
        self.kinesis_browse_button.setEnabled(False)
        self.kinesis_path_edit.setEnabled(False)
        self.kinesis_serial_edit.setEnabled(False)

        self.log_panel.append(
            f"正在检查 Kinesis 实际通信状态并尝试连接，路径：{path}"
        )

        self.kinesis_connect_thread = (
            DeviceConnectThread(
                connect_function=(
                    self.kinesis_controller.connect
                ),
                device_path=path,
                parent=self,
            )
        )

        self.kinesis_connect_thread.result_ready.connect(
            self._on_kinesis_connect_result
        )

        self.kinesis_connect_thread.finished.connect(
            self._on_kinesis_connect_thread_finished
        )

        if self.project_setup is not None:
            self.project_setup.clear_waveplate_confirmation()
            self._refresh_project_setup()
        self.kinesis_connect_thread.start()

    def _on_kinesis_connect_result(
        self,
        ok,
        message,
    ):
        self.kinesis_connect_progress.hide()

        self._last_kinesis_connect_ok = bool(ok)
        self._project_device_log("connect", "Kinesis 连接成功" if ok else "Kinesis 连接失败", ok)
        if ok:
            self._show_device_connection(self.kinesis_status, self.kinesis_controller, expected=True)
        else:
            self.kinesis_status.set_status("error", self._connect_failure_text(message))

        self.log_panel.append(message)
        # Controls are restored only from the matching finished signal.


    def _on_kinesis_connect_thread_finished(self):
        finished_thread = self.sender()
        if finished_thread is not None:
            finished_thread.deleteLater()
        if self.kinesis_connect_thread is finished_thread:
            self.kinesis_connect_thread = None
        self.kinesis_connect_button.setEnabled(True)
        self.kinesis_browse_button.setEnabled(True)
        self.kinesis_path_edit.setEnabled(True)
        self.kinesis_serial_edit.setEnabled(not bool(self._last_kinesis_connect_ok))
        self._refresh_project_setup()

    # ================================================================
    # LightField 实验管理
    # ================================================================

    def restore_project_form(self, values):
        self.project_form = values
        for key, control in (
            ("nir_wavelength_nm", self.nir_wavelength_spin),
            ("default_center_wavelength_nm", self.sfg_center_wavelength_spin),
            ("default_center_ir_wavenumber_cm", self.ir_center_wavenumber_spin),
        ):
            if key in values:
                control.setValue(values[key])
        if values.get("center_by_ir"):
            self.center_ir_radio.setChecked(True)

    def remember_project_selections(self):
        for key, combo in (
            ("default_lightfield_experiment", self.experiment_combo),
            ("current_grating_display", self.grating_combo),
        ):
            if combo.currentText():
                self.project_form[key] = combo.currentText()

    def project_form_values(self):
        self.remember_project_selections()
        return {
            **self.project_form,
            "nir_wavelength_nm": self.nir_wavelength_spin.value(),
            "default_center_wavelength_nm": self.sfg_center_wavelength_spin.value(),
            "default_center_ir_wavenumber_cm": self.ir_center_wavenumber_spin.value(),
            "center_by_ir": self.center_ir_radio.isChecked(),
        }

    def refresh_saved_experiments(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能刷新实验列表。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        if self.lightfield_controller is None:
            self.log_panel.append(
                "LightField 控制器未初始化。"
            )
            return

        ok, message, names = (
            self.lightfield_controller.get_saved_experiments()
        )

        self.log_panel.append(message)
        if self.project_setup is not None:
            self.project_setup.list_refreshed = bool(ok)
            if not ok:
                self.project_setup.invalidate_confirmation()
            self._refresh_project_setup()

        if not ok:
            return

        default_name = self.config_manager.get("default_lightfield_experiment", "")
        if self.project_setup is not None:
            self.remember_project_selections()
            default_name = self.project_form.get("default_lightfield_experiment", default_name)
        self._replace_device_options(self.experiment_combo, names, default_name)
        if self.project_setup is not None:
            self._select_project_experiment(self.experiment_combo.currentText())

    @staticmethod
    def _replace_device_options(combo, options, preferred):
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItems(options)
            index = combo.findText(preferred)
            if index >= 0:
                combo.setCurrentIndex(index)

    def load_selected_experiment(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能加载实验。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        if self.lightfield_controller is None:
            self.log_panel.append(
                "LightField 控制器未初始化。"
            )
            return

        name = self.experiment_combo.currentText().strip()

        if not name:
            self.log_panel.append(
                "没有选中任何实验。"
            )
            return

        if self.project_setup is not None:
            if not self.project_setup.list_refreshed:
                self.log_panel.append("请先刷新当前项目的实验列表。")
                return
            self.remember_project_selections()
            self.project_setup.clear_experiment()
            self.project_setup.runtime.last_experiment = None
            self.grating_combo.clear()
            self._refresh_project_setup()

        self._experiment_feedback = self._grating_feedback = self._center_feedback = None
        self.experiment_badge.set_status("connecting", "正在加载实验…")
        self.experiment_badge.repaint()
        ok, message = (
            self.lightfield_controller.load_experiment(name)
        )

        self.log_panel.append(message)
        self._project_device_log("experiment", f"加载 Experiment {name}" if ok else "Experiment 加载失败", ok)

        if ok:
            self.config_manager.set(
                "default_lightfield_experiment",
                name,
            )
            if self.project_setup is not None:
                self.project_setup.loaded(name)
                self.refresh_grating_options()
            else:
                self._experiment_feedback = ("connected", "已加载实验")
        else:
            self._experiment_feedback = ("error", "实验加载失败")
        self._refresh_group_badges()

    # ================================================================
    # Grating 设置
    # ================================================================

    def refresh_grating_options(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能刷新光栅列表。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        if self.lightfield_controller is None:
            self.log_panel.append(
                "LightField 控制器未初始化。"
            )
            return

        if self.project_setup is not None and not self.project_setup.experiment:
            self.log_panel.append("请先加载 Experiment，再刷新 Grating。")
            return
        ok, message, options = (
            self.lightfield_controller.get_grating_options()
        )

        self.log_panel.append(message)
        if self.project_setup is not None:
            if not ok:
                self.project_setup.clear_grating()
            self.project_setup.grating_list_refreshed = bool(ok)
            self._refresh_project_setup()

        if not ok:
            self._grating_feedback = ("error", "Grating 列表读取失败")
            self._center_feedback = None
            self._refresh_group_badges()
            return

        preferred = ""
        if self.project_setup is not None:
            self.remember_project_selections()
            default_grating = self.config_manager.get("current_grating_display", "")
            preferred = self.project_form.get("current_grating_display", default_grating)
        self._replace_device_options(self.grating_combo, options, preferred)
        if self.project_setup is not None:
            self._select_project_grating(self.grating_combo.currentText())

    def set_selected_grating(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能设置光栅。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        if self.lightfield_controller is None:
            self.log_panel.append(
                "LightField 控制器未初始化。"
            )
            return

        grating = self.grating_combo.currentText().strip()

        if not grating:
            self.log_panel.append(
                "没有选中任何 Grating。"
            )
            return

        if self.project_setup is not None:
            if not self.project_setup.grating_list_refreshed:
                self.log_panel.append("请先刷新本项目的 Grating 列表。")
                return
            self.project_setup.applied_grating("")
            self._refresh_project_setup()

        self._center_feedback = None
        self.grating_badge.set_status("connecting", "正在设置 Grating…")
        self.grating_badge.repaint()
        ok, message = (
            self.lightfield_controller.set_grating_by_text(
                grating
            )
        )

        self.log_panel.append(message)

        if ok:
            self.config_manager.set(
                "current_grating_display",
                grating,
            )
            self.grating_changed.emit(grating)
            if self.project_setup is not None:
                self.project_setup.applied_grating(grating)
            self._grating_feedback = None if self.project_setup is not None else ("connected", "Grating 已设置")
        else:
            self._grating_feedback = ("error", "Grating 设置失败")
        self._refresh_project_setup()

    # ================================================================
    # 中心波长或中心红外波数设置
    # ================================================================

    def apply_center_setting(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能设置光谱中心位置。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        if self.lightfield_controller is None:
            self.log_panel.append(
                "LightField 控制器未初始化。"
            )
            return

        if not self.lightfield_controller.is_connected:
            self.log_panel.append(
                "LightField 尚未连接，无法设置光谱中心位置。"
            )
            return

        if self.project_setup is not None:
            if not self.project_setup.grating:
                self.log_panel.append("请先成功设置 Grating。")
                return
            self._clear_project_center()

        self.center_badge.set_status("connecting", "正在设置中心位置…")
        self.center_badge.repaint()

        # 当前近红外波长
        nir_nm = float(
            self.nir_wavelength_spin.value()
        )

        if self.project_setup is None:
            self.config_manager.set("nir_wavelength_nm", nir_nm)

        # --------------------------------------------------------
        # 模式一：直接按 SFG 中心波长设置
        # --------------------------------------------------------

        if self.center_wavelength_radio.isChecked():
            sfg_wavelength_nm = float(
                self.sfg_center_wavelength_spin.value()
            )

            if self.project_setup is None:
                self.config_manager.set("default_center_wavelength_nm", sfg_wavelength_nm)

            ok, message = (
                self.lightfield_controller
                .set_center_wavelength_nm(
                    sfg_wavelength_nm
                )
            )

            self.log_panel.append(message)
            if ok and self.project_setup is not None:
                self.config_manager.update_many({
                    "nir_wavelength_nm": nir_nm, "default_center_wavelength_nm": sfg_wavelength_nm,
                })
                self.project_setup.applied_center("wavelength_nm", sfg_wavelength_nm, nir_nm)
            self._show_center_feedback(ok)
            return

        # --------------------------------------------------------
        # 模式二：按红外中心波数设置
        # --------------------------------------------------------

        ir_wavenumber_cm = float(
            self.ir_center_wavenumber_spin.value()
        )

        if self.project_setup is None:
            self.config_manager.set("default_center_ir_wavenumber_cm", ir_wavenumber_cm)

        ok, message = (
            self.lightfield_controller
            .set_center_by_ir_wavenumber(
                ir_wavenumber_cm=ir_wavenumber_cm,
                nir_wavelength_nm=nir_nm,
            )
        )

        self.log_panel.append(message)

        if ok:
            if self.project_setup is not None:
                self.config_manager.update_many({
                    "nir_wavelength_nm": nir_nm, "default_center_ir_wavenumber_cm": ir_wavenumber_cm,
                })
                self.project_setup.applied_center("ir_wavenumber_cm", ir_wavenumber_cm, nir_nm)
            self.ir_center_changed.emit(ir_wavenumber_cm)
        self._show_center_feedback(ok)

    # ================================================================
    # 中心设置模式
    # ================================================================

    def _show_center_feedback(self, ok):
        if not ok:
            self._center_feedback = ("error", "中心位置设置失败")
        elif self.project_setup is None:
            self._center_feedback = ("connected", "中心位置已设置")
        else:
            self._center_feedback = None
        self._refresh_project_setup()

    def _update_center_input_state(self, checked=None):
        """
        根据当前中心设置模式启用对应输入框，另一输入框保持禁用，
        使当前可编辑参数及其单位保持唯一。
        """

        use_sfg_wavelength = (
            self.center_wavelength_radio.isChecked()
        )

        self.sfg_center_wavelength_spin.setEnabled(
            use_sfg_wavelength
        )

        self.ir_center_wavenumber_spin.setEnabled(
            not use_sfg_wavelength
        )



    @property
    def is_connecting(self):
        """任一设备连接线程仍在运行时返回 True。"""
        return bool(
            (self.ell_panel is not None and self.ell_panel.job is not None) or (self.stage_panel is not None and self.stage_panel.job is not None)
            or (self.lightfield_connect_thread is not None and self.lightfield_connect_thread.isRunning())
            or (self.kinesis_connect_thread is not None and self.kinesis_connect_thread.isRunning())
        )

    def set_acquisition_state_provider(self, provider):
        """设置外部采谱状态查询函数，用于协调采谱与设备连接生命周期。"""
        self._acquisition_state_provider = provider

    def _acquisition_is_active(self):
        if self._acquisition_state_provider is None:
            return False
        try:
            return bool(self._acquisition_state_provider())
        except Exception as exc:
            self.log_panel.append(
                "读取采谱状态失败，为安全起见已阻止设备连接操作："
                f"{type(exc).__name__}: {exc}"
            )
            return True

    # ================================================================
    # 安全释放资源
    # ================================================================

    def safe_exit(self):
        if self.project_setup is not None:
            return
        self.log_panel.append(
            "开始执行安全退出与资源释放..."
        )

        if self._acquisition_state_provider is not None:
            try:
                if bool(self._acquisition_state_provider()):
                    self.log_panel.append(
                        "当前采谱或波片联动任务仍在进行，不能安全释放设备。"
                        "请先在对应采谱页按 STOP，并等待停止完成。"
                    )
                    return
            except Exception as exc:
                self.log_panel.append(
                    "读取采谱状态失败，已阻止安全退出："
                    f"{type(exc).__name__}: {exc}"
                )
                return

        # --------------------------------------------------------
        # 设备释放在连接线程全部结束后执行。
        # --------------------------------------------------------

        if (
            self.lightfield_connect_thread is not None
            and self.lightfield_connect_thread.isRunning()
        ):
            self.log_panel.append(
                "LightField 当前仍在连接中，暂时无法执行安全退出。"
                "请等待连接完成后再次点击安全退出。"
            )
            return

        if (
            self.kinesis_connect_thread is not None
            and self.kinesis_connect_thread.isRunning()
        ):
            self.log_panel.append(
                "Kinesis 当前仍在连接中，暂时无法执行安全退出。"
                "请等待连接完成后再次点击安全退出。"
            )
            return

        release_failed = False

        # --------------------------------------------------------
        # 释放 Kinesis
        # --------------------------------------------------------

        if self.kinesis_controller is not None:
            try:
                ok, message = (
                    self.kinesis_controller.disconnect()
                )

                self.log_panel.append(message)

                if not ok:
                    release_failed = True

            except Exception as exc:
                ok = False
                release_failed = True
                self.log_panel.append(
                    "Kinesis 释放过程中发生异常："
                    f"{type(exc).__name__}: {exc}"
                )

            if ok:
                self.kinesis_status.set_status("disconnected")
            else:
                self.kinesis_status.set_status("error", "释放失败")
            self.kinesis_serial_edit.setEnabled(True)

        # --------------------------------------------------------
        # 释放 LightField
        # --------------------------------------------------------

        if self.lightfield_controller is not None:
            try:
                ok, message = (
                    self.lightfield_controller.disconnect()
                )

                self.log_panel.append(message)

                if not ok:
                    release_failed = True

            except Exception as exc:
                ok = False
                release_failed = True
                self.log_panel.append(
                    "LightField 释放过程中发生异常："
                    f"{type(exc).__name__}: {exc}"
                )

            if ok:
                self.lightfield_status.set_status("disconnected")
            else:
                self.lightfield_status.set_status("error", "释放失败")
            self._set_lightfield_action_controls(False)

        # --------------------------------------------------------
        # 结果
        # --------------------------------------------------------

        if release_failed:
            self.log_panel.append(
                "资源释放流程结束，但其中存在异常。"
                "关闭程序前请检查上方日志。"
            )
            return

        self.log_panel.append(
            "安全退出与资源释放流程完成。"
        )

        # 通知主窗口：已经完成安全退出
        self.safe_exit_completed.emit()
