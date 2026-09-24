# -*- coding: utf-8 -*-
from app_info import APP_NAME, APP_VERSION

from hardware.lightfield_controller import LightFieldController
from hardware.lightfield_service import LightFieldService
from hardware.kinesis_controller import KinesisController
from hardware.kinesis_service import KinesisService

from PySide6.QtWidgets import (
    QMainWindow,
    QTabWidget,
    QMessageBox,
)

from gui.tab_home_connection import HomeConnectionTab
from gui.tab_numbered_acquisition import NumberedAcquisitionTab
from gui.tab_waveplate_acquisition import WaveplateAcquisitionTab
from gui.tab_spectrum_analysis import SpectrumAnalysisTab
from gui.tab_elliptical_polarization import EllipticalPolarizationTab
from gui.tab_nonlinear_fit import NonlinearFitTab
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks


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

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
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

        self.manual_acquire_tab.safe_exit_requested.connect(
            self._safe_exit_from_numbered_tab
        )
        self.waveplate_scan_tab.safe_exit_requested.connect(
            self._safe_exit_from_waveplate_tab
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

        self.tabs.addTab(self.home_tab, "程序信息与连接设置")
        self.tabs.addTab(self.manual_acquire_tab, "普通采谱（编号采谱）")
        self.tabs.addTab(self.waveplate_scan_tab, "电动波片架联动采谱")
        self.tabs.addTab(self.spe_processing_tab, "光谱数据分析")
        self.tabs.addTab(self.ellipse_analysis_tab, "椭圆偏振光分析")
        self.tabs.addTab(self.normalization_fit_tab, "非线性极化率计算与峰拟合")

        self.setCentralWidget(self.tabs)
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

    def _safe_exit_from_numbered_tab(self):
        self.home_tab.safe_exit()
        self.manual_acquire_tab.notify_safe_exit_result(
            self.safe_exit_confirmed
        )

    def _safe_exit_from_waveplate_tab(self):
        self.home_tab.safe_exit()
        self.waveplate_scan_tab.notify_safe_exit_result(
            self.safe_exit_confirmed
        )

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
        """处理窗口关闭请求，并根据分析任务和硬件状态执行安全退出流程。"""

        if has_running_analysis_tasks():
            QMessageBox.warning(
                self,
                "数据处理仍在进行",
                "当前仍有数据导入、处理或导出任务正在运行。\n\n"
                "请等待进度条完成后再关闭程序，确保本次处理和文件保存完整结束。",
            )
            event.ignore()
            return

        if bool(getattr(self.home_tab, "is_connecting", False)):
            QMessageBox.warning(
                self,
                "设备仍在连接",
                "LightField 或 Kinesis 正在建立连接。\n\n"
                "请等待连接结果提示出现后再关闭程序。",
            )
            event.ignore()
            return

        # 关闭前实时读取两个采谱页面的运行状态，将采谱、Homing 和波片运动统一纳入忙碌状态判断。
        self.acquisition_running = bool(
            self.manual_acquire_tab.is_acquiring
            or self.waveplate_scan_tab.is_acquiring
        )

        hardware_active = bool(
            self.lightfield_controller.is_connected
            or self.kinesis_controller.is_connected
        )

        # 离线分析状态下直接完成服务收尾并关闭窗口。
        if not hardware_active and not self.acquisition_running:
            self._shutdown_hardware_services(wait=True)
            event.accept()
            return

        if self.safe_exit_confirmed:
            self._shutdown_hardware_services(wait=True)
            event.accept()
            return

        warning_box = QMessageBox(self)
        warning_box.setIcon(
            QMessageBox.Icon.Warning
        )
        warning_box.setWindowTitle(
            "尚未安全退出"
        )

        if self.acquisition_running:
            warning_box.setText(
                "当前仍在采谱，而且还未安全退出。"
            )
            warning_box.setInformativeText(
                "强制关闭可能造成当前光谱损坏，并可能导致 LightField 进程卡死。\n\n"
                "建议点击“取消退出”，回到当前采谱页按 STOP，"
                "等待停止后再使用“安全退出并释放资源”。\n\n"
                "仍要强制退出程序吗？"
            )
        else:
            warning_box.setText(
                "还未安全退出，可能会导致 LightField 进程卡死。"
            )
            warning_box.setInformativeText(
                "建议点击“取消退出”，然后使用页面底部的"
                "“安全退出并释放资源”按钮。\n\n"
                "仍要强制退出程序吗？"
            )

        force_exit_button = warning_box.addButton(
            "仍要退出",
            QMessageBox.ButtonRole.DestructiveRole,
        )

        cancel_button = warning_box.addButton(
            "取消退出",
            QMessageBox.ButtonRole.RejectRole,
        )

        # 对话框默认聚焦“取消”，强制退出需要用户明确选择。
        warning_box.setDefaultButton(
            cancel_button
        )

        warning_box.exec()

        if warning_box.clickedButton() is force_exit_button:
            self._shutdown_hardware_services(wait=False)
            event.accept()
        else:
            event.ignore()
