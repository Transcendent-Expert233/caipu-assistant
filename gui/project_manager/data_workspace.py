"""Manage indexed project files and send selected inputs to analysis."""

from collections import Counter
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.project_service import ProjectService
from application.project_spectra import discover_spe
from gui.widgets.button_styles import style_auxiliary_action_button, style_primary_action_button
from gui.widgets.file_dialogs import get_existing_directories, get_existing_directory, get_open_file_names, get_save_file_name
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.scroll_layout import configure_page_scroll_area, configure_table_scrollbars
from gui.widgets.ui_layouts import add_labeled_widget_row
from .widgets import heading, label
from .data_explorer import DataExplorer, explorer_snapshot
from .data_recycle import RecyclePage
from gui.widgets.action_icons import icon
from gui.widgets.file_operation_errors import file_errors
from infrastructure.project.files import ProjectError
from infrastructure.project.spectrum_files import CommittedCleanupPending
from utils.windows_paths import problem

SPECTRUM_STATUS = {
    "available": "可用", "pending_removal": "移除原因待确认", "missing": "意外丢失",
    "user_removed": "主动移除", "modified": "内容待核查",
}
WORKBOOK_KINDS = {"auto":"逐份自动识别（推荐）","plot":"普通 Excel","chi2_reference":"参考样品 χ²", "historical_fit": "导入的历史结果 · 非线性拟合",
                  "historical_polarization": "导入的历史结果 · 偏振分析", "spectra": "处理结果或光谱", "peak": "区间寻峰结果", "chi2": "χ² 工作簿"}
def spe_import_summary(totals):
    parts = [f"新增 {totals['imported']} 条"]
    if totals["duplicate"]:
        parts.append(f"跳过 {totals['duplicate']} 条：相同内容已在项目中")
    for key, reason in (("name_conflict", "同名文件已跳过"), ("cancelled", "遇到同名，已停止"), ("committed_pending", "已登记待恢复"), ("failed", "读取错误")):
        if totals[key]:
            parts.append(f"{reason} {totals[key]} 条")
    return "，".join(parts)


def button(text, callback, *, primary=False, auxiliary=False):
    item = QPushButton(text)
    item.clicked.connect(callback)
    if primary:
        style_primary_action_button(item)
    elif auxiliary:
        style_auxiliary_action_button(item)
    return item


def table(headers):
    widget = QTableWidget(0, len(headers))
    configure_table_scrollbars(widget)
    widget.setHorizontalHeaderLabels(headers)
    widget.setAlternatingRowColors(True)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    widget.setTextElideMode(Qt.TextElideMode.ElideNone)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    return widget


def set_row(widget, index, values):
    for column, value in enumerate(values):
        text = str(value)
        cell = QTableWidgetItem(text)
        cell.setToolTip(text)
        widget.setItem(index, column, cell)


class ImportTarget(QDialog):
    def __init__(self, parent, experiments, *, for_import=True):
        super().__init__(parent)
        self.setWindowTitle("选择导入目标" if for_import else "新增实验类型")
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        self.mode = QComboBox()
        self.choice = QComboBox()
        for entry in experiments:
            if entry["folder_available"] and not entry["archived_at"]:
                self.choice.addItem(Path(entry["folder_relpath"]).name, entry["experiment_type_id"])
        self.mode.addItem("新建实验类型文件夹并导入", "new")
        if self.choice.count():
            self.mode.addItem("导入到已有实验类型文件夹", "existing")
            self.mode.setCurrentIndex(1)
        if for_import:
            add_labeled_widget_row(layout, "导入方式", self.mode, label_width=138)
        self.target_row = add_labeled_widget_row(layout, "已有实验文件夹", self.choice, label_width=138)
        self.number = QSpinBox()
        self.number.setRange(1, 999999)
        self.number.setValue(1)
        self.name = QLineEdit()
        self.number_row = add_labeled_widget_row(layout, "实验类型编号", self.number, label_width=138)
        self.name_row = add_labeled_widget_row(layout, "自定义名称", self.name, label_width=138)
        self.register = QCheckBox("使用项目内已存在、尚未登记的同名文件夹")
        self.shared_number = QCheckBox("允许相同编号对应不同名称的实验类型")
        layout.addWidget(self.register)
        layout.addWidget(self.shared_number)
        self.same = QComboBox()
        self.same.addItem("跳过同名文件", "skip")
        self.same.addItem("自动重命名后导入", "rename")
        self.same.addItem("遇到同名文件时停止导入", "cancel")
        self.duplicates = QCheckBox("即使文件内容相同，也作为新的独立光谱导入")
        if for_import:
            add_labeled_widget_row(layout, "同名文件", self.same, label_width=138)
            layout.addWidget(self.duplicates)
        else:
            self.mode.setCurrentIndex(0)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)
        self.mode.currentIndexChanged.connect(self._show_mode)
        self._show_mode()

    def _show_mode(self, *_):
        existing = self.mode.currentData() == "existing"
        for item in (self.number_row, self.name_row, self.register, self.shared_number):
            item.setVisible(not existing)
        self.target_row.setVisible(existing)

    def target(self):
        if self.mode.currentData() == "existing":
            return self.choice.currentData(), None
        return None, (self.number.value(), self.name.text().strip(),
                      self.shared_number.isChecked(), self.register.isChecked())


class ProjectDataWorkspace(QWidget):
    spectra_requested = Signal(object, object)
    workbook_requested = Signal(object, str, object)

    def __init__(self, data, run_job, *, auto_reload=True, selection_mode=False):
        super().__init__()
        self.data = data
        self.run_job = run_job
        self.experiment_rows = []
        self.catalog_workspace = None
        self.search_page = None
        self._snapshot_revision = None
        self._snapshot_loading = False
        outer = QVBoxLayout(self)
        outer.addWidget(heading("项目数据"))
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.explorer = DataExplorer(self, selection_mode=selection_mode)
        self.tabs.addTab(self.explorer, "数据浏览")
        self.recycle = None if selection_mode else RecyclePage(self)
        if self.recycle is not None:
            self.tabs.addTab(self.recycle, icon("project_recycle"), "项目回收站")
        self.tabs.tabBar().setVisible(not selection_mode)
        if auto_reload:
            self.reload()

    def install_catalog(self, catalog, action):
        from .catalog_workspace import CatalogWorkspace
        self.catalog_action = action
        self.catalog_workspace = CatalogWorkspace(catalog)
        self.catalog_workspace.action_requested.connect(action)
        self.catalog_workspace.locate_requested.connect(self.locate_object)
        self.search_page = configure_page_scroll_area(QScrollArea())
        self.search_page.setWidget(self.catalog_workspace)
        self.tabs.addTab(self.search_page, "项目检索")
        self.tabs.currentChanged.connect(lambda *_: self.refresh_active())

    def view_key(self):
        widget = self.tabs.currentWidget()
        return "search" if widget is self.search_page else "recycle" if widget is self.recycle else "browse"

    def restore_view(self, key):
        widget = {"search": self.search_page, "recycle": self.recycle}.get(key)
        self.tabs.setCurrentWidget(widget or self.explorer)

    def refresh_active(self):
        if self.view_key() == "search":
            self.catalog_workspace.reload()
        elif self._snapshot_revision != self._revision():
            self.reload()

    def _revision(self):
        connection = self.data.catalog.sql
        return connection.total_changes, connection.execute("PRAGMA data_version").fetchone()[0]

    def reload(self):
        revision = self._revision()
        self.experiment_rows = self.data.spectra.experiments()
        self.explorer.reload(self.experiment_rows)
        if self.recycle is not None:
            self.recycle.reload()
        self._snapshot_revision = revision

    def load_browser_background(self):
        from PySide6.QtCore import QTimer
        from gui.spectrum_analysis.analysis_worker import start_analysis_task

        revision = self._revision()
        if self._snapshot_loading or revision == self._snapshot_revision:
            return
        root = self.data.context.root
        self._snapshot_loading = True
        stale = False

        def feedback():
            if self._snapshot_loading:
                self._notify("正在读取项目数据…")

        def work(progress=None):
            with ProjectService.open_active(root) as data:
                return data.spectra.experiments(), explorer_snapshot(data)

        def ready(result):
            nonlocal stale
            if revision != self._revision() and not getattr(self.data,"structure_busy",lambda:False)():
                stale = True
                return
            self.experiment_rows, snapshot = result
            self.explorer.reload(self.experiment_rows, snapshot)
            self.recycle.reload()
            self._snapshot_revision = revision
            self._notify("")

        def finish():
            self._snapshot_loading = False
            if stale:
                QTimer.singleShot(0, self, self.load_browser_background)

        def error(message):
            self._notify(f"读取项目数据失败：{message}。可使用「刷新」重试。")

        QTimer.singleShot(170, self, feedback)
        start_analysis_task(self, work, on_result=ready, on_error=error, on_finished=finish,
                            task_title="读取项目数据")

    def locate_object(self, row):
        if self._snapshot_revision != self._revision():
            self.reload()
        identifier = row["id"]
        if identifier not in self.explorer.objects:
            retained = next((i for i, item in enumerate(self.recycle.rows) if item["spectrum_id"] == identifier), None)
            if retained is not None:
                self.restore_view("recycle")
                self.recycle.locate(retained)
                return
            QMessageBox.information(self, "数据浏览定位", "该对象当前不在数据浏览中，已回收的 SPE 可在项目回收站查看。")
            return
        positions = self.explorer.locations(self.explorer.objects[identifier])
        key = positions[0]
        if len(positions) > 1:
            labels = [self.explorer.location_title(item) for item in positions]
            picked, ok = QInputDialog.getItem(self, "选择查看位置", "此数据可从下列位置查看", labels, 0, False)
            if not ok:
                return
            key = positions[labels.index(picked)]
        self.restore_view("browse")
        self.explorer.locate(identifier, key)

    def _notify(self, text):
        self.explorer.message.setText(text)
        self.explorer.message.setVisible(bool(text))

    def _structure_blocked(self):
        if getattr(self.data,"structure_busy",lambda:False)():
            self._notify("采谱或项目操作正在进行；可查看与分析已归档数据，暂不能改变项目结构。")
            return True
        return False

    def _run(self, title, action, finished=None):
        reading = title in {"准备所选项目光谱","校验 Excel 工作簿"}
        if not reading and self._structure_blocked(): return
        root = self.data.context.root
        def work(progress):
            with ProjectService.open_active(root) as current:
                result = action(current.spectra, progress)
                return result, current.open_issues
        def done(result):
            value, issues = result
            self.data.open_issues = issues
            self.reload()
            if finished is not None:
                finished(value)
        self.run_job(title, work, done)

    def _refresh(self):
        if getattr(self.data,"structure_busy",lambda:False)():
            self.reload()
            self._notify("已刷新当前正式归档记录；正在采集的点尚未纳入。")
            return
        self._run("刷新文件状态", lambda service, progress: service.refresh())

    def _full_check(self):
        self._run("校验项目文件内容", lambda service, progress: service.data.check_files(progress),
                  self._show_file_check)

    def _show_file_check(self, issues):
        if not issues:
            QMessageBox.information(self, "完整文件校验", "校验完成。项目文件可用。")
            return
        self._notify(f"完整文件校验发现 {len(issues)} 项需核查。可在项目总览查看受影响的文件。")

    def _add_experiment(self):
        if self._structure_blocked(): return
        dialog = ImportTarget(self, self.experiment_rows, for_import=False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        _, (number, name, shared, register) = dialog.target()
        self._run("登记实验类型", lambda service, progress: service.add_experiment(
            number, name, accept_shared_number=shared, register=register,
        ), self._experiment_saved)

    def _experiment_saved(self, result):
        _, warnings = result
        if warnings:
            QMessageBox.information(self, "实验文件夹", "\n".join(warnings))

    def _import_files(self):
        if self._structure_blocked(): return
        files, _ = get_open_file_names(self, "选择 SPE 文件", "", "SPE (*.spe *.SPE)")
        if files:
            self._import(files, folder_mode=False)

    def _import_folders(self):
        if self._structure_blocked(): return
        folders = get_existing_directories(self, "选择包含 SPE 的一个或多个文件夹")
        if folders:
            self._import_batch_folders(folders, recursive=False)

    def _import_batch_folders(self, selected=None, *, recursive=True):
        if self._structure_blocked(): return
        scope=getattr(self,"structure_scope",None)
        if scope: scope.structural_depth+=1
        try: return self._batch_impl(selected,recursive=recursive)
        finally:
            if scope: scope.structural_depth-=1

    def _batch_impl(self, selected=None, *, recursive=True):
        from threading import Event
        from PySide6.QtWidgets import QListWidget, QProgressDialog
        from gui.spectrum_analysis.analysis_worker import start_analysis_task
        from .batch_import import BatchImportDialog, run_batch, scan

        if selected is None:
            sources = QDialog(self)
            sources.setWindowTitle("批量导入光谱数据 · 选择来源")
            layout = QVBoxLayout(sources)
            layout.addWidget(QLabel("添加共同上级目录，或分别添加多个实验类型目录。"))
            folders = QListWidget()
            layout.addWidget(folders)
            def add():
                selected = get_existing_directory(sources, "添加来源目录")
                if selected and not folders.findItems(str(selected), Qt.MatchFlag.MatchExactly):
                    folders.addItem(str(selected))
            layout.addWidget(button("添加文件夹…", add))
            layout.addWidget(button("移除所选来源", lambda: folders.takeItem(folders.currentRow())))
            subfolders = QCheckBox("扫描各级子文件夹")
            subfolders.setChecked(True)
            layout.addWidget(subfolders)
            controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            controls.accepted.connect(sources.accept)
            controls.rejected.connect(sources.reject)
            layout.addWidget(controls)
            if not sources.exec() or not folders.count():
                return
            selected = [folders.item(i).text() for i in range(folders.count())]

            recursive = subfolders.isChecked()

        def run_stage(title, task):
            cancel = Event()
            dialog = QProgressDialog(title, "停止", 0, 0, self)
            dialog.setWindowTitle("批量导入")
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setAutoClose(False)
            dialog.canceled.connect(cancel.set)
            state = {}
            def failed(message):
                state["error"] = message
            worker = start_analysis_task(self, task, cancel, on_result=lambda result: state.update(result=result),
                                         on_error=failed, on_finished=dialog.accept, task_title=title)
            worker.progress_changed.connect(lambda _, __, text: dialog.setLabelText(text))
            # A cancelled progress dialog closes immediately. Wait for the
            # current file transaction to finish before starting another job.
            from PySide6.QtCore import QEventLoop
            loop = QEventLoop(dialog)
            worker.finished.connect(loop.quit)
            dialog.show()
            loop.exec()
            dialog.close()
            if "error" in state:
                QMessageBox.warning(self, title, state["error"])
            return state.get("result"), cancel.is_set()

        def scan_work(cancel, progress):
            return scan(selected, recursive, cancel=cancel, progress=progress, include_plain=True)

        candidates, cancelled = run_stage("扫描实验类型和旧版元数据…", scan_work)
        if not candidates or cancelled:
            return
        preview = BatchImportDialog(self, candidates, self.experiment_rows)
        if not preview.exec():
            return
        plan, shared = preview.request(), preview.shared.isChecked()
        history = preview.history_request()
        duplicates = "copy" if preview.duplicates.isChecked() else "skip"
        same = preview.same.currentData()
        root = self.data.context.root
        total = sum(len(paths) for _, paths, _, target, _, _ in plan if target != "")

        def import_work(cancel, progress):
            done = 0
            def file_progress(message):
                nonlocal done
                done += 1
                progress(done, total, f"{done}/{total} · {message}")
            with ProjectService.open_active(root) as current:
                return run_batch(current.spectra, plan, shared, duplicates, same, file_progress, cancel=cancel, history=history)

        result, cancelled = run_stage("批量登记光谱…", import_work)
        self.reload()
        if result is not None:
            targets, succeeded, skipped, failed, issues = result
            report = QMessageBox(self)
            report.setWindowTitle("批量导入结果")
            report.setText(("已停止，保留已完成的登记。\n" if cancelled else "")
                           + f"登记 {targets} 个实验类型。\n" + issues.summary(succeeded, failed))
            if issues:
                report.setDetailedText("\n".join(issues))
            report.exec()

    def _import(self, sources, *, folder_mode):
        dialog = ImportTarget(self, self.experiment_rows)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        existing, request = dialog.target()
        recursive = self.explorer.include_subfolders
        same = dialog.same.currentData()
        duplicates = "copy" if dialog.duplicates.isChecked() else "skip"

        def work(service, progress):
            warnings = []
            paths = list(discover_spe(sources, recursive=recursive, on_error=warnings.append)) if folder_mode else sources
            if not paths:
                return [], warnings
            experiment = existing
            if request is not None:
                number, name, shared, register = request
                experiment, folder_warnings = service.add_experiment(
                    number, name, accept_shared_number=shared, register=register,
                )
                warnings.extend(folder_warnings)
            return service.import_spe(experiment, paths, duplicates=duplicates,
                                      same_name=same, progress=progress), warnings

        self._run("导入 SPE", work, self._imported)

    def _imported(self, result):
        rows, warnings = result
        if not rows:
            QMessageBox.information(self, "导入 SPE", "所选位置没有发现可读取的 SPE 文件。"
                                    + ("\n" + "\n".join(warnings[:10]) if warnings else ""))
            return
        totals = Counter(row.status for row in rows)
        affected = sum(row.conflict_count > 0 for row in rows)
        fields = sum(row.conflict_count for row in rows)
        counts = spe_import_summary(totals)
        renamed = sum(bool(getattr(row, "renamed_to", "")) for row in rows)
        if renamed:
            counts += f"，其中重名后导入 {renamed} 条"
        box = QMessageBox(self)
        box.setWindowTitle("SPE 导入结果")
        box.setText(f"{counts}。\n{affected} 个文件有元数据冲突，共 {fields} 项。")
        details = [*warnings, *(f"{row.source}  {row.message}" + (f"；保存为 {row.renamed_to}" if row.renamed_to else "") for row in rows
                                if row.status != "imported" or row.renamed_to or row.message != "已登记")]
        if details:
            box.setDetailedText("\n".join(details))
        box.exec()

    def _selected(self):
        rows = self.explorer.selection()
        return [row["spe"] for row in rows] if all(row["kind"] == "spectrum" for row in rows) else []

    def _one(self):
        rows = self._selected()
        if len(rows) != 1:
            QMessageBox.information(self, "项目 SPE", "请先选择一条光谱记录。")
            return None
        return rows[0]

    def _resolve_missing(self):
        if self._structure_blocked(): return
        row = self._one()
        if row is None:
            return
        if row["status"] != "pending_removal":
            QMessageBox.information(self, "确认移除原因", "请选择状态为「移除原因待确认」的记录。")
            return
        box = QMessageBox(self)
        box.setWindowTitle("确认移除原因")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"找不到原始 SPE\n{row['relative_path']}")
        box.setInformativeText("确认主动删除最新错误采集时，符合条件的编号将可复用。")
        own = box.addButton("主动删除的错误光谱", QMessageBox.ButtonRole.AcceptRole)
        lost = box.addButton("意外丢失", QMessageBox.ButtonRole.ActionRole)
        later = box.addButton("稍后处理", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(later)
        box.setEscapeButton(later)
        box.exec()
        picked = box.clickedButton()
        if picked in (own, lost):
            reason = "intentional" if picked is own else "accidental"
            self._run("确认移除原因", lambda service, progress: service.mark_missing(row["spectrum_id"], reason),
                      lambda released: self._notify("最新采集编号现可复用" if released else "已记录移除原因"))

    def export_selected_spe(self):
        rows = self._selected()
        if not rows or any(row["status"] != "available" for row in rows):
            return
        destination, _ = get_save_file_name(self, "批量导出所选 SPE", "所选光谱.zip", "ZIP (*.zip)")
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != ".zip":
            target = target.with_name(target.name + ".zip")
        ids = tuple(row["spectrum_id"] for row in rows)
        self._run("批量导出所选 SPE", lambda service, progress: service.export_selected_spe(ids, target, progress=progress),
                  lambda path: self._notify(f"已导出 {len(ids)} 条光谱：{path}"))

    def reidentify(self,row):
        if self._structure_blocked(): return
        key=row["id"]
        def confirm(info):
            if ask_yes_no(self,"重新识别数据类型",f'识别结果：{info["label"]}。'+("；".join(info["evidence"]) or "未找到专业分析证据。")+"\n仅更新这份工作簿的目录类别和摘要？"):
                self._run("更新工作簿识别",lambda s,_:s.reidentify(key,commit=True))
        self._run("检查原工作簿",lambda s,_:s.reidentify(key),confirm)

    def _remove(self, *, windows=False):
        if self._structure_blocked(): return
        from application.catalog_recycle import dependencies,move
        from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks
        workspace=self.window()
        if has_running_analysis_tasks() or getattr(workspace,"hardware_busy",False) or getattr(workspace,"data_job_busy",lambda:False)():
            QMessageBox.information(self,"项目正在处理","有任务正在进行，请等待任务结束再操作。");return
        picks=self.explorer.selection()
        if any(r["kind"]!="spectrum" for r in picks):
            allowed,reason=self.explorer.compatibility(picks)["windows" if windows else "remove"]
            if not allowed:QMessageBox.information(self,"无法回收",reason);return
            lines=[r["title"]+f'：{dependencies(self.data.catalog,r["id"])} 个下游引用' for r in picks]
            if not ask_yes_no(self,"移入项目回收站","非 SPE 从所有实验的正常选择中隐藏；文件、历史和既有方案保留。原始 SPE 按原有可逆文件事务处理。\n"+"\n".join(lines),warning=True):return
            def work(service,progress):
                errors=[]
                for r in picks:
                    try:
                        if r["kind"]=="spectrum":service.remove_spectrum(r["id"])
                        else:move(service.data.catalog,r["id"])
                    except (ProjectError,OSError,ValueError) as exc:errors.append((r["title"],str(exc)))
                return errors
            self._run("移入项目回收站",work,lambda e:file_errors(self,"未完成的项目",e) if e else None);return
        rows = self._selected()
        if not rows or any(row["status"] != "available" for row in rows):
            QMessageBox.information(self, "移除 SPE", "请选择一条或多条状态为「可用」的光谱。")
            return
        title = "移入 Windows 回收站" if windows else "移入项目回收站"
        if not ask_yes_no(self, title, f"将选中的 {len(rows)} 条原始 SPE {title}，并保留处理历史？",
                          warning=True, danger=True):
            return
        self.run_spectrum_batch(title, [row["spectrum_id"] for row in rows],
                                lambda service, key: service.recycle_to_windows(key) if windows
                                else service.remove_spectrum(key))

    def run_spectrum_batch(self, title, ids, operation):
        def work(service, progress):
            errors = []
            for key in ids:
                row = service.records.spectrum(key)
                try:
                    operation(service, key)
                except (OSError, ProjectError) as exc:
                    errors.append((row["display_filename"], str(exc)))
            return errors

        def report(errors):
            if errors:
                file_errors(self, title, errors)

        self._run(title, work, report)

    def _restore(self):
        if self._structure_blocked(): return
        row = self._one()
        if row is None or row["status"] == "available":
            return
        source = None
        if row["status"] in {"pending_removal", "missing", "modified"} or not self.data.spectra.has_retained_spe(row["spectrum_id"]):
            files, _ = get_open_file_names(self, "选择原始 SPE 以重新关联", "", "SPE (*.spe *.SPE)")
            if not files:
                return
            source = files[0]
        self._run("校验并恢复 SPE", lambda service, progress: service.restore(row["spectrum_id"], source))

    def _rebind(self):
        if self._structure_blocked(): return
        key = self.explorer.experiment_key()
        if key is None:
            QMessageBox.information(self, "关联实验目录", "请选择一个实验类型。")
            return
        folder = get_existing_directory(self, "选择项目内已移动的实验目录", str(self.data.context.root / "Experiments"))
        if folder:
            self._run("重新关联实验目录", lambda service, progress: service.rebind_experiment(key, folder))

    def _archive(self):
        if self._structure_blocked(): return
        key = self.explorer.experiment_key()
        row = next((item for item in self.experiment_rows if item["experiment_type_id"] == key), None)
        if row is None:
            QMessageBox.information(self, "实验类型", "请选择一个实验类型。")
            return
        enabled = not row["archived_at"]
        text = "归档后，导入目标将暂时隐藏此实验类型。是否继续？" if enabled else "恢复该实验类型到导入列表？"
        if ask_yes_no(self, "实验类型", text):
            self._run("更新实验类型", lambda service, progress: service.set_archived(key, enabled))

    def _send_spe(self):
        rows = self._selected()
        rows.sort(key=lambda row: (row["experiment_number"], row["experiment_name"],
                                   row["display_filename"], row["spectrum_id"]))
        ids = [row["spectrum_id"] for row in rows]
        if not ids or not self.explorer.compatibility()["process"][0]:
            QMessageBox.information(self, "项目 SPE", "请勾选要处理的可用光谱。")
            return
        self._run("准备所选项目光谱", lambda service, progress: service.analysis_inputs(ids, refresh=False),
                  self._deliver_spectra)

    def _deliver_spectra(self, inputs):
        from gui.widgets.nir_confirmation import confirm_nir
        if any(i.metadata.get("partial_acquisition_at_selection") for i in inputs):
            self._notify("采集尚未结束；此次仅使用当前选定的已归档光谱，不含后续角度。")
        selection = confirm_nir(self, inputs, self.data.settings()["nir_wavelength_nm"])
        if selection is not None:
            self.spectra_requested.emit(inputs, selection)

    def _import_excel(self):
        if self._structure_blocked(): return
        files, _ = get_open_file_names(self, "选择旧版 Excel 工作簿", "", "Excel (*.xlsx *.xlsm *.xls)")
        if not files:
            return
        box = QMessageBox(self)
        box.setWindowTitle("选择 Excel 数据类型")
        box.setText("请选择这些工作簿的数据类型。")
        options = {key: box.addButton(text, QMessageBox.ButtonRole.ActionRole)
                   for key,text in WORKBOOK_KINDS.items()}
        box.setDefaultButton(options["auto"])
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        chosen = next((key for key, widget in options.items() if widget is box.clickedButton()), None)
        coordinates = {
            "标准 χ² 工作簿，依据表头": None,
            "普通两列，首列为红外波数（cm⁻¹）": "ir_wavenumber_cm",
            "普通两列，首列为 SFG 波长（nm）": "wavelength_nm",
        }
        mode = None
        if chosen == "chi2":
            selected, accepted = QInputDialog.getItem(
                self, "χ² 文件横坐标", "请选择数据组织方式及横坐标",
                list(coordinates), editable=False,
            )
            if not accepted:
                return
            mode = coordinates[selected]
        if chosen:
            def work(service, progress):
                outcomes = []
                counts = Counter()
                for index, path in enumerate(files):
                    progress(f"读取 {Path(path).name}")
                    try:
                        service.import_workbook(path, kind=chosen, coordinate_mode=mode)
                    except CommittedCleanupPending as exc:
                        counts["pending"] += 1
                        counts["not_run"] += len(files) - index - 1
                        outcomes.append(problem("Excel 已登记待恢复", path, exc))
                        break
                    except (OSError, ValueError, RuntimeError, ImportError) as exc:
                        counts["failed"] += 1
                        outcomes.append(problem("导入 Excel 失败", path, exc))
                    else:
                        counts["imported"] += 1
                return counts, outcomes

            def report(result):
                counts, issues = result
                if issues:
                    box = QMessageBox(self)
                    box.setWindowTitle("Excel 导入结果")
                    parts = [f"已完成 {counts['imported']} 份", f"失败 {counts['failed']} 份"]
                    if counts["pending"]:
                        parts += [f"已登记待恢复 {counts['pending']} 份", f"尚未处理 {counts['not_run']} 份"]
                    box.setText("；".join(parts) + "。")
                    box.setDetailedText("\n".join(issues))
                    box.exec()

            self._run("导入旧版 Excel", work, report)

    def assign_workbook(self, row):
        if self._structure_blocked(): return
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

        dialog = QDialog(self)
        dialog.setWindowTitle("设置工作簿的实验归属")
        dialog.resize(480, 340)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("可勾选多个有明确来源关联的实验类型。清空勾选将保留为未归属。"))
        listing = QListWidget()
        for key, label, _ in self.data.catalog.experiments():
            item = QListWidgetItem(label, listing)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Checked if key in row["experiment_ids"] else Qt.CheckState.Unchecked)
        layout.addWidget(listing)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            keys = [item.data(Qt.ItemDataRole.UserRole) for i in range(listing.count())
                    if (item := listing.item(i)).checkState() == Qt.CheckState.Checked]
            try:
                self.data.catalog.assign_workbook_affiliations(row["id"], keys)
            except ProjectError as exc:
                self._notify(str(exc))
                return
            self.reload()

    def _send_workbook(self):
        rows = self.explorer.selection()
        if len(rows) != 1 or rows[0]["kind"] != "workbook":
            QMessageBox.information(self, "项目 Excel", "请选择一个工作簿。")
            return
        key = rows[0]["id"]
        self._run("校验 Excel 工作簿", lambda service, progress: service.workbook_selection(key),
                  lambda result: self.workbook_requested.emit(*result))

def select_processing_spectra(parent, data, *, single=False, preferred="raw", preferred_ids=()):
    """Run the project browser in a temporary, isolated selection session."""
    from .spectrum_basket import SpectrumSelectionDialog

    dialog = SpectrumSelectionDialog(parent, data, single=single, quick=True, preferred=preferred, preferred_ids=preferred_ids)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.selected_rows()
    return []
