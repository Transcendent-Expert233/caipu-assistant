"""Task, branch, history and data selection controls for project analysis."""

from functools import partial
from pathlib import Path
from utils.windows_paths import disk

from utils.local_clock import local_time
from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QInputDialog, QLabel,
    QMessageBox, QPushButton, QProgressBar, QMenu, QToolButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.project_processing import STAGES, loads
from application.project_service import ProjectService
from gui.spectrum_analysis.analysis_worker import pending_analysis_tasks, start_analysis_task
from gui.spectrum_analysis.common_widgets import records_stage, stage_rank, stage_display_name, processing_stage
from gui.spectrum_analysis.step_feedback import show_feedback
from gui.spectrum_analysis.project_export_actions import add_project_export_actions, update_result_status
from gui.spectrum_analysis.project_runs import execute_project_run, import_workbook_branch
from gui.widgets.action_icons import decorate, reveal_action
from gui.widgets.history_graph import HistoryPanel
from gui.widgets.button_styles import style_auxiliary_action_button, style_primary_action_button
from gui.widgets.file_dialogs import get_open_file_names
from gui.widgets.message_boxes import ask_yes_no
from processing.spectrum_importer import load_spe_record, load_registered_spe_records
from gui.widgets.nir_confirmation import confirm_nir
from infrastructure.project.files import ProjectError


STATUS = {"new": "进行中", "running": "处理中", "succeeded": "已保存", "completed": "已完成",
          "partial": "部分完成", "failed": "失败", "aborted": "中断", "excluded": "已排除",
          "skipped": "已跳过", "queued": "待处理"}
def _load_branch(root, branch_id, step=None, selected_version=None, progress=None):
    with ProjectService.open_active(root) as data:
        processing = data.processing
        branch = processing.branch(branch_id)
        selection = loads(branch["raw_selection_json"])
        raw_settings = data.load_draft("processing_raw_nir", branch_id) or {}
        manual_nir = raw_settings.get("manual_nir")
        step = step or branch["head_step_id"] or branch["origin_step_id"]
        is_origin = step is not None and step == branch["origin_step_id"]
        version = selected_version or (branch["origin_result_id"] if is_origin else None)
        if progress:
            progress(0, 0, "正在读取项目光谱与存档结果……")
        if not step:
            raw = processing.raw_records(selection, branch["confirmed_nir"], manual_nir=manual_nir)
            return raw, None, [], {}, is_origin, [], manual_nir
        run, output = processing.restore_run(step, version)
        params = data.load_parameter_snapshot(run["snapshot_id"])["parameters"]
        prior = []
        # Normalized versions already contain the cleaned frames needed for
        # rerunning time normalization. Prefer the separately saved repair
        # version so the next run links to the correct source.
        if run["stage"] == "time_normalized" and not is_origin and not selected_version:
            for item in processing.effective_items(step).values():
                ref = loads(item["input_json"]).get("primary")
                if ref and item["status"] == "succeeded":
                    try:
                        prior.append(processing.load_reference(ref))
                    except (ProjectError, OSError):
                        continue
        if run["stage"] in {"cosmic_cleaned", "time_normalized"}:
            try:
                raw = processing.raw_records(selection, branch["confirmed_nir"], manual_nir=manual_nir)
            except (ProjectError, OSError):
                raw = []
        else:
            raw = []
        return raw, dict(run), output, params, is_origin, prior, manual_nir


class ProjectWorkflow(QWidget):
    def __init__(self, tab, data, open_data, external_busy):
        super().__init__(tab)
        self.tab = tab
        self.data = data
        self.root = data.context.root
        self.processing = data.processing
        self.external_busy = external_busy
        self.task_id = None
        self.branch_id = None
        self.pending_raw = None
        self.pending_versions = None
        self.pending_excel = False
        self.selection_summary = ""
        self.explicit_page = None
        self.history_step = None
        self.pending_nir = None
        self.pending_manual_nir = None
        self.view_only = False
        self.restored_output_page = None
        self._override_draft = {}
        self._disposed = False
        self.selection_busy = False
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.hide()
        self.return_to_branch = QPushButton("返回当前处理进度")
        self.return_to_branch.setToolTip("结束历史查看，载入当前流程的最新进度。")
        self.return_to_branch.clicked.connect(lambda: self.activate(self.branch_id))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        source = QPushButton("从项目数据选择光谱")
        style_primary_action_button(source)
        decorate(source, "import_file")
        self.graph_panel = HistoryPanel("光谱处理历史图", self.root, ("processing",),
                                        self._graph_context, self._graph_actions)
        new_task = QPushButton("手动新建处理任务")
        new_task.clicked.connect(self.new_task)
        self.graph_panel.add_toolbar_action(new_task)
        layout.addWidget(self.graph_panel)
        state_row = QHBoxLayout()
        state_row.addWidget(self.summary, 1)
        state_row.addWidget(self.return_to_branch)
        layout.addLayout(state_row)
        layout.addWidget(self.progress)
        self.tab.steps.currentChanged.connect(self._step_actions)
        self.tab.steps.currentChanged.connect(self._load_default_input)
        self.tab.import_page.records_changed.connect(self._step_actions)

        for page in (tab.background_page, tab.reference_page):
            button = QPushButton("添加项目背景谱" if page is tab.background_page else "选择项目参考谱")
            if page is tab.reference_page:
                style_primary_action_button(button)
                page.reference_row.layout().addWidget(button)
                button.setToolTip("从本项目任一批次选择一条参考谱（除数），不替换已勾选的样品。")
                button.clicked.connect(partial(self.add_auxiliary, page))
                continue
            from gui.widgets.button_styles import style_workflow_end_button
            style_workflow_end_button(button)
            from PySide6.QtWidgets import QGroupBox
            groups = page.findChildren(QGroupBox)
            target = next((group for group in groups if group.title().startswith("B.")), None)
            if target is not None:
                from gui.widgets.ui_layouts import add_left_aligned_action_row
                holder = QHBoxLayout()
                holder.addWidget(button)
                holder.addStretch()
                target.layout().insertLayout(0, holder)
                button.clicked.connect(partial(self.add_auxiliary, page))
        for page in (tab.background_page, tab.smoothing_page, tab.reference_page, tab.peak_page):
            # The project data page owns file registration.
            page.import_button.hide()
        for page in (tab.background_page, tab.smoothing_page, tab.reference_page, tab.peak_page):
            add_project_export_actions(self, page, page.auto_export_check, page._export)
        add_project_export_actions(self, tab.import_page, tab.import_page.export_to_source_check,
                                   tab.import_page._export_current)
        for widget in (tab.import_page.load_files_button, tab.import_page.load_folder_button,
                       tab.import_page.read_or_label, tab.import_page.recursive_check):
            widget.hide()
        self.open_project_data = open_data
        first = tab.import_page
        row = self._containing_layout(first.load_files_button.parentWidget().layout(), first.load_files_button)
        row.insertWidget(0, source)
        source.clicked.connect(self._choose_cosmic_source)
        source.setToolTip("从项目选择原始 SPE。已有处理结果可在对应的后续步骤载入。")
        first.project_source_button = source
        self._add_input_menu(first, row, 1, "其他输入")
        for page in (tab.background_page, tab.smoothing_page, tab.reference_page, tab.peak_page):
            style_primary_action_button(page.refresh_button)
            row = self._containing_layout(page.refresh_button.parentWidget().layout(), page.refresh_button)
            self._add_input_menu(page, row, row.indexOf(page.refresh_button)+1, "更换输入")
        self._step_actions()

    @staticmethod
    def _containing_layout(layout, widget):
        if layout is None:
            return None
        if layout.indexOf(widget) >= 0:
            return layout
        for index in range(layout.count()):
            item = layout.itemAt(index)
            nested = item.layout()
            if nested is None and item.widget() is not None:
                nested = item.widget().layout()
            result = ProjectWorkflow._containing_layout(nested, widget)
            if result is not None:
                return result
        return None

    def cancel_pending_view_updates(self):
        self._disposed = True
        for page in (self.tab.smoothing_page, self.tab.reference_page, self.tab.peak_page):
            page._preview_timer.stop()

    def restore_last(self):
        if not self._disposed and self.branch_id is None and not self.selection_busy:
            draft = self.data.load_draft("processing", "workspace") or {}
            branch = self.processing.branch(draft.get("branch"))
            if branch is not None:
                self.activate(branch["branch_id"])

    def _idle(self):
        if self.selection_busy or pending_analysis_tasks() or self.tab.import_page._busy or self.external_busy():
            QMessageBox.information(self, "光谱处理中", "请等待当前光谱操作完成。")
            return False
        return True

    def _load_default_input(self, index):
        if index <= 0:
            return

        def load():
            page = self.tab.steps.widget(index)
            if (self._disposed or self.tab.steps.currentWidget() is not page or self.selection_busy
                    or page.records or not self.tab.session.current_records):
                return
            current = stage_rank(self.tab.session.settings.get("current_stage"))
            target = ("", "background_corrected", "smoothed", "reference_normalized", "peak")[index]
            if (current >= stage_rank("time_normalized") and (target == "peak" or current < stage_rank(target))
                    and self._is_confirmed_input(self.tab.session.current_records)):
                page.refresh_from_session()

        QTimer.singleShot(0, self, load)

    def _add_input_menu(self, page, row, index, label):
        control = QToolButton()
        control.setText(label)
        control.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(control)
        menu.addAction("选择项目光谱或处理结果…", partial(self._choose_input, page))
        action = menu.addAction("导入光谱数据（Excel）…", partial(self._import_excel_input, page))
        action.setToolTip("支持采谱小助手可识别的导出格式。请核对数据原有的处理阶段，并选择合适的起始步骤。")
        menu.setToolTipsVisible(True)
        menu.addAction("打开项目数据", self.open_project_data)
        control.setMenu(menu)
        row.insertWidget(index, control)

    def _choose_cosmic_source(self):
        self._choose_input(self.tab.import_page, raw_default=True)

    def _choose_input(self, page, *, raw_default=False):
        if not self._idle():
            return
        from gui.project_manager.data_workspace import select_processing_spectra

        stage, versions = ("raw", ()) if raw_default else self._preferred_source(page)
        rows = select_processing_spectra(self, self.data, preferred=stage, preferred_ids=versions)
        if rows:
            choices = [(row["title"], {"spectrum": "raw", "workbook": "excel"}.get(row["kind"], "version"),
                        row["id"]) for row in rows]
            self._use_input_choices(page, choices)

    def _preferred_source(self, page):
        if page is self.tab.import_page:
            return "raw", ()
        stages = {self.tab.background_page: "background_corrected", self.tab.smoothing_page: "smoothed",
                  self.tab.reference_page: "reference_normalized", self.tab.peak_page: "peak"}
        limit = float("inf") if page is self.tab.peak_page else stage_rank(stages[page])
        branch = self.processing.branch(self.branch_id)
        ids = [record.metadata.get("project_result_id") for record in self.tab.session.current_records]
        recorded = [self.processing._result_row(version)["step_id"] for version in ids if version]
        for step in dict.fromkeys(recorded):
            stage = self.processing.run_info(step)["stage"]
            if stage == "workbook" or 0 <= stage_rank(stage) < limit:
                versions = [version for version in ids if version and self.processing._result_row(version)["step_id"] == step]
                return stage, versions
        if branch:
            head = branch["head_step_id"] or branch["origin_step_id"]
            runs = self.processing.runs(self.branch_id)
            if head and not any(run["step_id"] == head for run in runs):
                runs = [self.processing.run_info(head), *runs]
            for run in runs:
                stage = run["stage"]
                if run["status"] in {"succeeded", "partial"} and (stage == "workbook" or 0 <= stage_rank(stage) < limit):
                    versions = [item["result_version_id"] for item in self.processing.effective_items(run["step_id"]).values()
                                if item["status"] == "succeeded" and item["result_version_id"]]
                    return stage, versions
        return "time_normalized", ()

    def _use_input_choices(self, page, choices):
        if not self._idle():
            return
        try:
            if page is self.tab.import_page and any(kind == "version" for _, kind, _ in choices):
                resolved = []
                for name, kind, identifier in choices:
                    if kind == "version":
                        identifier = self.processing._result_row(identifier)["spectrum_id"]
                        if not identifier:
                            raise ProjectError("此历史结果没有可核实的原始 SPE，请从适用的后续步骤继续。")
                        kind = "raw"
                    resolved.append((name, kind, identifier))
                if not ask_yes_no(self, "重新读取原始 SPE",
                                  "这些版本关联了原始 SPE。是否重新读取原始采集帧进行处理？"):
                    return
                choices = list({(kind, identifier): (name, kind, identifier)
                                for name, kind, identifier in resolved}.values())
            raw_ids = list(dict.fromkeys(identifier for _, kind, identifier in choices if kind == "raw"))
            items = self.data.spectra.analysis_inputs(raw_ids) if raw_ids else []
            selection = confirm_nir(self, items, self.data.settings()["nir_wavelength_nm"])
            if selection is None:
                return
            fallback, manual_override = selection
            membership = self.data.catalog.memberships()
            experiment_ids = {eid for _, kind, key in choices
                              for eid in membership.get(key[0] if kind == "excel" else key, ())}
            summary = f"已选择 {len(choices)} 条光谱 · 来自 {len(experiment_ids)} 个已归属实验类型"
            if len(items) == len(choices) and page is self.tab.import_page:
                self.select_raw(items, selection, summary=summary)
                return
            raw = {item.spectrum_id: load_spe_record(item.path, fallback, registered=item, manual_override=manual_override) for item in items}
            from .project_runs import load_workbook_spectrum

            workbook_records = {}
            records = []
            for _, kind, key in choices:
                if kind == "excel":
                    record = load_workbook_spectrum(self.data, *key, workbook_records)
                elif kind == "raw":
                    record = raw[key]
                else:
                    record, _ = self.processing.load_result(key)
                records.append(record)
            if not all(record.is_valid for record in records):
                raise ProjectError("所选光谱中存在无法使用的记录。")
            if self._confirm_input(page, records):
                self._clear_context()
                if len(items) == len(choices):
                    self.pending_raw, self.pending_nir = tuple(raw_ids), fallback
                    self.pending_manual_nir = fallback if manual_override else None
                else:
                    self.pending_excel = any(record.metadata.get("project_pending_excel") for record in records)
                    self.pending_versions = tuple(self.processing.reference(record) for record in records
                                                  if not record.metadata.get("project_pending_excel"))
                self.selection_summary = summary
                self._attach_input(page, records)
        except (OSError, ProjectError, ValueError) as exc:
            self._error(str(exc))

    def _confirm_input(self, page, records):
        steps = (self.tab.import_page, self.tab.background_page, self.tab.smoothing_page,
                 self.tab.reference_page, self.tab.peak_page)
        stages = ("cosmic_cleaned", "background_corrected", "smoothed", "reference_normalized", "peak")
        target = stages[steps.index(page)]
        labels = {processing_stage(record) for record in records}
        unknown = any(stage_rank(label) < 0 or label == "imported_excel" for label in labels)
        repeated = target != "peak" and any(stage_rank(label) >= stage_rank(target) for label in labels)
        if page is self.tab.import_page and any(
                processing_stage(record) not in {"raw", "imported"} or record.metadata.get("project_pending_excel") for record in records):
            self._error("所选数据缺少可核实的原始采集帧。请在相应的后续步骤使用已有光谱结果。")
            return False
        if unknown or repeated:
            detail = "部分输入的处理阶段未知。" if unknown else "所选输入可能已执行本步骤或后续步骤。"
            return ask_yes_no(self, "确认替换处理输入", f"{detail}\n仍将这些光谱作为本步骤输入？")
        return True

    def _attach_input(self, page, records):
        self.explicit_page = page
        session = self.tab.session
        session.set_current_records(records, records_stage(records, "unknown"))
        self.tab.steps.setCurrentWidget(page)
        self.tab._update_workflow_status()
        if page is self.tab.import_page:
            session.imported_records = records
            page._pending_load_summary = (len(records), len(records), 0, 0, 0)
            page._begin_populate_table(records)
        else:
            page.refresh_from_session()
        self.summary.setText(self.selection_summary or f"当前输入：{len(records)} 张 · {stage_display_name(records_stage(records, 'unknown'))}")
        self.graph_panel.refresh()

    def _import_excel_input(self, page):
        if not self._idle():
            return
        paths, _ = get_open_file_names(self, "导入光谱数据（Excel）", "", "Excel (*.xlsx *.xlsm *.xls)")
        if not paths:
            return
        try:
            from gui.spectrum_analysis.project_runs import workbook_input_records, load_workbook_spectrum
            from gui.project_manager.excel_intake import confirm_workbook
            from infrastructure.project.files import sha256_file

            prepared = []
            selected_records = []
            for path in map(Path, paths):
                digest = sha256_file(path)
                records = workbook_input_records(path)
                names = [f"{i+1} · {record.metadata['project_excel_sheet']} · {record.point_count} 点 · "
                         f"{record.metadata['project_excel_x_column']} / {record.metadata['project_excel_y_column']} · "
                         f"{stage_display_name(processing_stage(record))}" for i, record in enumerate(records)]
                if not names:
                    raise ProjectError(f"{path.name} 没有可识别的光谱工作表。支持已知格式或明确红外波数和强度的两列光谱。")
                dialog = QDialog(self)
                dialog.setWindowTitle(f"预览 Excel 光谱 · {path.name}")
                dialog.resize(760, 400)
                layout = QVBoxLayout(dialog)
                table = self._table(("工作表、坐标与处理阶段",))
                table.setSelectionMode(table.SelectionMode.ExtendedSelection)
                table.setRowCount(len(names))
                for i, name in enumerate(names):
                    self._row(table, i, (name,))
                table.selectAll()
                layout.addWidget(table)
                box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
                box.accepted.connect(dialog.accept)
                box.rejected.connect(dialog.reject)
                layout.addWidget(box)
                if not dialog.exec():
                    return
                order = sorted(index.row() for index in table.selectionModel().selectedRows())
                if not order:
                    return
                approval = confirm_workbook(self, self.data, path, "spectra", f"已选择 {len(order)} 个光谱工作表。")
                if approval is None or approval["sha256"] != digest:
                    return
                selected_records.extend(records[i] for i in order)
                prepared.append((path, order, approval))
            if not self._confirm_input(page, selected_records):
                return
            registered = {}
            records = []
            affiliations = []
            for path, order, approval in prepared:
                workbook = self.data.analysis.register_workbook(path, "spectra", expected_sha256=approval["sha256"])
                records.extend(load_workbook_spectrum(self.data, workbook, index, registered) for index in order)
                affiliations.append((workbook, approval))
            for workbook, approval in affiliations:
                self.data.analysis.apply_workbook_affiliations(workbook, approval)
            self._clear_context()
            self.pending_excel = True
            self.selection_summary = f"已载入 {len(records)} 条项目 Excel 光谱"
            self._attach_input(page, records)
            self.graph_panel.refresh()
            self._step_actions()
        except (ProjectError, OSError, ValueError, ImportError) as exc:
            self._error(str(exc))

    def _prompt(self, title, label, default=""):
        value, ok = QInputDialog.getText(self, title, label, text=default)
        return value.strip() if ok else ""

    def new_task(self):
        if not self._idle():
            return
        name = self._prompt("新建处理任务", "任务名称")
        if name:
            self._clear_context()
            self.task_id = self.processing.create_task(name)
            self.summary.setText(f"“{name}”已建立。可从项目数据选择原始光谱，或在历史图中选择分支起点。")
            self.graph_panel.refresh()

    def _choose_task(self):
        task = self.task_id
        if task is not None:
            return task
        name = self._prompt("新建处理任务", "任务名称", "光谱处理")
        return self.processing.create_task(name) if name else None

    def select_raw(self, items, fallback, *, summary=""):
        if not self._idle() or not items:
            return
        if isinstance(fallback, tuple):
            fallback, manual = fallback
        else:
            manual = False
        first = self.tab.import_page
        if any(not disk(item.path).is_file() for item in items):
            self._error("所选 SPE 文件不可访问。请检查文件位置后重试。")
            return
        from .common_widgets import confirm_clear_loaded_data
        if not confirm_clear_loaded_data(first, bool(self.tab.session.imported_records or self.branch_id),
                                         "当前光谱处理数据及其下游流程状态"):
            return

        def commit(records):
            if not records or not all(record.is_valid for record in records):
                self._error("所选光谱未能完整读取，当前工作区已保留。\n" +
                            "\n".join(record.error for record in records if not record.is_valid))
                return
            self._clear_context()
            self.pending_raw = tuple(item.spectrum_id for item in items)
            self.pending_nir = fallback
            self.pending_manual_nir = fallback if manual else None
            self.selection_summary = summary
            first.registered_inputs = tuple(items)
            first.pending_paths = [item.path for item in items]
            first.confirmed_project_default = self.pending_nir
            first.set_nir_selection(fallback, manual)
            self.tab.steps.setCurrentWidget(first)
            first._on_loaded(records)
            self.graph_panel.refresh()
            self._step_actions()

        start_analysis_task(self, load_registered_spe_records, tuple(items), fallback,
                            manual_override=manual, on_result=commit, on_error=self._error,
                            progress_bar=self.progress, busy_widgets=(self.tab.steps,))

    def _is_confirmed_input(self, records):
        statuses = {}
        for record in records:
            version = record.metadata.get("project_result_id")
            if not version:
                continue
            step = self.processing._result_row(version)["step_id"]
            if step not in statuses:
                statuses[step] = self.data.load_draft("processing_confirmation", step)
            state = statuses[step]
            if state is not None and version not in state.get("results", ()):
                return False
        return True

    def require_confirmed_input(self, stage, groups):
        if STAGES[stage][1] and not any((self.pending_raw, self.pending_versions, self.pending_excel, self.explicit_page)):
            if not self._is_confirmed_input(group["primary"] for group in groups):
                raise ProjectError("上游结果尚未确认。请返回上游步骤保存，或明确选择一个已有结果作为输入。")

    def prepare_execution(self, stage, groups):
        if getattr(self, "pending_excel", False):
            from .project_runs import materialize_workbook_inputs

            excel = materialize_workbook_inputs(self.data, [group["primary"] for group in groups])
            self.pending_versions = (*self.pending_versions, *excel)
            self.pending_excel = False
        if getattr(self, "pending_versions", None):
            origins = {self.processing._result_row(ref["version"])["step_id"]
                       for ref in self.pending_versions if ref.get("version")}
            origin = next(iter(origins)) if len(origins) == 1 and all(
                ref.get("version") for ref in self.pending_versions) else None
            if origin:
                run = self.processing.run_info(origin)
                task = self.processing.branch(run["branch_id"])["processing_task_id"]
            else:
                task = self.processing.create_task("项目光谱处理")
            branch = self.processing.create_branch(task, "更换输入后处理", origin_step=origin)
            self.pending_versions = None
            self._select_branch(branch)
        if self.pending_raw:
            branch = self.processing.branch_for_raw_batch(self.pending_raw, self.pending_nir)
            self.pending_raw = None
            self._select_branch(branch)
            if self.pending_manual_nir is not None:
                self.remember_raw_nir(self.pending_manual_nir)
        branch = self.processing.branch(self.branch_id)
        if branch is None or not any(row["stage"] == stage for row in self.processing.runs(self.branch_id)):
            return
        # A repeated stage is a new path. Only use an origin that all primary
        # versions share; per-spectrum provenance remains in the new execution.
        originals, versions = set(), set()
        for group in groups:
            reference = self.processing.reference(group["primary"])
            if reference.get("version"):
                versions.add(reference["version"])
            elif reference.get("spectrum"):
                originals.add(reference["spectrum"])
        origins = {self.processing._result_row(version)["step_id"] for version in versions}
        origin = next(iter(origins)) if len(origins) == 1 and not originals else None
        name = f"{STAGES[stage][0]}重新执行 #{len(self.processing.branches(branch['processing_task_id'])) + 1}"
        overrides = self._override_draft
        new_branch = self.processing.create_branch(
            branch["processing_task_id"], name, origin_step=origin,
            raw_ids=sorted(originals) if not versions else (), confirmed_nir=branch["confirmed_nir"],
        )
        self._select_branch(new_branch)
        self._override_draft = overrides
        if overrides:
            self.data.save_draft("processing_overrides", new_branch, overrides)

    def select_workbook(self, path):
        if not self._idle():
            return
        task = self._choose_task()
        if task is not None:
            name = self._prompt("导入项目光谱表", "分支名称", Path(path).stem)
            if name:
                branch = self.processing.create_branch(task, name)
                self._clear_context()
                self._select_branch(branch)
                start_analysis_task(self, import_workbook_branch, self.root, branch, Path(path),
                                    on_result=self._workbook_saved, on_error=self._error,
                                    busy_widgets=(self,), progress_bar=self.progress)

    def remember_raw_nir(self, value):
        if self.pending_raw:
            self.pending_manual_nir = value
        elif self.branch_id and not self.view_only:
            self.data.save_draft("processing_raw_nir", self.branch_id, {"manual_nir": value})

    def _workbook_saved(self, batch):
        self.committed(batch)
        if batch.status in {"succeeded", "partial"}:
            self.activate(self.branch_id, check_idle=False)

    def branch_from_catalog(self, step, version):
        if not self._idle():
            return
        run = self.processing.run_info(step)
        if run["status"] not in {"succeeded", "partial", "skipped"}:
            self._error("请选择可复用的处理结果或批次。")
            return
        task = self._choose_task()
        if task:
            name = self._prompt("建立处理分支", "分支名称", STAGES[run["stage"]][0])
            if name:
                branch = self.processing.create_branch(task, name, origin_step=step, origin_result=version)
                self.activate(branch, check_idle=False)

    def activate(self, branch, *, step=None, version=None, check_idle=True):
        if check_idle and not self._idle():
            return
        self.selection_busy = True
        self._clear_context()
        self._select_branch(branch, persist=step is None and version is None)
        self.view_only = step is not None or version is not None
        self.history_step = step
        self.summary.setText("正在载入处理进度……")
        start_analysis_task(self, _load_branch, self.root, branch, step, version,
                            on_result=self._restore, on_error=self._error, on_finished=self._restore_finished,
                            busy_widgets=(self, self.tab.steps), progress_bar=self.progress)

    def _restore_finished(self):
        self.selection_busy = False
        self._step_actions()
        self.graph_panel.refresh()
        if self.view_only:
            page = self.tab.steps.currentWidget()
            reveal_action(page.export_button if page.export_button.isEnabled() else
                          getattr(page, "process_button", getattr(page, "normalize_button", page.export_button)))

    def _select_branch(self, branch, *, persist=True):
        row = self.processing.branch(branch)
        self.branch_id = branch
        self._override_draft = self.data.load_draft("processing_overrides", branch) or {}
        self.task_id = row["processing_task_id"]
        if persist:
            self.data.save_draft("processing", "workspace", {"branch": branch})
        self._step_actions()

    def _clear_context(self):
        self.task_id = None
        self.branch_id = None
        self.pending_raw = None
        self.pending_versions = None
        self.pending_excel = False
        self.selection_summary = ""
        self.explicit_page = None
        self.history_step = None
        self.pending_nir = None
        self.pending_manual_nir = None
        self.view_only = False
        self.restored_output_page = None
        self._override_draft = {}
        session = self.tab.session
        session.set_stage("imported", [])
        first = self.tab.import_page
        show_feedback(first.result_state_label, "idle", "尚未执行")
        first.registered_inputs = ()
        first.confirmed_project_default = None
        first.pending_paths = []
        first.file_table.setRowCount(0)
        first._refresh_preview_records()
        first._update_action_states()
        self.tab.smoothing_page._saved_preview_records = ()
        self.tab.reference_page._saved_preview_records = ()
        for page in (self.tab.background_page, self.tab.smoothing_page,
                     self.tab.reference_page, self.tab.peak_page):
            page._source_mode = "session"
            page.invalidate_upstream_session_data()
        self.tab._update_workflow_status()
        self._step_actions()

    def _restore(self, result):
        raw, run, entries, settings, origin, prior, manual_nir = result
        tab = self.tab
        first = tab.import_page
        session = tab.session
        if raw:
            row = self.processing.branch(self.branch_id)
            first.set_nir_selection(manual_nir if manual_nir is not None else row["confirmed_nir"], manual_nir is not None)
            first._on_loaded(raw)
            try:
                first.registered_inputs = tuple(self.data.spectra.analysis_inputs(
                    loads(row["raw_selection_json"]), refresh=False))
            except (ProjectError, OSError):
                first.registered_inputs = ()
            first.pending_paths = [item.path for item in first.registered_inputs]
            first.confirmed_project_default = row["confirmed_nir"]
        if not run:
            tab.steps.setCurrentIndex(0)
            self._step_actions()
            return
        self.apply_settings(run["stage"], settings)
        stage = run["stage"]
        records = [record for record, _ in entries]
        if not records:
            self._step_actions()
            return
        if run["status"] == "skipped" or stage in {"peak", "workbook"}:
            actual = records_stage(records, default=run["input_stage"])
            if actual == "cosmic_time_normalized":
                actual = "time_normalized"
            if stage == "workbook":
                session.set_current_records(records, actual or "unknown")
            else:
                session.set_stage(actual, records)
        else:
            if prior:
                session.set_stage("cosmic_cleaned", prior)
            session.set_stage(stage, records)
        self._step_actions()
        tab._update_workflow_status()
        first._refresh_preview_records()
        first._update_action_states()
        if stage in {"cosmic_cleaned", "time_normalized"}:
            show_feedback(first.result_state_label,
                          "attention" if run["status"] == "partial" else "success",
                          "已载入部分结果 · 请核查" if run["status"] == "partial" else "已载入项目处理结果")
        index = STAGES[stage][1]
        if stage == "workbook":
            actual_rank = stage_rank(session.settings.get("current_stage", ""))
            index = next((index for previous, (_, index) in STAGES.items()
                          if index >= 1 and previous not in {"workbook", "peak"}
                          and stage_rank(previous) > actual_rank), 4)
        elif index and (origin or run["status"] == "skipped") and stage != "peak":
            index += 1
        elif origin and stage == "time_normalized":
            index = 1
        if stage == "workbook":
            self._attach_input(tab.steps.widget(index), records)
            return
        tab.steps.setCurrentIndex(index)
        page = tab.steps.widget(index)
        if index > 0 and index == STAGES[stage][1] and stage != "workbook" and run["status"] != "skipped":
            self.restored_output_page = page
        if index == 0:
            return
        if stage == "peak" and run["status"] != "skipped":
            from .peak_page import _record_peak_key
            page.records = list(records)
            page._source_mode = "session"
            page._refresh_source_list()
            page.peak_rows = [row for _, extra in entries for row in extra.get("rows", [])]
            page.peak_points = {_record_peak_key(record): extra.get("points", []) for record, extra in entries}
            page.processed_records = list(records)
            page._last_definitions = settings["definitions"]
            page._last_calculate_half_area = settings["half_area"] or any(
                "half_peak_area_ir_cm-1_intensity" in row for row in page.peak_rows
            )
            page._populate_results()
            page._refresh_preview_records()
            page.export_button.setEnabled(bool(page.peak_rows))
            show_feedback(page.result_state_label, "success", "已载入项目寻峰结果")
        elif index == STAGES[stage][1] and stage not in {"workbook", "peak"}:
            owner = tab.steps.widget(index)
            owner._source_mode = "session"
            if stage == "background_corrected":
                owner._set_result_valid(True)
                owner._refresh_preview_records()
            else:
                owner.show_saved_project_results(records)
                owner._set_result_valid(True)
            if run["status"] == "partial":
                show_feedback(owner.result_state_label, "attention", "已载入部分结果 · 请核查")
        else:
            page.refresh_from_session()

    def apply_settings(self, stage, params):
        if stage == "time_normalized" and params:
            page = self.tab.import_page
            values = (
                (page.target_time_spin, "target_seconds"), (page.manual_default_enable_check, "manual_enabled"),
                (page.manual_default_exposure_spin, "exposure"), (page.manual_default_epf_spin, "exposures_per_frame"),
            )
            for widget, key in values:
                with QSignalBlocker(widget):
                    (widget.setChecked if key == "manual_enabled" else widget.setValue)(params[key])
            with QSignalBlocker(page.manual_default_mode_combo):
                mode = page.manual_default_mode_combo.findData(params["combination"])
                if mode >= 0:
                    page.manual_default_mode_combo.setCurrentIndex(mode)
        elif stage == "smoothed" and params:
            page = self.tab.smoothing_page
            page.method_combo.setCurrentIndex(page.method_combo.findData(params["method"]))
            page.collection_od_spin.setValue(params["optical_density"])
            smoothing = params["smoothing"]
            window = "moving_window_spin" if params["method"] == "moving_average" else "sg_window_spin"
            for attr, key in ((window, "window"), ("sg_poly_spin", "polyorder"),
                              ("fft_cutoff_spin", "cutoff_percent"),
                              ("fft_transition_spin", "transition_percent")):
                if key in smoothing:
                    getattr(page, attr).setValue(smoothing[key])
        elif stage == "reference_normalized" and params:
            page = self.tab.reference_page
            threshold = params["threshold"]
            page.auto_threshold_check.setChecked(threshold is None)
            if threshold is not None:
                page.threshold_spin.setValue(threshold)
        elif stage == "peak" and params:
            page = self.tab.peak_page
            page.range_table.setRowCount(0)
            for definition in params["definitions"]:
                page._add_range_row(definition["name"], definition["lower"], definition["upper"], definition["unit"])
            page.half_area_check.setChecked(params["half_area"])

    def _step_actions(self, *_):
        from .step_feedback import _sync_operation_state
        for index in range(self.tab.steps.count()):
            _sync_operation_state(self.tab.steps.widget(index).result_state_label)
        self.return_to_branch.setVisible(self.view_only)
        update_result_status(self.tab.steps.currentWidget())
        branch = self.processing.branch(self.branch_id)
        if self.view_only:
            self.summary.setText("正在查看历史处理结果。可以从此结果开始新的处理流程，或返回当前处理进度。")
            return
        if self.selection_summary and (self.pending_versions or self.pending_excel or self.pending_raw):
            self.summary.setText(self.selection_summary)
        elif self.pending_versions or self.pending_excel:
            self.summary.setText("已选定输入光谱。设置参数后即可开始处理。")
        elif self.pending_raw:
            self.summary.setText(f"已选择 {len(self.pending_raw)} 条原始光谱。设置参数后即可开始处理，结果会记录在项目历史中。")
        elif branch is None:
            self.summary.setText("从项目数据选择光谱，或打开已保存的处理流程。")
        else:
            runs = self.processing.runs(self.branch_id)
            detail = (f"{STAGES[runs[0]['stage']][0]} · {STATUS[runs[0]['status']]} · "
                      f"{runs[0]['error_summary'] or ''}" if runs else "等待处理光谱")
            self.summary.setText(f"{branch['name']}  ｜  {detail}")
        steps = self.tab.steps
        index = steps.currentIndex()
        if index < 0:
            return
        current = steps.tabText(index)
        following = steps.tabText(index + 1) if index + 1 < steps.count() else "查看或导出结果"
        if index == 0:
            session = self.tab.import_page.session
            if session.time_normalized_records:
                current = "时间归一化"
            elif session.cosmic_cleaned_records:
                current, following = "宇宙射线去除", "时间归一化"
            elif session.imported_records:
                current, following = "原始光谱", "宇宙射线去除或时间归一化"
        self.summary.setText(f"{self.summary.text()}\n当前步骤：{current}　下一步：{following}")

    def committed(self, batch):
        self.explicit_page = None
        self._step_actions()
        self.graph_panel.refresh()
        if batch.status in {"partial", "failed", "aborted"}:
            run = self.processing.run_info(batch.step)
            QMessageBox.warning(self, STAGES[run["stage"]][0],
                                f"{run['error_summary']}。可在“光谱处理历史图”查看详情或重试失败光谱。")

    def skip(self, stage, records, input_stage):
        if not self.allow_changes(self.tab.steps.widget(STAGES[stage][1])) or not self._idle():
            return False
        try:
            if self.pending_raw or self.pending_versions or self.pending_excel:
                self.prepare_execution(stage, [{"primary": record} for record in records])
            refs = [self.processing.reference(record) for record in records]
            self.processing.skip(self.branch_id, stage, refs, input_stage)
        except (OSError, ProjectError) as exc:
            self._error(str(exc))
            return False
        self.explicit_page = None
        self._step_actions()
        self.graph_panel.refresh()
        return True

    def allow_changes(self, page=None):
        if page is not None and page is self.restored_output_page:
            QMessageBox.information(self, "当前页面显示存档结果",
                                    "可导出存档或继续下一步。重新处理此步骤时，请从上游结果建立分支。")
            return False
        if self.pending_raw or self.pending_versions or self.pending_excel or (self.branch_id and not self.view_only):
            return True
        QMessageBox.information(self, "选择处理分支", "请先选择处理分支；查看历史结果时可从历史记录建立分支。")
        return False

    def overrides(self, stage):
        overrides = self._override_draft.get(stage, {})
        if stage != "time_normalized":
            return overrides
        acquisition_fields = {"exposure_seconds": "exposure_seconds",
                              "actual_exposures_per_frame": "exposures_per_frame",
                              "frame_combination": "frame_combination"}
        result = {}
        for identity, saved in overrides.items():
            values = dict(saved)
            if "manual_epf" in values:
                values["exposures_per_frame"] = values.pop("manual_epf")
            acquisition = {field: values.pop(key) for key, field in acquisition_fields.items() if key in values}
            if acquisition:
                values["acquisition_override"] = acquisition
            result[identity] = values
        return result

    def _error(self, message):
        QMessageBox.warning(self, "项目光谱处理", str(message))
        self._step_actions()

    def add_auxiliary(self, page):
        if not self._idle() or not self.allow_changes(page):
            return
        from gui.project_manager.data_workspace import select_processing_spectra
        from .project_runs import load_workbook_spectrum, materialize_workbook_inputs

        stage = "raw"
        if page is self.tab.reference_page:
            stages = {processing_stage(r) for r in page.sample_list.checked_records()}
            if stages == {"cosmic_time_normalized"}:
                stage = "time_normalized"
            elif len(stages) == 1 and stages <= {"time_normalized", "background_corrected", "smoothed", "cosmic_cleaned"}:
                stage = next(iter(stages))
        # An empty preferred_ids keeps other batches and historical branches visible.
        rows = select_processing_spectra(self, self.data, single=True, preferred=stage)
        if len(rows) != 1:
            return
        selected = rows[0]
        kind, identifier = selected["kind"], selected["id"]
        try:
            if kind == "workbook":
                record = load_workbook_spectrum(self.data, *identifier, {})
                materialize_workbook_inputs(self.data, [record])
            elif kind != "spectrum":
                record, _ = self.processing.load_result(identifier)
            else:
                item, = self.data.spectra.analysis_inputs([identifier])
                selection = confirm_nir(self, [item], self.data.settings()["nir_wavelength_nm"])
                if selection is None:
                    return
                fallback, manual = selection
                record = load_spe_record(item.path, fallback, registered=item, manual_override=manual)
            if not record.is_valid:
                raise ProjectError(record.error)
            ref = self.processing.reference(record)
            if page is self.tab.reference_page:
                page.reference_combo.addItem(record.display_name, record)
                page.reference_combo.setCurrentIndex(page.reference_combo.count() - 1)
            else:
                if any(self.processing.reference(existing) == ref for existing in page.records if existing.is_valid):
                    raise ProjectError("此光谱已在配对表中。")
                if page._source_mode is None:
                    page._source_mode = "session"
                record.metadata["project_background_candidate"] = True
                page.add_project_background(record)
                page.log_panel.append(f"已添加 {record.display_name}。可用手动规则指定其为背景。")
        except (OSError, ProjectError) as exc:
            self._error(str(exc))

    def _rename_history(self, kind, identifier, current_name):
        if not self._idle():
            return
        name = self._prompt("修改名称", "显示名称", current_name)
        if name:
            try:
                self.processing.rename(kind, identifier, name)
            except (ProjectError, OSError) as exc:
                self._error(str(exc))
                return
            self._step_actions()
            self.graph_panel.refresh()

    def _load_history_branch(self, branch):
        if not self._idle():
            return
        if self.processing.branch(branch) is None:
            self._error("旧分支缺少载入所需的记录。仍可在历史图中查看其来源。")
            return
        self.activate(branch, check_idle=False)

    def _show_task_branches(self, task):
        branches = self.processing.branches(task)
        if not branches:
            QMessageBox.information(self, "处理分支", "此任务尚无可载入的分支。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("处理分支")
        layout = QVBoxLayout(dialog)
        table = self._table(("分支名称", "建立时间"))
        table.setRowCount(len(branches))
        for index, branch in enumerate(branches):
            self._row(table, index, (branch["name"], local_time(branch["created_at"])))
        table.selectRow(0)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton("载入所选分支", QDialogButtonBox.ButtonRole.AcceptRole)
        rename = buttons.addButton("修改分支名称", QDialogButtonBox.ButtonRole.ActionRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def rename_selected():
            index = table.currentRow()
            if index >= 0:
                branch = branches[index]
                self._rename_history("branch", branch["branch_id"], branch["name"])
                updated = self.processing.branch(branch["branch_id"])
                branches[index] = updated
                table.item(index, 0).setText(updated["name"])

        rename.clicked.connect(rename_selected)
        if dialog.exec() and table.currentRow() >= 0:
            self._load_history_branch(branches[table.currentRow()]["branch_id"])

    def _graph_context(self):
        branch = self.processing.branch(self.branch_id)
        if branch is None:
            return ((self.task_id,) if self.task_id else ()), None, "尚未载入分支"
        name = next((task["name"] for task in self.processing.tasks()
                     if task["processing_task_id"] == self.task_id), "")
        return ((self.task_id,), self.history_step or branch["head_step_id"], f"{name} › {branch['name']}")

    def _input_node_choices(self, node):
        if node.record.get("spectrum_ids"):
            return [(node.title, "raw", key) for key in node.record["spectrum_ids"]]
        key = node.record.get("object_id")
        if key is None:
            return []
        if node.kind == "spectrum":
            return [(node.title, "raw", key)]
        if node.kind in {"processing", "peak"}:
            return [(node.title, "version", key)]
        return []

    def _preview_input_node(self, choices):
        if not self._idle():
            return
        if len(choices) > 1:
            names = [self.data.spectra.records.spectrum(key)["display_filename"] for _, _, key in choices]
            labels = [f"{i+1} · {name}" for i, name in enumerate(names)]
            chosen, accepted = QInputDialog.getItem(self, "查看输入光谱", "选择光谱", labels, editable=False)
            if not accepted:
                return
            choices = [choices[labels.index(chosen)]]
        _, kind, key = choices[0]
        try:
            if kind == "raw":
                loaded = self.processing.raw_records([key])
                record = loaded[0]
            else:
                record, _ = self.processing.load_result(key)
            if not record.is_valid:
                raise ProjectError(record.error)
        except (OSError, ProjectError, ValueError) as exc:
            self._error(str(exc))
            return

        from gui.widgets.plot_canvas import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        dialog = QDialog(self)
        dialog.setWindowTitle(f"查看输入光谱 · {record.display_name}")
        dialog.resize(740, 450)
        layout = QVBoxLayout(dialog)
        figure = Figure(layout="tight")
        axes = figure.subplots()
        axes.plot(record.ir_wavenumber_cm, record.spectrum_for_stage())
        axes.set_xlabel("IR Wavenumber / cm⁻¹")
        axes.set_ylabel("Intensity")
        axes.grid(alpha=0.25)
        layout.addWidget(FigureCanvasQTAgg(figure))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _show_input_node(self, node):
        self._detail_text_dialog("输入光谱与来源", node.detail)

    def _detail_text_dialog(self, title, contents):
        from PySide6.QtWidgets import QPlainTextEdit

        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(670, 370)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(contents)
        text.setReadOnly(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _graph_actions(self, node):
        row = node.record
        if node.kind == "task":
            return [("查看分支列表", partial(self._show_task_branches, node.key)),
                    ("重命名处理流程", partial(self._rename_history, "task", node.key, node.title))]
        if node.kind != "step":
            choices = self._input_node_choices(node)
            actions = [("查看来源信息", partial(self._show_input_node, node))] if choices or node.kind == "workbook" else []
            if choices and node.status in {"available", "succeeded"}:
                actions.insert(0, ("查看输入光谱", partial(self._preview_input_node, choices)))
                actions.append(("以此光谱开始处理", partial(self._use_input_choices, self.tab.import_page, choices)))
            return actions
        actions = [
            ("切换到此处理路径", partial(self._load_history_branch, row["branch_id"])),
            ("修改分支名称", partial(self._rename_history, "branch", row["branch_id"], row["branch_name"])),
        ]
        if row["legacy_incomplete"]:
            return actions
        branch = row["branch_id"]
        actions.append(("查看本步参数", partial(self._show_step_parameters, row)))
        if row["read_step"] is not None:
            actions.insert(1, ("查看结果", lambda: self.activate(branch, step=row["read_step"])))
            actions.append(("从此结果继续", partial(self._fork_history, row)))
        if row["can_retry"] and row["stage"] != "workbook":
            actions.append(("重试失败光谱", partial(self._retry_history, row)))
        return actions

    def _show_step_parameters(self, row):
        from .parameter_description import describe_parameters

        snapshot = self.data.load_parameter_snapshot(row["snapshot_id"])
        text = describe_parameters(row["stage"], snapshot["parameters"])
        self._detail_text_dialog("处理参数", text)

    def _fork_history(self, row):
        if not self._idle():
            return
        stage_name = STAGES[row["stage"]][0]
        if not ask_yes_no(self, "从历史节点继续处理",
                          f"使用「{stage_name}」#{row['run_sequence']} 的存档结果建立新分支？"):
            return
        branch = self.processing.branch(row["branch_id"])
        new = self.processing.create_branch(branch["processing_task_id"],
                                            f"{stage_name} · 继续处理 #{len(self.processing.branches(branch['processing_task_id'])) + 1}",
                                            origin_step=row["read_step"])
        self.activate(new, check_idle=False)

    def _retry_history(self, row):
        if not self._idle():
            return
        step, branch = row["step_id"], row["branch_id"]
        try:
            self.processing.retry_groups(step)
        except ProjectError as exc:
            self._error(str(exc))
            return
        if not ask_yes_no(self, "重试失败光谱", f"重新执行「{STAGES[row['stage']][0]}」中失败或中断的光谱？"):
            return
        start_analysis_task(
            self, execute_project_run, self.root, branch, row["stage"], [], {}, {}, row["input_stage"],
            step, None, progress_bar=self.progress, busy_widgets=(self, self.tab.steps),
            on_result=lambda batch: self._retry_saved(batch, branch), on_error=self._error,
        )

    def _retry_saved(self, batch, branch):
        self.committed(batch)
        row = self.processing.branch(branch)
        self.activate(branch, step=batch.step if row["head_step_id"] != batch.step else None, check_idle=False)

    @staticmethod
    def _table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    @staticmethod
    def _row(table, row, values):
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setToolTip(str(value))
            table.setItem(row, column, item)
