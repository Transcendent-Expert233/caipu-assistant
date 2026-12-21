# -*- coding: utf-8 -*-

"""光谱数据分析主页面。"""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QGroupBox, QLabel, QMessageBox, QTabWidget, QVBoxLayout, QWidget, QScrollArea, QSizePolicy

from gui.project_manager.sections import SECTIONS
from gui.spectrum_analysis.common_widgets import SpectrumPreviewWidget, stage_display_name

from gui.spectrum_analysis.background_page import BackgroundPage
from gui.spectrum_analysis.import_cosmic_page import ImportCosmicPage
from gui.spectrum_analysis.peak_page import PeakPage
from gui.spectrum_analysis.reference_page import ReferencePage
from gui.spectrum_analysis.smoothing_page import SmoothingPage
from processing.spectrum_models import AnalysisSession
from gui.widgets import theme


class SpectrumAnalysisTab(QWidget):
    def __init__(self, config_manager, parent=None, *, project_data=None, open_data=None, external_busy=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.session = AnalysisSession()

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        from gui.widgets.scroll_layout import configure_page_scroll_area
        self.history_scroll = configure_page_scroll_area(QScrollArea())
        self.history_scroll.setObjectName("processingWorkspaceScroll")
        content = QWidget()
        self.history_scroll.setWidget(content)
        shell.addWidget(self.history_scroll)
        layout = QVBoxLayout(content)
        title = QLabel(SECTIONS["processing"])
        theme.heading(title)
        description = QLabel(
            "该模块可独立完成光谱数据处理，无需连接 LightField 或 Kinesis。"
            "各步骤均可单独导出；背景扣除、光谱平滑与缩放、参考样品归一化和区间寻峰均为可选功能。"
        )
        description.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(description)
        self.workflow_status = QLabel("当前流程结果：尚未生成")
        self.workflow_status.setWordWrap(True)
        layout.addWidget(self.workflow_status)

        self.steps = QTabWidget()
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
            "① 宇宙射线去除、时间归一化与帧平均",
        )
        self.steps.addTab(self.background_page, "② 背景扣除（可选）")
        self.steps.addTab(self.smoothing_page, "③ 光谱平滑与缩放（可选）")
        self.steps.addTab(self.reference_page, "④ 参考样品归一化（可选）")
        self.steps.addTab(self.peak_page, "⑤ 区间寻峰（可选）")
        if project_data is not None:
            from gui.spectrum_analysis.project_workflow import ProjectWorkflow
            self.project_workflow = ProjectWorkflow(self, project_data, open_data, external_busy or (lambda: False))
            self.session.project_processing = self.project_workflow
            layout.addWidget(self.project_workflow)
            QTimer.singleShot(0, self, self.project_workflow.restore_last)
        self.steps.setMinimumHeight(480)
        layout.addWidget(self.steps, 1)

        theme.apply_page(self, groups=self.findChildren(QGroupBox))
        theme.mark(description, "caipuText", "secondary")
        theme.set_status(self.workflow_status, "info")
        self.steps.tabBar().setUsesScrollButtons(True)
        if project_data is not None:
            # Each step owns its scrollbar. The tab viewport can shrink in
            # short windows without a second page-level scroll area.
            self.smoothing_page.compact_layout()
        for preview in self.findChildren(SpectrumPreviewWidget):
            preview.apply_theme()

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

        def top():
            if self.steps.currentWidget() is page:
                from PySide6.QtWidgets import QScrollArea
                scroll = page.findChild(QScrollArea, "pageScrollArea")
                if scroll is not None:
                    scroll.verticalScrollBar().setValue(0)
        top()
        def refresh_target():
            if self.steps.currentWidget() is not page:
                return
            try:
                page.refresh_from_session()
                top()
                QTimer.singleShot(0, self, top)
            except Exception as exc:
                QMessageBox.critical(
                    page,
                    f"{step_name}载入失败",
                    f"已进入{step_name}页面，但自动载入当前流程结果失败。\n"
                    f"{type(exc).__name__}: {exc}\n\n"
                    "可以在本页点击“载入当前流程结果”重试。",
                )

        QTimer.singleShot(0, self, refresh_target)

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
