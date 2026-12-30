"""Immediate nonmodal selection. Displayed fixed rows keep their IDs while the window is open."""
from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QPushButton

CHECKED=Qt.CheckState.Checked
ROLE=Qt.ItemDataRole.UserRole

class PreviewPicker(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner=owner
        self.setWindowTitle("选择预览光谱")
        self.setModal(False)
        self.resize(760,465)
        layout=QVBoxLayout(self)
        self.count_text=QLabel()
        self.explanation=QLabel("固定光谱按缓存时间从新到旧排列；可与动态最新项同时选择。")
        self.explanation.setWordWrap(True)
        layout.addWidget(self.count_text);layout.addWidget(self.explanation)
        self.list=QListWidget();self.list.setWordWrap(True);self.list.setAlternatingRowColors(True)
        layout.addWidget(self.list)
        self._later=QTimer(self);self._later.setSingleShot(True);self._later.timeout.connect(self.sync)
        done=QPushButton("完成");done.clicked.connect(self.close);layout.addWidget(done,0,Qt.AlignmentFlag.AlignRight)
        self.sync()
        self.list.itemChanged.connect(self.changed)

    def sync(self):
        owner=self.owner
        count=int(owner.follow_latest)+len(owner.fixed_ids)
        self.count_text.setText(f"已选择 {count}/10 项"+("（已达上限，取消一项后可添加）" if count==10 else ""))
        with QSignalBlocker(self.list):
            # A cache notification between pointer press and release must not
            # move a different ID under the finger. Apply the keyed diff when idle.
            if QApplication.mouseButtons()!=Qt.MouseButton.NoButton:
                self._later.start(70)
            else:
                wanted=[None,*owner.index]
                for i in reversed(range(self.list.count())):
                    if self.list.item(i).data(ROLE) not in wanted:self.list.takeItem(i)
                for i,key in enumerate(wanted):
                    if i<self.list.count() and self.list.item(i).data(ROLE)==key:continue
                    existing=next((j for j in range(i,self.list.count()) if self.list.item(j).data(ROLE)==key),None)
                    item=self.list.takeItem(existing) if existing is not None else QListWidgetItem()
                    item.setData(ROLE,key)
                    self.list.insertItem(i,item)
            for i in range(self.list.count()):
                item=self.list.item(i);key=item.data(ROLE)
                selected=owner.follow_latest if key is None else key in owner.fixed_ids
                available=key is None or key in owner.index
                if available:item.setText(owner.describe(key));item.setToolTip(item.text())
                item.setCheckState(CHECKED if selected else Qt.CheckState.Unchecked)
                flags=Qt.ItemFlag.ItemIsUserCheckable|Qt.ItemFlag.ItemIsSelectable
                if available and (selected or count<10):flags|=Qt.ItemFlag.ItemIsEnabled
                item.setFlags(flags)

    def changed(self,item):
        self.owner.set_checked(item.data(ROLE),item.checkState()==CHECKED)
        self.sync()
