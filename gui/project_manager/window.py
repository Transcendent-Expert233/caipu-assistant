"""Default project entry window, with a single project workspace at a time."""

import sqlite3
import time
import traceback
from pathlib import Path
from utils.windows_paths import disk

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QCloseEvent, QIcon, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QGridLayout, QHeaderView, QLabel, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from app_info import APP_TITLE
from utils.app_paths import resource_path
from .welcome import BrandHeader, action_card
from gui.widgets.exit_confirmation import ExitDialog, device_status
from application.project_lifecycle import ProjectCatalog, ProjectEntry, ProjectLifecycle
from application.project_service import ProjectService
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks, pending_analysis_tasks
from gui.tab_program_info import ProgramInfoTab
from gui.widgets import theme
from gui.widgets.scroll_layout import configure_page_scroll_area
from gui.widgets.ui_layouts import add_left_aligned_action_row
from infrastructure.project.files import ProjectError
from .widgets import DestinationDialog, documents_directory, heading, label, local_time
from .workspace import ProjectWorkspace


class ProjectJob(QThread):
    progress_message = Signal(str)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.value = None
        self.error = None
        self.details = ""
        self.last_progress = 0.0

    def report(self, message):
        now = time.monotonic()
        if now - self.last_progress >= 0.08:
            self.last_progress = now
            self.progress_message.emit(message)

    def run(self):
        try:
            self.value = self.action(self.report)
        except Exception as exc:
            self.error = exc
            self.details = traceback.format_exc()


class ProjectWindow(QMainWindow):
    def __init__(self, catalog=None):
        super().__init__()
        self.catalog = catalog if catalog is not None else ProjectCatalog()
        self.lifecycle = ProjectLifecycle(self.catalog)
        self.workspace = None
        self.device_runtime = None
        self.job = None
        self.job_finished = None
        self.job_title = ""
        self.job_message = ""
        self._exit_state = "idle"
        self.manager_entries = []
        self.setWindowTitle(APP_TITLE)
        self.resize(1190, 820)
        self.setMinimumSize(850, 600)
        self.shell = QStackedWidget()
        self.setCentralWidget(self.shell)
        self.manager = self._build_manager()
        self.shell.addWidget(self.manager)
        self.info = None
        self.shell.setCurrentWidget(self.manager)
        self.task_status = QLabel()
        self.task_status.setTextFormat(Qt.TextFormat.PlainText)
        self.task_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.statusBar().addWidget(self.task_status, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(120)
        self.statusBar().addPermanentWidget(self.progress)
        self.progress.hide()
        self.task_timer = QTimer(self)
        self.task_timer.timeout.connect(self._refresh_task_status)
        self.task_timer.start(150)
        try:
            self.catalog.initialize()
            startup_notice=getattr(getattr(self.catalog,"machine",None),"warning","")
            self.refresh_manager()
            if startup_notice: self.statusBar().showMessage(startup_notice)
            self._show_machine_warning()
        except (OSError, ValueError, ProjectError) as exc:
            self.statusBar().showMessage(f"无法读取本机项目列表：{exc}")

    def _show_machine_warning(self):
        warning=getattr(getattr(self.catalog,"machine",None),"warning","")
        if warning: self.statusBar().showMessage(warning)

    @staticmethod
    def _scroll_page(page):
        scroll = configure_page_scroll_area(QScrollArea())
        scroll.setWidget(page)
        return scroll

    def _build_manager(self):
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(24, 16, 24, 16)
        self.home_header = BrandHeader(self._show_info)
        column.addWidget(self.home_header)
        grid = QGridLayout()
        cards = []
        for index, (title, note, icon, callback) in enumerate((
            ("新建项目", "创建一个新的实验项目。", "new_project", self._new),
            ("从文件夹打开", "直接从原位置打开项目。", "open_project", self._browse),
            ("导入项目", "复制外部项目文件夹或 ZIP 到本机。", "import_project", self._import),
            ("同步更新项目", "选择另一台电脑上的同一项目副本，同步后续保存进度。遇到分歧时保留本机数据。", "sync_project", self._update),
            ("复制为新项目", "生成新项目 ID，可选择仅继承配置。", "copy_project", self._copy),
            ("导出项目", "导出完整项目文件夹或 ZIP，包含项目回收站。", "export_project", self._export),
        )):
            card = action_card(title, note, icon, callback)
            if index >= 3:
                card.setToolTip("请先在最近项目中选择一个项目")
            grid.addWidget(card, index // 2, index % 2)
            cards.append(card)
        column.addLayout(grid)
        column.addWidget(heading("最近使用的项目", "section"))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["项目", "位置", "最近使用", "状态"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.metric("row_height"))
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setAccessibleName("最近使用的项目")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 171)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _: self._open_selected())
        self.table.setFixedHeight(192)
        self.table.setProperty("caipuLocalWheel", True)
        for key in ("Return", "Enter"):
            shortcut = QShortcut(key, self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self._open_selected)
        column.addWidget(self.table)
        forget = QPushButton("从最近列表移除")
        forget.clicked.connect(self._forget)
        recycle = QPushButton("移入 Windows 回收站")
        recycle.setIcon(QIcon(str(resource_path("icons", "project_actions", "recycle_project.svg"))))
        recycle.clicked.connect(self._delete)
        theme.style_button(recycle, "caution")
        add_left_aligned_action_row(column, [forget, recycle])
        column.addStretch()
        self.selection_actions = (*cards[3:], recycle)
        self.forget_button = forget
        self.table.itemSelectionChanged.connect(self._update_selection_actions)
        self._update_selection_actions()
        theme.apply_page(page)
        return self._scroll_page(page)

    def refresh_manager(self):
        self.manager_entries = self.catalog.recents()
        self.table.setRowCount(len(self.manager_entries))
        for row, entry in enumerate(self.manager_entries):
            is_found = disk(entry["path"]).is_dir()
            for column, value in enumerate(
                (entry["name"], entry["path"], local_time(entry["last_opened"]),
                 "路径可用" if is_found else "位置不可用")
            ):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if column == 0:
                    font = self.table.font()
                    font.setBold(True)
                    cell.setFont(font)
                elif column == 1:
                    cell.setForeground(QColor(theme.color("muted")))
                self.table.setItem(row, column, cell)
        self._update_selection_actions()

    def _update_selection_actions(self):
        row = self.table.currentRow()
        selected = bool(self.table.selectedItems()) and row in range(len(self.manager_entries))
        self.forget_button.setEnabled(selected)
        selected = selected and disk(self.manager_entries[row]["path"]).is_dir()
        for button in self.selection_actions:
            button.setEnabled(selected)

    def _selection(self):
        row = self.table.currentRow()
        if not self.table.selectedItems() or row not in range(len(self.manager_entries)):
            return None
        item = self.manager_entries[row]
        return ProjectEntry(Path(item["path"]), item["name"], item["project_uuid"])

    def _destination(self, action, *, kind="choose", name=""):
        dialog = DestinationDialog(self, action, documents_directory(), kind=kind, default_name=name)
        return dialog if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _source(self, title):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText("选择项目来源。")
        folder = box.addButton("项目文件夹…", QMessageBox.ButtonRole.AcceptRole)
        archive = box.addButton("项目 ZIP…", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is folder:
            return QFileDialog.getExistingDirectory(self, title, str(documents_directory()))
        if box.clickedButton() is archive:
            path, _ = QFileDialog.getOpenFileName(self, title, str(documents_directory()), "项目 ZIP (*.zip)")
            return path
        return ""

    def _new(self):
        dialog = self._destination("新建项目", kind="create")
        if dialog is not None:
            destination, title = dialog.destination(), dialog.name.text().strip()
            notes, template = dialog.description.text().strip(), dialog.options.currentData()
            self._start_job("新建项目", lambda _: self.lifecycle.create(
                destination, name=title, description=notes, template_id=template
            ), self._open_entry)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "打开项目文件夹", str(documents_directory()))
        if path:
            self.open_path(path)

    def _open_selected(self):
        entry = self._selection()
        if entry is not None:
            if not disk(entry.path).is_dir():
                self.statusBar().showMessage("项目位置不可用。", 5000)
                return
            self._open_entry(entry)

    def _open_entry(self, entry):
        self.open_path(entry.path, expected_uuid=entry.project_uuid)

    def open_path(self, path, *, expected_uuid=None):
        if self.workspace is not None:
            after = lambda: self.open_path(path, expected_uuid=expected_uuid)
            if not self._close_workspace(after=after):
                return

        def load(_):
            data = ProjectService.open(path, lease_timeout=0, transferable=True)
            if expected_uuid is not None and data.context.project_uuid != expected_uuid:
                data.close()
                raise ProjectError("该位置的项目身份已变化。可通过「打开项目」选择当前文件夹。")
            return data

        self._start_job("打开项目", load, self._activate)

    def _activate(self, data):
        try:
            workspace = ProjectWorkspace(data, self._start_data_job, data_job_busy=lambda: self.job is not None,
                                         device_provider=self._get_device_runtime, catalog=self.catalog)
        except Exception:
            data.close()
            raise
        self.workspace = workspace
        if self.device_runtime is not None and getattr(self.device_runtime, "pending_project_message", ""):
            self.device_runtime.remember_release_boundary(data)
        workspace.return_requested.connect(self._close_workspace)
        workspace.save_requested.connect(self._save)
        self.shell.addWidget(workspace)
        self.shell.setCurrentWidget(workspace)
        try:
            self.catalog.remember(ProjectEntry(data.context.root, data.context.name, data.context.project_uuid))
        except (OSError, ValueError, ProjectError) as exc:
            self.statusBar().showMessage(f"项目已打开，但最近项目未保存：{exc}")
        known = self.device_runtime.last_experiment if self.device_runtime and self.device_runtime.lightfield.is_connected else None
        expected = data.settings().get("default_lightfield_experiment")
        if known and expected and known != expected:
            if self._confirm("项目 Experiment", f"当前加载「{known}」。该项目上次加载的是「{expected}」。"
                             "\n现在加载上次使用的 Experiment？"):
                workspace.accept_recorded_experiment(expected)

    def _get_device_runtime(self):
        if self.device_runtime is None:
            from application.project_devices import DeviceRuntime
            self.device_runtime = DeviceRuntime(self.catalog.machine.load())
        self._show_machine_warning()
        return self.device_runtime

    def _hardware_busy(self):
        return bool(self.workspace and self.workspace.hardware_busy)

    def _release_boundary(self):
        blocker = self._exit_blocker()
        if blocker:
            raise ProjectError(blocker)
        if self.workspace is not None:
            if self.workspace.structural_depth:
                raise ProjectError("项目结构仍在写入。")
            self.workspace.data.release_boundary()

    def _exit_only_ready(self, record):
        try:
            self._release_boundary()
            return self.device_runtime is not None and self.device_runtime.exit_only_available(record)
        except Exception:
            return False

    def _release_warning(self, error):
        from application.project_devices import release_journal
        runtime, workspace = self.device_runtime, self.workspace
        record, outcomes = error.record, error.outcomes
        safe = error.only_lightfield_failed and self._exit_only_ready(record)
        boundary = "空闲；归档及项目写入已核查" if safe else "未满足或未证实退出条件"
        saved, details = release_journal("右上角安全退出", outcomes, record, "未确认释放；保持程序打开", boundary)
        if workspace is not None:
            if workspace.home_hardware is not None:
                workspace.home_hardware.show_incomplete_release(runtime, outcomes)
            try:
                workspace.data.record_operation_error("设备释放", str(error), details)
            except Exception as exc:
                safe = False
                details += f"\n项目日志写入失败：{exc}"
        box = QMessageBox(self)
        box.setWindowTitle("设备释放未完成")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(str(error))
        box.setDetailedText(details)
        leave = None
        if safe and saved:
            box.setInformativeText("本次宿主已退出，但这不是硬件释放成功的回执。仅关闭采谱小助手；再次测量前请人工核查实验设备。")
            leave = box.addButton("确认退出采谱小助手", QMessageBox.ButtonRole.DestructiveRole)
            theme.style_button(leave, "danger")
        back = box.addButton("返回程序", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(back)
        box.setEscapeButton(back)
        box.exec()
        if leave is not None and box.clickedButton() is leave:
            if workspace is not self.workspace or runtime is not self.device_runtime or not self._exit_only_ready(record):
                self._error("退出程序", "任务、设备或项目状态已改变，已取消退出。")
                return
            ok, detail = release_journal("右上角安全退出", outcomes, record, "人工确认仅退出程序；设备释放仍未确认", boundary)
            if not ok:
                self._error("保存设备诊断", "未能保存人工处置结果，不退出程序。", detail)
                return
            self._exit_only_token = (runtime, workspace, record)
            self._queue_final_close()

    def _release_for_exit(self):
        self._release_boundary()
        self._exit_state = "releasing"

        def released(_messages):
            from application.project_devices import release_journal
            # The list only contains devices actually involved in this release.
            outcomes = {key: (True, str(msg)) for key, label in (("lightfield","LightField"),("kinesis","Kinesis"),("elliptec","ELL14K"),("esp301","ESP301"))
                        for msg in (_messages if isinstance(_messages, (list, tuple)) else ()) if str(msg).startswith(label + "：")}
            if outcomes:
                release_journal("右上角安全退出", outcomes, self.device_runtime.release_info(), "正常释放", "释放前通过任务与归档检查")
            try:
                if self.workspace is not None:
                    self.workspace.hardware_released()
                    try:
                        self.workspace.data.record_hardware_operation("release", "已释放设备资源。")
                    except (OSError, sqlite3.Error, ValueError, ProjectError) as exc:
                        self._error("记录设备释放", exc)
            except Exception:
                self._exit_state = "idle"
                raise
            self._queue_final_close()

        self._start_job("释放设备资源", lambda _: self.device_runtime.release(), released)

    def _save(self, *, after=None):
        workspace = self.workspace
        if workspace is None or self.job is not None or pending_analysis_tasks() or self._hardware_busy():
            self.statusBar().showMessage("当前任务结束后即可保存。", 5000)
            return
        try:
            workspace.persist()
        except (OSError, sqlite3.Error, ValueError, ProjectError) as exc:
            workspace.saved.setText("保存失败")
            self._error("保存项目", exc)
            return
        workspace.saved.setText("正在保存")
        root = workspace.data.context.root

        def checkpoint(progress):
            # The workspace holds the lease. This worker uses its own connection.
            with ProjectService.open_active(root) as data:
                if data.open_issues:
                    issue = data.open_issues[0]
                    raise ProjectError(f"项目文件需要核查：{issue.relative_path}（{issue.code}）")
                return data.checkpoint(progress=progress, incremental=True)

        def done(value):
            self._saved(value)
            if after is not None:
                after()

        self._start_job("保存项目", checkpoint, done)

    def _saved(self, _):
        self.workspace.saved.setText("已保存")
        if self.workspace.current_section == "overview":
            self.workspace.refresh_overview()

    def _close_workspace(self, *, after=None):
        if self.workspace is None:
            return True
        if (self.job is not None or pending_analysis_tasks() or self._hardware_busy()
                or getattr(getattr(self.device_runtime,"elliptec",None),"fault","") or getattr(getattr(self.device_runtime,"esp301",None),"uncertain","")):
            self.statusBar().showMessage("请等待设备任务完成；若运动状态未确认，请先在设备页检查并恢复。", 5000)
            return False
        plotting = self.workspace.pages.get("plotting")
        if plotting is not None and plotting.dirty:
            def resume_close():
                if getattr(self, "_exit_only_token", None) is not None and after is not None:
                    after()  # recheck the original project before closing it after an async save
                    return
                if self._close_workspace(after=after) and after is not None:
                    after()
            if not plotting.confirm_close(resume_close):
                return False
        for key in ("ellipse", "fitting"):
            page = self.workspace.pages.get(key)
            if page is not None and not page.project_analysis.confirm_close():
                return False
        try:
            self.workspace.persist()
        except (OSError, sqlite3.Error, ValueError, ProjectError) as exc:
            self._error("关闭项目", exc)
            return False
        return self._release_workspace()

    def _release_workspace(self):
        # Going home/switching may be necessary for normal journal recovery.
        # Remember any outstanding evidence BEFORE surrendering this lease.
        if self.device_runtime is not None:
            self.device_runtime.remember_release_boundary(self.workspace.data)
        analysis = self.workspace.pages.get("processing")
        if analysis is not None:
            analysis.project_workflow.cancel_pending_view_updates()
        self.workspace.stop_hardware_view_updates()
        bindings=[page.project_analysis for key,page in self.workspace.pages.items() if key in {"ellipse","fitting"} and getattr(page,"project_analysis",None)]
        for binding in bindings:binding.detach()
        try:
            self.workspace.data.close()
        except (OSError, sqlite3.Error, ValueError, ProjectError) as exc:
            for binding in bindings:binding.resume_after_failed_detach()
            self._error("关闭项目", exc)
            return False
        page, self.workspace = self.workspace, None
        self.shell.setCurrentWidget(self.manager)
        self.shell.removeWidget(page)
        page.deleteLater()
        self.setWindowTitle(APP_TITLE)
        try:
            self.refresh_manager()
            self._show_machine_warning()
        except (OSError, ValueError, ProjectError) as exc:
            self._error("读取最近项目", exc)
        return True

    def _import(self):
        source = self._source("导入项目")
        if not source:
            return
        dialog = self._destination("选择导入位置", name=Path(source).stem)
        if dialog is not None:
            target = dialog.destination()
            self._start_job("导入项目", lambda progress: self.lifecycle.import_project(
                source, target, progress=progress
            ), self._open_entry)

    def _export(self):
        entry = self._selection()
        if entry is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("导出项目")
        box.setText("选择导出形式。")
        folder = box.addButton("项目文件夹", QMessageBox.ButtonRole.AcceptRole)
        archive = box.addButton("项目 ZIP", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is folder:
            dialog = self._destination("导出项目文件夹", name=entry.name)
            if dialog is None:
                return
            target, as_zip = dialog.destination(), False
        elif box.clickedButton() is archive:
            target, _ = QFileDialog.getSaveFileName(
                self, "导出项目 ZIP", str(Path.home() / (entry.name + ".zip")),
                "项目 ZIP (*.zip)", options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if not target:
                return
            if not target.lower().endswith(".zip"):
                target += ".zip"
            as_zip = True
        else:
            return
        def export_checked(missing):
            if missing:
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle("确认导出含缺失文件的项目")
                box.setText(f"项目有 {len(missing)} 个光谱或配套文件不在原位置。导出会保留缺失记录和追溯信息。")
                box.setDetailedText("\n".join(str(entry.path / path) for path in missing))
                proceed = box.addButton("继续导出", QMessageBox.ButtonRole.AcceptRole)
                cancel = box.addButton(QMessageBox.StandardButton.Cancel)
                box.setDefaultButton(cancel)
                box.exec()
                if box.clickedButton() is not proceed:
                    return
            self._start_job("导出项目", lambda progress: self.lifecycle.export_project(
                entry.path, target, as_zip=as_zip, expected_uuid=entry.project_uuid,
                progress=progress, approved_missing=missing
            ), lambda result: self.statusBar().showMessage(f"已导出到 {result.path}", 10000))

        self._start_job("检查导出文件", lambda _: self.lifecycle.export_missing_files(
            entry.path, expected_uuid=entry.project_uuid
        ), export_checked)

    def _copy(self, source=None, *, fixed_full=False):
        selected = self._selection()
        if source is None:
            if selected is None:
                return
            source = selected.path
            expected_uuid = selected.project_uuid
            name = selected.name + " 副本"
        else:
            expected_uuid = None
            name = Path(source).stem + " 副本"
        dialog = self._destination("复制项目", name=name, kind="choose" if fixed_full else "copy")
        if dialog is not None:
            target, title, config_only = dialog.destination(), dialog.name.text().strip(), dialog.options.currentData()
            self._start_job("复制项目", lambda progress: self.lifecycle.copy_project(
                source, target, config_only=bool(config_only), name=title,
                expected_uuid=expected_uuid, progress=progress
            ), self._open_entry)

    def _update(self):
        entry = self._selection()
        if entry is None:
            return
        source = self._source("选择用于更新的项目副本")
        if not source or not self._confirm(
            "更新项目",
            f"程序将检查外部副本能否接续本机「{entry.name}」的当前保存版本。\n"
            "只有可以安全衔接的后续进度才会同步。副本较旧或两边进度有分歧时，将保留本机数据。继续检查？",
        ):
            return
        self._start_job("检查并更新项目", lambda progress: self.lifecycle.update_project(
            entry.path, source, expected_uuid=entry.project_uuid, progress=progress
        ), lambda result: self._update_finished(result, source))

    def _update_finished(self, result, source):
        messages = {
            "updated": "项目已更新到外部副本的保存版本。",
            "same": "本机与外部副本已经是同一保存版本。",
            "older": "外部副本比本机旧，本机已保留。",
            "different_project": "外部副本属于另一个项目。可使用「导入项目」。",
            "diverged": "两份副本都含有各自的改动，或找不到可验证的共同保存版本。已保留双方。",
        }
        self.statusBar().showMessage(messages[result.status], 10000)
        if result.status == "diverged":
            if self._confirm("项目更新需要人工确认", messages["diverged"] + "\n是否将外部副本另存为独立项目？"):
                self._copy(source, fixed_full=True)
        else:
            self.refresh_manager()

    def _delete(self):
        entry = self._selection()
        if entry is None:
            return
        if not self._confirm(
            "移入 Windows 回收站",
            f"将「{entry.name}」的整个项目文件夹移入 Windows 回收站？\n{entry.path}\n\n"
            "其中的 project.db、SPE、处理结果、图像、Excel 和配置会一并移动，可从回收站恢复。",
            warning=True, confirm_text="移入 Windows 回收站", danger=True,
        ):
            return
        def recycled(warning):
            self.refresh_manager()
            if warning:
                QMessageBox.warning(self, "项目已移入回收站", warning)
            else:
                self.statusBar().showMessage("项目已移入回收站。", 5000)

        self._start_job("移入回收站", lambda _: self.lifecycle.delete_project(
            entry.path, expected_uuid=entry.project_uuid
        ), recycled)

    def _forget(self):
        entry = self._selection()
        if entry is not None:
            try:
                self.catalog.forget(entry.path)
                self.refresh_manager()
            except (OSError, ValueError, ProjectError) as exc:
                self._error("移除最近记录", exc)

    def _show_info(self):
        if self.info is None:
            self.info = QWidget()
            column = QVBoxLayout(self.info)
            back = QPushButton("返回首页")
            back.clicked.connect(lambda: self.shell.setCurrentWidget(self.manager))
            add_left_aligned_action_row(column, [back])
            info = ProgramInfoTab(project_mode=True)
            column.addWidget(info, 1)
            theme.apply_page(self.info, include_groups=True)
            self.shell.addWidget(self.info)
        self.shell.setCurrentWidget(self.info)

    def _start_data_job(self, title, action, finished):
        if title in {"准备项目谱","准备所选项目光谱","校验 Excel 工作簿"}:
            if self.job is not None or pending_analysis_tasks():
                self.statusBar().showMessage("请等待当前项目或分析操作结束。",6000);return
            from gui.spectrum_analysis.analysis_worker import start_analysis_task
            packet=[]
            def complete():
                if packet:
                    try: finished(packet[0])
                    except Exception as exc:self._report_job_error(title,exc,traceback.format_exc())
            start_analysis_task(self, lambda progress: action(lambda message: progress(0,0,message)),
                                on_result=packet.append, on_finished=complete,
                                on_error=lambda message: self._error(title,message),task_title=title)
            return
        if has_running_analysis_tasks() or self._hardware_busy():
            self.statusBar().showMessage("请先等待光谱分析或设备操作结束。", 6000)
            return
        self._start_job(title, action, finished)

    def _start_job(self, title, action, finished):
        if self.job is not None:
            return
        self.job_title = title
        self.job_message = ""
        self.job_finished = finished
        self.job = ProjectJob(action, self)
        self.job.progress_message.connect(self._show_progress)
        self.job.finished.connect(self._job_done)
        self.shell.setEnabled(False)
        self.statusBar().clearMessage()
        self._refresh_task_status()
        self.job.start()

    def _show_progress(self, message):
        self.job_message = message
        self._refresh_task_status()

    def _refresh_task_status(self):
        current, total, message = 0, 0, ""
        if self.job is not None:
            title, message = self.job_title, self.job_message
        elif self._hardware_busy():
            title, current, total, message = self.workspace.hardware_feedback()
        elif workers := pending_analysis_tasks():
            worker = workers[0]
            title = worker.task_label
            current, total, message = worker.feedback
            if len(workers) > 1:
                title += f"（{len(workers)} 项任务）"
        else:
            self.task_status.clear()
            self.task_status.setToolTip("")
            self.progress.hide()
            return
        caption = f"{title} · {message or '进行中'}"
        if self._hardware_busy() and (workers := pending_analysis_tasks()):
            worker=workers[0]
            count,limit,note=worker.feedback
            caption += f"   |   离线：{worker.task_label} · {note or '进行中'}" + (f" {count}/{limit}" if limit else "")
        self.task_status.setText(caption)
        self.task_status.setToolTip(caption)
        self.progress.setRange(0, max(0, total))
        self.progress.setTextVisible(total > 0)
        if total > 0:
            self.progress.setValue(max(0, min(current, total)))
        self.progress.show()

    def _job_done(self):
        job, callback, title = self.job, self.job_finished, self.job_title
        self.job, self.job_finished = None, None
        self.shell.setEnabled(True)
        self._refresh_task_status()
        self.statusBar().clearMessage()
        job.deleteLater()
        if job.error is not None:
            if title == "保存项目" and self.workspace is not None:
                self.workspace.saved.setText("快照保存失败")
            if self._exit_state == "releasing":
                self._exit_state = "idle"
            self._report_job_error(title, job.error, job.details)
            return
        try:
            callback(job.value)
        except Exception as exc:
            self._report_job_error(title, exc, traceback.format_exc())

    def _report_job_error(self, title, error, details):
        from application.project_devices import ReleaseIncomplete
        if title == "释放设备资源" and isinstance(error, ReleaseIncomplete):
            self._release_warning(error)
            return
        if self.workspace is not None:
            if title == "释放设备资源" and self.workspace.home_hardware is not None:
                self.workspace.home_hardware.show_incomplete_release(self.device_runtime)
            try:
                self.workspace.data.record_operation_error(title, f"{title}未完成 · {error}", details)
            except (OSError, sqlite3.Error, ValueError, ProjectError) as log_error:
                details += f"\n写入项目日志失败：{log_error}"
        self._error(title, error, details)

    def _confirm(self, title, message, *, warning=False, confirm_text="确认", cancel_text="取消", danger=False):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        yes = box.addButton(confirm_text, QMessageBox.ButtonRole.YesRole)
        if danger:
            theme.style_button(yes, "danger")
        cancel = box.addButton(cancel_text, QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is yes

    def _error(self, title, error, details=""):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"{title}未完成")
        box.setInformativeText(
            f"{error}\n\n请检查当前项目、文件或设备的状态后重试。"
        )
        if details:
            box.setDetailedText(details)
        box.exec()

    def _queue_final_close(self):
        self._exit_state = "authorized"
        QTimer.singleShot(0, self._close_if_authorized)

    def _close_if_authorized(self):
        if self._exit_state == "authorized":
            self.close()

    def _exit_blocker(self):
        note = getattr(self.device_runtime, "pending_project_message", "")
        if isinstance(note, str) and note:
            return note
        if self.job is not None:
            return f"后台任务：{self.job_title}。请等待任务完成。"
        if workers := pending_analysis_tasks():
            return "分析或数据任务：" + "、".join(worker.task_label for worker in workers) + "。请等待任务完成。"
        if self._hardware_busy():
            if self.workspace.home_hardware.is_connecting:
                return "设备连接正在进行。请等待连接完成。"
            title, *_ = self.workspace.hardware_feedback()
            return f"设备任务：{title}。请先按 STOP 停止采集，或等待设备操作结束。"
        fault = getattr(getattr(self.device_runtime,"elliptec",None),"fault","")
        stage=getattr(getattr(self.device_runtime,"esp301",None),"uncertain","")
        if stage:return stage+"；请在硬件页核查后恢复。"
        if fault:
            return "ELL14K 状态未确认，请检查供电及连接，在硬件页重试断开或释放探测串口。"
        if self.device_runtime is not None and self.device_runtime.busy:
            return "采谱或波片运动正在进行。请先按 STOP 停止采集，或等待运动结束。"
        return ""

    def closeEvent(self, event: QCloseEvent):
        event.ignore()
        state = self._exit_state
        if state not in {"idle", "authorized"}:
            return
        self._exit_state = "confirming"
        uncertain = False
        try:
            try:
                blocker = self._exit_blocker()
            except Exception:
                blocker = "无法核验当前设备或任务状态，请检查后再试。"
            if blocker:
                ExitDialog(self, blocked=blocker).exec()
                return
            if state == "idle":
                self._exit_only_token = None
                runtime = self.device_runtime
                if runtime is None:
                    lightfield, kinesis = False, False
                else:
                    lightfield = device_status(lambda: runtime._device_active("lightfield"))
                    kinesis = device_status(lambda: runtime._device_active("kinesis"))
                    if uncertain:
                        lightfield = kinesis = None
                esp301=(device_status(lambda: runtime._device_active("esp301")) if runtime and getattr(runtime,"esp301",None) else False)
                elliptec = (device_status(lambda: runtime._device_active("elliptec")) if runtime and getattr(runtime,"elliptec",None) else False)
                from hardware.lightfield_service import pending_release_details
                release_details = pending_release_details(getattr(runtime, "lightfield", None))
                exit_options = {"lightfield_release_pending": True} if release_details else {}
                if esp301 is not False:exit_options["esp301"]=esp301
                if ExitDialog(self, lightfield, kinesis, elliptec=elliptec, **exit_options).exec() != QDialog.DialogCode.Accepted:
                    return
                if runtime is not None and (lightfield is not False or kinesis is not False or elliptec is not False or esp301 is not False):
                    self._release_for_exit()
                    return

            token = getattr(self, "_exit_only_token", None) if state == "authorized" else None
            if token is not None:
                runtime, workspace, record = token
                if runtime is not self.device_runtime or workspace is not self.workspace or not self._exit_only_ready(record):
                    self._exit_only_token = None
                    self._error("退出程序", "设备或项目状态未能重新确认，已取消退出。")
                    return
            self._exit_state = "closing"
            if self._close_workspace(after=self._queue_final_close):
                if self.device_runtime is not None:
                    if token is not None:
                        # Only the owning service thread retires local references; never call the dead SDK.
                        self.device_runtime.lightfield.retire_exited_session(record)
                        self._exit_only_token = None
                    self.device_runtime.shutdown()
                    self.device_runtime = None
                event.accept()
        except Exception as exc:
            self._error("退出程序", exc)
        finally:
            if self._exit_state != "releasing":
                self._exit_state = "idle"
