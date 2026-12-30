"""Project recycle bin for retained SPE and companion files."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QTableWidgetItem, QVBoxLayout, QWidget

from .widgets import local_time
from gui.widgets import theme
from gui.widgets.action_icons import decorate, icon
from application.project_spectra import RestoreConflict
from gui.widgets.file_operation_errors import file_errors
from infrastructure.project.files import ProjectError


class RecyclePage(QWidget):
    def __init__(self, owner):
        from .data_workspace import button, table

        super().__init__()
        self.owner = owner
        self.rows = []
        layout = QVBoxLayout(self)
        self.state = QLabel()
        layout.addWidget(self.state)
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addStretch()
        illustration = QLabel()
        illustration.setPixmap(icon("recycle_empty").pixmap(112, 112))
        for item in (illustration, QLabel("项目回收站为空"), QLabel("移入项目回收站的光谱、工作簿、结果与绘图方案将在这里显示。")):
            item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(item)
        empty_layout.addStretch()
        layout.addWidget(self.empty, 1)
        self.table = table(("选择", "文件", "类别", "实验类型", "原位置", "移入时间", "来源"))
        self.table.setSelectionMode(self.table.SelectionMode.ExtendedSelection)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        self.buttons = []
        for label, callback in (
            ("全选", lambda: self._set_checks(False)), ("反选", lambda: self._set_checks(True)),
            ("查看详情", self.details), ("恢复所选", self.restore),
            ("移入 Windows 回收站", self.send_to_windows),
        ):
            widget = button(label, callback)
            self.buttons.append(widget)
            actions.addWidget(widget)
        theme.style_button(self.buttons[3], "primary")
        theme.style_button(self.buttons[4], "caution")
        decorate(self.buttons[3], "restore")
        decorate(self.buttons[4], "windows_recycle")
        actions.addStretch()
        layout.addLayout(actions)
        self.table.itemChanged.connect(lambda _: self._update_actions())
        self._update_actions()

    def _update_actions(self):
        present = bool(self.rows)
        selected = len(self.picked()) if present else 0
        self.state.setText(
            f"已勾选 {selected} 项" if selected else
            "请先勾选要操作的记录。" if present else "项目回收站为空"
        )
        self.buttons[4].setToolTip("仅保留副本的原始 SPE 可转入 Windows 回收站。")
        self.empty.setVisible(not present)
        self.state.setVisible(present)
        self.table.setVisible(present)
        for widget, enabled in zip(self.buttons, (present, present, selected == 1, selected > 0, selected > 0 and all(not self.rows[i].get("logical") for i in self.picked()))):
            widget.setVisible(present)
            widget.setEnabled(enabled)

    def reload(self):
        from .data_workspace import set_row

        from application.catalog_recycle import rows as logical_rows
        self.rows = self.owner.data.spectra.recycle_rows()+logical_rows(self.owner.data.catalog)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            set_row(self.table, i, ("", row["display_filename"], row.get("category","原始 SPE"),
                                     row["experiment_name"] if row.get("logical") else f"{row['experiment_number']} · {row['experiment_name']}", row["relative_path"],
                                     local_time(row["removed_at"]), row["source_type"]))
            item = QTableWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, item)
        self.table.blockSignals(False)
        self._update_actions()

    def picked(self):
        return [index for index in range(len(self.rows))
                if self.table.item(index, 0).checkState() == Qt.CheckState.Checked]

    def locate(self, index):
        self.table.blockSignals(True)
        for row in range(len(self.rows)):
            self.table.item(row, 0).setCheckState(
                Qt.CheckState.Checked if row == index else Qt.CheckState.Unchecked
            )
        self.table.blockSignals(False)
        self.table.selectRow(index)
        self.table.scrollToItem(self.table.item(index, 1))
        self._update_actions()

    def _set_checks(self, invert):
        self.table.blockSignals(True)
        for index in range(len(self.rows)):
            item = self.table.item(index, 0)
            checked = invert and item.checkState() == Qt.CheckState.Checked
            item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        self.table.blockSignals(False)
        self._update_actions()

    def details(self):
        picked = self.picked()
        if len(picked) == 1:
            row = self.rows[picked[0]]
            if row.get("logical"):
                QMessageBox.information(self,"逻辑回收详情","\n".join([row["display_filename"],row["experiment_name"],row["relative_path"],row["source_type"],local_time(row["removed_at"])]));return
            info = self.owner.data.spectra.records.spectrum(row["spectrum_id"])
            QMessageBox.information(self, "回收站详情", "\n".join(filter(None, (
                row["display_filename"], row["relative_path"], row["retained_path"],
                local_time(row["removed_at"]), info["sidecar_path"], info["sha256"],
            ))))

    def restore(self):
        if self.owner._structure_blocked(): return
        ids = [self.rows[i]["spectrum_id"] for i in self.picked()]
        if not ids:
            return

        logical={self.rows[i]["spectrum_id"]:self.rows[i]["display_filename"] for i in self.picked() if self.rows[i].get("logical")}
        def restore_batch(keys, rename=False):
            def work(service, progress):
                conflicts, errors = [], []
                for key in keys:
                    if key in logical:
                        from application.catalog_recycle import move
                        try:move(service.data.catalog,key,True)
                        except (ProjectError,OSError,ValueError) as exc:errors.append((logical[key],str(exc)))
                        continue
                    row = service.records.spectrum(key)
                    progress(f"恢复 {row['display_filename']}")
                    try:
                        service.restore(key, rename_on_conflict=rename)
                    except RestoreConflict:
                        conflicts.append((key, row["display_filename"]))
                    except (OSError, ProjectError) as exc:
                        errors.append((row["display_filename"], str(exc)))
                return conflicts, errors

            def finished(result):
                conflicts, errors = result
                if errors:
                    file_errors(self, "部分光谱未恢复", errors)
                if conflicts:
                    box = QMessageBox(self)
                    box.setWindowTitle("恢复位置有同名文件")
                    box.setText(f"{len(conflicts)} 项的原位置被占用。其他已恢复的记录不受影响。")
                    box.setDetailedText("\n".join(name for _, name in conflicts))
                    preserve = box.addButton("保留在回收站", QMessageBox.ButtonRole.RejectRole)
                    retry = box.addButton("自动重命名后恢复", QMessageBox.ButtonRole.ActionRole) if not rename else None
                    box.setDefaultButton(preserve)
                    box.exec()
                    if retry is not None and box.clickedButton() is retry:
                        restore_batch([key for key, _ in conflicts], True)

            self.owner._run("恢复原始光谱", work, finished)

        restore_batch(ids)

    def send_to_windows(self):
        if self.owner._structure_blocked(): return
        picked = self.picked()
        if any(self.rows[i].get("logical") for i in picked):
            QMessageBox.information(self,"不能物理删除","非 SPE 对象只支持项目逻辑回收及恢复。");return
        if not picked:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("移入 Windows 回收站")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"将所选 {len(picked)} 项移入 Windows 回收站。操作后无法在项目回收站内恢复。")
        names = [self.rows[index]["display_filename"] for index in picked]
        box.setInformativeText("\n".join(names[:3]) + ("\n其余文件见详情。" if len(names) > 3 else ""))
        box.setDetailedText("\n".join(names))
        proceed = box.addButton("移入 Windows 回收站", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is proceed:
            self.run_batch(picked, "移入 Windows 回收站",
                           lambda service, key: service.recycle_to_windows(key, retained=True))

    def run_batch(self, indices, title, operation):
        self.owner.run_spectrum_batch(title, [self.rows[i]["spectrum_id"] for i in indices], operation)
