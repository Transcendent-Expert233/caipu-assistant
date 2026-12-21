"""Read paginated operation history from the active project database."""

import json
from datetime import date, datetime, time, timezone

from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QGridLayout, QLabel, QLineEdit,
    QPlainTextEdit, QVBoxLayout, QWidget,
)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from gui.widgets import theme
from gui.widgets.ui_layouts import add_left_aligned_action_row
from .catalog_presentation import readable_log
from .data_workspace import button, set_row, table
from .widgets import heading, local_time

CATEGORIES = {
    "project": "项目管理", "project_data": "资料登记与校验", "hardware": "硬件连接",
    "acquisition": "光谱采集", "processing": "光谱处理", "analysis": "专业分析",
    "ellipse": "椭圆偏振", "nonlinear": "非线性分析", "plot": "自由绘图",
    "export": "结果导出", "integrity": "文件完整性", "error": "运行异常",
}
LEVELS = {"INFO": "信息", "WARNING": "警告", "ERROR": "错误"}
PAGE_SIZE = 50


class ProjectLogWorkspace(QWidget):
    def __init__(self, data):
        super().__init__()
        self.data = data
        self.page = 0
        self.rows = []
        self.filters = {}
        column = QVBoxLayout(self)
        column.addWidget(heading("项目日志"))
        controls = QGridLayout()
        self.controls = {}
        for index, (key, caption) in enumerate((
            ("level", "级别"), ("category", "类别"), ("since", "自当日起"),
            ("until", "早于当日"), ("experiment_id", "实验类型"), ("text", "全局搜索"),
        )):
            if key in {"level", "category", "experiment_id"}:
                edit = QComboBox()
                edit.addItem("全部实验类型" if key == "experiment_id" else "全部", "")
                if key == "level":
                    for value, title in LEVELS.items():
                        edit.addItem(title, value)
            else:
                edit = QLineEdit()
                if key in {"since", "until"}:
                    edit.setPlaceholderText("YYYY-MM-DD")
                if key == "text":
                    edit.setPlaceholderText("搜索文件名、操作或说明")
                edit.returnPressed.connect(self.search)
            row, group = divmod(index, 2)
            controls.addWidget(QLabel(caption), row, group * 2)
            controls.addWidget(edit, row, group * 2 + 1)
            self.controls[key] = edit
        column.addLayout(controls)
        self.details = button("查看所选详情", self.show_details)
        self.details.setEnabled(False)
        add_left_aligned_action_row(column, [button("筛选记录", self.search, primary=True),
                                             button("刷新", self.reload), self.details])
        self.listing = table(("时间", "级别", "类别", "摘要"))
        self.listing.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.listing.horizontalHeader().setStretchLastSection(True)
        for index, width in enumerate((150, 60, 95)):
            self.listing.setColumnWidth(index, width)
        self.listing.itemSelectionChanged.connect(lambda: self.details.setEnabled(self.listing.currentRow() >= 0))
        self.listing.cellDoubleClicked.connect(lambda *_: self.show_details())
        column.addWidget(self.listing, 1)
        self.previous = button("上一页", lambda: self.turn(-1))
        self.next_page = button("下一页", lambda: self.turn(1))
        self.status = QLabel()
        add_left_aligned_action_row(column, [self.previous, self.next_page, self.status])

    def search(self):
        values = {key: edit.currentData() if isinstance(edit, QComboBox) else edit.text().strip()
                  for key, edit in self.controls.items()}
        try:
            for key in ("since", "until"):
                if values[key]:
                    day = date.fromisoformat(values[key])
                    values[key] = datetime.combine(day, time()).astimezone(timezone.utc).isoformat(timespec="milliseconds")
            if values["since"] and values["until"] and values["since"] >= values["until"]:
                self.status.setText("开始日期必须早于结束日期。结束日期当天不计入结果。")
                return
        except (ValueError, OverflowError):
            self.status.setText("请输入 YYYY-MM-DD 格式的日期。")
            return
        self.filters, self.page = values, 0
        self.reload()

    def turn(self, delta):
        self.page = max(0, self.page + delta)
        self.reload()

    def reload(self):
        category = self.controls["category"]
        selection = category.currentData()
        category.clear()
        category.addItem("全部", "")
        for key in self.data.log_categories():
            category.addItem(CATEGORIES.get(key, key), key)
        category.setCurrentIndex(max(0, category.findData(selection)))
        experiments = self.controls["experiment_id"]
        selection = experiments.currentData()
        experiments.clear()
        experiments.addItem("全部实验类型", "")
        for key, label, _ in self.data.catalog.experiments():
            experiments.addItem(label, key)
        experiments.setCurrentIndex(max(0, experiments.findData(selection)))
        self.rows, more = self.data.query_logs(page=self.page, size=PAGE_SIZE, **self.filters)
        self.listing.clearSelection()
        self.listing.setCurrentItem(None)
        self.listing.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            set_row(self.listing, index, (local_time(row["created_at"]), LEVELS[row["level"]],
                                         CATEGORIES.get(row["category"], row["category"]), readable_log(row["summary"])))
            self.listing.item(index, 1).setIcon(theme.status_icon(row["level"]))
        self.details.setEnabled(False)
        self.previous.setEnabled(self.page > 0)
        self.next_page.setEnabled(more)
        self.status.setText(f"第 {self.page + 1} 页" if self.rows else "没有符合条件的记录")

    def show_details(self):
        index = self.listing.currentRow()
        if not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        contents = [readable_log(row["summary"]), f"操作  {readable_log(row['action'])}"]
        for key, title in (("entity_kind", "关联记录类型"), ("entity_id", "记录编号"), ("experiment", "实验类型"),
                           ("acquisition", "采集任务"), ("task", "处理任务")):
            if row[key]:
                contents.append(f"{title}  {row[key]}")
        if row["details_json"]:
            packet = json.loads(row["details_json"])
            diagnostic = packet.pop("diagnostic", "")
            if packet:
                contents.append(readable_log(json.dumps(packet, ensure_ascii=False, indent=2)))
            if diagnostic:
                contents.append(readable_log(diagnostic))
        dialog = QDialog(self)
        dialog.setWindowTitle("操作记录详情")
        dialog.resize(680, 340)
        layout = QVBoxLayout(dialog)
        details = QPlainTextEdit("\n\n".join(contents))
        details.setReadOnly(True)
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
