"""Use the actual image output format next to the image selection."""
from PySide6.QtWidgets import QCheckBox, QComboBox, QSizePolicy
from processing.plot_render import IMAGE_FORMATS


def _row_for(layout, widget):
    if layout.indexOf(widget) >= 0:
        return layout
    for index in range(layout.count()):
        item = layout.itemAt(index)
        child = item.layout() or (item.widget().layout() if item.widget() is not None else None)
        if child is not None:
            found = _row_for(child, widget)
            if found is not None:
                return found
    return None


def add_formats(layout, image_checks):
    python = QCheckBox("导出 Python 绘图代码（Matplotlib）")
    image = QComboBox()
    image.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    python.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    for fmt in IMAGE_FORMATS:
        image.addItem(fmt.upper(), fmt)
    row = _row_for(layout, image_checks[-1])
    if row is None:
        row = layout
    index = row.indexOf(image_checks[-1])
    if index >= 0:
        row.insertWidget(index + 1, image)
        row.insertWidget(index + 2, python)
    else:
        row.addWidget(image)
        row.addWidget(python)

    def update():
        image.setEnabled(any(check.isChecked() and not check.isHidden() for check in image_checks))
    for check in image_checks:
        check.toggled.connect(update)
    update()
    image.update_image_enabled = update
    return python, image



def hide_location_row(widget):
    container = widget.parentWidget()
    if container is not None and container.layout() is not None and container.layout().count() <= 3:
        container.hide()
    else:
        widget.hide()
