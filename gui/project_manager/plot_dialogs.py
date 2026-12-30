"""Editors for per-layer mappings, appearance and axis settings."""

from copy import deepcopy
from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QColorDialog, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from processing.plot_render import LINE_STYLES, MARKERS, CJK_FONTS

ROLE = Qt.ItemDataRole.UserRole
MODE_OPTIONS = [("line","折线图"),("points","散点图"),("both","点线图"),("bars","柱状图"),("arrow","方向箭头")]
MARKER_OPTIONS = list(zip(MARKERS, ("圆形","方形","向上三角形","向下三角形","菱形","加号","叉号","小圆点","星形")))
LEGEND_OPTIONS = [("best","自动（最佳位置）"),("upper right","右上"),("upper left","左上"),("lower right","右下"),("lower left","左下"),("center right","右侧"),("center left","左侧"),("upper center","上方"),("lower center","下方"),("center","中央")]

class LegendDialog(QDialog):
    def __init__(self,parent,settings):
        super().__init__(parent)
        self.setWindowTitle("图例快捷设置")
        layout=QVBoxLayout(self)
        form=QFormLayout()
        self.position=choice(LEGEND_OPTIONS,"best" if settings.get("legend")=="none" else settings.get("legend","best"))
        self.visible=check(settings.get("legend_visible",settings.get("legend")!="none"))
        self.columns=QSpinBox()
        self.columns.setRange(1,10)
        self.columns.setValue(settings.get("legend_columns",1))
        self.size=real(settings.get("legend_size") or settings["font_size"],5,72)
        self.frame=check(settings.get("legend_frame",True))
        for caption,widget in (("显示图例",self.visible),("图例位置",self.position),("列数",self.columns),("字号（pt）",self.size),("边框",self.frame)):
            form.addRow(caption,widget)
        layout.addLayout(form)
        _actions(self,layout)

    def value(self):
        return {"legend":self.position.currentData(),"legend_visible":self.visible.isChecked(),"legend_columns":self.columns.value(),"legend_size":self.size.value(),"legend_frame":self.frame.isChecked()}



def _actions(dialog, layout):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)


def choice(items, active):
    combo = QComboBox()
    for key, label in items:
        combo.addItem(label, key)
    combo.setCurrentIndex(max(0, combo.findData(active)))
    return combo


def check(active):
    field = QCheckBox()
    field.setChecked(active)
    return field


def real(value, minimum, maximum, decimals=2):
    spin = QDoubleSpinBox()
    spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    return spin


def field_combo(fields, active):
    combo=choice([(key, f"{field.label} ({field.unit})" if field.unit else field.label) for key,field in fields.items()],active)
    for i,key in enumerate(fields):combo.setItemData(i,str(key),Qt.ItemDataRole.ToolTipRole)
    return combo


def select_series(parent, groups, *, polar=False, guard=None):
    from .plot_import_controls import CheckRanges
    dialog = QDialog(parent)
    dialog.setWindowTitle("选择系列与字段")
    dialog.resize(720, 535)
    column = QVBoxLayout(dialog)
    items = QListWidget()
    items.setTextElideMode(Qt.TextElideMode.ElideNone)
    items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    column.addWidget(items)
    row_datasets = []
    selected_indices = set()
    for group in groups:
        for index, dataset in enumerate(group):
            source = dataset.source
            if polar and (not any(field.dimension == "angle" and field.unit in {"deg", "rad"} for field in dataset.fields.values()) or (source["kind"] == "ellipse" and not str(source.get("series")).startswith("polar:"))):
                continue
            attached = index == 0 or source["kind"] in {"chi2", "fit", "qwp"} or (polar and source["kind"] == "ellipse" and str(source.get("series")).endswith(":raw"))
            if attached:
                selected_indices.add(len(row_datasets))
            row_datasets.append(dataset)
    if not row_datasets:
        QMessageBox.information(parent, "选择数据系列", "所选来源没有当前坐标类型所需的字段。极坐标需要明确的角度单位（deg 或 rad）。")
        dialog.deleteLater()
        return [], None, None, ""
    row = QHBoxLayout()
    all_button, none_button = QPushButton("全选可用系列"), QPushButton("取消勾选全部系列")
    prev, following, page_label = QPushButton("上一页"), QPushButton("下一页"), QLabel()
    for widget in (prev, following, page_label):
        row.addWidget(widget)
    row.addWidget(all_button)
    row.addWidget(none_button)
    row.addStretch()
    column.addLayout(row)
    form = QFormLayout()
    x, y = QComboBox(), QComboBox()
    label = QLineEdit("{name}")
    label.setToolTip("{name} 代表系列名称，{n} 代表序号。")
    form.addRow("批量 X 字段", x)
    form.addRow("批量 Y 字段", y)
    form.addRow("图例命名", label)
    column.addLayout(form)
    note = QLabel("可采用各系列的推荐字段，生成后仍可单独编辑。")
    note.setWordWrap(True)
    column.addWidget(note)
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    def accept():
        if guard is None or guard.allow(layers=len(selected_indices)):
            dialog.accept()
    actions.accepted.connect(accept)
    actions.rejected.connect(dialog.reject)
    column.addWidget(actions)

    def selected():
        return [row_datasets[i] for i in sorted(selected_indices)]

    def populate(*_):
        selected_items = selected()
        n = len(selected_items)
        total = n + (guard.existing if guard else 0)
        notice = "（图层较多，绘图及交互可能变慢）" if n and total > 50 else ""
        note.setText(f"已选 {n:,} 个系列，预计全图 {total:,} 个图层{notice}。可采用各系列的推荐字段。")
        preferred = (None, None)
        shared = {}
        if selected_items:
            first = selected_items[0]
            shared = {key: value for key, value in first.fields.items()
                      if all(key in item.fields and
                             (value.unit, value.dimension) == (item.fields[key].unit, item.fields[key].dimension)
                             for item in selected_items)}
            if len(selected_items) == 1:
                preferred = first.preferred
        for combo, key in zip((x, y), preferred):
            committed = combo.currentData()
            combo.clear()
            combo.addItem("使用各系列的推荐字段", None)
            for field_key, field in shared.items():
                if polar and combo is x and (field.dimension != "angle" or field.unit not in {"deg", "rad"}):
                    continue
                combo.addItem(f"{field.label} ({field.unit})" if field.unit else field.label, field_key)
                from processing.excel_fields import describe
                meaning=describe(field_key);combo.setItemData(combo.count()-1,str(field_key)+" · "+meaning.role+" "+meaning.note,Qt.ItemDataRole.ToolTipRole)
            combo.setCurrentIndex(max(0, combo.findData(committed or key)))

    ranges = CheckRanges(items)
    dialog.finished.connect(ranges.detach)
    page = 0
    page_size = 150
    def show_page(delta=0):
        nonlocal page
        ranges.reset()
        page = min(max(page+delta,0),(len(row_datasets)-1)//page_size)
        offset = page*page_size
        from PySide6.QtCore import QSignalBlocker
        from gui.widgets.action_icons import icon
        icons = {"spectrum": "file_spe", "workbook": "file_excel", "external": "file_excel",
                 "processing": "processing_result", "peak": "processing_result", "fit": "analysis_result",
                 "chi2": "analysis_result", "ellipse": "analysis_result", "qwp": "analysis_result"}
        with QSignalBlocker(items):
            items.clear()
            for idx, ds in enumerate(row_datasets[offset:offset+page_size],offset):
                src = ds.source
                title = ds.name
                if src["kind"] == "ellipse" and str(src.get("series")).startswith(("curve:", "polar:")):
                    title += " · " + ("归一化尺度" if str(src.get("series")).endswith(":normalized") else "原始尺度")
                item = QListWidgetItem(title)
                item.setToolTip(f"{ds.name}\n{src.get('id') or src.get('path')}\n{src.get('series')}")
                if src["kind"] in icons:
                    item.setIcon(icon(icons[src["kind"]]))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if idx in selected_indices else Qt.CheckState.Unchecked)
                items.addItem(item)
        prev.setEnabled(page > 0)
        following.setEnabled(offset+page_size < len(row_datasets))
        page_label.setText(f"{page+1}/{1+(len(row_datasets)-1)//page_size} 页 · {len(row_datasets):,} 个系列")

    def set_rows(indices, state):
        ranges.set_rows(indices, state)
        global_rows = (page*page_size+i for i in indices)
        if state:
            selected_indices.update(global_rows)
        else:
            selected_indices.difference_update(global_rows)

    def set_checks(state):
        if state:
            selected_indices.update(range(len(row_datasets)))
        else:
            selected_indices.clear()
        ranges.set_rows(range(items.count()),state)
        populate()

    def keyboard_change(item):
        idx = page*page_size+items.row(item)
        if item.checkState() == Qt.CheckState.Checked:
            selected_indices.add(idx)
        else:
            selected_indices.discard(idx)
        populate()

    ranges.toggled.connect(set_rows)
    ranges.finished.connect(populate)
    all_button.clicked.connect(lambda: set_checks(True))
    none_button.clicked.connect(lambda: set_checks(False))
    prev.clicked.connect(lambda: show_page(-1))
    following.clicked.connect(lambda: show_page(1))
    items.itemChanged.connect(keyboard_change)
    show_page()
    populate()
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return [], None, None, ""
        return selected(), x.currentData(), y.currentData(), label.text()
    finally:
        # The modal loop has returned. Release its many item wrappers while the
        # workspace is still alive, including when the caller immediately closes.
        from shiboken6 import delete
        delete(dialog)


class LayerDialog(QDialog):
    def __init__(self, parent, layer, dataset, *, polar=False):
        super().__init__(parent)
        self.layer = layer
        self.setWindowTitle("编辑绘图图层")
        self.setMinimumWidth(440)
        column = QVBoxLayout(self)
        form = QFormLayout()
        column.addLayout(form)
        self.name = QLineEdit(layer["label"])
        self.x = field_combo({key: field for key, field in dataset.fields.items() if not polar or field.dimension == "angle" and field.unit in {"deg", "rad"}}, layer["x_key"])
        self.y = field_combo(dataset.fields, layer["y_key"])
        self.mode = choice([option for option in MODE_OPTIONS if not polar or option[0] in {"line", "points", "both"}], layer["mode"])
        self.line = choice([(key, text) for key, text in zip(LINE_STYLES, ("实线", "虚线", "点划线", "点线"))],
                           layer["line"])
        self.marker = choice(MARKER_OPTIONS, layer["marker"])
        self.width = real(layer["width"], .1, 40)
        self.marker_size = real(layer["marker_size"], .1, 60)
        self.side = choice([("left", "左 Y 轴"), ("right", "右 Y 轴")], "left" if polar else layer["side"])
        self.side.setEnabled(not polar)
        self.visible = check(layer["visible"])
        self.color = QPushButton(layer["color"])
        self.color.clicked.connect(self.choose_color)
        form.addRow("名称 / 图例", self.name)
        form.addRow("X 字段", self.x)
        form.addRow("Y 字段", self.y)
        form.addRow("绘制方式", self.mode)
        form.addRow("线型", self.line)
        form.addRow("数据点形状", self.marker)
        form.addRow("线宽（pt）", self.width)
        form.addRow("数据点大小（pt）", self.marker_size)
        form.addRow("线条颜色", self.color)
        if not polar:
            form.addRow("坐标轴", self.side)
        form.addRow("显示", self.visible)
        def controls():
            mode=self.mode.currentData()
            self.line.setEnabled(mode in {"line","both"})
            self.width.setEnabled(mode in {"line","both","arrow"})
            self.marker.setEnabled(mode in {"points","both"})
            self.marker_size.setEnabled(mode in {"points","both"})
        self.mode.currentIndexChanged.connect(controls)
        controls()
        _actions(self, column)

    def choose_color(self):
        from PySide6.QtGui import QColor
        color = QColorDialog.getColor(QColor(self.color.text()), self)
        if color.isValid():
            self.color.setText(color.name())

    def value(self):
        return {**self.layer, "label": self.name.text().strip(), "x_key": self.x.currentData(),
                "y_key": self.y.currentData(), "mode": self.mode.currentData(), "line": self.line.currentData(),
                "marker": self.marker.currentData(), "width": self.width.value(), "marker_size": self.marker_size.value(),
                "color": self.color.text(), "side": self.side.currentData(), "visible": self.visible.isChecked()}


class PlotSettingsDialog(QDialog):
    def __init__(self, parent, settings, *, fixed_kind=False):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("图形与坐标轴")
        self.setMinimumWidth(465)
        self.start = deepcopy(settings)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        general = QWidget()
        form = QFormLayout(general)
        self.kind = choice([("cartesian", "二维直角坐标"), ("polar", "极坐标")],
                           settings["kind"])
        self.title = QLineEdit(settings["title"])
        self.font = QComboBox()
        self.font.setEditable(True)
        self.font.addItems(["", *CJK_FONTS, "DejaVu Sans", "Arial", "Times New Roman"])
        self.font.setCurrentText(settings["font"])
        self.font_size = QSpinBox()
        self.font_size.setRange(5, 72)
        self.font_size.setValue(settings["font_size"])
        self.width = real(settings["size"][0], 1.5, 40)
        self.height = real(settings["size"][1], 1.5, 40)
        self.size_preset = choice([("custom", "自定义"), ("default", "默认 8.2 × 5.2 英寸"),
                                   ("single", "论文单栏 89 mm"), ("double", "论文双栏 183 mm"),
                                   ("report", "科研报告 16:9")], "custom")
        self.size_preset.currentIndexChanged.connect(self._apply_size)
        self.dpi = QSpinBox()
        self.dpi.setRange(72, 1200)
        self.dpi.setValue(settings["dpi"])
        self.legend = choice(LEGEND_OPTIONS, "best" if settings["legend"]=="none" else settings["legend"])
        self.legend_visible=check(settings.get("legend_visible",settings["legend"]!="none"))
        self.legend_columns = QSpinBox()
        self.legend_columns.setRange(1,10)
        self.legend_columns.setValue(settings.get("legend_columns",1))
        self.legend_size = real(settings.get("legend_size") or settings["font_size"],5,72)
        self.legend_frame = check(settings.get("legend_frame",True))
        self.grid = check(settings["grid"])
        self.polar_display = {}
        if settings["kind"] == "polar":
            for key,caption,default in (("polar_rings","显示同心圆网格",settings["grid"]),
                                         ("polar_spokes","显示角向辐条网格",settings["grid"]),
                                         ("polar_radial_values","显示径向刻度数值",True)):
                self.polar_display[key] = (caption, check(settings.get(key, default)))
        self.minor_grid = check(settings["minor_grid"])
        self.minor_ticks = check(settings["minor_ticks"])
        self.tick_direction = choice([("in", "向内"), ("out", "向外"), ("inout", "两侧")], settings["tick_direction"])
        self.mixed = check(settings["mixed_units"])
        for text, widget in (("图形类型", self.kind), ("标题", self.title), ("字体", self.font),
                             ("字号（pt）", self.font_size), ("尺寸预设", self.size_preset), ("宽（in）", self.width), ("高（in）", self.height),
                             ("图片 DPI", self.dpi), ("显示图例",self.legend_visible), ("图例位置", self.legend), ("图例列数", self.legend_columns), ("图例字号（pt）", self.legend_size), ("图例边框",self.legend_frame), ("主网格", self.grid),
                             ("次网格", self.minor_grid), ("次刻度", self.minor_ticks),
                             ("刻度方向", self.tick_direction), ("已确认同轴混合量纲", self.mixed)):
            if self.polar_display and widget is self.grid:
                for caption, field in self.polar_display.values():
                    form.addRow(caption, field)
            elif not (fixed_kind and widget is self.kind):
                form.addRow(text, widget)
        self.theta_zero = choice([("E", "右侧（东）"), ("N", "上方（北）"), ("W", "左侧（西）"), ("S", "下方（南）")], settings.get("theta_zero", "E"))
        if settings["kind"] == "polar":
            form.addRow("显示角度零点", self.theta_zero)
        tabs.addTab(general, "图形")
        self.axes = {}
        self.range_modes = {}
        for key, name in (("x", "X 轴"), ("left", "左 Y 轴 / 径向"), ("right", "右 Y 轴")):
            if fixed_kind and settings["kind"] == "polar" and key == "right":
                # No page means no Qt owner for its children. Do not construct
                # or read inaccessible controls; retain their saved settings.
                continue
            previous = settings["axes"][key]
            axis = QWidget()
            controls = QFormLayout(axis)
            label, unit = QLineEdit(previous["label"]), QLineEdit(previous["unit"])
            scale = choice([("linear", "线性")] if fixed_kind and settings["kind"] == "polar" and key == "x" else [("linear", "线性"), ("log", "对数")], previous["scale"])
            if settings["kind"] == "polar" and key == "left":
                scale.setToolTip("对数径向轴仅绘制角度与半径都有限、且半径大于零的点；其余点显示为断点，原始数据不变。")
            lower, upper = QLineEdit(), QLineEdit()
            if previous["limits"] is not None:
                lower.setText(str(previous["limits"][0]))
                upper.setText(str(previous["limits"][1]))
            mode = choice([("auto", "自动"), ("manual", "手动")], "auto" if previous["limits"] is None else "manual")
            self.range_modes[key] = mode
            mode.setToolTip("自动按可见数据适应；直角坐标的纵轴只考虑当前 X 显示区间。")
            def toggle_mode(*_, selector=mode, fields=(lower, upper)):
                for field in fields:
                    field.setEnabled(selector.currentData() == "manual")
            mode.currentIndexChanged.connect(toggle_mode)
            toggle_mode()
            lower.setPlaceholderText("手动下限")
            upper.setPlaceholderText("手动上限")
            major, minor = QLineEdit(), QLineEdit()
            for field, value in ((major, previous["major"]), (minor, previous["minor"])):
                field.setPlaceholderText("留空自动")
                if value is not None:
                    field.setText(str(value))
            reverse = check(previous["reverse"])
            def update_spacing(*_, selector=scale, fields=(major, minor)):
                for editor in fields:
                    editor.setEnabled(selector.currentData() == "linear")
                    editor.setToolTip("线性刻度可指定间距，对数刻度按十进制排列。")
            scale.currentIndexChanged.connect(update_spacing)
            update_spacing()
            for description, widget in (("标题（留空读取字段）", label), ("显示单位（留空读取字段）", unit),
                                         ("刻度", scale), ("范围模式", mode), ("下限", lower), ("上限", upper),
                                         ("主刻度间距", major), ("次刻度间距", minor), ("反转方向", reverse)):
                controls.addRow(description, widget)
            tabs.addTab(axis, ("角度轴" if key == "x" else "径向轴") if fixed_kind and settings["kind"] == "polar" else name)
            self.axes[key] = (label, unit, scale, lower, upper, major, minor, reverse)
        _actions(self, layout)

    @staticmethod
    def _number(editor):
        text = editor.text().strip()
        if not text:
            return None
        value = float(text)
        if not isfinite(value):
            raise ValueError("坐标轴设置须为有限数值。")
        return value

    def _apply_size(self):
        kind = self.size_preset.currentData()
        if kind == "custom":
            return
        sizes = {"default": (8.2, 5.2), "single": (89/25.4, 89/25.4 * 0.68),
                 "double": (183/25.4, 183/25.4 * 0.62), "report": (12.8, 7.2)}
        self.width.setValue(sizes[kind][0])
        self.height.setValue(sizes[kind][1])

    def value(self):
        axes = deepcopy(self.start["axes"])
        for key, (label, unit, scale, low, high, major, minor, reverse) in self.axes.items():
            manual = self.range_modes[key].currentData() == "manual"
            limits = (self._number(low), self._number(high)) if manual else (None, None)
            if manual and None in limits:
                raise ValueError("手动范围需要同时填写有效的下限和上限。")
            if (limits[0] is None) != (limits[1] is None):
                raise ValueError("手动范围需要同时填写下限和上限。")
            if limits[0] is not None and not limits[0] < limits[1]:
                raise ValueError("坐标轴下限须小于上限。")
            if scale.currentData() == "log" and limits[0] is not None and limits[0] <= 0:
                raise ValueError("对数轴的下限须大于零。")
            primary, secondary = self._number(major), self._number(minor)
            if any(value is not None and value <= 0 for value in (primary, secondary)):
                raise ValueError("刻度间距须大于零。")
            axes[key] = {**axes[key], "label": label.text().strip(), "unit": unit.text().strip(), "scale": scale.currentData(),
                         "limits": limits if limits[0] is not None else None, "reverse": reverse.isChecked(),
                         "major": primary, "minor": secondary}
        if self.kind.currentData() == "polar" and axes["x"]["scale"] == "log":
            raise ValueError("极坐标角轴使用线性刻度。")
        return {**self.start, **{k:field.isChecked() for k,(_,field) in self.polar_display.items()}, "theta_zero": self.theta_zero.currentData(), "kind": self.kind.currentData(), "title": self.title.text().strip(),
                "font": self.font.currentText().strip(), "font_size": self.font_size.value(),
                "size": [self.width.value(), self.height.value()], "dpi": self.dpi.value(),
                "legend": self.legend.currentData(), "legend_visible": self.legend_visible.isChecked(), "legend_columns": self.legend_columns.value(), "legend_size": self.legend_size.value(), "legend_frame": self.legend_frame.isChecked(), "grid": self.grid.isChecked(), "axes": axes,
                "minor_ticks": self.minor_ticks.isChecked(), "minor_grid": self.minor_grid.isChecked(),
                "tick_direction": self.tick_direction.currentData(), "mixed_units": self.mixed.isChecked()}

    def accept(self):
        try:
            self.value()
        except ValueError as exc:
            QMessageBox.warning(self, "坐标设置", str(exc))
            return
        super().accept()
