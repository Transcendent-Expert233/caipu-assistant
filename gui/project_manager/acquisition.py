"""Project adapters for the existing acquisition forms and their file results."""

from pathlib import Path
import stat

import numpy as np

from PySide6.QtCore import QSignalBlocker, QUrl, Signal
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
from processing.spe_reader import SpeReadError, SpeReader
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
        return self.data.spectra.next_round(row["experiment_type_id"], start, refresh=refresh)

    def prepare(self, folder, request, mode):
        metadata = request.get("metadata", request.get("metadata_base"))
        required = self.next_round(folder, 1, refresh=True)
        if int(metadata["round_number"]) < required:
            raise ProjectError(f"该轮号已有采集历史。当前可用起始轮号为 {required:02d}。")
        return prepare_capture(self.data, self.setup, folder, request, mode)

    def launch_failed(self, plan, exc):
        if plan is not None:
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


class RecentSpectrumCombo(NoWheelComboBox):
    opening = Signal()

    def showPopup(self):
        self.opening.emit()
        super().showPopup()


class CaptureRecords(QWidget):
    def __init__(self, binding, mode):
        super().__init__()
        self.binding = binding
        self.mode = mode
        self.rows = []
        layout = QVBoxLayout(self)
        self.canvas = None
        self.preview_record = None
        self.selection_notice = ""
        state = binding.data.load_draft("acquisition", f"{mode}_preview") or {}
        self.selected_id = state.get("spectrum_id")
        self.follow_latest = state.get("follow_latest", True)
        self.x_limits = state.get("x_limits", {})
        self.y_limits = state.get("y_limits")
        self.preview_group = QGroupBox("光谱预览")
        self.preview_layout = QVBoxLayout(self.preview_group)
        layout.addWidget(self.preview_group)
        self._create_preview(state)
        self.result_group = QGroupBox("采集文件与结果")
        results = QVBoxLayout(self.result_group)
        layout.addWidget(self.result_group)
        self.has_angles = mode == "waveplate"
        columns = ("轮号", *(("目标角度",) if self.has_angles else ()), "文件", "状态", "完成时间")
        self.files = table(columns)
        self.files.setMinimumHeight(153)
        for index, width in enumerate((63, *((100,) if self.has_angles else ()), 310, 135, 151)):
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
            state = row["status"]
            set_row(self.files, index, (f"{row['round_number']:02d}", *angles, name, ATTEMPT_LABELS[state], finished))
            status = self.files.item(index, 3 if self.has_angles else 2)
            status.setIcon(theme.status_icon({"needs_review": "attention"}.get(state, state)))
            status.setToolTip(row["detail"] or ATTEMPT_LABELS[state])

    def update_record(self, result):
        self.reload()
        self.refresh_preview(result if "wavelength_nm" in result else None)

    def preview_state(self):
        return {
            "spectrum_id": self.selected_id,
            "follow_latest": self.follow_latest,
            "unit": self.axis_combo.currentData(),
            "high_left": self.high_left.isChecked(),
            "auto_x": self.auto_x.isChecked(),
            "auto_y": self.auto_y.isChecked(),
            "x_limits": self.x_limits,
            "y_limits": self.y_limits,
        }

    def refresh_preview(self, captured=None):
        spectra = self.binding.data.spectra
        from infrastructure.project.preview_cache import recent_previews

        cached = {item["spectrum_id"]: item for item in recent_previews(self.binding.root, self.mode)}
        candidates = {}
        for row in spectra.records.preview_candidates(self.mode):
            if len(candidates) >= 40:
                break
            identifier = row["spectrum_id"]
            try:
                path = managed_path(self.binding.data.context.root, row["spectrum_path"])
                info = file_info(path)
                if not stat.S_ISREG(info.st_mode) or info.st_size != row["file_size"]:
                    continue
            except (OSError, ProjectError):
                continue
            candidates.setdefault(identifier, (path, row["target_angle_deg"]))
            if len(candidates) >= 40:
                break

        for key, item in cached.items():
            candidates.setdefault(key, (Path(item["actual_file"]), item["target_angle_deg"]))
        if captured is not None and captured.get("spectrum_id") in candidates:
            key = captured["spectrum_id"]
            candidates = {key: candidates[key], **candidates}
        candidates = dict(list(candidates.items())[:40])
        wanted = next(iter(candidates), None) if self.follow_latest else self.selected_id
        previous = self.selected_id
        record = None
        order = dict.fromkeys([wanted, *candidates])
        for identifier in order:
            if identifier not in candidates:
                continue
            path, _ = candidates[identifier]
            if captured is not None and captured.get("spectrum_id") == identifier:
                record = captured
            elif self.preview_record is not None and previous == identifier and captured is not None:
                record = self.preview_record
            elif identifier in cached:
                record = cached[identifier]
            else:
                try:
                    item, = spectra.analysis_inputs([identifier], refresh=False)
                    spectra._verify(item.path, spectra.records.spectrum(identifier))
                    raw = SpeReader().read(item.path)
                    record = {"actual_file": path.name, "wavelength_nm": raw.wavelength_nm,
                              "nir_wavelength_nm": item.metadata.get("nir_wavelength_nm"),
                              "intensity": raw.frames.mean(axis=0)}
                except (OSError, ValueError, ProjectError, SpeReadError):
                    candidates.pop(identifier)
                    continue
            self.selected_id = identifier
            break
        if record is None:
            self.selected_id = None
        self.preview_record = record
        self.selection_notice = (
            "原选中的光谱已不可用或已超出最近 40 张，已切换到最近可用光谱。"
            if not self.follow_latest and wanted and wanted != self.selected_id and record is not None
            else ""
        )
        with QSignalBlocker(self.recent_combo):
            self.recent_combo.clear()
            for identifier, (path, angle) in candidates.items():
                description = path.name if angle is None else f"{path.name} · {angle:g}°"
                self.recent_combo.addItem(description, identifier)
            self.recent_combo.setCurrentIndex(self.recent_combo.findData(self.selected_id)
                                              if self.selected_id is not None else -1)
        self.recent_combo.setEnabled(bool(candidates))
        self.latest.setEnabled(bool(candidates) and not self.follow_latest)
        self._draw_preview()

    def _select_recent(self, *_):
        identifier = self.recent_combo.currentData()
        if identifier is not None:
            self.follow_latest = False
            self.selected_id = identifier
            self.refresh_preview()

    def _return_to_latest(self):
        self.follow_latest = True
        self.refresh_preview()

    def _create_preview(self, state):
        from gui.widgets.plot_canvas import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        self.preview_title = label("")
        self.preview_title.setStyleSheet("font-weight: bold;")
        self.preview_layout.addWidget(self.preview_title)
        self.recent_combo = RecentSpectrumCombo()
        self.recent_combo.setMinimumContentsLength(24)
        self.recent_combo.setSizeAdjustPolicy(self.recent_combo.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recent_combo.opening.connect(self.refresh_preview)
        self.recent_combo.currentIndexChanged.connect(self._select_recent)
        self.latest = QPushButton("返回最新")
        self.latest.clicked.connect(self._return_to_latest)
        add_left_aligned_action_row(self.preview_layout, [QLabel("最近 40 张"), self.recent_combo, self.latest])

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
        if not enabled and self.preview_record is not None and len(self.axes.lines[0].get_xdata()):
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

        record = self.preview_record
        unit = self.axis_combo.currentData()
        wave_number = unit == "ir_wavenumber_cm"
        self.high_left.setEnabled(wave_number)
        self.axes.clear()
        notice = self.selection_notice
        if record is None:
            self.preview_title.setText("帧平均预览（未扣除宇宙射线、未时间归一化）")
            notice = "暂无可预览的采集光谱。"
        else:
            filename = Path(record["actual_file"]).name
            self.preview_title.setText(f"{filename} 帧平均预览（未扣除宇宙射线、未时间归一化）")
            axis, intensity = record["wavelength_nm"], record["intensity"]
            if wave_number:
                try:
                    nir = float(record.get("nir_wavelength_nm"))
                    if not np.isfinite(nir) or not np.all(np.isfinite(axis)):
                        raise ValueError
                    axis = sfg_wavelength_to_ir_wavenumber(axis, nir)
                except (TypeError, ValueError):
                    notice = "波长标定或 NIR Laser Line 无效，可切换至 SFG 波长预览。"
                    axis, intensity = [], []
            self.axes.plot(axis, intensity, color="#2878b9")
            if len(axis):
                limits = self.x_limits.get(unit)
                if not self.auto_x.isChecked():
                    if limits is None:
                        limits = list(self.axes.get_xlim())
                        self.x_limits[unit] = limits
                    self.axes.set_xlim(limits)
                    if np.max(axis) < limits[0] or np.min(axis) > limits[1]:
                        notice = "当前光谱在固定横坐标范围之外。"
                if not self.auto_y.isChecked():
                    if self.y_limits is None:
                        self.y_limits = list(self.axes.get_ylim())
                    self.axes.set_ylim(self.y_limits)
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
                field.setEnabled(not check.isChecked() and record is not None)
                field.setText(f"{value:.8g}" if record is not None else "")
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
