"""Edit annotations separately from experimental data series."""

from copy import deepcopy

from PySide6.QtWidgets import QDialog, QHBoxLayout, QListWidget, QVBoxLayout
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from .data_workspace import button
from .plot_annotation_editor import AnnotationEditor

CARTESIAN = {"horizontal": "水平辅助线", "vertical": "垂直辅助线", "segment": "自定义线段",
             "text": "自定义文本标注", "peak": "峰位标记"}
POLAR = {"radial": "径向辅助线", "circle": "圆形辅助线", "text": "自定义文本标注"}


class AnnotationDialog(QDialog):
    def __init__(self, parent, spec, *, unit="deg", coordinate=None, series=(), ranges=()):
        super().__init__(parent)
        self.setWindowTitle("辅助线与标注")
        self.resize(660, 490)
        self.polar = spec["settings"]["kind"] == "polar"
        self.kinds = POLAR if self.polar else CARTESIAN
        self.annotations = deepcopy(spec.get("annotations", []))
        self.spec = spec
        self.series = series
        self.ranges = ranges
        self.coordinate = coordinate
        layout = QVBoxLayout(self)
        self.listing = QListWidget()
        layout.addWidget(self.listing, 1)
        row = QHBoxLayout()
        row.addWidget(button("添加", self.add))
        row.addWidget(button("编辑", self.edit))
        row.addWidget(button("删除", self.delete))
        row.addWidget(button("显示 / 隐藏", self.toggle))
        row.addStretch()
        layout.addLayout(row)
        self.unit = unit
        self.refresh()
        self.listing.itemDoubleClicked.connect(lambda *_: self.edit())
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def refresh(self):
        self.listing.clear()
        for item in self.annotations:
            x, y = item.get("x", 0), item.get("y", 0)
            pos = (f"绘图区 {x:.1%}, {y:.1%}" if item.get("coordinate_mode") == "axes_fraction"
                   else f"数据坐标 {x:g}, {y:g}")
            self.listing.addItem(f"{self.kinds.get(item['kind'], item['kind'])} · {item.get('text', '')} · {pos} · {'显示' if item.get('visible', True) else '隐藏'}")

    def add(self):
        initial = {}
        if self.coordinate:
            initial.update(kind="text", x=self.coordinate[0], y=self.coordinate[1], side=self.coordinate[2])
        item = self.editor(initial)
        if item is not None:
            self.annotations.append(item)
            self.refresh()

    def edit(self):
        index = self.listing.currentRow()
        if index >= 0:
            item = self.editor(self.annotations[index], index)
            if item is not None:
                self.annotations[index] = item
                self.refresh()
                self.listing.setCurrentRow(index)

    def delete(self):
        index = self.listing.currentRow()
        if index >= 0:
            self.annotations.pop(index)
            self.refresh()

    def toggle(self):
        index = self.listing.currentRow()
        if index >= 0:
            self.annotations[index]["visible"] = not self.annotations[index].get("visible", True)
            self.refresh()
            self.listing.setCurrentRow(index)

    def editor(self, item, index=None):
        dialog = AnnotationEditor(self, item, index)
        try:
            return dialog.result_item if dialog.exec() == QDialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()
