"""A separate, keyboard-scrollable legend; never changes the spectrum axes geometry."""
from PySide6.QtCore import QPointF, Qt, QSize
from PySide6.QtGui import QColor, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QStyledItemDelegate, QSizePolicy

COLOR = int(Qt.ItemDataRole.UserRole)
_PALETTE = ("#1766AC", "#CB542E", "#138270", "#8C58A7", "#AF7509",
            "#AD3E72", "#478DAB", "#666A32", "#675FB1", "#79513E", "#485B67")


class _LegendLine(QStyledItemDelegate):
    def measure(self, index, option):
        view = self.parent()
        layout = QTextLayout(str(index.data() or ""), view.font())
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(wrap)
        width = max(28, view.viewport().width()-49)
        layout.beginLayout()
        y = 0
        while True:
            line = layout.createLine()
            if not line.isValid():break
            line.setLineWidth(width)
            line.setPosition(QPointF(0,y))
            y += line.height()
        layout.endLayout()
        return layout, int(y+6)

    def sizeHint(self, option, index):
        return QSize(48,self.measure(index,option)[1])

    def paint(self,painter,option,index):
        painter.save()
        painter.setClipRect(option.rect)
        rect=option.rect
        layout,_=self.measure(index,option)
        y=rect.top()+3+self.parent().fontMetrics().height()//2
        painter.setPen(QPen(QColor(index.data(COLOR)),3))
        painter.drawLine(rect.left()+7,y,rect.left()+30,y)
        painter.setPen(self.parent().palette().text().color())
        layout.draw(painter,QPointF(rect.left()+38,rect.top()+3))
        painter.restore()


class PreviewLegend(QListWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("预览图例")
        self.setItemDelegate(_LegendLine(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setResizeMode(self.ResizeMode.Adjust)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self._entries=()
        self.hide()

    def set_entries(self, entries):
        if tuple(entries)!=self._entries:
            self._entries=tuple(entries)
            self.clear()
            for name,color in entries:
                item=QListWidgetItem(name,self)
                item.setData(COLOR,color)
                item.setToolTip(name)
            self._fit()
        self.setVisible(bool(entries))

    def _fit(self):
        self.doItemsLayout()
        h=sum(self.sizeHintForRow(i) for i in range(self.count()))
        self.setFixedHeight(min(max(28,h+2*self.frameWidth()+3),max(200,12*(self.fontMetrics().height()+2))))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if event.size().width()!=event.oldSize().width() and self.count():self._fit()
