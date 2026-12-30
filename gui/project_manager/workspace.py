"""A project-bound workspace that instantiates analysis pages on demand."""

import sqlite3

from infrastructure.project.files import ProjectError

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QPlainTextEdit, QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QStackedWidget, QStyledItemDelegate, QTabWidget, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks
from gui.tab_program_info import ProgramInfoTab
from gui.widgets import theme
from gui.widgets.action_icons import LoadingRing
from gui.widgets.button_styles import style_primary_action_button
from gui.widgets.scroll_layout import configure_page_scroll_area
from gui.widgets.ui_layouts import add_left_aligned_action_row
from infrastructure.project.preferences import template_settings
from infrastructure.project.transfers import LOCATION_WORKSPACE
from .widgets import heading, label, local_time

from .sections import SECTIONS, section_icon
from .shortcuts import ShortcutGrid


class ProjectAnalysisConfig:
    """The inherited analysis controls store an import override as a session draft."""

    def __init__(self, data):
        self.data = data
        self.defaults = {**template_settings(data.project_info()['template_id']), **data.settings()}
        self.overrides = data.load_draft("analysis_import", "inputs") or {}

    def get(self, key, default=None):
        return self.overrides.get(key, self.defaults.get(key, default))

    def set(self, key, value):
        if self.overrides.get(key, self.defaults.get(key)) != value:
            change = {**self.overrides, key: value}
            self.data.save_draft("analysis_import", "inputs", change)
            self.overrides = change


class _NavigationDelegate(QStyledItemDelegate):
    """Keep navigation names searchable and accessible even in an icon-only rail."""

    compact = False

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self.compact:
            option.text = ""


class ProjectWorkspace(QWidget):
    return_requested = Signal()
    save_requested = Signal()

    def __init__(self, data, run_data_job, *, device_provider=None, catalog=None, data_job_busy=None):
        super().__init__()
        self.data = data
        self.run_data_job = run_data_job
        self.data_job_busy = data_job_busy or (lambda: False)
        self.data.structure_busy = lambda: self.hardware_busy or self.data_job_busy()
        self.structural_depth = 0
        self.data.machine_notice=lambda msg: self.window().statusBar().showMessage(msg)
        self.device_provider = device_provider
        self.catalog = catalog
        self.home_hardware = None
        self.numbered = None
        self.waveplate = self.ell14 = self.stage_tab = None
        self.acquisition_tabs = None
        self.analysis_config = ProjectAnalysisConfig(data)
        self.pages = {}
        self.views = {}
        info = data.project_info()
        self.last_view = data.load_draft(LOCATION_WORKSPACE, "last") or {}
        self.last_section = self.last_view.get("section", "overview")
        if self.last_section not in SECTIONS:
            self.last_section = "overview"
        self.current_section = "overview"
        self._section_token = 0
        self._immediate_navigation = False
        self._loading_view = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        top = QHBoxLayout()
        top.addWidget(heading(info["name"], "project"), 1)
        self.saved = label("已打开")
        theme.mark(self.saved, "caipuBadge")
        top.addWidget(self.saved)
        outer.addLayout(top)

        save = QPushButton("保存项目")
        save.setShortcut("Ctrl+S")
        save.setToolTip("保存当前工作状态并创建项目快照，可用于跨电脑更新。")
        style_primary_action_button(save)
        save.clicked.connect(self.save_requested)
        close = QPushButton("返回首页")
        close.clicked.connect(self.return_requested)
        add_left_aligned_action_row(outer, [save, close])

        content = QHBoxLayout()
        self.navigation = QListWidget()
        self.navigation.setMinimumWidth(193)
        self.navigation.setMaximumWidth(222)
        self.navigation.setIconSize(QSize(23, 23))
        self._nav_delegate = _NavigationDelegate(self.navigation)
        self.navigation.setItemDelegate(self._nav_delegate)
        for key, caption in SECTIONS.items():
            item = QListWidgetItem(section_icon(key), caption)
            item.setToolTip(caption)
            self.navigation.addItem(item)
        self.navigation.setAccessibleName("项目工作区")
        theme.mark(self.navigation, "caipuNavigation")
        self.stack = QStackedWidget()
        content.addWidget(self.navigation)
        content.addWidget(self.stack, 1)
        outer.addLayout(content, 1)
        theme.apply_page(self)
        self.navigation.currentRowChanged.connect(self._show_section)
        self.navigation.setCurrentRow(0)

    def _resize_plot_navigation(self):
        compact = self.current_section == "plotting" and self.width() < 1020
        if self._nav_delegate.compact != compact:
            self._nav_delegate.compact = compact
            self.navigation.setMinimumWidth(56 if compact else 193)
            self.navigation.setMaximumWidth(56 if compact else 222)
            self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if compact
                                                        else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.navigation.doItemsLayout()
            self.navigation.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_nav_delegate"):
            self._resize_plot_navigation()

    def navigate(self, key):
        if key in SECTIONS:
            index = tuple(SECTIONS).index(key)
            self._immediate_navigation = True
            try:
                if self.navigation.currentRow() == index and key not in self.pages:
                    self._show_section(index)
                else:
                    self.navigation.setCurrentRow(index)
            finally:
                self._immediate_navigation = False

    def open_result_plot(self, spec, datasets):
        if "plotting" not in self.pages:
            self.navigate("plotting")
        tabs = self.pages["plotting"]
        page = tabs.target(spec)

        def use():
            self.navigate("plotting")
            tabs.setCurrentWidget(page)
            page.show_result_plan(spec, datasets)

        if page.confirm_close(use):
            use()

    def _show_section(self, row):
        if row < 0:
            return
        key = tuple(SECTIONS)[row]
        for index, section in enumerate(SECTIONS):
            self.navigation.item(index).setIcon(section_icon(section, index == row))
        self._section_token += 1
        token = self._section_token
        if (not self._immediate_navigation and key not in self.pages
                and key in {"data", "processing", "ellipse", "fitting", "plotting"}):
            self._show_loading_section(key)
            def deferred():
                if token != self._section_token:
                    return
                try:
                    self._mount_section(key, background=True)
                except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
                    self._show_loading_section(key, error=str(exc))
            QTimer.singleShot(32, self, deferred)
        else:
            self._mount_section(key)

    def _show_loading_section(self, key, *, error=None):
        if self._loading_view is not None:
            self.stack.removeWidget(self._loading_view)
            self._loading_view.deleteLater()
        self._loading_view = QWidget()
        layout = QVBoxLayout(self._loading_view)
        layout.addWidget(heading(f"正在准备{SECTIONS[key]}工作区" if error is None else f"{SECTIONS[key]}加载失败"))
        if error is None:
            layout.addWidget(LoadingRing())
        if error:
            message = label(error)
            message.setWordWrap(True)
            layout.addWidget(message)
            retry = QPushButton("重试")
            retry.clicked.connect(lambda: self._show_section(tuple(SECTIONS).index(key)))
            layout.addWidget(retry)
        layout.addStretch()
        self.stack.addWidget(self._loading_view)
        self.stack.setCurrentWidget(self._loading_view)

    def _mount_section(self, key, *, background=False):
        if key not in self.pages:
            page = self._make_page(key)
            page.project_task_title = SECTIONS[key]
            accent = {"hardware": "teal", "acquisition": "teal", "data": "teal",
                      "ellipse": "violet", "fitting": "violet", "logs": "log_accent"}.get(key)
            if accent:
                theme.mark(page, "caipuAccent", accent)
            theme.apply_page(page, include_groups=True)
            self.pages[key] = page
            view = page
            if key in {"acquisition","plotting"}:
                view=QWidget()
                column=QVBoxLayout(view)
                column.setContentsMargins(0,0,0,0);column.setSpacing(3)
                column.addWidget(heading(SECTIONS[key]))
                column.addWidget(page,1)
            if key == "logs":
                view = configure_page_scroll_area(QScrollArea())
                view.setWidget(page)
            self.views[key] = view
            self.stack.addWidget(view)
            if key in {"ellipse", "fitting"}:
                page.project_analysis.saved_state = page.project_analysis.edit_state()
                page.project_analysis.load_draft(quiet=True)
        self.stack.setCurrentWidget(self.views[key])
        if self._loading_view is not None:
            self.stack.removeWidget(self._loading_view)
            self._loading_view.deleteLater()
            self._loading_view = None
        self.current_section = key
        self._resize_plot_navigation()
        if key != "overview":
            self.last_section = key
        if key == "overview":
            self.refresh_overview()
        elif key == "logs":
            self.pages["logs"].reload()
        elif key == "acquisition":
            self.acquisition_tabs.currentWidget().project_records.refresh_preview()
        elif key == "data":
            page = self.pages["data"]
            if (background or page._snapshot_revision is not None) and page.view_key() == "browse":
                page.load_browser_background()
            else:
                page.refresh_active()

    def continue_work(self):
        key = self.last_section
        created = key in self.pages
        self.navigate(key)
        if created:
            return
        page = self.pages[key]
        if key == "data":
            page.restore_view(self.last_view.get("data_view", "browse"))
        elif key == "acquisition":
            page.setCurrentIndex(3 if self.last_view.get("esp301") else 2 if self.last_view.get("ell14") else 1 if self.last_view.get("waveplate") else 0)
        elif key == "plotting":
            if self.last_view.get("plot_tabs"):
                page.restore_view(self.last_view["plot_tabs"])
            elif self.last_view.get("plot_plan"):
                page.open_plan(self.last_view["plot_plan"])
        # Professional drafts are restored once when the workspace is mounted.

    @staticmethod
    def _scroll_page(title):
        scroll = configure_page_scroll_area(QScrollArea())
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(12, 8, 12, 8)
        column.addWidget(heading(title))
        scroll.setWidget(page)
        return scroll, column

    def _make_page(self, key):
        if key in ("hardware", "acquisition"):
            self._prepare_hardware_pages()
            return self.home_hardware if key == "hardware" else self.acquisition_tabs
        if key == "data":
            from .data_workspace import ProjectDataWorkspace
            from .catalog_navigation import dispatch_catalog_action
            page = ProjectDataWorkspace(self.data, self.run_data_job, auto_reload=False)
            page.structure_scope = self
            page.install_catalog(self.data.catalog, lambda action, rows: dispatch_catalog_action(self, action, rows))
            if self.last_view.get("data_splitter"):
                page.explorer.splitter.setSizes(self.last_view["data_splitter"])
            page.spectra_requested.connect(self._use_project_spe)
            page.workbook_requested.connect(self._use_project_workbook)
            return page
        if key == "processing":
            from gui.tab_spectrum_analysis import SpectrumAnalysisTab
            return SpectrumAnalysisTab(config_manager=self.analysis_config, project_data=self.data,
                                       open_data=lambda: self.navigate("data"),
                                       external_busy=lambda: self.data_job_busy() or self.structural_depth)
        if key == "ellipse":
            from gui.tab_elliptical_polarization import EllipticalPolarizationTab
            return EllipticalPolarizationTab(config_manager=self.analysis_config, project_data=self.data,
                                            project_busy=lambda: self.data_job_busy() or self.structural_depth)
        if key == "fitting":
            from gui.tab_nonlinear_fit import NonlinearFitTab
            return NonlinearFitTab(config_manager=self.analysis_config, project_data=self.data,
                                            project_busy=lambda: self.data_job_busy() or self.structural_depth)
        if key == "plotting":
            from .plot_workspace import ProjectPlotTabs
            return ProjectPlotTabs(self.data, lambda: self.data_job_busy() or self.structural_depth)
        if key == "help":
            page = ProgramInfoTab(project_mode=True)
            return page
        if key == "logs":
            from .log_workspace import ProjectLogWorkspace
            return ProjectLogWorkspace(self.data)
        return self._make_overview()

    @staticmethod
    def _overview_card(caption):
        card = QFrame()
        theme.mark(card, "caipuCard")
        body = QVBoxLayout(card)
        inset = theme.metric("section_inset")
        body.setContentsMargins(inset, 12, inset, 12)
        body.setSpacing(6)
        body.addWidget(heading(caption, "section"))
        return card, body

    def _make_overview(self):
        scroll, column = self._scroll_page(SECTIONS["overview"])
        column.setSpacing(theme.metric("gap_group"))
        info = self.data.project_info()
        description, notes = self._overview_card("项目简介")
        self.description_text = label(info["description"] or "暂无项目简介")
        notes.addWidget(self.description_text)
        edit = QPushButton("编辑简介")
        edit.clicked.connect(self._edit_description)
        add_left_aligned_action_row(notes, [edit])
        column.addWidget(description)

        details, body = self._overview_card("项目资料")
        for text in (f"项目位置  {self.data.context.root}", f"创建于  {local_time(info['created_at'])}"):
            item = label(text)
            theme.mark(item, "caipuText", "secondary")
            body.addWidget(item)
        self.last_check = label("上次完整校验：未记录")
        body.addWidget(self.last_check)
        check = QPushButton("执行完整文件校验")
        check.clicked.connect(self._check_from_overview)
        add_left_aligned_action_row(body, [check])
        column.addWidget(details)

        statistics, stats_body = self._overview_card("实验统计")
        metrics = QHBoxLayout()
        metrics.setSpacing(theme.metric("gap_control"))
        self.overview_metrics = {}
        for key, caption in (("experiment_types", "实验类型"), ("spectra", "可用 SPE"),
                             ("tasks", "处理任务"), ("unfinished", "待继续任务")):
            card = QFrame()
            theme.mark(card, "caipuCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(16, 10, 16, 10)
            title = label(caption)
            theme.mark(title, "caipuText", "secondary")
            value = heading("0", "metric")
            value.setAccessibleName(caption)
            self.overview_metrics[key] = value
            layout.addWidget(title)
            layout.addWidget(value)
            metrics.addWidget(card, 1)
        stats_body.addLayout(metrics)
        column.addWidget(statistics)

        work, body = self._overview_card("继续工作")
        self.pending = label("")
        body.addWidget(self.pending)
        self.continue_button = QPushButton("继续上次工作")
        self.continue_button.clicked.connect(self.continue_work)
        style_primary_action_button(self.continue_button)
        add_left_aligned_action_row(body, [self.continue_button])
        body.addWidget(ShortcutGrid(self.navigate))
        column.addWidget(work)

        activity, body = self._overview_card("最近操作")
        self.recent_log = label("")
        self.recent_save = label("")
        for item in (self.recent_log, self.recent_save):
            theme.mark(item, "caipuText", "secondary")
        body.addWidget(self.recent_log)
        body.addWidget(self.recent_save)
        column.addWidget(activity)
        column.addStretch(1)
        return scroll

    def _check_from_overview(self):
        if self.hardware_busy or self.data_job_busy() or has_running_analysis_tasks():
            return
        from application.project_service import ProjectService
        root = self.data.context.root
        def work(progress):
            with ProjectService.open_active(root) as current:
                return current.check_files(progress)
        def done(issues):
            self.data.open_issues = tuple(issues)
            self.refresh_overview()
            self.saved.setText("待保存快照")
            if issues:
                QMessageBox.warning(self, "完整文件校验", "以下文件需要核查：\n" +
                                    "\n".join(f"{issue.relative_path}（{issue.code}）" for issue in issues[:12]))
            else:
                QMessageBox.information(self, "完整文件校验", "校验完成。项目文件可用。")
        self.run_data_job("校验项目文件内容", work, done)

    def _edit_description(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑项目简介")
        dialog.resize(540, 300)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(self.data.project_info()["description"])
        editor.setAccessibleName("项目简介")
        layout.addWidget(editor)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            if self.data.update_description(editor.toPlainText()):
                self.saved.setText("待保存快照")
                self.refresh_overview()
        except (OSError, sqlite3.Error, ValueError, ProjectError) as exc:
            QMessageBox.warning(self, "无法保存项目简介", str(exc))

    def _prepare_hardware_pages(self):
        if self.home_hardware is not None:
            return
        from application.project_devices import ManualDeviceSetup, ProjectAcquisitionConfig, ProjectNamingTags
        from gui.project_manager.acquisition import AcquisitionBinding
        from gui.tab_home_connection import HomeConnectionTab
        from gui.tab_numbered_acquisition import NumberedAcquisitionTab
        from gui.tab_waveplate_acquisition import WaveplateAcquisitionTab

        runtime = self.device_provider()
        config = ProjectAcquisitionConfig(self.data, self.catalog)
        setup = ManualDeviceSetup(runtime)
        binding = AcquisitionBinding(self.data, setup, config)
        tags = ProjectNamingTags(config)
        home = HomeConnectionTab(config, runtime.lightfield, runtime.kinesis, parent=self.stack,
                                 project_setup=setup)
        home.restore_project_form(self.data.load_draft("acquisition", "hardware_form") or {})
        numbered_config = ProjectAcquisitionConfig(self.data, self.catalog, form="numbered_form")
        numbered = NumberedAcquisitionTab(numbered_config, runtime.lightfield, project=binding, project_tags=tags)
        waveplate_config = ProjectAcquisitionConfig(self.data, self.catalog, form="waveplate_form")
        waveplate = WaveplateAcquisitionTab(waveplate_config, runtime.lightfield, runtime.kinesis,
                                          project=binding, project_tags=tags)
        from gui.tab_elliptec_acquisition import ElliptecAcquisitionTab
        ell_config = ProjectAcquisitionConfig(self.data,self.catalog,form="ell14_form")
        self.ell14 = ElliptecAcquisitionTab(ell_config,runtime.lightfield,runtime.elliptec,project=binding,project_tags=tags)
        from gui.tab_esp301_acquisition import Esp301Tab
        stage_config=ProjectAcquisitionConfig(self.data,self.catalog,form="esp301_form")
        self.stage_tab=Esp301Tab(stage_config,runtime.lightfield,project=binding,project_tags=tags)
        self.stage_tab.device_status_source = numbered.device_status_source = waveplate.device_status_source = self.ell14.device_status_source = home
        numbered_config.form_defaults.clear()
        waveplate_config.form_defaults.clear()
        ell_config.form_defaults = {k:v for k,v in ell_config.form_defaults.items() if k.startswith("waveplate_")}
        pages = QTabWidget(self.stack)
        pages.setDocumentMode(True)
        pages.addTab(numbered, "普通采谱")
        pages.addTab(waveplate, "PRM1Z8 电动波片架联动采谱")
        pages.addTab(self.ell14, "ELL14K 电动波片架联动采谱")
        pages.addTab(self.stage_tab,"ESP301 电动位移台联动采谱")
        pages.setCurrentIndex(3 if self.last_view.get("esp301") else 2 if self.last_view.get("ell14") else 1 if self.last_view.get("waveplate") else 0)
        self.home_hardware, self.numbered, self.waveplate = home, numbered, waveplate
        self.acquisition_tabs = pages
        pages.currentChanged.connect(lambda _: pages.currentWidget().project_records.refresh_preview())
        home.set_acquisition_state_provider(lambda: self.acquiring)
        home.grating_changed.connect(numbered.set_grating_from_home)
        home.grating_changed.connect(waveplate.set_grating_from_home)
        home.ir_center_changed.connect(numbered.set_ir_center_from_home)
        home.ir_center_changed.connect(waveplate.set_ir_center_from_home)
        home.grating_changed.connect(self.ell14.set_grating_from_home)
        home.ir_center_changed.connect(self.ell14.set_ir_center_from_home)
        home.grating_changed.connect(self.stage_tab.set_grating_from_home)
        home.ir_center_changed.connect(self.stage_tab.set_ir_center_from_home)
        for current in (numbered,waveplate,self.ell14,self.stage_tab):
            current.set_external_busy_provider(lambda own=current:any(self._other_hardware_busy(other) for other in (numbered,waveplate,self.ell14,self.stage_tab) if other is not own))
        home.project_setup_changed.connect(self._refresh_device_tabs)
        for tab in (numbered, waveplate, self.ell14,self.stage_tab):
            tab.hardware_settings_requested.connect(self._show_hardware)
            tab.acquisition_state_changed.connect(home._refresh_project_setup)
        self._refresh_device_tabs()

    def _show_hardware(self):
        self.navigate("hardware")

    @property
    def acquiring(self):
        return any(tab is not None and tab.is_acquiring for tab in (self.numbered, self.waveplate, self.ell14,self.stage_tab))

    def _other_hardware_busy(self, other):
        home = self.home_hardware
        return (other.is_acquiring or any(getattr(other,k,None) is not None for k in ("acquisition_thread","scan_thread","linked_stop_thread","stop_thread","kinesis_action_thread")) or self.structural_depth or self.data_job_busy()
                or home.is_connecting or bool(home.ell_panel and home.ell_panel.job))

    @property
    def hardware_busy(self):
        if self.home_hardware is None:
            return False
        home, numbered, waveplate = self.home_hardware, self.numbered, self.waveplate
        # Include the interval between QThread finishing and the GUI handling
        # the queued result/finished signals, before disposing those pages.
        return self.acquiring or any((
            home.lightfield_connect_thread, home.kinesis_connect_thread, numbered.acquisition_thread,
            numbered.stop_thread, waveplate.scan_thread, waveplate.linked_stop_thread,
            waveplate.kinesis_action_thread, home.ell_panel.job if home.ell_panel else None,
            home.stage_panel.job if home.stage_panel else None,self.stage_tab.acquisition_thread,self.stage_tab.manual_job,self.stage_tab.stop_thread,
            self.ell14.scan_thread,self.ell14.linked_stop_thread,self.ell14.kinesis_action_thread,
        )) or home.project_setup.runtime.busy

    def hardware_feedback(self):
        home, numbered, waveplate = self.home_hardware, self.numbered, self.waveplate
        if self.stage_tab and self.stage_tab.is_acquiring:
            return "ESP301 位移台任务",self.stage_tab.progress_bar.value(),self.stage_tab.progress_bar.maximum(),self.stage_tab.task_phase
        if home.stage_panel and home.stage_panel.job:return "ESP301 设备操作",0,0,home.stage_panel.detail.text()
        if self.ell14 and (self.ell14.is_acquiring or self.ell14.scan_thread):
            return "ELL14K 联动或手动操作",self.ell14.progress_bar.value(),self.ell14.progress_bar.maximum(),self.ell14.scan_phase_label.text()
        if home.ell_panel and home.ell_panel.job:
            return "ELL14K 设备操作",0,0,home.ell_panel.detail.text()
        if numbered.stop_thread or waveplate.linked_stop_thread or self.ell14 and self.ell14.linked_stop_thread:
            return "停止采集", 0, 0, "等待设备停止"
        if waveplate.scan_thread or waveplate.is_acquiring:
            bar = waveplate.progress_bar
            return "联动采谱", bar.value(), bar.maximum(), waveplate.scan_phase_label.text()
        if numbered.acquisition_thread or numbered.is_acquiring:
            thread = numbered.acquisition_thread
            name = thread.request.get("base_name", "") if thread is not None else ""
            return "普通采谱", 0, 0, name
        if home.lightfield_connect_thread:
            return "连接 LightField", 0, 0, home.lightfield_status.text()
        if home.kinesis_connect_thread:
            return "连接波片旋转架", 0, 0, home.kinesis_status.text()
        return "波片旋转架操作", 0, 0, ""

    def _refresh_device_tabs(self, *_):
        self.analysis_config.defaults.update(self.data.settings())
        for tab in (self.numbered, self.waveplate, self.ell14,self.stage_tab):
            if tab is not None:tab._refresh_connection_status()

    def stop_hardware_view_updates(self):
        for tab in (self.numbered, self.waveplate, self.ell14,self.stage_tab):
            if tab is not None:
                tab.connection_timer.stop()

    def hardware_released(self):
        home = self.home_hardware
        if home is not None:
            home.remember_project_selections()
            home.project_setup.reset()
            home.experiment_combo.clear()
            home.grating_combo.clear()
            home._sync_shared_device_state()

    def accept_recorded_experiment(self, name):
        self.navigate("hardware")
        self.home_hardware.load_project_experiment(name)

    def _use_project_spe(self, items, fallback):
        self.navigate("processing")
        page = self.pages["processing"]
        page.project_workflow.select_raw(items, fallback)

    def _use_project_workbook(self, path, kind, parameters):
        if kind == "peak":
            self.navigate("ellipse")
            self.pages["ellipse"].load_project_peak_paths([path])
        elif kind == "chi2":
            self.navigate("fitting")
            self.pages["fitting"].load_project_chi2_paths(
                [path], coordinate_mode=parameters.get("coordinate_mode"),
                default_nir=parameters.get("default_nir_wavelength_nm"),
            )
        elif kind == "spectra":
            self.navigate("processing")
            page = self.pages["processing"]
            page.project_workflow.select_workbook(path)
        elif kind in {"plot","historical_fit","historical_polarization","chi2_reference"}:
            row=next((item for item in self.data.spectra.workbooks() if self.data.context.root/item["relative_path"]==path),None)
            if row:
                from .workbook_preview import show_preview
                show_preview(self,self.data.catalog.object(row["workbook_id"]))

    def refresh_overview(self):
        self.description_text.setText(self.data.project_info()["description"] or "暂无项目简介")
        overview = self.data.overview()
        counts = overview["counts"]
        saved = overview["saved"]
        saved_text = f"{local_time(saved['created_at'])} · 修订 {saved['ordinal']}" if saved else "尚无快照"
        self.recent_save.setText(f"最近保存  {saved_text}")
        last_check = self.data.last_complete_check()
        self.last_check.setText(f"上次完整校验：{local_time(last_check['created_at'])} · {last_check['summary']}" if last_check else "上次完整校验：未记录")
        available = max(0, counts["spectra"] - self.data.unavailable_raw_count())
        for key, value in self.overview_metrics.items():
            value.setText(str(available if key == "spectra" else counts[key]))
        if "spectra" in self.overview_metrics:
            from collections import Counter
            from processing.controller_identity import LABELS
            src=self.data.catalog.controller_models()
            by=Counter(src.get(row[0],"unknown") for row in self.data.catalog.sql.execute("SELECT spectrum_id FROM spectra WHERE status=\'available\'"))
            self.overview_metrics["spectra"].setToolTip("可用原始光谱 · "+"；".join(f"{LABELS[k]}：{n}" for k,n in sorted(by.items())))
        flags = [f"{issue.relative_path}（{issue.code}）" for issue in self.data.open_issues]
        page = SECTIONS.get(self.last_section, "项目总览")
        pending = f"上次工作位置  {page}"
        if flags:
            pending += "\n需要核查的文件\n" + "\n".join(flags[:6])
            if len(flags) > 6:
                pending += f"\n共 {len(flags)} 项"
        if counts.get("captures_to_check", 0):
            pending += f"\n待核查采集文件  {counts['captures_to_check']} 条"
        if counts["spectra_to_check"]:
            pending += f"\n待确认或核查的光谱记录  {counts['spectra_to_check']} 条"
        self.pending.setText(pending)
        self.recent_log.setText(self._log_text(overview["recent"]))
        self.continue_button.setEnabled(self.last_section != "overview")

    @staticmethod
    def _log_text(rows):
        return "\n".join(f"{local_time(row['created_at'])}   {row['summary']}" for row in rows) or "暂无操作"

    def persist(self):
        if self.home_hardware is not None:
            self.data.save_draft("acquisition", "hardware_form", self.home_hardware.project_form_values())
            for name, tab in (("numbered_form", self.numbered), ("waveplate_form", self.waveplate),("ell14_form", self.ell14),("esp301_form", self.stage_tab)):
                values = tab._form_values()
                values.pop("default_data_root", None)
                self.data.save_draft("acquisition", name, values)
                records = tab.project_records
                self.data.save_draft("acquisition", f"{records.mode}_preview", records.preview_state())
        view = {**self.last_view, "section": self.last_section}
        if "data" in self.pages:
            view.pop("data_tab", None)
            view["data_view"] = self.pages["data"].view_key()
            view["data_splitter"] = self.pages["data"].explorer.splitter.sizes()
        if self.acquisition_tabs is not None:
            view["esp301"]=self.acquisition_tabs.currentWidget() is self.stage_tab
            view["ell14"] = self.acquisition_tabs.currentWidget() is self.ell14
            view["waveplate"] = self.acquisition_tabs.currentWidget() is self.waveplate
        if "plotting" in self.pages:
            view["plot_plan"] = self.pages["plotting"].plan
            view["plot_tabs"] = self.pages["plotting"].view_state()
        self.data.save_draft(LOCATION_WORKSPACE, "last", view)
