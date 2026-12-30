"""Project source picker, professional history, drafts and shared export controls."""

from dataclasses import asdict, is_dataclass
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from pprint import pformat

from PySide6.QtCore import Qt, QUrl, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPlainTextEdit,
    QPushButton, QRadioButton, QButtonGroup, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.project_analysis import KINDS, PayloadCodec
from application.project_exports import export_parent, export_professional
from application.project_processing import STAGES, dumps, loads
from application.project_service import ProjectService
from gui.project_manager.widgets import local_time
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks, start_analysis_task
from gui.widgets.action_icons import decorate, reveal_action
from gui.widgets.history_graph import HistoryPanel
from gui.widgets.message_boxes import ask_yes_no
from gui.widgets.button_styles import style_auxiliary_action_button, style_primary_action_button, style_workflow_export_button, style_workflow_end_button
from gui.widgets.file_dialogs import get_existing_directory
from infrastructure.project.files import ProjectError

STATUS = {"completed": "已完成", "partial": "部分完成", "nonconverged": "优化器未收敛"}


def _service_call(root, method, args, kwargs, progress=None):
    with ProjectService.open_active(root) as data:
        return getattr(data.analysis, method)(*args, **kwargs, progress=progress)


def _graph_detail(root, version, section, progress=None):
    with ProjectService.open_active(root) as data:
        if section == "parameters":
            result = data.analysis.snapshot(version)
        elif section == "sources":
            lines = []
            for source in data.analysis.inputs(version):
                key = source["processing"] or source["professional"] or source["workbook"]
                try:
                    row = data.catalog.object(key)
                    title = " · ".join(filter(None, (row["title"], row["experiment"], row["path"])))
                except ProjectError:
                    title = "来源信息不完整"
                role = {"initial_model": "历史初始模型", "chi2_channel": "χ² 通道",
                        "peak": "寻峰结果", "reference": "参考数据", "spectrum": "输入光谱",
                        "plus_45": "+45°", "minus_45": "−45°", "ellipse": "椭圆结果",
                        "derived_from": "历史结果引用"}.get(source["role"], source["role"])
                lines.append(f"{role} · {title} · {key}\n{pformat(source['locator'], width=75)}")
            return "\n\n".join(lines) or "来源信息不完整"
        else:
            payload = data.analysis.load(version)
            if section == "fit":
                fit = payload["result"]
                result = {"全局 RMSE": fit.global_rmse, "全局 R²": fit.global_r2,
                          "终止原因": fit.termination_reason, "通道残差": fit.channel_results,
                          "振子参数": fit.oscillator_results}
            elif section == "qwp":
                result = [(item.peak_label, item.chirality_index, item.judgement) for item in payload["results"]]
            else:
                result = [(item.peak_label, item.long_axis_angle_deg, item.axis_ratio_b_over_a, item.r_squared)
                          for item in payload["results"]]
        return f"版本 {version}\n\n{pformat(result, width=90)}"


def _processing_inputs(root, kind, selections, progress=None):
    with ProjectService.open_active(root) as data:
        records = []
        for index, (version, rows) in enumerate(selections.items()):
            if progress:
                progress(index, len(selections), "读取项目结果……")
            if version.startswith("workbook:"):
                book = data.analysis.workbook_records(version.removeprefix("workbook:"), kind)
                records.extend(book if rows is None else [book[index] for index in rows])
            elif kind == "peak":
                records.extend(data.analysis.processing_peaks(version, rows))
            elif kind == "spectra":
                records.append(data.analysis.processing_spectrum(version))
            else:
                channels = data.analysis.chi2_channels(version)
                records.extend(channels if rows is None else [channels[index] for index in rows])
        return records


def _read_history(root, version, progress=None):
    with ProjectService.open_active(root) as data:
        service = data.analysis
        row = service.result(version)
        return (dict(row), service.snapshot(version), service.load(version), service.inputs(version))


def _descendants(item):
    children = item.childCount()
    if not children:
        yield item
    else:
        for index in range(children):
            yield from _descendants(item.child(index))


def _insert_near(button, new_buttons):
    def find(layout):
        if layout.indexOf(button) >= 0:
            return layout
        for index in range(layout.count()):
            nested = layout.itemAt(index).layout()
            if nested is not None:
                result = find(nested)
                if result is not None:
                    return result
        return None

    row = find(button.parentWidget().layout())
    if row is None:
        raise RuntimeError("找不到项目分析操作行。")
    index = row.indexOf(button)
    for offset, new in enumerate(new_buttons, 1):
        row.insertWidget(index + offset, new)


def select_ellipse_plot_kind(parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("选择要转入自由绘图的图形")
    column = QVBoxLayout(dialog)
    options = QButtonGroup(dialog)
    values = ("curve", "polar", "ellipse")
    for index, text in enumerate((
        "角度-强度实验数据与拟合曲线（直角坐标）",
        "角度-强度实验数据与拟合曲线（极坐标）",
        "理论偏振椭圆（直角坐标）",
    )):
        option = QRadioButton(text, dialog)
        options.addButton(option, index)
        column.addWidget(option)
    options.button(0).setChecked(True)
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    column.addWidget(actions)
    return values[options.checkedId()] if dialog.exec() == QDialog.DialogCode.Accepted else None


class AnalysisBinding:
    def __init__(self, page, data, kinds, other_busy):
        self.page = page
        self.data = data
        self.root = data.context.root
        self.kinds = kinds
        self.other_busy = other_busy
        self.versions = {}
        self.initial_version = None
        self.actions = []
        self.saved_state = {}
        self.active_version = None
        self.graph_panels = {}
        self.output_settings = {}
        self.result_status = {}
        self.result_controls = {}
        self.view_only = set()
        self.workflow_errors={}
        self._draft_timer=QTimer(page);self._draft_timer.setSingleShot(True);self._draft_timer.setInterval(450)
        self._draft_timer.timeout.connect(self._checkpoint)
        self._restoring=False;self._recovery_error=False;self._checkpoint_state=None;self._closed=False

    def changed(self,*_):
        if not self._closed and not self._restoring and not self._recovery_error:self._draft_timer.start()

    def detach(self):
        """Cancel deferred writes before ProjectData closes, not at deleteLater()."""
        self._closed=True;self._draft_timer.stop()
        for panel in self.graph_panels.values():panel.detach()

    def resume_after_failed_detach(self):
        self._closed=False
        for panel in self.graph_panels.values():panel._detached=False
        self.changed()

    def _checkpoint(self):
        if self._closed or self._restoring or self._recovery_error:return
        try:
            options={"prepare":False} if self.kinds[0]=="chi2" else {}
            draft=self.page.capture_analysis_draft(**options)
            codec=PayloadCodec(self.root);encoded=codec.encode(draft)
            if codec.arrays:return
            fingerprint=dumps(encoded)
            if fingerprint!=self._checkpoint_state:
                base=self.data.load_draft("professional",self.kinds[0])
                self.data.save_draft("professional_recovery",self.kinds[0],{"base":self._draft_digest(base),"draft":json.loads(fingerprint)})
                self._checkpoint_state=fingerprint
            for panel in self.graph_panels.values():
                if panel.toggle.isChecked():panel.refresh()
        except (RuntimeError,ValueError,KeyError,IndexError,OSError,ProjectError) as exc:
            self.page.log_panel.append(f"未自动保存本次草稿：{exc}")

    def toolbar(self, layout, *, kind=None, insert_at=None):
        family = tuple(self.kinds) if kind in {"chi2", "fit"} else ((kind,) if kind else tuple(self.kinds))
        title = {"ellipse": "椭圆偏振拟合结果树", "qwp": "QWP 旋性结果树", "chi2": "有效 χ² 结果关系图", "fit": "峰拟合结果关系图"}.get(kind, "非线性拟合结果关系图")
        panel = HistoryPanel(title, self.root, family, lambda: self._graph_context(kind), self._graph_actions)
        if kind is not None:panel.flow_context=lambda:self._flow_context(kind)
        self.graph_panel = panel
        self.graph_panels[kind] = panel
        if insert_at is None:
            layout.addWidget(panel)
        else:
            layout.insertWidget(insert_at, panel)

    def _refresh_graphs(self):
        self.update_result_status()
        for panel in self.graph_panels.values():
            panel.refresh()

    def source_button(self, beside, label, kind, callback):
        from PySide6.QtWidgets import QMenu, QToolButton
        menu_button = QToolButton()
        menu_button.setText("更换输入" if kind == "chi2" else "其他输入")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        if kind == "chi2":
            menu.addAction(label, lambda: self.select_sources(kind, callback))
        menu.addAction(beside.text(), lambda: beside.click() if self.idle() else None)
        def open_data():
            parent = self.page.parentWidget()
            while parent is not None:
                if hasattr(parent, "navigate"):
                    parent.navigate("data")
                    break
                parent = parent.parentWidget()
        menu.addAction("打开项目数据", open_data)
        menu_button.setMenu(menu)
        button = None
        if kind != "chi2":
            button = QPushButton(label)
            style_primary_action_button(button)
            button.clicked.connect(lambda: self.select_sources(kind, callback))
            _insert_near(beside, [button, menu_button])
            self.actions.append(button)
        else:
            _insert_near(beside, [menu_button])
            if hasattr(self.page, "chi2_source_or_label"):
                self.page.chi2_source_or_label.hide()
        beside.hide()
        self.actions.append(menu_button)
        return button or menu_button

    def export_buttons(self, existing, callback, origin=None, *, kind, workflow=None):
        if origin is not None:
            from gui.widgets.export_options import hide_location_row
            hide_location_row(origin)
        existing.setText("保存并导出至默认文件夹")
        style_workflow_export_button(existing)
        decorate(existing, "export_result_light")
        existing.setToolTip("确认本次结果，并将勾选内容导出到项目文件夹。")
        alternate = QPushButton("保存并导出至指定位置")
        open_folder = QPushButton("打开默认导出目录")
        style_workflow_export_button(alternate)
        style_workflow_end_button(open_folder)
        decorate(alternate, "export_result_light")
        decorate(open_folder, "open_folder")
        alternate.clicked.connect(lambda: callback(mode="custom"))
        open_folder.clicked.connect(self.open_folder)
        _insert_near(existing, [open_folder, alternate])
        layout = existing.parentWidget().layout()
        confirm = QPushButton("保存本步结果" if workflow is not None else "保存当前结果")
        style_primary_action_button(confirm)
        decorate(confirm, "save_result_light")
        bridge = QPushButton("转到绘图功能中查看")
        style_workflow_end_button(bridge)
        decorate(bridge, "to_plot")
        status = QLabel()
        status.hide()
        status.setWordWrap(True)
        if workflow is not None:
            from gui.widgets.ui_layouts import add_workflow_action_row
            add_workflow_action_row(workflow, [confirm, self.page.continue_fit_button, bridge])
        else:
            _insert_near(alternate, [bridge])
            _insert_near(existing, [confirm])
            row = layout
            for index in range(layout.count()):
                nested = layout.itemAt(index).layout()
                if nested is not None and nested.indexOf(existing) >= 0:
                    row = nested
                    break
            row.removeWidget(confirm)
            row.insertWidget(row.indexOf(existing), confirm)
        from gui.widgets.ui_layouts import wrap_action_row
        if workflow is None and row is not layout:
            wrap_action_row(layout, row)
        (workflow if workflow is not None else layout).addWidget(status)
        confirm.clicked.connect(lambda: self.confirm_scope(self._active_kind(kind)))
        bridge.clicked.connect(lambda: self.transfer(self._active_kind(kind)))
        self.result_status[kind] = status
        self.result_controls[kind] = (confirm, bridge, existing, alternate)
        if workflow is not None:
            self.result_controls[kind] += (self.page.continue_fit_button,)
            self.actions.append(self.page.continue_fit_button)
        from gui.widgets.export_options import add_formats
        if kind == "ellipse":
            checks = [self.page.export_polar_check, self.page.export_fit_curve_check,
                      self.page.export_ellipse_check, self.page.export_overlay_check, self.page.export_handedness_check]
        elif kind == "fit":
            checks = [self.page.export_fit_images_check]
        else:
            self.page.export_chi2_excel_check = QCheckBox("有效 χ² Excel")
            self.page.export_chi2_excel_check.setChecked(True)
            checks = [QCheckBox("有效 χ² 图片")]
            row = QHBoxLayout()
            label = QLabel("导出内容：")
            label.setFixedWidth(190)
            row.addWidget(label)
            row.addWidget(self.page.export_chi2_excel_check)
            row.addWidget(checks[0])
            row.addStretch()
            layout.insertLayout(1, row)
        python, image = add_formats(layout, checks)
        self.image_checks = getattr(self, "image_checks", {})
        self.image_checks[kind] = checks
        self.output_settings[kind] = python, image
        self.actions.extend([existing, alternate, confirm, bridge])
        self.update_result_status()
        return existing, alternate, open_folder

    def _active_kind(self, kind):
        if kind == "ellipse" and "qwp" in self.kinds and self.page.analysis_tabs.currentIndex() == 1:
            return "qwp"
        return kind

    def _plot_settings(self, kind):
        return self.output_settings.get("ellipse" if kind == "qwp" else kind)

    def extra_output(self, kind):
        widgets = self._plot_settings(kind)
        return bool(widgets and (widgets[0].isChecked() or (kind == "chi2" and widgets[1].isEnabled())))

    def update_result_status(self, *_):
        if self._closed:return
        for family, label in self.result_status.items():
            kind = self._active_kind(family)
            version = self._current_result(kind)
            for control in self.result_controls[family]:
                batch=kind=="ellipse" and getattr(self.page,"batch_outputs",None)
                valid_scope=bool(self.page._scope_jobs()) if batch else bool(version)
                control.setEnabled(not getattr(self.page,"_professional_job_token",None) and bool(((bool(version) or bool(batch and self.page.compare_radio.isChecked() and len(self.page._compare_rows())>=2)) if control==self.result_controls[family][1] else valid_scope) and (kind!="ellipse" or getattr(self.page,"_selection_applied",True))))
            if kind=="ellipse" and not getattr(self.page,"_selection_applied",True) and getattr(self.page,"selected_data",None):
                text="所选数据已变更 · 旧结果非当前结果，请重新确认"
            elif not version:
                text = ""
            elif kind in self.view_only:
                text = "正在查看历史结果"
            elif self.data.load_draft("analysis_confirmation", version):
                text = "已完成 · 项目已确认"
            else:
                text = "已计算 · 待确认"
            label.setText(text)
            label.setVisible(bool(text))

    def confirm_scope(self,kind):
        if kind=="ellipse" and getattr(self.page,"batch_outputs",None):
            if not self.page._selection_applied:self.report("请先确认当前选择。");return False
            return self.confirm(kind,[p[0] for _,__,p in self.page._scope_jobs()])
        return self.confirm(kind)

    def invalidate_result(self, kind):
        version=self.versions.pop(kind,None)
        if version is not None and self.active_version==version:
            self.active_version=next(iter(reversed(self.versions.values())),None)
        self.workflow_errors.pop(kind,None)
        self.view_only.discard(kind)
        return version is not None

    def _current_result(self,kind):
        version=self.versions.get(kind)
        if kind=="qwp" and not getattr(self.page,"handedness_results",None):return None
        if kind=="ellipse" and not (getattr(self.page,"fit_results",None) and getattr(self.page,"_selection_applied",False)):return None
        return version

    def confirm(self, kind, versions=None):
        if getattr(self.page,"_professional_job_token",None):
            self.report("请等待当前分析完成，再确认结果。");return False
        current=self._current_result(kind)
        selected = list(versions) if versions is not None else [current]
        if kind=="qwp" and selected!=[current]:selected=[]
        if kind=="ellipse" and getattr(self.page,"batch_outputs",None):
            valid={p[0] for _,p in self.page.batch_outputs if p[0] and p[1][0]} if self.page._selection_applied else set()
            if not set(selected)<=valid:selected=[]
        elif kind=="ellipse" and selected!=[current]:selected=[]
        if not selected or not all(selected):
            self.report("请先生成当前分析结果。")
            return False
        if versions is None and kind in self.view_only:
            return True
        try:
            for version in selected:
                if self.data.analysis.result(version)["kind"] != kind:
                    raise ProjectError("所选结果类型不符，请重新选择。")
            for version in selected:
                if kind not in self.view_only or version != self.versions.get(kind):
                    self.data.save_draft("analysis_confirmation", version, {"kind": kind})
        except (ProjectError, OSError) as exc:
            self.report(exc)
            return False
        self._refresh_graphs();self.changed()
        return True

    def _plot_request(self, kind, *, choose=False):
        page = self.page
        version = self._current_result(kind)
        request = {"kind": kind, "id": version}
        titles = ({"ellipse": "Polarization Ellipse Analysis", "qwp": "QWP ±45° Comparison",
                   "chi2": "Effective |χ⁽²⁾|²", "fit": "Multichannel Nonlinear Fit"} if choose else
                  {"ellipse": "椭圆偏振分析", "qwp": "QWP ±45°比较", "chi2": "有效 χ²", "fit": "多通道非线性拟合"})
        settings = {"title": titles[kind]}
        if kind == "ellipse":
            index = page.preview_peak_combo.currentData()
            comparing=bool(getattr(page,"compare_radio",None) and page.compare_radio.isChecked())
            if index is None and not comparing:
                raise ProjectError("请先选择一个可用的峰区间。")
            selection = select_ellipse_plot_kind(page) if choose else "curve"
            if selection is None:
                return [], {}
            active_fit = page.fit_results[index] if index is not None else None
            settings["title"] = page.compare_peak.currentText() if comparing else active_fit.peak_label
            settings["size"] = page.export_image_size.value()
            if comparing or page.overlay_preview_radio.isChecked():
                many=(page._compare_rows() if page.compare_radio.isChecked() else
                      [(r.peak_label,version,i,r) for i,r in enumerate(page.fit_results) if any(r is chosen for chosen in page._selected_overlay_results())])
                if not many or (comparing and len(many)<2):raise ProjectError("请先勾选足够的有效结果。")
                variant="normalized" if page.normalize_intensity_check.isChecked() else "raw"
                settings.update(equal=selection=="ellipse",polar=selection=="polar")
                out=[]
                from processing.polarization_analysis import normalized_ellipse_xy
                from matplotlib.colors import to_hex
                figure={"ellipse":page.ellipse_figure,"polar":page.polar_figure,"curve":page.fit_curve_figure}[selection]
                artists=iter(figure.axes[0].lines if figure.axes else ())
                for index_in_view,(label,vid,i,r) in enumerate(many):
                    family="polar" if selection=="polar" else "curve"
                    if selection=="ellipse":
                        if not normalized_ellipse_xy(r)[0].size:continue
                        codes=[(f"ellipse:{i}",False,next(artists,None)),(f"ellipse-axis:{i}",False,next(artists,None))]
                    else:
                        artist=next(artists,None)
                        codes=[(f"{family}:{i}:{series}:{variant}",series=="observed",artist) for series in ("observed","fitted")]
                    for code,pts,artist in codes:
                        if artist is None:raise ProjectError("当前预览尚未完成，请重新选择绘图。")
                        options={"color":to_hex(artist.get_color()),"line":artist.get_linestyle(),"width":artist.get_linewidth()}
                        out.append({"kind":"ellipse","id":vid,"series":code,"points":pts,"group_label":label,**options})
                return out,settings
            if selection == "ellipse":
                settings["equal"] = True
                options = [{**request, "series": f"ellipse:{index}", "color": page._color_override("ellipse", active_fit)},
                           {**request, "series": f"ellipse-axis:{index}", "line": "--",
                            "color": page._color_override("ellipse_axis", active_fit)}]
                if active_fit.peak_key in page.fit_handedness:
                    options.append({**request, "series": f"ellipse-arrow:{index}", "mode": "arrow"})
                return options, settings
            settings["polar"] = selection == "polar"
            family = "polar" if settings["polar"] else "curve"
            variant = "normalized" if page.normalize_intensity_check.isChecked() else "raw"
            return [{**request, "series": f"{family}:{index}:observed:{variant}", "points": True},
                    {**request, "series": f"{family}:{index}:fitted:{variant}",
                     "color": page._color_override("polar_fit" if settings["polar"] else "fit_curve", active_fit)}], settings
        elif kind == "qwp":
            request.update(series=max(0, page.handedness_table.currentRow()), mode="bars")
        elif kind == "chi2":
            request.update(series=max(0, page.chi2_preview_combo.currentIndex()),
                           axis="ir" if page.chi2_axis_combo.currentData() == "ir_wavenumber_cm" else "wavelength")
            settings["reverse"] = request["axis"] == "ir" and page.chi2_high_left_check.isChecked()
            settings["size"] = page.chi2_image_size.value()
        elif kind == "fit":
            options = ("实验与拟合曲线", "残差曲线")
            selection, ok = QInputDialog.getItem(page, "选择图形", "图形", options, editable=False) if choose else (options[0], True)
            if not ok:
                return [], {}
            request.update(series=page.fit_preview_combo.currentText(), fields=["residual"] if selection == options[1]
                           else ["observed", "fitted"], axis="ir" if page.fit_axis_combo.currentData() == "ir_wavenumber_cm" else "wavelength")
            settings["reverse"] = request["axis"] == "ir" and page.fit_high_left_check.isChecked()
        return [request], settings

    def transfer(self, kind):
        from gui.project_manager.result_plot_actions import open_result_plot

        if not self.idle():
            return
        try:
            requests, settings = self._plot_request(kind, choose=True)
        except ProjectError as exc:
            self.report(exc)
            return
        if requests:
            open_result_plot(self.page, self, requests, settings)

    def report(self, message):
        QMessageBox.warning(self.page, "项目专业分析", str(message))

    def idle(self):
        if has_running_analysis_tasks() or self.other_busy():
            self.report("请等待当前分析、项目操作或设备任务完成。")
            return False
        return True

    def calculation_failed(self,kind,message):
        self.invalidate_result(kind)
        self.workflow_errors[kind]=str(message)
        self.changed();self._refresh_graphs()
        QMessageBox.critical(self.page,"分析失败",str(message))

    def run(self, method, *args, **kwargs):
        if method in {'fit','effective_chi2','qwp','ellipse','ellipse_batch'}:
            self.page._active_analysis_kind={'effective_chi2':'chi2','ellipse_batch':'ellipse'}.get(method,method)
            self.workflow_errors.pop(self.page._active_analysis_kind,None);self.changed()
        return _service_call, self.root, method, args, kwargs

    def accept(self, kind, value):
        version, output = value
        self.view_only.discard(kind)
        if not version:self.workflow_errors[kind]="没有可用的计算结果。"
        if version:
            self.versions[kind] = version
            self.active_version = version
            state = self.edit_state()
            keys = {"ellipse": ("ellipse", "records", "angles", "angle_overrides"),
                    "qwp": ("qwp", "plus", "minus", "other"),
                    "chi2": ("chi2",), "fit": ("fit",)}[kind]
            for key in keys:
                if key in state:
                    self.saved_state[key] = state[key]
        else:
            self.versions.pop(kind, None)
        self._refresh_graphs();self.changed()
        return output

    def import_call(self, paths, kind, **options):
        from application.project_analysis import BOOK_LOADERS
        from gui.project_manager.excel_intake import confirm_workbook
        approvals = {}
        try:
            for path in paths:
                kwargs = {}
                if kind == "chi2":
                    kwargs = {"coordinate_mode": options.get("coordinate_mode"),
                              "default_nir_wavelength_nm": options.get("default_nir_wavelength_nm", 800.0)}
                if kind == "spectra":
                    kwargs.update(strict=True, include_workbook_locator=True)
                records = BOOK_LOADERS[kind](path, **kwargs)
                if not records:
                    raise ValueError(f"{Path(path).name} 没有可用于当前分析的数据。")
                description = f"已识别 {len(records)} 条数据。"
                if kind == "spectra":
                    lines = [f"{record.metadata.get('project_excel_sheet')} · {record.metadata.get('project_excel_x_column')} / {record.metadata.get('project_excel_y_column')}" for record in records]
                    description += "\n" + "\n".join(lines[:12])
                    if any(record.metadata.get("processing_stage") == "unknown" for record in records):
                        description += "\n普通两列光谱需确认第一列为红外波数 cm⁻¹、第二列为光谱强度；处理阶段未知。不支持未注明坐标的波长转换。"
                confirmation = confirm_workbook(self.page, self.data, path, kind, description)
                if confirmation is None:
                    return None
                approvals[str(path)] = confirmation
        except (ValueError, OSError, ProjectError, ImportError) as exc:
            self.report(exc)
            return None
        return self.run("import_inputs", list(paths), kind, approvals=approvals, **options)

    def load_sources(self, kind, selections, callback, *busy):
        import copy
        selections=copy.deepcopy(selections)
        ids=[v for v in selections if not v.startswith("workbook:")]
        if any(self.data._repository.connection.execute(
            "SELECT 1 FROM result_versions v JOIN spectra s USING(spectrum_id) JOIN acquisition_tasks a USING(acquisition_task_id) WHERE v.result_version_id=? AND a.status='running'",(v,)).fetchone() for v in ids):
            QMessageBox.information(self.page,"当前部分数据","所选来源包含仍在采集的扫描。目前只使用已归档且选定的数据，后续角度不会自动追加。")
        if hasattr(self.page, "_read_plot_data"):
            return self.page._read_plot_data(_processing_inputs, kind, selections, on_result=callback)
        start_analysis_task(self.page, _processing_inputs, self.root, kind, selections,
                            on_result=callback, on_error=self.report, progress_bar=self.page.progress,
                            busy_widgets=tuple(self.actions) + busy)

    def select_sources(self, kind, callback):
        if not self.idle():
            return
        from gui.project_manager.data_workspace import table, set_row, button
        from gui.widgets.action_icons import icon
        from PySide6.QtWidgets import QComboBox, QLineEdit, QCheckBox
        objects = []
        timestamps = {}
        memberships = self.data.catalog.memberships()
        if kind == "chi2":
            for row in self.data.analysis.history(("chi2",)):
                version = row["version_id"]
                try:
                    metadata = self.data.catalog.object(version)
                    if metadata.get("logically_recycled") is True:continue
                    labels = self.data.analysis.snapshot(version).get("labels", [])
                except (ProjectError, OSError, ValueError):
                    continue
                for index, label in enumerate(labels or ["全部通道"]):
                    objects.append((version,index if labels else None,str(label),"chi2",metadata.get("experiment",""),""))
        else:
            for row in self.data.analysis.processing_choices(kind):
                peaks = row["peaks"] if kind == "peak" else [{"label":row["name"],"index":None}]
                for peak in peaks:
                    name = f"{row['name']} · {peak['label']}" if kind == "peak" else row["name"]
                    objects.append((row["version_id"],peak["index"],name,row["stage"],row.get("experiment",""),row.get("branch","")))
        for book in self.data.spectra.workbooks():
            if book["import_kind"] != kind:
                continue
            identifier = book["workbook_id"]
            try:
                metadata = self.data.catalog.object(identifier)
                if metadata.get("logically_recycled") is True:continue
                summary = json.loads(book["summary_json"])
            except (ProjectError, ValueError):
                continue
            for index, item in enumerate(summary):
                name = f"{book['original_filename']} · {item.get('sheet') or item.get('name') or index+1}"
                key = "excel:" + (item.get("processing_stage") or kind)
                objects.append(("workbook:"+identifier,index,name,key,metadata.get("experiment",""),"工作簿"))
        versions = dict.fromkeys(item[0] for item in objects)
        stamps = self.data.catalog.plot_input_facts(v.removeprefix("workbook:") for v in versions)
        timestamps = {v: local_time(stamps[v.removeprefix("workbook:")])
                      if v.removeprefix("workbook:") in stamps else "未知时间" for v in versions}
        if not objects:
            self.report("当前项目没有可用的结果。")
            return
        dialog = QDialog(self.page)
        dialog.setWindowTitle("项目数据浏览 · 选择分析输入")
        dialog.resize(1130,680)
        layout = QVBoxLayout(dialog)
        filters = QHBoxLayout()
        stage = QComboBox()
        preferred = {"spectra":"reference_normalized","peak":"peak","chi2":"chi2"}[kind]
        stages = set(item[3] for item in objects)
        stages.add(preferred)
        def stage_name(key):
            if key.startswith("excel:"):
                value=key.removeprefix("excel:")
                return "Excel · " + STAGES.get(value,{"chi2":("有效 χ²",),"spectra":("光谱",),"unknown":("阶段未知",)}.get(value,(value,)))[0]
            return STAGES.get(key,("有效 χ² 结果" if key=="chi2" else key,))[0]
        for key in [preferred,*sorted(stages-{preferred})]:
            stage.addItem(stage_name(key),key)
        experiment = QComboBox()
        experiment.addItem("全部实验类型",None)
        for key,label,_ in self.data.catalog.experiments():
            experiment.addItem(label,key)
        query = QLineEdit()
        query.setPlaceholderText("搜索名称、通道或版本")
        advanced = QCheckBox("高级选择（混合数据来源）")
        for widget in (stage,experiment,query,advanced):
            filters.addWidget(widget)
        layout.addLayout(filters)
        listing = table(["加入","名称","实验类型","处理阶段","分支 / 生成时间"])
        for index,width in enumerate((52,360,180,170,260)):
            listing.setColumnWidth(index,width)
        layout.addWidget(listing,1)
        basket = table(["已选名称","处理阶段","生成时间"])
        basket.setMaximumHeight(145)
        layout.addWidget(basket)
        for index,width in enumerate((430,180,360)):
            basket.setColumnWidth(index,width)
        notice = QLabel()
        layout.addWidget(notice)
        from .plot_import_controls import CheckRanges
        ranges = CheckRanges(listing)
        checked, pages = {}, [0, 0]
        matched, visible, basket_keys = [], [], []
        page_size = 150
        def refresh(reset=True):
            ranges.reset()
            if reset:
                pages[0] = 0
            matched[:] = [item for item in objects if (advanced.isChecked() or item[3]==stage.currentData())
                          and (experiment.currentData() is None or experiment.currentData() in memberships.get(item[0].removeprefix("workbook:"),()))
                          and query.text().casefold() in " ".join(str(x) for x in item).casefold()]
            pages[0] = min(pages[0], max(0, (len(matched)-1)//page_size))
            left = pages[0]*page_size
            visible[:] = matched[left:left+page_size]
            listing.blockSignals(True)
            listing.setRowCount(len(visible))
            for row,item in enumerate(visible):
                version,index,name,key,label,branch=item
                set_row(listing,row,["",name,label,stage_name(key),f"{branch} · {timestamps[version]}"])
                cell=listing.item(row,0)
                cell.setFlags(cell.flags()|Qt.ItemFlag.ItemIsUserCheckable)
                cell.setCheckState(Qt.CheckState.Checked if (version,index) in checked else Qt.CheckState.Unchecked)
                listing.item(row,1).setIcon(icon("file_excel" if version.startswith("workbook:") else "analysis_result" if kind=="chi2" else "processing_result"))
            listing.blockSignals(False)
            update_basket()
        def update_basket():
            pages[1] = min(pages[1], max(0, (len(checked)-1)//page_size))
            notice.setText(f"筛选共 {len(matched):,} 项 · 第 {pages[0]+1}/{max(1,(len(matched)+page_size-1)//page_size)} 页"
                           f" · 已勾选 {len(checked):,} 项 · 篮中第 {pages[1]+1}/{max(1,(len(checked)+page_size-1)//page_size)} 页")
            from itertools import islice
            left = pages[1]*page_size
            basket_keys[:] = islice(checked, left, left+page_size)
            basket.setRowCount(len(basket_keys))
            for row,key in enumerate(basket_keys):
                item = checked[key]
                set_row(basket,row,[item[2],stage_name(item[3]),timestamps[item[0]]])
        def toggle(cell):
            if cell.column()==0 and cell.row()<len(visible):
                item=visible[cell.row()]
                key=item[:2]
                if cell.checkState()==Qt.CheckState.Checked:
                    checked[key]=item
                else:
                    checked.pop(key,None)
                update_basket()
        def change_source():
            if not advanced.isChecked() and not hasattr(self.page, "_import_guard"):
                for key,item in list(checked.items()):
                    if item[3]!=stage.currentData():
                        checked.pop(key)
            refresh()
        def check_range(indices, state):
            ranges.set_rows(indices,state)
            for row in indices:
                item = visible[row]
                if state:
                    checked[item[:2]] = item
                else:
                    checked.pop(item[:2], None)
        ranges.toggled.connect(check_range)
        ranges.finished.connect(update_basket)
        listing.itemChanged.connect(toggle)
        stage.currentIndexChanged.connect(change_source)
        advanced.toggled.connect(change_source)
        experiment.currentIndexChanged.connect(lambda *_: refresh())
        query.textChanged.connect(lambda *_: refresh())
        controls=QHBoxLayout()
        def set_all(flag):
            # The button explicitly covers this filter, across pages, not the whole project.
            if flag:
                checked.update((item[:2],item) for item in matched)
            else:
                for item in matched:
                    checked.pop(item[:2],None)
            ranges.set_rows(range(len(visible)),flag)
            update_basket()
        def turn(which,delta):
            pages[which]=max(0,pages[which]+delta)
            refresh(False) if which==0 else update_basket()
        for which,caption in ((0,"来源"),(1,"篮中")):
            controls.addWidget(button(caption+"上页",lambda _=False,i=which:turn(i,-1)))
            controls.addWidget(button(caption+"下页",lambda _=False,i=which:turn(i,1)))
        controls.addWidget(button("全选筛选结果",lambda: set_all(True)))
        controls.addWidget(button("取消勾选筛选结果",lambda: set_all(False)))
        def remove():
            for row in sorted({index.row() for index in basket.selectedIndexes()},reverse=True):
                checked.pop(basket_keys[row],None)
            refresh(False)
        controls.addWidget(button("移除篮中所选",remove))
        controls.addStretch()
        layout.addLayout(controls)
        actions=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        def accept_selection():
            if (kind == "peak" and hasattr(self.page,"_import_guard") and
                    not self.page._import_guard().allow(sources=len({version for version,index in checked}), scan=True)):
                return
            dialog.accept()
        actions.accepted.connect(accept_selection)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        refresh()
        accepted = dialog.exec()==QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted:
            return
        selections={}
        for version,index in checked:
            if index is None:
                selections[version]=None
            else:
                selections.setdefault(version,set()).add(index)
        if selections:
            self.load_sources(kind,{key:None if val is None else sorted(val) for key,val in selections.items()},callback)

    def open_folder(self):
        try:
            folder = export_parent(self.root, self.root, mode="default")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                raise ProjectError(f"无法打开文件夹：{folder}")
        except (OSError, ProjectError) as exc:
            self.report(exc)

    def export(self, kind, versions, writer, mode, *, grouped=False):
        if not self.idle() or not versions or not all(versions):
            return
        folder = self.root / "导出"
        if mode == "custom":
            path = get_existing_directory(self.page, "选择导出位置", str(folder))
            if not path:
                return
            folder = Path(path)
        if not grouped:
            python, image = self._plot_settings(kind)
            image_format = image.currentData() if image.isEnabled() else None
            if kind == "chi2":
                if python.isChecked() or image_format:
                    from application.project_plot_exports import append_plot_outputs
                    try:
                        requests, settings = self._plot_request(kind)
                    except ProjectError as exc:
                        self.report(exc)
                        return
                    writer = partial(append_plot_outputs, self.root, writer, requests, settings,
                                     python.isChecked(), image_format if kind == "chi2" else None)
            else:
                writer = partial(write_formatted, writer, image_format, python.isChecked())
        def complete(output):
            if not self.confirm(kind,versions):
                self.report("导出文件已生成，但结果确认未完成。");return
            log = getattr(self.page, f"{kind}_log_panel", self.page.log_panel)
            log.append(f"分析结果已导出：{output}")
            QMessageBox.information(self.page, "导出完成", str(output))
        start_analysis_task(self.page, export_professional, self.root, kind, mode, folder, versions, writer,
                            on_result=complete, on_error=lambda message: self.report(
                                f"外部导出失败，原有计算结果仍保留。本次不会改变确认状态。请检查目标位置后重试。\n{message}"), busy_widgets=tuple(self.actions),
                            progress_bar=self.page.progress)

    def open_result(self, version, mode="view"):
        if not self.idle():
            return
        start_analysis_task(self.page, _read_history, self.root, version,
                            on_result=lambda result: self._restore_graph_result(result, version, mode),
                            on_error=self.report, progress_bar=self.page.progress,
                            busy_widgets=tuple(self.actions))

    def _restore_graph_result(self, result, version, mode):
        if getattr(self.page,"_professional_job_token",None):return
        kind = result[0]["kind"]
        if hasattr(self.page, "analysis_tabs"): 
            current = self.versions.get(kind)
            state=self.edit_state()
            if kind in {"qwp","ellipse"}:
                keys=({"qwp","qwp_choices","plus","minus","other"} if kind=="qwp" else {"ellipse","loaded","records","checked","angles","assignments","angle_overrides","batch","batch_mode","group_views","comparison"})
            else:keys={kind,"raw_"+kind}
            edited=any(state.get(k)!=self.saved_state.get(k) for k in keys)
            unconfirmed = current and not self.data.load_draft("analysis_confirmation", current)
            if current != version and (edited or unconfirmed):
                if not ask_yes_no(self.page, "载入历史结果",
                        "当前步骤有未保存的设置或结果。载入历史记录将替换当前工作区，项目中已有历史结果仍会保留。是否继续？"):
                    return
            self.page.analysis_tabs.setCurrentIndex(0 if kind in {"chi2","ellipse"} else 1)
        self.page.restore_analysis(*result, mode=mode)
        self.active_version = version
        kind = result[0]["kind"]
        if mode == "view":
            self.view_only.add(kind)
            if kind in {"chi2", "fit"}:
                self.saved_state.update({key: value for key, value in self.edit_state().items() if key == kind})
        else:
            self.view_only.discard(kind)
        self._refresh_graphs()
        target = {"ellipse": "run_fit_button", "qwp": "run_handedness_button",
                  "fit": "run_fit_button", "chi2": "calculate_chi2_button"}.get(kind)
        if target:
            reveal_action(getattr(self.page, target))

    def _flow_context(self,kind):
        p=self.page;refs=[];versions=[];outcomes=[]
        def step(title,ready,detail,absent="new"):
            return (title,"draft_ready" if ready else absent,detail)
        def sources(records,role):
            for r in records:
                ref=(r.metadata or {}).get("analysis_source")
                if ref:
                    desc={**ref,"role":role,"_name":getattr(r,"display_name","") or getattr(r,"channel","")}
                    if kind=="ellipse":desc["_group"]=p._group_label(p._group_record(r))
                    refs.append(desc)
        version=self._current_result(kind)
        if kind=="ellipse":
            sources(p.peak_data,"peak"); checked=p._checked_data_indices()
            selected=p.selected_data if p._selection_applied else []
            missing=[r.display_name for r in selected if p.manual_angles.get(r.source_key,r.mechanical_angle_deg) is None]
            steps=[step("载入寻峰数据",p.peak_data,f"{len(p.peak_data)} 条峰记录"),step("确认峰区间",selected,f"勾选 {len(checked)} 条；{'已确认' if selected else '尚未确认'}","draft_edit" if checked else "new"),
                   step("机械角与换算设置",selected and not missing,"；".join(missing[:15]) if missing else f"{len(p.angle_groups)} 个实验组；{len(p.angle_overrides)} 组独立参数","draft_missing" if selected else "new")]
            if p._selection_applied:
                versions=[packet[0] for _,packet in p.batch_outputs if packet[0]]
                outcomes=[f"{label}：{'、'.join(packet[1][2]) or '已计算'}" for label,packet in p.batch_outputs]
            else:version=None
        elif kind=="qwp":
            plus,minus,unassigned=p._checked_qwp_data();sources(plus,"plus_45");sources(minus,"minus_45")
            used={p._qwp_assignment_key(r) for r in (*plus,*minus)};sources([r for r in p.qwp_data if p._qwp_assignment_key(r) not in used],"qwp")
            steps=[step("载入 QWP 数据",p.qwp_data,f"{len(p.qwp_data)} 条记录"),step("分配 ±45°",plus and minus,f"+45°：{len(plus)}；−45°：{len(minus)}；尚未分配：{unassigned}","draft_missing" if p.qwp_data else "new"),
                   step("旋性判定参数",plus and minus,f"{p.qwp_metric_combo.currentText()} · 阈值 {p.handedness_threshold_spin.value():g}" if p.handedness_threshold_check.isChecked() else "不启用阈值")]
        elif kind=="chi2":
            selected=p._selected_spectrum_rows();sources([p.spectrum_records[i] for i in selected],"spectrum")
            registered={str(self.root / row["relative_path"]).casefold():row["workbook_id"] for row in self.data.spectra.workbooks()} if any(w["mode"].currentData()=="excel" for w in p.reference_widgets) else {}
            for w in p.reference_widgets:
                value=w["value"].text();identifier=registered.get(value.casefold()) if w["mode"].currentData()=="excel" else None
                if identifier:refs.append({"workbook":identifier,"role":"reference","locator":{"channel":p.spectrum_table.item(w["source_row"],1).text()},"_name":Path(value).name})
            try: valid=bool(selected) and all(p._reference_spec_from_widgets(w,silent=False) is not None for w in p.reference_widgets)
            except (TypeError,ValueError):valid=False
            steps=[step("载入实验光谱",selected,f"{len(selected)} 条选中光谱"),step("参考样品与计算条件",valid,f"{len(p.reference_widgets)} 项参考设置；NIR {p.default_nir:g} nm","draft_missing" if selected else "new")]
        else:
            selected=p._selected_fit_rows();sources([p.fit_records[i] for i in selected],"chi2_channel")
            if self.initial_version:refs.append({"professional":self.initial_version,"role":"initial_model","locator":{}})
            lo,hi=p.fit_lower_spin.value(),p.fit_upper_spin.value()
            try: valid=bool(selected) and bool(p._collect_fit_config()[1])
            except (TypeError,ValueError,IndexError):valid=False
            steps=[step("载入拟合数据",selected,f"{len(selected)} 条通道"),step("设置拟合范围",selected and lo<hi,f"{lo:g} – {hi:g} cm⁻¹","draft_missing" if selected else "new"),
                   step("振子、约束与初值",valid,f"{p.oscillator_table.rowCount()} 个振子；"+("已载入历史模型" if self.initial_version else "当前模型参数"),"draft_edit" if selected else "new")]
        if version and version not in versions:versions.append(version)
        errors=kind=="ellipse" and p._selection_applied and any(packet[1][2] for _,packet in p.batch_outputs)
        running=getattr(p,"_active_analysis_kind",None)==kind and bool(getattr(p,"_analysis_workers",[]))
        status="running" if running else ("partial" if versions else "failed") if errors else "calculated" if versions else "new"
        if kind in self.workflow_errors and not running:
            status="failed";outcomes.append(self.workflow_errors[kind])
        if kind=="ellipse" and not running and p.batch_outputs and not versions and all(any("未执行" in msg for msg in packet[1][2]) for _,packet in p.batch_outputs):status="aborted"
        steps.append(({"ellipse":"分组拟合","qwp":"旋性判定","chi2":"有效 χ² 计算","fit":"执行峰拟合"}[kind],status,"\n".join(outcomes) or f"{len(versions)} 个真实结果版本"))
        confirmed=sum(bool(self.data.load_draft("analysis_confirmation",v)) for v in versions)
        steps.append(("完成确认","confirmed" if versions and confirmed==len(versions) else "partial" if confirmed else "new",f"已确认 {confirmed}/{len(versions)}"))
        return {"kind":kind,"steps":steps,"refs":refs,"versions":versions}

    def _graph_context(self, kind=None):
        version = self._current_result(kind) if kind else self.active_version or next(iter(reversed(self.versions.values())), None)
        group_versions=tuple(p[0] for _,p in getattr(self.page,"batch_outputs",()) if p[0]) if kind=="ellipse" and getattr(self.page,"_selection_applied",False) else ()
        return (group_versions or ((version,) if version else ())), version, (
            "已载入当前分析结果" if version else "当前分析流程 · 尚无计算结果"
        )

    def _graph_actions(self, node):
        if "members" in node.record:
            return [("查看来源集合",lambda:self._collection_dialog(node))]
        version = node.record.get("version_id")
        if version is None:
            return []
        actions = [("查看分析结果", lambda: self.open_result(version)),
                   ("查看分析参数", lambda: self._show_graph_detail(version, "parameters")),
                   ("查看数据来源", lambda: self._show_graph_detail(version, "sources"))]
        if node.kind == "fit":
            actions.extend([("查看残差", lambda: self._show_graph_detail(version, "fit")),
                            ("复制拟合参数", lambda: self._reuse_graph_result(version, "copy")),
                            ("用作初始模型", lambda: self._reuse_graph_result(version, "initial"))])
        else:
            actions.append(("复制设置与输入", lambda: self._reuse_graph_result(version, "copy")))
        if node.kind in {"ellipse", "qwp"}:
            actions.append(("查看结果摘要", lambda: self._show_graph_detail(version, node.kind)))
        return actions

    def _collection_dialog(self,node):
        from gui.project_manager.source_collection import show_collection
        show_collection(self,node)

    def _reuse_graph_result(self, version, mode):
        action = "使用历史拟合作为初始模型" if mode == "initial" else "复制历史输入与设置"
        if ask_yes_no(self.page, action, "将所选历史结果的记录载入当前工作区？"):
            self.open_result(version, mode)

    def _show_graph_detail(self, version, section):
        if not self.idle():
            return
        start_analysis_task(self.page, _graph_detail, self.root, version, section,
                            on_result=lambda detail: self._detail_dialog(detail), on_error=self.report)

    def _detail_dialog(self, detail):
        dialog = QDialog(self.page)
        dialog.setWindowTitle("分析记录详情")
        dialog.resize(760, 420)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(detail)
        text.setReadOnly(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def edit_state(self):
        """Read the editor without registering external files or saving a result."""
        try:
            options = {"prepare": False} if self.kinds[0] == "chi2" else {}
            return {key: repr(value) for key, value in self.page.capture_analysis_draft(**options).items()}
        except (OSError, ProjectError, ValueError) as exc:
            return {"unavailable": str(exc)}

    @staticmethod
    def _draft_digest(draft):
        return sha256(dumps(draft).encode("utf-8")).hexdigest()

    def _clear_recovery(self):
        self._draft_timer.stop()
        self.data.save_draft("professional_recovery",self.kinds[0],{})
        self._checkpoint_state=None

    def confirm_close(self):
        if self.saved_state == self.edit_state():
            return True
        buttons = QMessageBox.StandardButton
        choice = QMessageBox.question(
            self.page, "保存分析草稿", "当前分析选项有修改。可以保存草稿后下次继续。",
            buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save,
        )
        if choice == buttons.Discard:
            try:self._clear_recovery()
            except (OSError,RuntimeError,ProjectError) as exc:
                self.report(f"无法放弃恢复草稿：{exc}");return False
            return True
        return choice == buttons.Save and self.save_draft()

    def save_draft(self):
        if self._recovery_error:
            self.report("原草稿未完整恢复，不能用当前不完整状态覆盖。请找回缺失的来源或结果，再重新载入草稿。");return False
        if not self.idle():
            return False
        try:
            draft = self.page.capture_analysis_draft()
            if not draft:
                return False
            codec = PayloadCodec(self.root)
            encoded = codec.encode(draft)
            if codec.arrays:
                raise ProjectError("草稿应引用已有来源。")
            self.data.save_draft("professional", self.kinds[0], json.loads(dumps(encoded)))
            self.saved_state = self.edit_state();self._clear_recovery();self._recovery_error=False
            self.page.log_panel.append("当前分析草稿已保存。")
            return True
        except (OSError, ProjectError, ValueError) as exc:
            self.report(exc)
            return False

    def load_draft(self, *, quiet=False):
        if not self.idle():return
        durable=self.data.load_draft("professional",self.kinds[0])
        recovery=self.data.load_draft("professional_recovery",self.kinds[0]) or {}
        recovered=recovery.get("draft") if quiet and recovery.get("base")==self._draft_digest(durable) else None
        if durable is None and recovered is None:
            if not quiet:self.report("当前页面没有已保存的分析草稿。")
            return
        self._restoring=True;self._draft_timer.stop()
        try:
            def restore(encoded):
                self.page.restore_analysis_draft(PayloadCodec(self.root).decode(loads(dumps(encoded))))
            if durable is not None and recovered is None:
                restore(durable);self.saved_state=self.edit_state()
            elif recovered is not None:
                # Preserve current durable version if recovery followed a crash, so
                # subsequent “Discard” reopens the durable snapshot, not recovery.
                if durable is not None:
                    restore(durable);self.saved_state=self.edit_state()
                restore(recovered);self._checkpoint_state=dumps(recovered)
                self.page.log_panel.append("已恢复上次意外结束前的分析草稿；保存后才会替换正式草稿。")
            self._recovery_error=False
            self._refresh_graphs()
        except (OSError,ProjectError,ValueError,KeyError,IndexError,TypeError) as exc:
            self._recovery_error=True
            self.report(f"部分草稿来源或版本不可用，原草稿已保留：{exc}")
        finally:self._restoring=False

def write_formatted(writer, image, python, output, progress=None):
    from processing.figure_export import image_output
    with image_output(image, code=python, write_images=not python or bool(image)):
        if writer is not None:
            return writer(output, progress)


def write_ellipse_export(output, progress, *, inputs, fits, qwp, qwp_rows, options, overlays,
                         normalize, measurement, image_size, colors, metric,legacy_links=None):
    from processing.polarization_tasks import export_polarization_package
    return export_polarization_package(
        output, fits, inputs, qwp, qwp_rows, options["export_excel"], options["export_polar"],
        options["export_fit_curve"], options["export_ellipse"], options["export_handedness"],
        options["export_overlay"], overlays, normalize, measurement, image_size, colors, metric,
        progress=progress,legacy_links=legacy_links,
    )


def write_ellipse_batch(root, groups, options, python, image, output, progress=None, *, comparison=(),compare_normalize=True,compare_size=(8.2,5.2),incomplete=()):
    from utils.windows_paths import disk
    from application.project_plot_exports import append_plot_outputs
    from processing.figure_export import image_output
    from utils.acquisition_naming import sanitize_filename_component

    for index, (label, version, settings, renderer) in enumerate(groups, 1):
        component = sanitize_filename_component(label, default="实验组", max_length=38)
        directory = output / f"{index:02d}-{component}"
        disk(directory).mkdir()
        if progress:
            progress(index - 1, len(groups), f"正在导出 {label}")
        has_legacy = settings.get("has_content",any(options.values()))
        if python or image:
            variant = "normalized" if settings["normalize"] else "raw"
            requests = [{"kind": "ellipse", "id": version, "series": f"curve:0:{series}:{variant}",
                         "points": series == "observed"} for series in ("observed", "fitted")]
            with image_output(image or None, code=python, write_images=not python or bool(image)) as packages:
                if has_legacy:
                    renderer(directory, None)
            if python and not packages:
                append_plot_outputs(root, None, requests, {"title": label, "size": settings["size"]},
                                    True, None, directory)
        elif has_legacy:
            renderer(directory, None)


    if comparison:
        from processing.ellipse_compare import write_comparison
        with image_output(image or None,code=python,write_images=not python or bool(image)):
            write_comparison(output/"多实验类型对比图",comparison,compare_normalize,compare_size)
    disk(output/"实验组清单.json").write_text(json.dumps({"groups":[{"name":l,"version":v} for l,v,_,__ in groups],"incomplete":list(incomplete)},ensure_ascii=False,indent=2),encoding="utf8")


def write_chi2_export(output, progress, *, records):
    from processing.nonlinear_fit import export_chi2_workbook
    return export_chi2_workbook(records, output / "sample_effective_chi2.xlsx", progress=progress,
                                reserve_description_sheet=True)


def write_fit_export(output, progress, *, result, records, config, options):
    from processing.nonlinear_fit import export_fit_package
    return export_fit_package(result, records, config, output, progress=progress, **options)
