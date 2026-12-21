"""Confirm missing NIR metadata without altering the active processing batch."""
import math

from PySide6.QtWidgets import QDialog, QDoubleSpinBox, QLabel, QRadioButton, QVBoxLayout
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox


def missing_nir(items):
    def valid(item):
        try:
            value = float(item.metadata.get("nir_wavelength_nm"))
            return math.isfinite(value) and value > 0
        except (TypeError, ValueError):
            return False
    return [item for item in items if not valid(item)]


def confirm_nir(parent, items, initial):
    missing = missing_nir(items)
    if not missing:
        return None, False
    dialog = QDialog(parent)
    dialog.setWindowTitle("补充 NIR Laser Line")
    layout = QVBoxLayout(dialog)
    label = QLabel(f"所选的 {len(items)} 条光谱中，有 {len(missing)} 条缺少 NIR 波长。\n"
                   "请填写这些光谱采集时实际使用的近红外波长。")
    label.setWordWrap(True)
    layout.addWidget(label)
    spin = QDoubleSpinBox()
    spin.setRange(1.0, 10000.0)
    spin.setDecimals(3)
    spin.setSuffix(" nm")
    spin.setPrefix("NIR 波长：")
    spin.setValue(initial)
    layout.addWidget(spin)
    only = QRadioButton("仅补充缺失波长的光谱")
    only.setChecked(True)
    all_spectra = QRadioButton("覆盖本次选择的全部光谱")
    if len(missing) < len(items):
        layout.addWidget(only)
        layout.addWidget(all_spectra)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    buttons.addButton("确认并读取光谱", QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return spin.value(), all_spectra.isChecked()
