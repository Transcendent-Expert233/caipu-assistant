"""Preview and choose built-in or project-owned scientific plot styles."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QInputDialog, QMessageBox)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox
from matplotlib.figure import Figure
from gui.widgets.plot_canvas import FigureCanvasQTAgg
from application.plot_styles import PRESETS, apply_builtin, example_plot
from application.project_plots import paint_series
from processing.plot_render import render_figure


class TemplateDialog(QDialog):
    def __init__(self, workspace):
        super().__init__(workspace)
        self.workspace = workspace
        self.store = workspace.data.plots.templates
        self.setWindowTitle("科研绘图样式")
        self.resize(820, 570)
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        column = QVBoxLayout()
        body.addLayout(column)
        column.addWidget(QLabel("内置科研绘图样式"))
        self.builtin = QListWidget()
        for key, (name, *_) in PRESETS.items():
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.builtin.addItem(item)
        column.addWidget(self.builtin)
        column.addWidget(QLabel("自定义绘图样式"))
        self.mine = QListWidget()
        column.addWidget(self.mine)
        self.figure = Figure()
        self.canvas = FigureCanvasQTAgg(self.figure)
        body.addWidget(self.canvas, 1)
        self.message = QLabel("请选择绘图样式预览，点击应用后才会改变当前方案。")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.addButton("应用绘图样式", QDialogButtonBox.ButtonRole.AcceptRole)
        apply.clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.management = []
        for caption, callback in (("保存为自定义绘图样式", self.save_current), ("重命名", self.rename),
                                  ("更新自定义绘图样式", self.update_template), ("删除自定义绘图样式", self.delete_template)):
            control = buttons.addButton(caption, QDialogButtonBox.ButtonRole.ActionRole)
            control.clicked.connect(callback)
            if callback != self.save_current:
                self.management.append(control)
        outer.addWidget(buttons)
        self.builtin.currentItemChanged.connect(lambda *_: self.preview(self.builtin))
        self.mine.currentItemChanged.connect(lambda *_: self.preview(self.mine))
        self.reload_mine()
        self.builtin.setCurrentRow(0)

    def reload_mine(self):
        self.mine.clear()
        for record in self.store.list():
            item = QListWidgetItem(record["name"])
            item.setData(Qt.ItemDataRole.UserRole, record["id"])
            self.mine.addItem(item)

    def preview(self, listing):
        item = listing.currentItem()
        if item is None:
            return
        other = self.mine if listing is self.builtin else self.builtin
        other.setCurrentRow(-1)
        key = item.data(Qt.ItemDataRole.UserRole)
        self.selected = ("builtin" if listing is self.builtin else "mine", key)
        for control in self.management:
            control.setEnabled(listing is self.mine)
        spec, datasets = example_plot()
        if listing is self.builtin:
            spec = apply_builtin(spec, key)
        else:
            # Preview only, leaving the current plan untouched.
            spec = self.workspace.data.plots.apply_template(spec, key)
        try:
            series, _ = paint_series(spec, datasets)
            render_figure(spec, series, self.figure, display_dpi=100)
            self.figure.set_size_inches(max(2, self.canvas.width())/100, max(2, self.canvas.height())/100,
                                        forward=False)
            self.canvas.draw_idle()
            self.message.setText(item.text())
        except (ValueError, RuntimeError) as exc:
            self.message.setText(str(exc))

    def value(self):
        category, key = self.selected
        if category == "builtin":
            return apply_builtin(self.workspace.spec, key)
        return self.workspace.data.plots.apply_template(self.workspace.spec, key)

    def save_current(self):
        name, ok = QInputDialog.getText(self, "保存自定义绘图样式", "名称")
        if ok and name.strip():
            self.workspace.data.plots.save_template(name, self.workspace.spec)
            self.reload_mine()

    def rename(self):
        item = self.mine.currentItem()
        if item is not None:
            name, ok = QInputDialog.getText(self, "重命名", "名称", text=item.text())
            if ok and name.strip():
                key = item.data(Qt.ItemDataRole.UserRole)
                self.store.save(name, self.store.load(key)[1], key)
                self.reload_mine()

    def update_template(self):
        item = self.mine.currentItem()
        if item is not None:
            self.workspace.data.plots.save_template(item.text(), self.workspace.spec, item.data(Qt.ItemDataRole.UserRole))

    def delete_template(self):
        item = self.mine.currentItem()
        if item is not None and QMessageBox.question(self, "删除绘图样式", f"删除 {item.text()}？") == QMessageBox.StandardButton.Yes:
            self.store.delete(item.data(Qt.ItemDataRole.UserRole))
            self.reload_mine()
            self.builtin.setCurrentRow(0)
