# -*- coding: utf-8 -*-
from app_info import APP_TITLE

from hardware.lightfield_controller import LightFieldController
from hardware.lightfield_service import LightFieldService
from hardware.kinesis_controller import KinesisController
from hardware.kinesis_service import KinesisService

from gui.widgets.exit_confirmation import ExitDialog, device_status

from PySide6.QtWidgets import (
    QDialog, QMainWindow,
    QTabWidget,
    QMessageBox,
)

from gui.tab_home_connection import HomeConnectionTab
from gui.tab_program_info import ProgramInfoTab
from gui.tab_numbered_acquisition import NumberedAcquisitionTab
from gui.tab_waveplate_acquisition import WaveplateAcquisitionTab
from gui.tab_spectrum_analysis import SpectrumAnalysisTab
from gui.tab_elliptical_polarization import EllipticalPolarizationTab
from gui.tab_nonlinear_fit import NonlinearFitTab
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks
from gui.widgets import theme


class MainWindow(QMainWindow):
    def __init__(self, config_manager):
        super().__init__()

        self.config_manager = config_manager

        # 只有安全退出完成后，右上角关闭按钮才直接生效
        self.safe_exit_confirmed = False
        self.acquisition_running = False

        # LightField 的 .NET Automation 对象由长期驻留专用线程管理。
        self.lightfield_raw_controller = LightFieldController()
        self.lightfield_controller = LightFieldService(
            self.lightfield_raw_controller
        )

        self.kinesis_raw_controller = KinesisController(
            serial_number=self.config_manager.get(
                "kinesis_serial_number",
                ""
            )
        )
        self.kinesis_controller = KinesisService(
            self.kinesis_raw_controller
        )

        self.setWindowTitle(APP_TITLE)
        self.resize(1200, 800)

        self.tabs = QTabWidget()

        # 创建控制器之后，才能把它们传给首页
        self.home_tab = HomeConnectionTab(
            config_manager=self.config_manager,
            lightfield_controller=self.lightfield_controller,
            kinesis_controller=self.kinesis_controller,
        )

        self.home_tab.safe_exit_completed.connect(
            self._mark_safe_exit_completed
        )

        self.home_tab.resources_activated.connect(
            self._mark_resources_active
        )

        self.manual_acquire_tab = NumberedAcquisitionTab(
            config_manager=self.config_manager,
            lightfield_controller=self.lightfield_controller,
        )

        self.waveplate_scan_tab = WaveplateAcquisitionTab(
            config_manager=self.config_manager,
            lightfield_controller=self.lightfield_controller,
            kinesis_controller=self.kinesis_controller,
        )

        # 第一页的 Grating / 红外中心波数可同步到两个采谱页面。
        self.home_tab.grating_changed.connect(
            self.manual_acquire_tab.set_grating_from_home
        )
        self.home_tab.grating_changed.connect(
            self.waveplate_scan_tab.set_grating_from_home
        )
        self.home_tab.ir_center_changed.connect(
            self.manual_acquire_tab.set_ir_center_from_home
        )
        self.home_tab.ir_center_changed.connect(
            self.waveplate_scan_tab.set_ir_center_from_home
        )

        # 两个采谱页面共享同一个 LightField 控制权，并通过运行状态互斥协调。
        self.manual_acquire_tab.set_external_busy_provider(
            lambda: self.waveplate_scan_tab.is_acquiring
        )
        self.waveplate_scan_tab.set_external_busy_provider(
            lambda: self.manual_acquire_tab.is_acquiring
        )

        # 任意采谱或波片运动期间，首页安全退出按钮不得释放设备。
        self.home_tab.set_acquisition_state_provider(
            lambda: (
                self.manual_acquire_tab.is_acquiring
                or self.waveplate_scan_tab.is_acquiring
            )
        )

        self.manual_acquire_tab.acquisition_state_changed.connect(
            self._on_acquisition_state_changed
        )
        self.waveplate_scan_tab.acquisition_state_changed.connect(
            self._on_acquisition_state_changed
        )

        self.spe_processing_tab = SpectrumAnalysisTab(
            config_manager=self.config_manager,
        )

        self.ellipse_analysis_tab = EllipticalPolarizationTab(
            config_manager=self.config_manager,
        )

        self.normalization_fit_tab = NonlinearFitTab(
            config_manager=self.config_manager,
        )

        # 顶层分为程序说明、采谱功能和数据分析三个大标签页。
        self.program_info_tab = ProgramInfoTab()

        self.acquisition_tabs = QTabWidget()
        self.acquisition_tabs.addTab(self.home_tab, "硬件与设备")
        self.acquisition_tabs.addTab(self.manual_acquire_tab, "普通采谱")
        self.acquisition_tabs.addTab(
            self.waveplate_scan_tab,
            "PRM1Z8 电动波片架联动采谱",
        )

        self.analysis_tabs = QTabWidget()
        self.analysis_tabs.addTab(self.spe_processing_tab, "光谱处理")
        self.analysis_tabs.addTab(self.ellipse_analysis_tab, "椭圆偏振分析")
        self.analysis_tabs.addTab(
            self.normalization_fit_tab,
            "非线性极化率与峰拟合",
        )

        self.tabs.addTab(self.program_info_tab, "程序说明")
        self.tabs.addTab(self.acquisition_tabs, "采谱功能")
        self.tabs.addTab(self.analysis_tabs, "数据分析")

        self.setCentralWidget(self.tabs)
        theme.apply_page(self, include_groups=True)
        # 状态栏用于短时状态反馈，空闲时留白。
        self.statusBar().clearMessage()
        if getattr(self.config_manager, "last_warning", ""):
            self.home_tab.log_panel.append("配置文件警告：" + self.config_manager.last_warning)

    def _mark_safe_exit_completed(self):
        """
        首页已完成 LightField 和 Kinesis 的安全释放。
        """
        self.safe_exit_confirmed = True


    def _mark_resources_active(self):
        """
        用户开始重新连接硬件后，必须再次执行安全退出。
        """
        self.safe_exit_confirmed = False

    def _on_acquisition_state_changed(self, _running):
        self.acquisition_running = bool(
            self.manual_acquire_tab.is_acquiring
            or self.waveplate_scan_tab.is_acquiring
        )
        if self.acquisition_running:
            self.safe_exit_confirmed = False

    def _shutdown_hardware_services(self, wait):
        try:
            self.lightfield_controller.shutdown(wait=bool(wait))
        except Exception:
            pass
        try:
            self.kinesis_controller.shutdown(wait=bool(wait))
        except Exception:
            pass

    def closeEvent(self, event):
        event.ignore()
        if getattr(self, "_closing", False):
            return
        self._closing = True
        try:
            blocked = ""
            if has_running_analysis_tasks():
                blocked = "正在执行数据分析任务，请等待完成。"
            elif self.home_tab.is_connecting:
                blocked = "设备正在连接，请等待完成。"
            elif self.manual_acquire_tab.is_acquiring or self.waveplate_scan_tab.is_acquiring:
                blocked = "正在采谱或运动，请先按 STOP 停止采集，或等待运动完成。"
            if blocked:
                ExitDialog(self, blocked=blocked).exec()
                return
            lightfield = device_status(lambda: self.lightfield_controller.is_connected
                                       or self.lightfield_raw_controller.auto is not None)
            kinesis = device_status(lambda: self.kinesis_controller.is_connected
                                    or self.kinesis_raw_controller.device is not None)
            if ExitDialog(self, lightfield, kinesis).exec() != QDialog.DialogCode.Accepted:
                return
            if lightfield is not False or kinesis is not False:
                self.safe_exit_confirmed = False
                self.home_tab.safe_exit()
                if not self.safe_exit_confirmed:
                    QMessageBox.warning(self, "释放资源失败", "请查看硬件与设备页的日志，然后重试。")
                    return
            self._shutdown_hardware_services(wait=True)
            event.accept()
        finally:
            self._closing = False
