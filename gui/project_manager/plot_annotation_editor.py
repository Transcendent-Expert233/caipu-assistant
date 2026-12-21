"""Edit one annotation in a disposable preview of the current scientific figure."""
from copy import deepcopy
from math import degrees, isfinite, radians

from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDialog, QFormLayout,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.plot_styles import PRESETS
from gui.widgets.plot_canvas import FigureCanvasQTAgg
from processing.plot_render import draw_annotation, render_figure


def annotation_fonts():
    return tuple(dict.fromkeys(style[1]["font"] for style in PRESETS.values()))


def position_at(axis, point, *, relative=False, polar=False, unit="deg"):
    """Pixel coordinates are Matplotlib display coordinates, not Qt logical pixels."""
    x, y = (axis.transAxes if relative else axis.transData).inverted().transform(point)
    if polar and not relative and unit == "deg":
        x = degrees(x)
    if not (isfinite(x) and isfinite(y)):
        raise ValueError("当前位置不能转换为有效坐标，请重新定位。")
    return float(x), float(y)


def choose_value(combo, key):
    combo.setCurrentIndex(max(0, combo.findData(key)))


def _combo(entries, initial=None):
    box = QComboBox()
    for key, label in entries:
        box.addItem(label, key)
    choose_value(box, initial)
    return box


class AnnotationEditor(QDialog):
    def __init__(self, manager, item, index=None):
        super().__init__(manager)
        self.setWindowTitle("标注属性")
        self.resize(940, 560)
        self.manager, self.original = manager, deepcopy(item)
        self.polar, self.unit = manager.polar, item.get("angle_unit", manager.unit)
        self.series = manager.series
        self.spec = dict(manager.spec, annotations=[a for n, a in enumerate(manager.annotations) if n != index])
        self._artists, self._last_good = [], None
        self._picking = None
        self.fields, self.result_item = {}, None
        self.timer = QTimer(self, singleShot=True, interval=120)
        self.timer.timeout.connect(self.refresh_preview)
        outer = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        controls = QWidget()
        self.form = QFormLayout(controls)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        scroll.setWidget(controls)
        split.addWidget(scroll)

        self.kind = _combo(manager.kinds.items(), item.get("kind"))
        self.form.addRow("类型", self.kind)
        self.side = _combo([("left", "左 Y 轴"), ("right", "右 Y 轴")], item.get("side"))
        self.form.addRow("数据参考轴", self.side)
        self.mode = _combo([("data", "坐标轴数据"), ("axes_fraction", "绘图区相对位置（%）")],
                           item.get("coordinate_mode", "data") if item.get("kind") == "text" else "data")
        self._previous_mode = self.mode.currentData()
        self.form.addRow("位置参考", self.mode)
        for key, title, default in (("x", "X", 0), ("y", "Y", 0), ("x2", "终点 X", 0), ("y2", "终点 Y", 0),
                                    ("text", "标注文字", ""), ("width", "线宽", 1),
                                    ("alpha", "透明度（0–1）", 1), ("font_size", "字号", 11)):
            value = item.get(key, default)
            if key in {"x", "y"} and self._previous_mode == "axes_fraction":
                value = format(100 * value, ".15g")
            self.fields[key] = QLineEdit(str(value))
            self.form.addRow(title, self.fields[key])
        self.font = _combo([("", "跟随当前绘图样式")] + [(v, v) for v in annotation_fonts()], item.get("font"))
        self.form.addRow("标注字体", self.font)
        self.line = _combo([("-", "实线"), ("--", "虚线"), ("-.", "点划线"), (":", "点线")], item.get("line", "--"))
        self.form.addRow("线型", self.line)
        self.align = _combo([("left", "左对齐"), ("center", "居中"), ("right", "右对齐")], item.get("align"))
        self.form.addRow("文字对齐", self.align)
        self.color = QPushButton(item.get("color", "#444444"))
        self.color.setAutoDefault(False)
        self.color.clicked.connect(self._color)
        self.form.addRow("颜色", self.color)
        self.pick = QPushButton("鼠标重新定位")
        self.pick_end = QPushButton("定位线段终点")
        for btn, endpoint in ((self.pick, "start"), (self.pick_end, "end")):
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda checked=False, which=endpoint: self.begin_pick(which))
            self.form.addRow(btn)

        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        preview_layout.addWidget(QLabel("当前图形预览（仅编辑草稿）"))
        self.figure = Figure()
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setMinimumSize(240, 200)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        preview_layout.addWidget(self.canvas, 1)
        split.addWidget(preview)
        split.setStretchFactor(1, 1)
        split.setSizes([335, 550])
        self.status = QLabel()
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        outer.addWidget(self.actions)
        self.actions.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        self.actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.actions.accepted.connect(self.accept)
        self.actions.rejected.connect(self.reject)
        self.canvas.mpl_connect("button_press_event", self._clicked)
        self.canvas.mpl_connect("key_press_event", self._canvas_key)
        render_figure(self.spec, self.series, self.figure, display_dpi=100 * self.canvas.device_pixel_ratio)
        self.axes = {"left": self.figure.axes[0], "right": self.figure.axes[-1]}
        for ax, (xlim, ylim) in zip(self.figure.axes, manager.ranges):
            ax.set_xlim(xlim)
            ax.set_ylim(ylim)
        # The current axis limits need not equal the saved limits after a toolbar zoom.
        self.side.model().item(1).setEnabled(self.axes["right"] is not self.axes["left"])
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.side.currentIndexChanged.connect(self._changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        for box in (self.font, self.line, self.align):
            box.currentIndexChanged.connect(self._changed)
        for edit in self.fields.values():
            edit.textChanged.connect(self._changed)
        self._layout()
        try:
            self._initial = self.values()
        except ValueError:
            self._initial = None
        self.refresh_preview()

    def _color(self):
        chosen = QColorDialog.getColor(QColor(self.color.text()), self)
        if chosen.isValid():
            self.color.setText(chosen.name())
            self._changed()

    def _kind_changed(self, *_):
        if self.kind.currentData() != "text" and self.mode.currentData() != "data":
            choose_value(self.mode, "data")
        self._changed()

    def _active(self):
        k = self.kind.currentData()
        return {name for name, enabled in {
            "x": k not in {"horizontal", "circle"}, "y": k not in {"vertical", "radial"},
            "x2": k == "segment", "y2": k == "segment", "text": k in {"text", "peak"},
            "alpha": True, "width": k != "text", "font_size": k in {"text", "peak"},
        }.items() if enabled}

    def _quantity(self, coord):
        options = self.spec["settings"]["axes"][coord]
        relevant = [s for s in self.series if s["visible"] and (coord == "x" or s["side"] == coord)]
        fields = [s["x_field" if coord == "x" else "y_field"] for s in relevant]
        physical = {(f["label"], f["unit"]) for f in fields}
        normalized = self.polar and coord != "x" and self.spec["settings"].get("polar_normalization", "none") != "none"
        label = " / ".join(dict.fromkeys(f["label"] for f in fields))
        unit = fields[0]["unit"] if len(physical) == 1 else ""
        if not normalized:
            label = options.get("label") or label
            unit = options.get("unit") or unit
        if self.polar and coord == "x":
            unit = "°" if self.unit == "deg" else "rad"
        if normalized:
            unit = "无量纲"
        name = ("角度" if self.polar else "X 轴") if coord == "x" else (
            "径向" if self.polar else "右 Y 轴" if coord == "right" else "左 Y 轴")
        if unit in {"deg", "degrees"}:
            unit = "°"
        if not label and not unit:
            return name + "数据坐标"
        result = f"{name} · {label}" if label else name
        if unit:
            result += f"（{unit}）"
        if coord != "x" and any(s.get("y_offset", 0) for s in relevant):
            result += "，含偏移的显示值"
        return result

    def _layout(self):
        active = self._active()
        for key, widget in self.fields.items():
            self.form.setRowVisible(widget, key in active)
        k, rel = self.kind.currentData(), self._relative()
        self.form.setRowVisible(self.mode, k == "text")
        self.form.setRowVisible(self.font, k in {"peak", "text"})
        self.form.setRowVisible(self.align, k in {"peak", "text"})
        self.form.setRowVisible(self.line, k != "text")
        self.form.setRowVisible(self.side, not rel and not self.polar and
                                (self.axes["right"] is not self.axes["left"] or self.side.currentData() == "right"))
        self.form.setRowVisible(self.pick_end, k == "segment")
        xlabel = "距绘图区左边界（%）" if rel else self._quantity("x")
        ylabel = "距绘图区下边界（%）" if rel else self._quantity(self.side.currentData())
        for key, value in (("x", xlabel), ("y", ylabel), ("x2", "终点 · " + xlabel), ("y2", "终点 · " + ylabel)):
            self.form.labelForField(self.fields[key]).setText(value)

    def _relative(self):
        return self.kind.currentData() == "text" and self.mode.currentData() == "axes_fraction"

    def _changed(self, *_):
        self._layout()
        self.timer.start()

    def _set_xy(self, x, y, endpoint="start", precision=15):
        for key, number in zip(("x2", "y2") if endpoint == "end" else ("x", "y"), (x, y)):
            self.fields[key].setText("" if number is None else format(number, f".{precision}g"))

    def _mode_changed(self, *_):
        was, now = self._previous_mode, self.mode.currentData()
        self._previous_mode = now
        if was == now:
            return
        axis = self.axes[self.side.currentData()]
        try:
            x, y = (float(self.fields[key].text()) for key in ("x", "y"))
            if was == "axes_fraction":
                point = axis.transAxes.transform((x/100, y/100))
            else:
                point = axis.transData.transform((radians(x) if self.polar and self.unit == "deg" else x, y))
            x, y = position_at(axis, point, polar=self.polar, unit=self.unit, relative=now == "axes_fraction")
            if now == "axes_fraction":
                if not all(-1e-9 <= v <= 1+1e-9 for v in (x, y)):
                    raise ValueError()
                x, y = (100 * min(1, max(0, v)) for v in (x, y))
            self._set_xy(x, y)
        except (ValueError, OverflowError):
            self._set_xy(None, None)
        self._changed()

    def values(self):
        active = self._active()
        item = dict(self.original)
        try:
            numbers = {k: float(self.fields[k].text()) for k in active - {"text"}}
        except ValueError:
            raise ValueError("请输入有效数值，或使用鼠标在预览中重新定位。") from None
        if not all(isfinite(n) for n in numbers.values()):
            raise ValueError("坐标与样式数值必须有限。")
        if not (0 <= numbers["alpha"] <= 1 and 0 < numbers.get("width", 1) <= 40 and
                5 <= numbers.get("font_size", 11) <= 72):
            raise ValueError("透明度须为 0–1，线宽大于 0 且不超过 40，字号为 5–72。")
        relative = self._relative()
        if relative:
            if not all(0 <= numbers[k] <= 100 for k in ("x", "y")):
                raise ValueError("绘图区相对位置须在 0%–100% 之间；也可以用鼠标定位。")
            for k in ("x", "y"):
                numbers[k] /= 100
        else:
            axis = self.axes[self.side.currentData()]
            if self.side.currentData() == "right" and axis is self.axes["left"]:
                raise ValueError("当前没有可见的右 Y 轴；请先选择有效的数据参考轴。")
            for key in active & {"x", "x2", "y", "y2"}:
                if getattr(axis, "get_" + key[0] + "scale")() == "log" and numbers[key] <= 0:
                    raise ValueError("对数轴的数据坐标必须大于零。")
        item.update(numbers, kind=self.kind.currentData(), color=self.color.text(),
                    side="left" if self.polar or relative else self.side.currentData(),
                    line=self.line.currentData(), align=self.align.currentData(), visible=item.get("visible", True))
        if "text" in active:
            item["text"] = self.fields["text"].text()
            # Matplotlib parses math lazily during drawing. Check it before replacing
            # the previous overlay so an incomplete formula cannot destroy the preview.
            if "$" in item["text"]:
                from matplotlib.cbook import is_math_text
                from matplotlib.mathtext import MathTextParser
                if is_math_text(item["text"]):
                    try:
                        MathTextParser("path").parse(item["text"], dpi=100)
                    except ValueError:
                        raise ValueError("数学公式不完整，请检查标注文字。") from None
        if self.polar and not relative:
            item["angle_unit"] = self.unit
        elif relative:
            item.pop("angle_unit", None)
        if relative:
            item["coordinate_mode"] = "axes_fraction"
        else:
            item.pop("coordinate_mode", None)
        if self.font.currentData() and "text" in active:
            item["font"] = self.font.currentData()
        else:
            item.pop("font", None)
        return item

    def refresh_preview(self):
        self.timer.stop()
        try:
            item = self.values()
            if item != self._last_good:
                # Render before retiring the previous overlay. A failed edit keeps it intact.
                artists = draw_annotation(item, self.axes, self.polar, self.unit, self.spec["settings"])
                old_artists, self._artists = self._artists, artists
                for old in old_artists:
                    old.remove()
                self._last_good = item
                self.canvas.draw_idle()
            note = "点击预览图定位，按 Esc 退出定位。" if self._picking else (
                "相对位置以绘图区的外接矩形为准。" if self._relative() else "预览使用当前绘图的数据和显示范围。")
            if not item.get("visible", True):
                note += " 此标注当前已隐藏。"
            self.status.setText(note)
            self.actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
            return True
        except (ValueError, TypeError, OverflowError) as exc:
            self.status.setText(str(exc))
            self.actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return False

    def begin_pick(self, which):
        self._picking = which
        self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        self.canvas.setFocus()
        self.status.setText("请在预览图中点击目标位置，按 Esc 可取消定位。")

    def _stop_pick(self):
        self._picking = None
        self.canvas.unsetCursor()

    def _canvas_key(self, event):
        if event.key == "escape" and self._picking:
            self._stop_pick()
            self.refresh_preview()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._picking:
            self._stop_pick()
            self.refresh_preview()
            event.accept()
            return
        super().keyPressEvent(event)

    def _clicked(self, event):
        if not self._picking or event.button != 1 or event.x is None or event.y is None:
            return
        axis = self.axes[self.side.currentData()]
        relative = self._relative()
        if (not axis.bbox.contains(event.x, event.y) or
                (not relative and (event.inaxes is None or not axis.patch.contains_point((event.x, event.y))))):
            return
        try:
            x, y = position_at(axis, (event.x, event.y), relative=relative, polar=self.polar, unit=self.unit)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if relative:
            x, y = 100*x, 100*y
        self._set_xy(x, y, self._picking, precision=7)
        self._stop_pick()
        self.refresh_preview()

    def accept(self):
        if self.refresh_preview():
            if "kind" in self.original and self._initial == self._last_good:
                self.result_item = dict(self.original)
            else:
                self.result_item = self._last_good
            super().accept()
