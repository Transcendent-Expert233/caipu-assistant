# -*- coding: utf-8 -*-

"""光谱数据分析主页面。"""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from gui.spectrum_analysis.common_widgets import stage_display_name

from gui.spectrum_analysis.background_page import BackgroundPage
from gui.spectrum_analysis.import_cosmic_page import ImportCosmicPage
from gui.spectrum_analysis.peak_page import PeakPage
from gui.spectrum_analysis.reference_page import ReferencePage
from gui.spectrum_analysis.smoothing_page import SmoothingPage
from processing.spectrum_models import AnalysisSession


class SpectrumAnalysisTab(QWidget):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = AnalysisSession()

        layout = QVBoxLayout(self)
        title = QLabel("光谱数据分析")
        title.setStyleSheet("font-size: 15pt; font-weight: bold;")
        description = QLabel(
            "该模块可独立完成光谱数据处理，无需连接 LightField 或 Kinesis。"
            "各步骤均可单独导出；背景扣除、光谱平滑与缩放、参考样品归一化和区间寻峰均为可选功能。"
        )
        description.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(description)
        self.workflow_status = QLabel("当前流程结果：尚未生成")
        self.workflow_status.setWordWrap(True)
        self.workflow_status.setStyleSheet(
            "QLabel{background:#eef6ff;border:1px solid #90caf9;padding:6px;color:#174a7e;}"
        )
        layout.addWidget(self.workflow_status)

        self.steps = QTabWidget()
        self.steps.setStyleSheet(
            """
            QTabWidget::pane {
                border: 1px solid #b0bec5;
                top: -1px;
            }
            QTabBar::tab {
                color: #405466;
                background: #edf1f5;
                border: 1px solid #cfd8dc;
                border-bottom: 3px solid #cfd8dc;
                padding: 8px 13px;
                min-height: 24px;
                margin-right: 3px;
                font-size: 9.75pt;
                font-weight: 600;
            }
            QTabBar::tab:hover:!selected {
                color: #0d47a1;
                background: #e3f2fd;
            }
            QTabBar::tab:selected {
                color: white;
                background: #1565c0;
                border: 1px solid #0d47a1;
                border-bottom: 3px solid #0b3d91;
                font-weight: bold;
            }
            """
        )
        self.steps.tabBar().setExpanding(False)
        self.import_page = ImportCosmicPage(
            config_manager=self.config_manager,
            session=self.session,
        )
        self.background_page = BackgroundPage(
            config_manager=self.config_manager,
            session=self.session,
        )
        self.smoothing_page = SmoothingPage(
            config_manager=self.config_manager,
            session=self.session,
        )
        self.reference_page = ReferencePage(
            config_manager=self.config_manager,
            session=self.session,
        )
        self.peak_page = PeakPage(
            config_manager=self.config_manager,
            session=self.session,
        )

        self.steps.addTab(
            self.import_page,
            "1. 宇宙射线去除、时间归一化与帧平均",
        )
        self.steps.addTab(self.background_page, "2. 背景扣除（可选）")
        self.steps.addTab(self.smoothing_page, "3. 光谱平滑与缩放（可选）")
        self.steps.addTab(self.reference_page, "4. 参考样品归一化（可选）")
        self.steps.addTab(self.peak_page, "5. 区间寻峰（可选）")
        layout.addWidget(self.steps, 1)

        self.import_page.request_next_page.connect(self._go_background)
        self.background_page.request_next_page.connect(self._go_smoothing)
        self.smoothing_page.request_next_page.connect(self._go_reference)
        self.reference_page.request_next_page.connect(self._go_peak)
        self.import_page.records_changed.connect(self._refresh_downstream)
        self.background_page.records_changed.connect(self._refresh_smoothing_and_downstream)
        self.smoothing_page.records_changed.connect(self._refresh_reference_and_peak)
        self.reference_page.records_changed.connect(self._refresh_peak)
        self.import_page.records_changed.connect(self._update_workflow_status)
        self.background_page.records_changed.connect(self._update_workflow_status)
        self.smoothing_page.records_changed.connect(self._update_workflow_status)
        self.reference_page.records_changed.connect(self._update_workflow_status)
        self._update_workflow_status()

    def _open_step(self, page, step_name):
        """先切换到目标页面，再在下一轮事件循环中载入当前流程数据。

        页面切换与数据载入保持两个独立步骤；载入异常在目标页面直接提示，
        使导航状态始终与用户当前看到的页面一致。
        """
        self.steps.setCurrentWidget(page)

        def refresh_target():
            try:
                page.refresh_from_session()
            except Exception as exc:
                QMessageBox.critical(
                    page,
                    f"{step_name}载入失败",
                    f"已进入{step_name}页面，但自动载入当前流程结果失败。\n"
                    f"{type(exc).__name__}: {exc}\n\n"
                    "可以在本页点击“载入当前流程结果”重试。",
                )

        QTimer.singleShot(0, refresh_target)

    def _go_background(self):
        self._open_step(self.background_page, "背景扣除")

    def _go_smoothing(self):
        self._open_step(self.smoothing_page, "光谱平滑与缩放")

    def _go_reference(self):
        self._open_step(self.reference_page, "参考样品归一化")

    def _go_peak(self):
        self._open_step(self.peak_page, "区间寻峰")

    def _update_workflow_status(self):
        stage = str(self.session.settings.get("current_stage", "") or "")
        records = [
            record for record in self.session.current_records
            if record.is_valid and record.spectrum_for_stage() is not None
        ]
        if not records or not stage:
            self.workflow_status.setText("当前流程结果：尚未生成")
            return
        parts = []
        if self.session.time_normalized_records:
            parts.append("时间归一化与帧平均")
        if self.session.background_corrected_records:
            parts.append("背景扣除")
        if self.session.smoothed_records:
            parts.append("光谱平滑与缩放")
        if self.session.reference_normalized_records:
            parts.append("参考样品归一化")
        if not parts:
            parts = [stage_display_name(stage)]
        self.workflow_status.setText(
            f"当前流程结果：{' → '.join(parts)}｜{len(records)} 张谱"
        )

    def _refresh_downstream(self):
        # 当前流程更新后清理下游页面的流程输入；手动读取的 Excel 数据保持独立。
        self.background_page.invalidate_upstream_session_data()
        self.smoothing_page.invalidate_upstream_session_data()
        self.reference_page.invalidate_upstream_session_data()
        self.peak_page.invalidate_upstream_session_data()

    def _refresh_smoothing_and_downstream(self):
        self.smoothing_page.invalidate_upstream_session_data()
        self.reference_page.invalidate_upstream_session_data()
        self.peak_page.invalidate_upstream_session_data()

    def _refresh_reference_and_peak(self):
        self.reference_page.invalidate_upstream_session_data()
        self.peak_page.invalidate_upstream_session_data()

    def _refresh_peak(self):
        self.peak_page.invalidate_upstream_session_data()
