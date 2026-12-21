"""Workbook plot routes. Only read already-parsed series; never recompute a fit."""
from dataclasses import dataclass, replace

import numpy as np
from PySide6.QtWidgets import QComboBox, QDialog, QFormLayout, QLabel, QVBoxLayout

from gui.widgets.dialog_buttons import ChineseDialogButtonBox as Buttons
from processing.excel_series import decode
from processing.workbook_profile import metadata_sheet


def identity(ds):
    locator = ds.source.get("series")
    decoded = decode(locator)
    return (decoded[0], dict(decoded[1])) if decoded else (locator, {})


def valid(ds, x, y, mode="cartesian"):
    if x == y or x not in ds.fields or y not in ds.fields:
        return False
    f = ds.fields[x]
    if mode == "polar" and not (f.dimension == "angle" and f.unit in {"deg", "rad"}):
        return False
    a, b = ds.values[x], ds.values[y]
    return len(a) == len(b) and bool(np.any(np.isfinite(a) & np.isfinite(b)))


def usable(ds, mode):
    if ds is None or metadata_sheet(identity(ds)[0]):
        return None
    if valid(ds, *ds.preferred, mode):
        return ds
    # For sparse or wide custom sheets, rule out unpaired axes in linear time.
    masks = {key: np.isfinite(ds.values[key]) for key in ds.fields}
    counts = np.zeros(len(next(iter(masks.values()))), dtype=np.int32)
    for mask in masks.values():
        counts += mask
    for x in dict.fromkeys((ds.preferred[0], *ds.fields)):
        field = ds.fields[x]
        if mode == "polar" and (field.dimension != "angle" or field.unit not in {"deg", "rad"}):
            continue
        overlap = masks[x] & (counts >= 2)
        if np.any(overlap):
            for y in dict.fromkeys((ds.preferred[1], *ds.fields)):
                if y != x and np.any(overlap & masks[y]):
                    return replace(ds, preferred=(x, y))
    return None


def modes(items):
    return {mode: rows for mode in ("cartesian", "polar")
            if (rows := [d for item in items if (d := usable(item, mode)) is not None])}


@dataclass
class Route:
    title: str
    mode: str
    rows: list
    styles: dict
    ellipse: bool = False


def recommendations(rows, info):
    if "ellipse" not in info["facets"]:
        return []
    angle = ("equivalent_analyzer_angle_deg", "equivalent_analyzer_angle_rad")
    observed = ("analysis_value", "peak_intensity")
    fitted = ("fitted_value", "fitted_intensity")
    choices = [
        ("实验测量角分布图", "SelectedData", "polar", angle, observed),
        ("极坐标拟合曲线", "PolarPlotData", "polar", angle, fitted),
        ("实验数据与拟合曲线对比图", "OverlayPlotData", "polar", angle, ("analysis_value", "intensity")),
        ("理论偏振椭圆图", "EllipsePlotData", "cartesian", ("s_x",), ("p_y",)),
        ("直角坐标角度拟合曲线", "FitCurveData", "cartesian", angle, fitted),
    ]
    result = []
    for title, sheet, mode, xs, ys in choices:
        candidates = []
        for ds in rows:
            tab, group = identity(ds)
            if tab != sheet or not decode(ds.source["series"]):
                continue
            keys = {k.casefold(): k for k in ds.fields}
            pair = next(((keys[x], keys[y]) for x in xs for y in ys
                         if x in keys and y in keys and valid(ds, keys[x], keys[y], mode)), None)
            if pair is None:
                continue
            if sheet == "EllipsePlotData" and any(ds.fields[k].dimension != "ellipse_xy" for k in pair):
                continue
            role = str(group.get("data_type", "")).strip().casefold()
            key = tuple((k, v) for k, v in group.items() if k != "data_type")
            if sheet == "OverlayPlotData" and role not in {"measured", "fitted"}:
                continue
            candidates.append((replace(ds, preferred=pair), key, role))
        if sheet == "OverlayPlotData":
            measured = {g for _, g, r in candidates if r == "measured"}
            fitted_groups = {g for _, g, r in candidates if r == "fitted"}
            candidates = [v for v in candidates if v[1] in measured & fitted_groups]
        if candidates:
            styles = {d.source["series"]: ("points" if sheet == "SelectedData" or role == "measured" else "line")
                      for d, _, role in candidates}
            result.append(Route(title, mode, [d for d, _, _ in candidates], styles, sheet == "EllipsePlotData"))
    return result


class PlotChoice(QDialog):
    """Select a verified chart or explicitly choose a data sheet and coordinate system."""
    def __init__(self, parent, items, info, current=None):
        super().__init__(parent)
        self.setWindowTitle("绘制当前工作表" if current else "转到自由绘图")
        box = QVBoxLayout(self)
        box.addWidget(QLabel("选择图形后，可勾选系列并调整 X、Y 字段。"))
        form = QFormLayout(); box.addLayout(form)
        self.chart, self.sheet, self.coords = QComboBox(), QComboBox(), QComboBox()
        form.addRow("图形类型", self.chart); form.addRow("数据工作表", self.sheet); form.addRow("坐标类型", self.coords)
        self.by_sheet = {}
        for ds in items:
            self.by_sheet.setdefault(identity(ds)[0], []).append(ds)
        self.scientific = recommendations(items, info)
        self.options = [] if current else self.scientific
        for opt in self.options:
            self.chart.addItem(opt.title)
        self.chart.addItem("自定义 Excel 数据绘图")
        for title in self.by_sheet:
            self.sheet.addItem(str(title), title)
        self.chart.currentIndexChanged.connect(self.sync)
        self.sheet.currentIndexChanged.connect(self.sync)
        self.sync()
        buttons = Buttons(Buttons.StandardButton.Ok | Buttons.StandardButton.Cancel)
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def sync(self, *_):
        i = self.chart.currentIndex()
        custom = i >= len(self.options)
        self.sheet.setEnabled(custom and self.sheet.count() > 1)
        if not custom:
            self.sheet.blockSignals(True)
            self.sheet.setCurrentIndex(self.sheet.findData(identity(self.options[i].rows[0])[0]))
            self.sheet.blockSignals(False)
        self.coords.clear()
        self.available = modes(self.by_sheet[self.sheet.currentData()]) if custom else {}
        for mode in self.available if custom else [self.options[i].mode]:
            self.coords.addItem({"cartesian": "直角坐标", "polar": "极坐标"}[mode], mode)
        self.coords.setEnabled(custom and self.coords.count() > 1)
        self.chart.setEnabled(bool(self.options))

    def selected(self):
        i = self.chart.currentIndex()
        if i < len(self.options):
            return self.options[i], True
        mode = self.coords.currentData()
        items = self.available[mode]
        styles = {k: v for route in self.scientific for k, v in route.styles.items()}
        ellipse = self.sheet.currentData() == "EllipsePlotData" and any(r.ellipse for r in self.scientific)
        return Route("自定义 Excel 数据绘图", mode, items, styles, ellipse), False
