"""Independent hardware-page disclosure; visibility never mutates a device setting."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QToolButton, QSizePolicy
from gui.widgets import theme

class DeviceSection(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        title = panel.title() or panel.accessibleName()
        self.toggle = QToolButton()
        self.toggle.setText(title)
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme._font(self.toggle, "section", self.toggle.font().Weight.DemiBold)
        theme.mark(self.toggle,"caipuDeviceSection")
        panel.setAccessibleName(title)
        panel.setTitle("")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(3)
        layout.addWidget(self.toggle)
        layout.addWidget(panel)
        self.toggle.toggled.connect(self.expand)
        self.expand(False)

    def expand(self, opened):
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
        self.panel.setVisible(opened)
