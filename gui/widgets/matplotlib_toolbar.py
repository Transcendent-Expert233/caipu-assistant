"""Shared SVGs and Chinese hints for Matplotlib's native toolbar actions."""

from pathlib import Path

from matplotlib.backends.backend_qtagg import NavigationToolbar2QT
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLabel, QPushButton, QGroupBox, QTabWidget, QComboBox, QInputDialog, QMessageBox

from gui.widgets.dialog_buttons import qt_button_translation
from utils.app_paths import resource_path


TOOLBAR_ICONS = {
    "home": "home", "back": "back", "forward": "forward",
    "move": "pan", "zoom_to_rect": "zoom", "subplots": "subplots", "filesave": "save",
    "qt4_editor_options": "customize",
}

ACTION_TEXT = {
    "home": ("初始视图", "恢复图表的初始视图。"),
    "back": ("后退", "返回上一个视图范围。"),
    "forward": ("前进", "前进到下一个视图范围。"),
    "pan": ("平移", "按住鼠标左键拖动以平移图表；按住右键可缩放。"),
    "zoom": ("框选放大", "拖动鼠标框选区域以放大查看。"),
    "configure_subplots": ("子图布局", "调整图表中子图的边距和间距。"),
    "edit_parameters": ("图表设置", "调整坐标轴、曲线和图像参数。"),
    "save_figure": ("保存图像", "保存当前图表。"),
}

COLOR_EXPORT_HINT = (
    "在此处调整曲线颜色会应用到导出图；线宽、线型、数据点样式、"
    "坐标范围、字体、标题和网格仍以本页的标准绘图设置为准。"
)


class SvgPreferredNavigationToolbar(NavigationToolbar2QT):
    def __init__(self, canvas, parent=None, *, coordinates=True):
        super().__init__(canvas, parent, coordinates)
        for key, (name, note) in ACTION_TEXT.items():
            action = self._actions.get(key)
            if action is not None:
                action.setText(name)
                self.set_action_hint(key, note)

    def set_action_hint(self, key, note):
        action = self._actions.get(key)
        if action is not None:
            action.setToolTip(note)
            action.setStatusTip(note)

    @staticmethod
    def _translate(dialog):
        words = {
            "Title": "标题", "Min": "下限", "Max": "上限", "Label": "标签", "Scale": "坐标轴类型",
            "Axes": "坐标轴", "Curves": "曲线", "Images, etc.": "图像及其他",
            "<b>X-Axis</b>": "<b>X 轴</b>", "<b>Y-Axis</b>": "<b>Y 轴</b>",
            "<b>Line</b>": "<b>线条</b>", "<b>Marker</b>": "<b>标记</b>",
            "(Re-)Generate automatic legend": "重新生成自动图例", "Line style": "线型", "Draw style": "绘制方式",
            "Width": "线宽", "Color (RGBA)": "颜色 (RGBA)", "Style": "样式", "Size": "大小",
            "Face color (RGBA)": "填充颜色 (RGBA)", "Edge color (RGBA)": "边缘颜色 (RGBA)",
            "Colormap": "色图", "Min. value": "最小值", "Max. value": "最大值", "Interpolation": "插值",
            "Interpolation stage": "插值阶段",
            "Borders": "边距", "Spacings": "间距", "top": "上", "bottom": "下", "left": "左", "right": "右",
            "hspace": "垂直间距", "wspace": "水平间距", "Export values": "导出参数",
            "Tight layout": "自动紧凑布局",
        }
        for widget in dialog.findChildren(QLabel) + dialog.findChildren(QPushButton):
            text = widget.text()
            caption = words.get(text)
            if isinstance(widget, QPushButton):
                caption = qt_button_translation("QDialogButtonBox", text) or caption
            if caption:
                widget.setText(caption)
        for widget in dialog.findChildren(QGroupBox):
            if widget.title() in words:
                widget.setTitle(words[widget.title()])
        for tabs in dialog.findChildren(QTabWidget):
            for index in range(tabs.count()):
                tabs.setTabText(index, words.get(tabs.tabText(index), tabs.tabText(index)))
        values = {"linear": "线性", "log": "对数", "symlog": "对称对数", "logit": "Logit",
                  "solid": "实线", "dashed": "虚线", "dashdot": "点划线", "dotted": "点线",
                  "None": "无", "default": "默认", "steps-pre": "前阶梯", "steps-mid": "中阶梯", "steps-post": "后阶梯"}
        for combo in dialog.findChildren(QComboBox):
            options = [combo.itemText(index) for index in range(combo.count())]
            if options and all(value in values for value in options):
                for index, value in enumerate(options):
                    combo.setItemText(index, values[value])

    def edit_parameters(self):
        from matplotlib.backends.qt_editor import figureoptions
        axes = self.canvas.figure.get_axes()
        if not axes:
            QMessageBox.warning(self, "图表编辑", "当前没有可编辑的坐标轴。")
            return
        index = 0
        if len(axes) > 1:
            names = [f"{i+1} · {axis.get_title() or axis.get_ylabel() or '坐标轴'}" for i, axis in enumerate(axes)]
            value, ok = QInputDialog.getItem(self, "图表编辑", "选择坐标轴", names, editable=False)
            if not ok:
                return
            index = names.index(value)
        figureoptions.figure_edit(axes[index], self)
        dialog = getattr(self, "_fedit_dialog", None)
        if dialog is not None:
            dialog.setWindowTitle("图表编辑")
            self._translate(dialog)

    def configure_subplots(self):
        dialog = super().configure_subplots()
        if dialog is not None:
            dialog.setWindowTitle("子图布局")
            self._translate(dialog)
        return dialog

    def save_figure(self, *args):
        from matplotlib import rcParams
        from PySide6.QtWidgets import QFileDialog
        filetypes = self.canvas.get_supported_filetypes_grouped()
        default = self.canvas.get_default_filetype()
        directory = getattr(self, "_save_directory", Path(rcParams["savefig.directory"]).expanduser())
        filters, preferred = [], ""
        for name, extensions in sorted(filetypes.items()):
            pattern = " ".join(f"*.{extension}" for extension in extensions)
            label = f"{name} ({pattern})"
            filters.append(label)
            if default in extensions:
                preferred = label
        filename, _ = QFileDialog.getSaveFileName(
            self.canvas.parent(), "保存当前图像", str(directory / self.canvas.get_default_filename()),
            ";;".join(filters), preferred)
        if filename:
            self._save_directory = Path(filename).parent
            try:
                self.canvas.figure.savefig(filename)
            except Exception as exc:
                QMessageBox.critical(self, "图像保存失败", str(exc))
        return filename

    def _icon(self, name):
        key = TOOLBAR_ICONS.get(Path(name).stem)
        if key is None:
            return QIcon()
        return QIcon(str(resource_path("icons", "plot_toolbar", f"toolbar_{key}.svg")))
