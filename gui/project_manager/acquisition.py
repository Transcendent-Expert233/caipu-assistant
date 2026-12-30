"""Project adapters for the existing acquisition forms and their file results."""

from pathlib import Path
import stat
import sqlite3

import numpy as np

from PySide6.QtCore import QSignalBlocker, QUrl, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QGroupBox,
    QCheckBox, QInputDialog, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from application.project_capture import prepare_capture
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.no_wheel_spinbox import NoWheelComboBox
from gui.widgets.ui_layouts import add_labeled_widget_row, add_left_aligned_action_row
from infrastructure.project.files import ProjectError, file_info, managed_path
from processing.axis_conversion import sfg_wavelength_to_ir_wavenumber
from gui.widgets.preview_legend import PreviewLegend, _PALETTE
from gui.widgets.preview_picker import PreviewPicker
from infrastructure.project import preview_cache
from infrastructure.project.spectrum_files import pending_publications
from utils.acquisition_naming import list_experiment_folders, resolve_experiment_folder, validate_output_path
from .data_workspace import set_row, table
from gui.widgets import theme
from .widgets import label, local_time

ATTEMPT_LABELS = {"running": "采集中", "completed": "已登记", "aborted": "已停止",
                  "failed": "失败", "needs_review": "暂存文件待核查"}


class AcquisitionBinding:
    def __init__(self, data, setup, config):
        self.data = data
        self.setup = setup
        self.config = config

    @property
    def root(self):
        return self.data.context.root / "Experiments"

    def preview_folder(self, number, custom_name):
        folder, warnings = resolve_experiment_folder(self.root, number, custom_name, create=False)
        matching = next((row for row in self.data.spectra.experiments()
                         if (row["number"], row["name"]) == (number, custom_name)), None)
        return (self.data.context.root / matching["folder_relpath"], []) if matching else (folder, warnings)

    def select_folder(self, page, number, custom_name):
        folder, warnings = resolve_experiment_folder(self.root, number, custom_name, create=False)
        rows = self.data.spectra.experiments()
        exact = next((row for row in rows if (row["number"], row["name"]) == (number, custom_name)), None)
        if exact is not None:
            return self.data.spectra.acquisition_folder(exact["experiment_type_id"]), warnings
        existing = self.data.spectra.acquisition_experiment_at(folder)
        if existing:
            return folder, warnings

        known = {self.data.context.root / row["folder_relpath"]: row
                 for row in rows if row["number"] == number}
        alternatives = [path for path in dict.fromkeys([*known, *list_experiment_folders(self.root, number)])
                        if path != folder and path.is_dir()
                        and (path not in known or not known[path]["archived_at"])]
        if alternatives and not folder.is_dir():
            options = [f"新建 {folder.name}", *(f"使用 {path.name}" for path in alternatives)]
            selected, accepted = QInputDialog.getItem(page, "选择实验文件夹", "该编号已有文件夹",
                                                       options, 0, False)
            if not accepted:
                return None, warnings
            if selected != options[0]:
                chosen = alternatives[options.index(selected)-1]
                if chosen in known:
                    row = known[chosen]
                    page.experiment_type_name_edit.setText(row["name"])
                    return self.data.spectra.acquisition_folder(row["experiment_type_id"]), warnings
                page._set_experiment_type_name_from_folder(chosen)
                folder, custom_name = chosen, page.experiment_type_name_edit.text().strip()

        experiment_id, notices = self.data.spectra.add_experiment(
            number, custom_name, accept_shared_number=True, register=folder.is_dir(),
        )
        return self.data.spectra.acquisition_folder(experiment_id), notices

    def next_round(self, folder, start, *, refresh=False):
        row = self.data.spectra.acquisition_experiment_at(folder)
        if row is None:
            # Preview of an experiment that has not been created yet.
            return start
        return self.data.spectra.next_round(row["experiment_type_id"], start, refresh=False)

    def prepare(self, folder, request, mode):
        metadata = request.get("metadata", request.get("metadata_base"))
        required = self.next_round(folder, 1, refresh=False)
        if int(metadata["round_number"]) < required:
            raise ProjectError(f"该轮号已有采集历史。当前可用起始轮号为 {required:02d}。")
        return prepare_capture(self.data, self.setup, folder, request, mode)

    def launch_failed(self, plan, exc):
        if plan is not None:
            if plan.gate:
                plan.gate.release(plan.token)
            self.data.spectra.finish_acquisition(plan.task_id, status="failed", error_summary=str(exc))

    def rename_if_needed(self, page, folder, base, *, occupied=None):
        if occupied is None:
            occupied = self.data.spectra.acquisition_name_occupied(folder, base)
        if not occupied:
            return base
        # This method runs in the GUI thread only. A file collision is checked
        # again by the worker immediately before acquisition and publication.
        index = 2
        while True:
            candidate = f"{base}-repeat{index}"
            if validate_output_path(folder, candidate):
                raise ProjectError("同名文件的追加标记会超出路径长度，请先缩短原名称。")
            if not self.data.spectra.acquisition_name_occupied(folder, candidate):
                break
            index += 1
        if ask_yes_no(page, "采集文件名已占用", f"使用 {candidate}.spe 继续采集？"):
            return candidate
        return None


class CaptureRecords(QWidget):
    def __init__(self, binding, mode):
        super().__init__()
        self.binding = binding
        self.mode = mode
        self.rows = []
        layout = QVBoxLayout(self)
        self.canvas = None
        self.selection_notice = ""
        self.index = {}
        self._records = {}
        self._colors = {}
        self._picker = None
        self._refresh_pending = False
        state = binding.data.load_draft("acquisition", f"{mode}_preview") or {}
        self.follow_latest = bool(state.get("follow_latest", True))
        old = [state.get("spectrum_id")] if not self.follow_latest else []
        ids = state.get("fixed_ids", old)
        self.fixed_ids = list(dict.fromkeys(i for i in ids if isinstance(i,str)))[:10-int(self.follow_latest)] if isinstance(ids,list) else []
        self.x_limits = state.get("x_limits", {})
        self.y_limits = state.get("y_limits")
        self.preview_group = QGroupBox("光谱预览")
        self.preview_layout = QVBoxLayout(self.preview_group)
        layout.addWidget(self.preview_group)
        self._create_preview(state)
        self.result_group = QGroupBox("采集文件与结果")
        results = QVBoxLayout(self.result_group)
        layout.addWidget(self.result_group)
        self.has_angles = mode in {"waveplate","waveplate_ell14"}
        self.has_position=mode=="esp301"
        columns = ("轮号", *(("目标 mm","实际 mm") if self.has_position else ()), *(("目标角度",) if self.has_angles else ()), "文件", "状态", "完成时间")
        self.files = table(columns)
        self.files.setMinimumHeight(153)
        for index, width in enumerate((63, *((95,95) if self.has_position else ()), *((100,) if self.has_angles else ()), 310, 135, 151)):
            self.files.setColumnWidth(index, width)
        results.addWidget(self.files)
        open_button = QPushButton("打开所选文件位置")
        open_button.clicked.connect(self.open_selected)
        add_left_aligned_action_row(results, [open_button])
        theme.apply_page(self, groups=(self.preview_group, self.result_group))
        self.reload()
        self.refresh_preview()

    def reload(self):
        self.rows = self.binding.data.spectra.records.attempts(mode=self.mode)
        self.files.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            angle = row["target_angle_deg"]
            name = row["spectrum_path"] or (
                row["staging_path"] if row["status"] == "needs_review" else row["requested_name"]
            )
            finished = local_time(row["finished_at"]) if row["finished_at"] else ""
            angles = ("" if angle is None else f"{angle:.3f}°",) if self.has_angles else ()
            if self.has_position:angles=tuple("—" if row.get(k) is None else str(row[k]) for k in ("position_target_mm","position_actual_mm"))
            state = row["status"]
            set_row(self.files, index, (f"{row['round_number']:02d}", *angles, name, ATTEMPT_LABELS[state], finished))
            status = self.files.item(index, 4 if self.has_position else 3 if self.has_angles else 2)
            status.setIcon(theme.status_icon({"needs_review": "attention"}.get(state, state)))
            status.setToolTip(row["detail"] or ATTEMPT_LABELS[state])

    def update_record(self, result):
        self.reload()
        if not self._refresh_pending:
            self._refresh_pending = True
            QTimer.singleShot(0, self, self.refresh_preview)

    def preview_state(self):
        return {
            "fixed_ids": list(self.fixed_ids),
            "follow_latest": self.follow_latest,
            "unit": self.axis_combo.currentData(),
            "high_left": self.high_left.isChecked(),
            "auto_x": self.auto_x.isChecked(),
            "auto_y": self.auto_y.isChecked(),
            "x_limits": self.x_limits,
            "y_limits": self.y_limits,
        }

    def refresh_preview(self):
        self._refresh_pending = False
        root = self.binding.data.context.root
        try:
            rows, invalid = preview_cache.preview_index(root, self.mode)
            verified = {}
            for row in self.binding.data.spectra.records.preview_candidates(
                    self.mode, [entry["spectrum_id"] for entry in rows]):
                # Only check file identity/status metadata; never open a formal SPE here.
                try:
                    info = file_info(managed_path(root, row["spectrum_path"]))
                    if (stat.S_ISREG(info.st_mode) and info.st_size == row["file_size"]
                            and row["spectrum_path"].casefold() not in pending_publications(root)):
                        verified[row["spectrum_id"]] = Path(row["spectrum_path"]).name
                except (OSError, ProjectError):
                    continue
            self.index = {entry["spectrum_id"]: {**entry, "actual_file":verified[entry["spectrum_id"]]}
                          for entry in rows if entry["spectrum_id"] in verified}
        except (ProjectError, OSError, ValueError, sqlite3.Error) as exc:
            self.index = {}
            self.selection_notice = f"预览缓存暂不可用：{exc}"
            self._records.clear()
            self._draw_preview()
            return
        previous = len(self.fixed_ids)
        self.fixed_ids = [i for i in self.fixed_ids if i in self.index]
        lost = previous-len(self.fixed_ids)
        self.selection_notice = (f"{lost} 条所选光谱已超出最近 40 张或不可用，已移除。" if lost else
                                 "已跳过不可读取的缓存。" if invalid else "")
        self._sync_records()

    def describe(self, key):
        if key is None:
            latest = next(iter(self.index.values()), None)
            return f"最新光谱（{latest['actual_file'] if latest else '待采集'}）"
        return self.index[key]["actual_file"]

    def _sync_records(self):
        # Index is metadata-only; retained arrays must always belong to active choices.
        while True:
            latest = next(iter(self.index), None) if self.follow_latest else None
            ids = list(dict.fromkeys(([latest] if latest else []) + self.fixed_ids))
            keep = {}
            bad = []
            for key in ids:
                entry = self.index.get(key)
                if entry is None:continue
                generation = entry["cache_path"], entry["cache_signature"]
                cached = self._records.get(key)
                if cached is None or cached[0] != generation:
                    try:
                        cached = generation, preview_cache.load_indexed(entry)
                    except preview_cache._INVALID:
                        bad.append(key);continue
                keep[key] = cached
            self._records = keep
            if not bad:break
            for key in bad:self.index.pop(key,None)
            self.fixed_ids = [i for i in self.fixed_ids if i not in bad]
            self.selection_notice = "部分预览已不可用，已从列表移除。"
        self._colors = {i:c for i,c in self._colors.items() if i in self.fixed_ids}
        for i in self.fixed_ids:
            if i not in self._colors:
                self._colors[i] = next(c for c in _PALETTE[1:] if c not in self._colors.values())
        self._draw_preview()

    def set_checked(self,key,checked):
        if key is not None and key not in self.index:return
        total = len(self.fixed_ids) + int(self.follow_latest)
        if key is None:
            if checked and not self.follow_latest and total>=10:return
            self.follow_latest=checked
        elif checked and key not in self.fixed_ids:
            if total>=10:return
            self.fixed_ids.append(key)
        elif not checked and key in self.fixed_ids:
            self.fixed_ids.remove(key)
        self.selection_notice=""
        self._sync_records()

    def open_selector(self):
        self.refresh_preview()
        if self._picker is not None:
            self._picker.raise_();self._picker.activateWindow();return
        dialog=PreviewPicker(self)
        self._picker=dialog
        def closed(*_):
            if self._picker is dialog:self._picker=None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()

    def _return_to_latest(self):
        self.follow_latest = True
        self.fixed_ids.clear()
        self.refresh_preview()

    def _create_preview(self, state):
        from gui.widgets.plot_canvas import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        self.preview_title = label("")
        self.preview_title.setStyleSheet("font-weight: bold;")
        self.preview_layout.addWidget(self.preview_title)
        self.select_button = QPushButton("选择光谱…")
        self.select_button.clicked.connect(self.open_selector)
        self.count_label = QLabel()
        self.latest = QPushButton("仅显示最新光谱")
        self.latest.clicked.connect(self._return_to_latest)
        add_left_aligned_action_row(self.preview_layout, [QLabel("预览光谱"), self.select_button, self.count_label, self.latest])

        self.axis_combo = NoWheelComboBox()
        self.axis_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.axis_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.axis_combo.setCurrentIndex(max(0, self.axis_combo.findData(state.get("unit"))))
        self.high_left = QCheckBox("高波数在左侧")
        self.high_left.setChecked(state.get("high_left", False))
        add_left_aligned_action_row(self.preview_layout, [QLabel("预览横坐标"), self.axis_combo, self.high_left])
        self.auto_x, self.x_fields = self._range_row("横轴范围", state.get("auto_x", False), "x")
        self.auto_y, self.y_fields = self._range_row("纵轴范围", state.get("auto_y", True), "y")
        restore = QPushButton("恢复默认范围")
        restore.clicked.connect(self._reset_ranges)
        add_left_aligned_action_row(self.preview_layout, [restore])

        self.preview_notice = label("")
        self.preview_layout.addWidget(self.preview_notice)
        figure = Figure(figsize=(6, 2.7), layout="tight")
        figure.get_layout_engine().set(pad=0.65)
        self.axes = figure.add_subplot()
        self.canvas = FigureCanvasQTAgg(figure)
        self.canvas.setMinimumSize(360, 220)
        self.preview_layout.addWidget(self.canvas)
        self.legend = PreviewLegend()
        self.preview_layout.addWidget(self.legend)
        self.axis_combo.currentIndexChanged.connect(self._draw_preview)
        self.high_left.toggled.connect(self._draw_preview)

    def _range_row(self, caption, automatic, coordinate):
        check = QCheckBox("随数据变化")
        check.setChecked(automatic)
        check.toggled.connect(lambda enabled: self._set_automatic_range(coordinate, enabled))
        fields = QLineEdit(), QLineEdit()
        for field, hint in zip(fields, ("下限", "上限")):
            field.setPlaceholderText(hint)
            field.setFixedWidth(95)
            field.editingFinished.connect(lambda direction=coordinate, pair=fields:
                                          self._apply_range(direction, pair))
        add_left_aligned_action_row(self.preview_layout, [QLabel(caption), fields[0], QLabel("至"), fields[1], check])
        return check, fields

    def _set_automatic_range(self, coordinate, enabled):
        if not enabled and bool(self.axes.lines):
            if coordinate == "x":
                self.x_limits[self.axis_combo.currentData()] = sorted(self.axes.get_xlim())
            else:
                self.y_limits = list(self.axes.get_ylim())
        self._draw_preview()

    def _apply_range(self, coordinate, fields):
        try:
            limits = [float(field.text()) for field in fields]
            if not np.all(np.isfinite(limits)) or limits[0] >= limits[1]:
                raise ValueError
        except ValueError:
            self.preview_notice.setText("请输入有效的坐标范围，下限须小于上限。")
            self.preview_notice.show()
            return
        if coordinate == "x":
            self.x_limits[self.axis_combo.currentData()] = limits
        else:
            self.y_limits = limits
        self._draw_preview()

    def _reset_ranges(self):
        self.x_limits.clear()
        self.y_limits = None
        with QSignalBlocker(self.auto_x), QSignalBlocker(self.auto_y):
            self.auto_x.setChecked(False)
            self.auto_y.setChecked(True)
        self._draw_preview()

    def _draw_preview(self):
        from matplotlib.ticker import MultipleLocator

        unit = self.axis_combo.currentData()
        wave_number = unit == "ir_wavenumber_cm"
        self.high_left.setEnabled(wave_number)
        self.axes.clear()
        self.count_label.setText(f"已选择 {int(self.follow_latest)+len(self.fixed_ids)}/10 项")
        if self._picker is not None:self._picker.sync()
        self.latest.setEnabled(bool(self.fixed_ids or not self.follow_latest))
        self.preview_title.setText("帧平均预览（未扣除宇宙射线、未时间归一化）")
        notices = [self.selection_notice] if self.selection_notice else []
        latest = next(iter(self.index),None) if self.follow_latest else None
        entries, invalid, outside = [],0,0
        limits=self.x_limits.get(unit)
        for key,(_,record) in self._records.items():
            x,y=record["wavelength_nm"],record["intensity"]
            good=np.isfinite(x)&np.isfinite(y)
            if wave_number:
                if np.any(x[good]<=0):
                    invalid+=1;continue
                try:
                    nir=float(record.get("nir_wavelength_nm"))
                    if not np.isfinite(nir):raise ValueError
                    x=sfg_wavelength_to_ir_wavenumber(x[good],nir);y=y[good]
                    good=np.isfinite(x)&np.isfinite(y)
                except (TypeError,ValueError,OverflowError):
                    invalid+=1;continue
            if not np.any(good):
                invalid+=1;continue
            name=self.describe(key)
            color=_PALETTE[0] if latest==key else self._colors[key]
            if key==latest:name=("最新 · 已固定｜" if key in self.fixed_ids else "最新｜")+name
            self.axes.plot(x[good],y[good],color=color,label=name)
            entries.append((name,color))
            if limits and not self.auto_x.isChecked() and (x[good].max()<limits[0] or x[good].min()>limits[1]):outside+=1
        self.legend.set_entries(entries)
        if entries:
            if not self.auto_x.isChecked():
                if limits is None:self.x_limits[unit]=limits=sorted(self.axes.get_xlim())
                self.axes.set_xlim(limits)
            if not self.auto_y.isChecked():
                if self.y_limits is None:self.y_limits=list(self.axes.get_ylim())
                self.axes.set_ylim(self.y_limits)
        elif not invalid:
            notices.append("暂无本模式的有效缓存。" if not self.index else "尚未选择预览光谱。")
        if invalid:notices.append(f"{invalid} 条光谱在当前坐标无有效数据。"+("可切换至 SFG 波长查看。" if wave_number else ""))
        if outside:notices.append(f"{outside} 条光谱在固定横坐标范围外。")
        notice=" ".join(notices)
        self.axes.set_xlabel(r"IR wavenumber (cm$^{-1}$)" if wave_number else "SFG wavelength (nm)")
        self.axes.set_ylabel("Mean intensity (counts)")
        self.axes.set_axisbelow(True)
        self.axes.grid(True, which="major", axis="both", color="#c9d4df", linewidth=0.65)
        x_limits = self.axes.get_xlim()
        if wave_number and max(x_limits) - min(x_limits) <= 5000:
            self.axes.xaxis.set_major_locator(MultipleLocator(50))
        if wave_number and self.high_left.isChecked():
            self.axes.invert_xaxis()
        for fields, check, limits in (
            (self.x_fields, self.auto_x, sorted(self.axes.get_xlim())),
            (self.y_fields, self.auto_y, self.axes.get_ylim()),
        ):
            for field, value in zip(fields, limits):
                field.setEnabled(not check.isChecked() and bool(entries))
                field.setText(f"{value:.8g}" if entries else "")
        self.preview_notice.setText(notice)
        self.preview_notice.setVisible(bool(notice))
        self.canvas.draw_idle()

    def open_selected(self):
        selection = self.files.currentRow()
        if selection not in range(len(self.rows)):
            return
        row = self.rows[selection]
        relative = row["spectrum_path"] or row["staging_path"]
        path = managed_path(self.binding.data.context.root, relative)
        folder = path if path.is_dir() else path.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
