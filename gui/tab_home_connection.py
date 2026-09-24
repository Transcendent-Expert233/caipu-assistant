# -*- coding: utf-8 -*-

from app_info import APP_NAME, APP_VERSION
from utils.app_paths import resource_path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QPixmap, QDesktopServices
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QFileDialog,
    QGroupBox,
    QRadioButton,
    QButtonGroup,
    QScrollArea,
    QSizePolicy,
    QProgressBar,
    QMessageBox,
)

from gui.widgets.log_panel import LogPanel
from gui.widgets.no_wheel_spinbox import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
)
from gui.device_connect_thread import DeviceConnectThread


class HomeConnectionTab(QWidget):
    # 安全释放完成后通知主窗口
    safe_exit_completed = Signal()

    # 开始重新连接硬件后，通知主窗口取消“已安全退出”状态
    resources_activated = Signal()

    # 第一页光谱仪设置同步到普通采谱页
    grating_changed = Signal(str)
    ir_center_changed = Signal(float)

    def __init__(
        self,
        config_manager,
        lightfield_controller=None,
        kinesis_controller=None,
        parent=None,
    ):
        # 必须首先初始化 QWidget 基类
        super().__init__(parent)

        self.config_manager = config_manager
        self.lightfield_controller = lightfield_controller
        self.kinesis_controller = kinesis_controller
        self._acquisition_state_provider = None

        # ============================================================
        # 连接状态
        # ============================================================

        self.lightfield_status = QLabel(
            "LightField：未连接"
        )

        self.kinesis_status = QLabel(
            "Kinesis：未连接"
        )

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

        self.lightfield_connect_button = QPushButton("连接 LightField")
        self.kinesis_connect_button = QPushButton("连接 Kinesis")

        # ============================================================
        # LightField 实验管理控件
        # ============================================================

        self.experiment_combo = NoWheelComboBox()
        self.refresh_experiment_button = QPushButton("刷新实验列表")
        self.load_experiment_button = QPushButton("加载所选实验")

        # ============================================================
        # LightField 光谱仪设置控件
        # ============================================================

        self.grating_combo = NoWheelComboBox()
        self.refresh_grating_button = QPushButton("刷新 Grating")
        self.set_grating_button = QPushButton("设置 Grating")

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
                    600.0,
                )
            )
        )
        self.sfg_center_wavelength_spin.setSuffix(" nm")

        # 红外中心波数输入框
        self.ir_center_wavenumber_spin = NoWheelDoubleSpinBox()
        self.ir_center_wavenumber_spin.setRange(1.0, 100000.0)
        self.ir_center_wavenumber_spin.setDecimals(3)
        self.ir_center_wavenumber_spin.setSingleStep(10.0)
        self.ir_center_wavenumber_spin.setValue(
            float(
                self.config_manager.get(
                    "default_center_ir_wavenumber_cm",
                    1000.0,
                )
            )
        )
        self.ir_center_wavenumber_spin.setSuffix(" cm⁻¹")

        self.apply_center_button = QPushButton("设置光谱中心位置")



        # ============================================================
        # 安全退出按钮
        # ============================================================

        self.safe_exit_button = QPushButton("安全退出并释放资源")
        self.safe_exit_button.setStyleSheet(
            """
            QPushButton {
                background-color: #c62828;
                color: white;
                font-size: 11.25pt;
                font-weight: bold;
                padding: 8px 14px;
                border-radius: 6px;
            }

            QPushButton:hover {
                background-color: #b71c1c;
            }

            QPushButton:pressed {
                background-color: #8e0000;
            }
            """
        )

        # ============================================================
        # 日志
        # ============================================================

        self.log_panel = LogPanel()

        self._build_ui()
        self._connect_signals()
        self._set_tooltips()
        # 初始未连接时禁止 LightField 实验/光谱仪操作。
        self._set_lightfield_action_controls(False)
        self._update_center_input_state()

    # ================================================================
    # 构建界面
    # ================================================================

    def _build_ui(self):
        # 整个标签页的最外层布局
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(6)

        # 可上下滚动的区域
        scroll_area = QScrollArea(self)
        scroll_area.setWidgetResizable(True)

        # 不显示左右滚动条，只允许上下滚动
        scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        scroll_area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

        scroll_area.setStyleSheet(
            """
            QScrollArea {
                border: none;
                background: transparent;
            }
            """
        )

        # 页面内容统一放入滚动区域的内容容器。
        scroll_content = QWidget()

        # 后面的 layout.addWidget(...) 全部继续使用这个 layout
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title = QLabel("程序说明与连接设置")
        title.setStyleSheet(
            "font-size: 13.5pt; font-weight: bold;"
        )

        description = QLabel(
            "本页用于查看程序说明，并设置 LightField 和 Kinesis 的安装路径。"
            "没有连接仪器时，仍然可以使用后续 SPE 数据分析功能。"
        )
        description.setWordWrap(True)

        layout.addWidget(title)
        layout.addWidget(description)

        # ============================================================
        # 程序说明区域
        # ============================================================

        intro_group = QGroupBox("程序说明")
        intro_group.setStyleSheet(
            """
            QGroupBox {
                font-size: 12pt;
                font-weight: bold;
            }

            QGroupBox QLabel {
                font-size: 9.75pt;
                font-weight: normal;
            }
            """
        )

        intro_outer_layout = QVBoxLayout(intro_group)
        intro_outer_layout.setContentsMargins(12, 18, 18, 12)

        intro_content_layout = QHBoxLayout()

        intro_text = QLabel(
            "本程序基于 Python 和 PySide6 在 ChatGPT 辅助下开发，"
            "用于 LightField 自动化采谱、Kinesis 波片控制以及 "
            "SPE 光谱数据分析。\n\n"

            "程序分为两个主要功能模块：\n"

            "1. LightField 自动化采谱：需要安装 LightField，"
            "可完成采谱工作；安装 Kinesis 后，可实现对应电动波片架的"
            "角度扫描采谱等功能。\n"

            "2. SPE 光谱数据分析：可在未安装 LightField 的电脑上独立运行，"
            "用于宇宙射线去除、时间归一化、背景扣除、光谱平滑、波数转换、"
            "椭圆偏振光分析和非线性极化率计算与峰拟合。\n\n"

            "使用时，请优先检查路径设置和连接状态。运行涉及仪器的功能前，"
            "请确认 LightField 和 Kinesis 已正确连接。\n\n"

            "结束采谱时，请一定使用安全退出按钮，否则可能会导致进程卡死，"
            "影响下次使用。\n\n"

            f"当前版本：{APP_VERSION}"
        )

        intro_text.setWordWrap(True)
        intro_text.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        intro_text.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        intro_text.setMinimumWidth(0)

        manual_link = QLabel(
            '<a href="manual" style="color:red;">'
            "点击此处查看说明书"
            "</a>"
        )
        manual_link.setOpenExternalLinks(False)
        manual_link.linkActivated.connect(self.open_user_manual)
        manual_link.setToolTip("点击后打开程序说明书 PDF。")

        intro_text_layout = QVBoxLayout()
        intro_text_layout.addWidget(intro_text)
        intro_text_layout.addWidget(manual_link)
        intro_text_layout.addStretch()

        image_label = QLabel()
        image_label.setFixedSize(185, 195)
        image_label.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        image_label.setAlignment(Qt.AlignCenter)
        image_label.setStyleSheet(
            """
            QLabel {
                border: 1px solid #cccccc;
                background-color: #f7f7f7;
            }
            """
        )

        image_path = resource_path("images", "intro_decor.png")

        if image_path.exists():
            pixmap = QPixmap(str(image_path))
            pixmap = pixmap.scaled(
                image_label.size(),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            image_label.setPixmap(pixmap)
        else:
            image_label.setText("装饰图片\n未找到")
            image_label.setToolTip(
                "请将图片放到 "
                "resources\\images\\intro_decor.png"
            )

        intro_content_layout.addLayout(
            intro_text_layout,
            stretch=3,
        )
        intro_content_layout.addWidget(
            image_label,
            stretch=1,
        )

        # 左侧文字允许伸缩，右侧图片保持固定尺寸
        intro_content_layout.setStretch(0, 1)
        intro_content_layout.setStretch(1, 0)

        signature_label = QLabel(
            "开发者：EXPERT233\n"
            f"{APP_NAME} {APP_VERSION}\n"
            "2026.9.4"
        )

        signature_label.setAlignment(
            Qt.AlignRight | Qt.AlignBottom
        )

        signature_label.setStyleSheet(
            """
            QLabel {
                font-size: 10.5pt;
                color: #666666;
                font-style: italic;
                padding-right: 18px;
                padding-bottom: 4px;
            }
            """
        )

        intro_outer_layout.addLayout(intro_content_layout)
        intro_outer_layout.addWidget(signature_label)

        layout.addWidget(intro_group)

        # ============================================================
        # LightField 连接设置
        # ============================================================

        lf_group = QGroupBox("LightField 设置")
        lf_group.setStyleSheet(
            """
            QGroupBox {
                font-size: 12pt;
                font-weight: bold;
            }

            QGroupBox QLabel,
            QGroupBox QLineEdit,
            QGroupBox QPushButton {
                font-size: 9.75pt;
                font-weight: normal;
            }
            """
        )

        lf_layout = QVBoxLayout(lf_group)

        lf_note = QLabel(
            '<span style="color:red;">*</span> '
            "默认地址一般正确，不需要修改。"
            "只有路径检查失败时才需要手动选择。"
        )
        lf_note.setWordWrap(True)

        lf_layout.addWidget(lf_note)

        lf_path_layout = QHBoxLayout()
        lf_path_layout.addWidget(QLabel("LightField 路径："))
        lf_path_layout.addWidget(self.lightfield_path_edit)
        lf_path_layout.addWidget(self.lightfield_browse_button)
        lf_path_layout.addWidget(self.lightfield_connect_button)

        lf_layout.addLayout(lf_path_layout)
        lf_layout.addWidget(self.lightfield_status)
        lf_layout.addWidget(
            self.lightfield_connect_progress
        )

        layout.addWidget(lf_group)

        # ============================================================
        # LightField 实验管理
        # ============================================================

        experiment_group = QGroupBox("LightField 实验管理")
        experiment_group.setStyleSheet(
            """
            QGroupBox {
                font-size: 12pt;
                font-weight: bold;
            }

            QGroupBox QLabel,
            QGroupBox QPushButton,
            QGroupBox QComboBox {
                font-size: 9.75pt;
                font-weight: normal;
            }
            """
        )

        experiment_layout = QVBoxLayout(experiment_group)

        experiment_note = QLabel(
            '<span style="color:red;">*</span> '
            "连接 LightField 后，可以刷新已保存实验列表并加载指定实验。"
        )
        experiment_note.setWordWrap(True)

        experiment_layout.addWidget(experiment_note)

        experiment_row = QHBoxLayout()
        experiment_row.addWidget(QLabel("已保存实验："))
        experiment_row.addWidget(self.experiment_combo)
        experiment_row.addWidget(self.refresh_experiment_button)
        experiment_row.addWidget(self.load_experiment_button)

        experiment_layout.addLayout(experiment_row)

        layout.addWidget(experiment_group)

        # ============================================================
        # LightField 光谱仪设置
        # ============================================================

        spectrometer_group = QGroupBox(
            "LightField 光谱仪设置"
        )

        spectrometer_group.setStyleSheet(
            """
            QGroupBox {
                font-size: 12pt;
                font-weight: bold;
            }

            QGroupBox QLabel,
            QGroupBox QPushButton,
            QGroupBox QComboBox,
            QGroupBox QDoubleSpinBox,
            QGroupBox QRadioButton {
                font-size: 9.75pt;
                font-weight: normal;
            }
            """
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
        grating_row.addWidget(
            self.refresh_grating_button
        )
        grating_row.addWidget(
            self.set_grating_button
        )

        spectrometer_layout.addLayout(
            grating_row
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
        nir_explanation.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Preferred,
        )
        nir_explanation.adjustSize()

        nir_row.addWidget(
            nir_explanation
        )

        nir_row.addStretch()

        spectrometer_layout.addLayout(
            nir_row
        )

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

        center_choice_row.addWidget(
            self.center_wavelength_radio
        )

        center_choice_row.addWidget(
            self.sfg_center_wavelength_spin
        )

        center_choice_row.addSpacing(20)

        center_choice_row.addWidget(
            self.center_ir_radio
        )

        center_choice_row.addWidget(
            self.ir_center_wavenumber_spin
        )

        center_choice_row.addSpacing(20)

        center_choice_row.addWidget(
            self.apply_center_button
        )

        center_choice_row.addStretch()

        spectrometer_layout.addLayout(
            center_choice_row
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

        kin_group = QGroupBox("Kinesis 设置")
        kin_group.setStyleSheet(
            """
            QGroupBox {
                font-size: 12pt;
                font-weight: bold;
            }

            QGroupBox QLabel,
            QGroupBox QLineEdit,
            QGroupBox QPushButton {
                font-size: 9.75pt;
                font-weight: normal;
            }
            """
        )

        kin_layout = QVBoxLayout(kin_group)

        kin_note = QLabel(
            '<span style="color:red;">*</span> '
            "默认地址一般正确，不需要修改。"
            "只有路径检查失败时才需要手动选择。"
        )
        kin_note.setWordWrap(True)

        kin_layout.addWidget(kin_note)

        kin_path_layout = QHBoxLayout()
        kin_path_layout.addWidget(QLabel("Kinesis 路径："))
        kin_path_layout.addWidget(self.kinesis_path_edit)
        kin_path_layout.addWidget(self.kinesis_browse_button)
        kin_path_layout.addWidget(self.kinesis_connect_button)

        kin_layout.addLayout(kin_path_layout)

        kin_serial_layout = QHBoxLayout()
        kin_serial_layout.addWidget(QLabel("电动波片架序列号："))
        kin_serial_layout.addWidget(self.kinesis_serial_edit)
        kin_serial_note = QLabel(
            '<span style="color:red;">*</span> '
            "默认序列号一般正确，不需要修改。"
        )
        kin_serial_note.setWordWrap(True)
        kin_serial_layout.addWidget(kin_serial_note)
        kin_serial_layout.addStretch()
        kin_layout.addLayout(kin_serial_layout)

        kin_layout.addWidget(self.kinesis_status)
        kin_layout.addWidget(
            self.kinesis_connect_progress
        )

        layout.addWidget(kin_group)

        # ============================================================
        # 安全退出和日志
        # ============================================================

        # ============================================================
        # 日志区域：放在滚动页面内
        # ============================================================

        layout.addWidget(QLabel("日志："))

        # 日志框设置最大高度，使窗口空间优先分配给连接与实验设置区域。
        self.log_panel.setMinimumHeight(180)
        self.log_panel.setMaximumHeight(280)

        layout.addWidget(self.log_panel)

        # 把全部页面内容放入滚动区域
        scroll_area.setWidget(scroll_content)

        # 滚动区域占据窗口的主要空间
        outer_layout.addWidget(scroll_area, 1)

        # ============================================================
        # 安全退出按钮：固定在窗口底部，不随页面滚动
        # ============================================================

        safe_exit_layout = QHBoxLayout()
        safe_exit_layout.setContentsMargins(12, 0, 12, 12)
        safe_exit_layout.addWidget(self.safe_exit_button)

        outer_layout.addLayout(safe_exit_layout)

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

        self.safe_exit_button.clicked.connect(
            self.safe_exit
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
            "填写本机实际连接的电动波片架控制器序列号。"
            "源码包不预置任何设备唯一标识。"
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

        self.safe_exit_button.setToolTip(
            "请一定使用此按钮释放 LightField 和 Kinesis 资源后再结束程序。"
            "如果直接关闭窗口或强制退出，可能导致 LightField、相机或 "
            "Kinesis 进程卡住。"
        )

        self.nir_wavelength_spin.setToolTip(
            "填写当前实验所用的近红外光波长。"
            "首次使用请按当前实验填写实际波长。"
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
        self.safe_exit_button.setToolTipDuration(15000)

    # ================================================================
    # 打开说明书
    # ================================================================

    def open_user_manual(self):
        manual_path = resource_path("manual", "user_manual.pdf")

        if not manual_path.exists():
            self.log_panel.append(
                f"说明书文件不存在：{manual_path}"
            )
            return

        opened = QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(manual_path))
        )

        if opened:
            self.log_panel.append("已打开说明书 PDF。")
        else:
            self.log_panel.append(
                "尝试打开说明书 PDF 失败。"
                "请检查系统是否安装了默认 PDF 阅读器。"
            )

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
        folder = QFileDialog.getExistingDirectory(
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
        folder = QFileDialog.getExistingDirectory(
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

    def check_lightfield_path(self):
        if self._acquisition_is_active():
            message = "当前采谱或波片联动任务仍在进行，不能重新连接 LightField。请先停止采集并等待任务结束。"
            self.log_panel.append(message)
            QMessageBox.warning(self, "采谱进行中", message)
            return
        path = self.lightfield_path_edit.text().strip()

        if not path:
            self.lightfield_status.setText(
                "LightField：路径为空"
            )
            self.log_panel.append(
                "LightField 连接失败：路径为空。"
            )
            return

        if self.lightfield_controller is None:
            self.lightfield_status.setText(
                "LightField：控制器未初始化"
            )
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

        self.lightfield_status.setText(
            "LightField：正在连接..."
        )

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
            self.lightfield_status.setText(
                "LightField：已连接"
            )
            self.log_panel.append(message)
        else:
            self.lightfield_status.setText(
                "LightField：连接失败"
            )
            self.log_panel.append(message)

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
            self.kinesis_status.setText(
                "Kinesis：路径为空"
            )
            self.log_panel.append(
                "Kinesis 连接失败：路径为空。"
            )
            return

        if self.kinesis_controller is None:
            self.kinesis_status.setText(
                "Kinesis：控制器未初始化"
            )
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
            self.kinesis_status.setText("Kinesis：序列号为空")
            self.log_panel.append("Kinesis 连接失败：序列号不能为空。")
            return

        ok, serial_message = self.kinesis_controller.set_serial_number(
            serial_number
        )
        if not ok:
            self.log_panel.append(serial_message)
            return

        # 开始新的硬件连接流程时，将退出状态切换为活动状态
        self.resources_activated.emit()

        self.config_manager.set("kinesis_root", path)
        self.config_manager.set("kinesis_serial_number", serial_number)

        self.kinesis_status.setText(
            "Kinesis：正在检查并连接..."
        )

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

        self.kinesis_connect_thread.start()

    def _on_kinesis_connect_result(
        self,
        ok,
        message,
    ):
        self.kinesis_connect_progress.hide()

        self._last_kinesis_connect_ok = bool(ok)
        if ok:
            self.kinesis_status.setText(
                "Kinesis：已连接"
            )
        else:
            self.kinesis_status.setText(
                "Kinesis：连接失败"
            )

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

    # ================================================================
    # LightField 实验管理
    # ================================================================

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

        if not ok:
            return

        self.experiment_combo.clear()
        self.experiment_combo.addItems(names)

        default_name = self.config_manager.get(
            "default_lightfield_experiment",
            "",
        )

        if default_name:
            index = self.experiment_combo.findText(
                default_name
            )

            if index >= 0:
                self.experiment_combo.setCurrentIndex(
                    index
                )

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

        ok, message = (
            self.lightfield_controller.load_experiment(name)
        )

        self.log_panel.append(message)

        if ok:
            self.config_manager.set(
                "default_lightfield_experiment",
                name,
            )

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

        ok, message, options = (
            self.lightfield_controller.get_grating_options()
        )

        self.log_panel.append(message)

        if not ok:
            return

        self.grating_combo.clear()
        self.grating_combo.addItems(options)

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

        # 当前近红外波长
        nir_nm = float(
            self.nir_wavelength_spin.value()
        )

        # 修改后立即保存为新的默认近红外波长
        self.config_manager.set(
            "nir_wavelength_nm",
            nir_nm,
        )

        # --------------------------------------------------------
        # 模式一：直接按 SFG 中心波长设置
        # --------------------------------------------------------

        if self.center_wavelength_radio.isChecked():
            sfg_wavelength_nm = float(
                self.sfg_center_wavelength_spin.value()
            )

            self.config_manager.set(
                "default_center_wavelength_nm",
                sfg_wavelength_nm,
            )

            ok, message = (
                self.lightfield_controller
                .set_center_wavelength_nm(
                    sfg_wavelength_nm
                )
            )

            self.log_panel.append(message)
            return

        # --------------------------------------------------------
        # 模式二：按红外中心波数设置
        # --------------------------------------------------------

        ir_wavenumber_cm = float(
            self.ir_center_wavenumber_spin.value()
        )

        self.config_manager.set(
            "default_center_ir_wavenumber_cm",
            ir_wavenumber_cm,
        )

        ok, message = (
            self.lightfield_controller
            .set_center_by_ir_wavenumber(
                ir_wavenumber_cm=ir_wavenumber_cm,
                nir_wavelength_nm=nir_nm,
            )
        )

        self.log_panel.append(message)

        if ok:
            self.ir_center_changed.emit(ir_wavenumber_cm)

    # ================================================================
    # 中心设置模式
    # ================================================================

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
            (self.lightfield_connect_thread is not None and self.lightfield_connect_thread.isRunning())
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
                release_failed = True
                self.log_panel.append(
                    "Kinesis 释放过程中发生异常："
                    f"{type(exc).__name__}: {exc}"
                )

            self.kinesis_status.setText(
                "Kinesis：未连接"
            )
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
                release_failed = True
                self.log_panel.append(
                    "LightField 释放过程中发生异常："
                    f"{type(exc).__name__}: {exc}"
                )

            self.lightfield_status.setText(
                "LightField：未连接"
            )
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
            "现在可以直接关闭程序。"
        )

        # 通知主窗口：已经完成安全退出
        self.safe_exit_completed.emit()
