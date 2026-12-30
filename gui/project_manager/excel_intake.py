"""Confirm workbook identity and experiment affiliations before project import."""
from pathlib import Path
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QVBoxLayout, QScrollArea, QWidget, QHBoxLayout, QLineEdit, QSpinBox, QMessageBox
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox
from infrastructure.project.files import sha256_file


def confirm_workbook(parent, data, path, kind, description, *, digest=None):
    if getattr(data,"structure_busy",lambda:False)():
        QMessageBox.information(parent,"登记外部工作簿","采谱期间不能新增项目资料；可使用已登记数据。")
        return None
    path = Path(path)
    digest = digest if digest is not None else sha256_file(path)
    same = next((row for row in data.spectra.workbooks() if row["sha256"] == digest), None)
    if same and data.catalog.object(same["workbook_id"]).get("logically_recycled") is True:
        raise ValueError("相同工作簿已在项目回收站，请明确恢复后再选择。")
    if same and same["import_kind"] != kind:
        raise ValueError("同内容工作簿已登记为其他类型；请到已有工作簿的详情或右键菜单选择“重新识别数据类型”。")
    existing = set(data.catalog.memberships().get(same["workbook_id"], ())) if same else set()
    dialog = QDialog(parent)
    dialog.setWindowTitle("项目 Excel 导入与归属确认")
    dialog.resize(600, 420)
    layout = QVBoxLayout(dialog)
    note = QLabel(f"{path.name}\n{description}\n" + ("复用已登记工作簿。" if same else "将复制至项目交换数据目录。"))
    note.setWordWrap(True)
    layout.addWidget(note)
    layout.addWidget(QLabel("实验归属（可多选；全部不选表示暂不归属）"))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    panel = QWidget()
    choices = QVBoxLayout(panel)
    checks = {}
    for key, label, _ in data.catalog.experiments():
        control = QCheckBox(label)
        control.setChecked(key in existing)
        checks[key] = control
        choices.addWidget(control)
    choices.addStretch()
    scroll.setWidget(panel)
    layout.addWidget(scroll, 1)
    new = QCheckBox("新建实验类型")
    number = QSpinBox()
    number.setRange(1, 9999)
    used = [row["number"] for row in data.spectra.records.experiments()]
    number.setValue(max(used, default=0)+1)
    name = QLineEdit()
    name.setPlaceholderText("新实验名称")
    row = QHBoxLayout()
    row.addWidget(new)
    row.addWidget(number)
    row.addWidget(name, 1)
    layout.addLayout(row)
    number.setEnabled(False)
    name.setEnabled(False)
    new.toggled.connect(number.setEnabled)
    new.toggled.connect(name.setEnabled)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    buttons.addButton("导入项目并载入当前步骤", QDialogButtonBox.ButtonRole.AcceptRole)
    def accept():
        if new.isChecked() and (not name.text().strip() or number.value() in used):
            QMessageBox.warning(dialog, "新建实验类型", "请填写实验名称并使用尚未登记的编号。")
            return
        dialog.accept()
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return {"sha256": digest, "experiments": [key for key, widget in checks.items() if widget.isChecked()],
            "new_experiment": (number.value(), name.text().strip()) if new.isChecked() else None}
