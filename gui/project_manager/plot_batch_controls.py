"""Qt controls for atomic field and visibility updates on existing plot layers."""
from copy import deepcopy

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QMessageBox, QWidget

from application.plot_batch import common_fields, field_change_effects
from application.project_plots import IR, WAVELENGTH
from application.project_service import ProjectService
from gui.widgets.message_boxes import ask_yes_no
from infrastructure.project.files import ProjectError

def _reload_ir(root, refs, progress=None):
    """Resolve only explicitly approved raw spectra, preserving the pinned frame/mean."""
    loaded = []
    with ProjectService._open_locked(root, recover_files=False, refresh_spectra=False) as project:
        cache = {}
        for i, ref in enumerate(refs):
            if progress:
                progress(i, len(refs), str(ref.get("series", "")))
            base = (ref["id"], ref.get("sha256"), ref["nir"], ref.get("series") == "mean")
            if base not in cache:
                cache[base] = {d.source.get("series"): d for d in project.plots.datasets(ref)
                               if d.source.get("id") == ref["id"]}
            same = cache[base].get(ref.get("series"))
            if same is None or "ir" not in same.fields:
                raise ProjectError("不能按原始 SPE 身份、帧编号和已确认的 NIR 恢复波数。未修改图层。")
            loaded.append(same)
    return loaded


class BatchPlotControls:
    def _global_field_control(self, column):
        self.global_x_box = QComboBox()
        self.global_x_box.setToolTip("一次修改全部图层（含隐藏图层）的横坐标；不改变源光谱。")
        if self.kind != "polar":
            section = QWidget()
            form = QFormLayout(section)
            form.setContentsMargins(0, 0, 0, 0)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.addRow("横坐标字段（全图）", self.global_x_box)
            self.field_scope_note = QLabel()
            self.field_scope_note.setWordWrap(True)
            form.addRow(self.field_scope_note)
            column.addWidget(section)
        else:
            self.global_x_box.setParent(self)
            self.global_x_box.hide()
        self.global_x_box.activated.connect(lambda _: self._field_activated(self.global_x_box, "x_key", True))

    def _selected_field_controls(self, form):
        self.layer_x_box, self.layer_y_box = QComboBox(), QComboBox()
        form.addRow("角度字段" if self.kind == "polar" else "X 数据字段", self.layer_x_box)
        form.addRow("径向字段" if self.kind == "polar" else "Y 数据字段", self.layer_y_box)
        self.layer_x_box.activated.connect(lambda _: self._field_activated(self.layer_x_box, "x_key", False))
        self.layer_y_box.activated.connect(lambda _: self._field_activated(self.layer_y_box, "y_key", False))

    def _field_combo(self, combo, key, rows):
        polar_angle = self.kind == "polar" and key == "x_key"
        combo._caipu_nir_index = -1
        choices = common_fields(self.datasets, rows, polar_angle=polar_angle)
        blocker = QSignalBlocker(combo)
        combo.clear()
        active = tuple(self.spec["layers"][i][key] for i in rows)
        chosen = -1
        combo._caipu_choices = {}
        for token, opt in choices.items():
            combo.addItem(opt.caption, token)
            combo.setItemData(combo.count() - 1, opt.caption, Qt.ItemDataRole.ToolTipRole)
            combo._caipu_choices[token] = opt.keys
            if opt.keys == active:
                chosen = combo.count() - 1
        # This is a request to resolve missing metadata, not a synthetic field.
        if rows and key == "x_key" and self.kind == "cartesian":
            missing = []
            for row in rows:
                ds = self.datasets[row]
                if ds is None:
                    break
                defined = [k for k, f in ds.fields.items() if (f.label, f.dimension, f.unit) == (IR.label, IR.dimension, IR.unit)]
                if len(defined) == 1:
                    continue
                if not defined and ds.source.get("kind") == "spectrum" and "wavelength" in ds.fields:
                    missing.append(row)
                else:
                    break
            else:
                if missing:
                    combo.addItem("红外波数（cm⁻¹；需补充 NIR）")
                    combo._caipu_nir_index = combo.count() - 1
        missing_layers = [self.spec["layers"][i]["label"] for i in rows if self.datasets[i] is None]
        placeholder = ("来源缺失：" + "、".join(missing_layers[:3]) if missing_layers else
                       "没有共同字段" if rows and not combo.count() else "多个值" if rows else "未选择图层")
        combo.setPlaceholderText(placeholder)
        combo.setToolTip(("无法整体修改；下列图层数据缺失：" + "、".join(missing_layers)) if missing_layers else
                         "全图切换包括暂时隐藏的图层。" if combo is self.global_x_box else "仅修改所选图层。")
        if combo is self.global_x_box and self.kind != "polar":
            reasons = []
            if missing_layers:
                reasons.append("来源缺失：" + "、".join(missing_layers))
            elif any(any((f.label, f.unit, f.dimension) in {
                            (IR.label, IR.unit, IR.dimension), (WAVELENGTH.label, WAVELENGTH.unit, WAVELENGTH.dimension)}
                        for f in self.datasets[i].fields.values()) for i in rows):
                for field in (IR, WAVELENGTH):
                    if field is IR and combo._caipu_nir_index >= 0:
                        continue  # An explicitly confirmed NIR can resolve all of these.
                    lacking = []
                    for i in rows:
                        flds = self.datasets[i].fields.values()
                        if not any((f.label, f.unit, f.dimension) == (field.label, field.unit, field.dimension) for f in flds):
                            lacking.append(self.spec["layers"][i]["label"])
                    if lacking:
                        reasons.append(f"{len(lacking)} 个图层没有可核实的{field.label}字段：" + "、".join(lacking))
            self.field_scope_note.setVisible(bool(reasons))
            if reasons:
                detail = "\n".join(reasons)
                self.field_scope_note.setText(detail if len(detail) < 94 else detail[:90] + "…（悬停查看完整名单）")
                self.field_scope_note.setToolTip(detail)
                combo.setToolTip(detail)
        combo.setCurrentIndex(chosen)
        if chosen >= 0:
            combo.setToolTip(combo.currentText() + "\n" + combo.toolTip())
        combo.setEnabled(bool(combo.count()))
        del blocker

    def _field_activated(self, combo, key, global_scope):
        if self._painting:
            return
        rows = list(range(len(self.datasets))) if global_scope else self.selected_rows()
        if not rows:
            return
        if combo.currentIndex() == getattr(combo, "_caipu_nir_index", -1) and combo.currentIndex() >= 0:
            self._supply_ir(rows)
        else:
            selected = combo._caipu_choices.get(combo.currentData())
            if selected and len(selected) == len(rows):
                if self._apply_fields(rows, key, selected):
                    return
        self._sync_field_controls()

    def _sync_field_controls(self):
        if self.kind == "cartesian":
            self._field_combo(self.global_x_box, "x_key", list(range(len(self.datasets))))
        rows = self.selected_rows()
        self._field_combo(self.layer_x_box, "x_key", rows)
        self._field_combo(self.layer_y_box, "y_key", rows)

    def _supply_ir(self, rows):
        if not self._idle():
            return
        indices = [i for i in rows if self.datasets[i].source.get("kind") == "spectrum" and "ir" not in self.datasets[i].fields]
        if not indices:
            return
        nir = float(self.data.settings()["nir_wavelength_nm"])
        if not ask_yes_no(self, "缺少 NIR 波长",
                          f"{len(indices)} 个原始谱图层不能直接切换为红外波数。是否使用项目默认 NIR 波长 {nir:g} nm 重新读取这些来源？"
                          "选择否将保留当前绘图。"):
            return
        pin = self.spec
        project_root = self.root_path
        data = list(self.datasets)
        refs = [{**pin["layers"][i]["source"], "nir": nir, "keep_detector_order": True} for i in indices]

        def apply(new):
            if self.root_path != project_root or self.spec is not pin or len(new) != len(indices):
                return
            for idx, ds in zip(indices, new):
                data[idx] = ds
            keys = []
            for idx in rows:
                supported = [k for k, f in data[idx].fields.items()
                             if (f.label, f.dimension, f.unit) == (IR.label, IR.dimension, IR.unit)]
                if len(supported) != 1:
                    QMessageBox.warning(self, "横坐标字段", "补充 NIR 后仍不能唯一确定所有图层的红外波数字段。")
                    return
                keys.append(supported[0])
            self._apply_fields(rows, "x_key", keys, datasets=data, update_sources=indices)

        self._worker(_reload_ir, refs, on_result=apply, title="补充红外波数坐标")

    def _apply_fields(self, rows, key, keys, *, datasets=None, update_sources=()):
        candidate = deepcopy(self.spec)
        for i, value in zip(rows, keys, strict=True):
            candidate["layers"][i][key] = value
        for i in update_sources:
            candidate["layers"][i]["source"] = dict(datasets[i].source)
        return self.commit_candidate(candidate, datasets)

    def _guard_fields(self, candidate, datasets):
        if len(candidate["layers"]) != len(self.spec["layers"]):
            return True
        # Different source or order is not a field edit. A confirmed NIR
        # enrichment preserves source identity (kind, id/path, series).
        def identity(layer):
            source = layer["source"]
            return tuple(source.get(k) for k in ("kind", "id", "path", "series"))
        if any(identity(a) != identity(b) for a, b in zip(self.spec["layers"], candidate["layers"])):
            return True
        notes = field_change_effects(self.spec, candidate, datasets)
        # A professional result may carry a generated, field-dependent legend.
        # The optional display helper never overwrites a manually edited legend.
        from application import project_plots
        auto_legend = getattr(project_plots, "refresh_field_legend", None)
        if auto_legend is not None:
            for old, new, data in zip(self.spec["layers"], candidate["layers"], datasets):
                if old["y_key"] != new["y_key"] and data is not None:
                    auto_legend(new, data)
        return not notes or ask_yes_no(self, "坐标字段变化", "\n".join(notes) + "\n确定继续？选择否将完整保留原图。")

    def copy_layer(self):
        rows = self.selected_rows()
        if not rows:
            return
        candidate = deepcopy(self.spec)
        datasets = list(self.datasets)
        insert = rows[-1] + 1
        copies = [deepcopy(self.spec["layers"][row]) for row in rows]
        used = {layer["label"] for layer in self.spec["layers"]}
        for layer in copies:
            base = layer["label"]
            label = f"{base} (copy)"
            count = 2
            while label in used:
                label = f"{base} (copy {count})"
                count += 1
            used.add(label)
            layer["label"] = label
        candidate["layers"][insert:insert] = copies
        datasets[insert:insert] = [self.datasets[row] for row in rows]
        return self.commit_candidate(candidate, datasets, list(range(insert, insert+len(rows))))
