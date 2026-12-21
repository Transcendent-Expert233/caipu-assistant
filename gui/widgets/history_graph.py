"""Foldable, read-only Qt Graphics View for persisted history relationships."""

from collections import defaultdict, deque
from dataclasses import replace
from functools import partial
from gui.widgets.action_icons import decorate, icon

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QFrame, QSizePolicy, QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView, QGridLayout,
    QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout, QWidget, QSplitter, QScrollArea,
)

from utils.local_clock import local_time
from application.project_history import load_graph
from gui.spectrum_analysis.analysis_worker import start_analysis_task
from gui.widgets import theme

STATUS = {
    "draft_ready":"已设置","draft_edit":"设置中","draft_missing":"缺少参数","confirmed":"已确认","calculated":"已计算 · 待确认","new": "待执行", "queued": "待执行", "running": "执行中", "completed": "已完成",
    "succeeded": "已完成", "partial": "部分完成", "failed": "失败", "aborted": "已中断",
    "skipped": "已跳过", "available": "可用", "missing": "文件缺失", "user_removed": "已移除",
    "modified": "需要核查", "nonconverged": "未收敛", "unknown": "待核查",
}
SIZE = (192, 61)
COLUMN, ROW = 300, 86
COLORS = {
    "step": ("teal_soft", "teal"), "task": ("teal_soft", "teal"),
    "ellipse": ("violet_soft", "violet"), "qwp": ("violet_soft", "violet"),
    "fit": ("violet_soft", "focus"), "chi2": ("violet_soft", "focus"),
    "channel": ("brand_soft", "export"),
}
PENS = {"direct": Qt.PenStyle.SolidLine, "aux": Qt.PenStyle.DashLine, "reference": Qt.PenStyle.DotLine}


class HistoryNodeItem(QGraphicsItem):
    def __init__(self, node):
        super().__init__()
        self.node = node
        self.current = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setToolTip(f"{node.title}\n{STATUS.get(node.status, node.status)}")
        self.setZValue(2)

    def boundingRect(self):
        return QRectF(-2, -2, SIZE[0] + 4, SIZE[1] + 4)

    def paint(self, painter, option, widget):
        surface, accent = COLORS.get(self.node.kind, ("log_soft", "log_accent"))
        chosen = self.isSelected()
        painter.setPen(QPen(QColor(theme.color("indicator" if chosen else accent)), 3 if chosen else 1))
        painter.setBrush(QColor(theme.color(surface)))
        painter.drawRoundedRect(QRectF(0, 0, *SIZE), 8, 8)
        font = QFont(painter.font())
        font.setPointSize(10)
        font.setBold(True)
        painter.setFont(font)
        suffix = " · 当前" if self.current else ""
        painter.setPen(QColor(theme.color("ink")))
        title = painter.fontMetrics().elidedText(self.node.title + suffix, Qt.TextElideMode.ElideRight, 167)
        painter.drawText(QRectF(12, 8, 168, 23), Qt.AlignmentFlag.AlignVCenter, title)
        status = STATUS.get(self.node.status, self.node.status)
        if status:
            token = ("skip" if self.node.status in {"aborted", "partial", "nonconverged"} else
                     {"draft_ready":"teal","confirmed":"teal","draft_missing":"skip","draft_edit":"focus","calculated":"focus"}.get(self.node.status) or theme.status_token(self.node.status))
            painter.setBrush(QColor(theme.color(token)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(12, 39, 7, 7))
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(QColor(theme.color("muted")))
            painter.drawText(QRectF(25, 32, 154, 23), Qt.AlignmentFlag.AlignVCenter, status)


class HistoryEdgeItem(QGraphicsPathItem):
    def __init__(self, edge, start, end, rail):
        path = QPainterPath(start)
        if rail is None:
            middle = (start.x() + end.x()) / 2
            path.cubicTo(middle, start.y(), middle, end.y(), end.x(), end.y())
        else:
            path.lineTo(start.x() + 24, start.y())
            path.lineTo(start.x() + 24, rail)
            path.lineTo(end.x() - 24, rail)
            path.lineTo(end.x() - 24, end.y())
            path.lineTo(end)
        super().__init__(path)
        self.edge = edge
        self.end = end
        self.highlight(False)
        self.setToolTip(edge.label or {"direct": "直接来源", "aux": "辅助输入", "reference": "引用关系"}[edge.style])

    def highlight(self, enabled):
        self.shade = QColor(theme.color("indicator" if enabled else "scroll_thumb"))
        self.setPen(QPen(self.shade, 2.8 if enabled else 1.5, PENS[self.edge.style]))

    def boundingRect(self):
        return super().boundingRect().adjusted(-9, -9, 9, 9)

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        end = self.end
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.shade)
        painter.drawPolygon(QPolygonF([end, end + QPointF(-8, -4), end + QPointF(-8, 4)]))


def graph_positions(graph):
    """Stable topological columns, with separate rows for independent tasks."""
    parents = defaultdict(list)
    children = defaultdict(list)
    for edge in graph.edges:
        parents[edge.target].append(edge.source)
        children[edge.source].append(edge.target)
    remaining = {key: len(parents[key]) for key in graph.nodes}
    ready = deque(key for key, count in remaining.items() if count == 0)
    depth = dict.fromkeys(graph.nodes, 0)
    while ready:
        source = ready.popleft()
        for target in children[source]:
            depth[target] = max(depth[target], depth[source] + 1)
            remaining[target] -= 1
            if remaining[target] == 0:
                ready.append(target)
    groups = defaultdict(list)
    for key, node in graph.nodes.items():
        groups[node.scope].append(key)
    long_edges = defaultdict(int)
    for edge in graph.edges:
        if depth[edge.target] - depth[edge.source] != 1:
            long_edges[graph.nodes[edge.target].scope] += 1
    positions, offset = {}, 0
    for scope, keys in groups.items():
        offset += 16 + 8 * long_edges[scope]
        columns = defaultdict(int)
        for key in sorted(keys, key=depth.get):
            col = depth[key]
            positions[key] = (col * COLUMN, offset + columns[col] * ROW)
            columns[col] += 1
        offset += (max(columns.values(), default=0) + 1) * ROW
    return positions


class HistoryView(QGraphicsView):
    def update_scale_label(self):
        if self.scale_label is not None:
            self.scale_label.setText(f"{self.transform().m11():.0%}")

    def fitInView(self, *args):
        self.setSceneRect(self.scene().sceneRect())
        super().fitInView(*args)
        self.update_scale_label()

    def resetTransform(self):
        super().resetTransform()
        self.update_scale_label()

    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.scale_label = None
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._pan_start = None
        self.setToolTip("按住空白处拖动以平移图形；滚轮缩放，点击节点查看详情。")
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(theme.color("subtle")))
        theme.mark(self, "caipuLocalWheel")

    def zoom(self, factor):
        current = self.transform().m11()
        target = max(0.08, min(3.5, current * factor))
        self.scale(target / current, target / current)
        # Keep a viewport-sized margin in view coordinates after zoom, so edge
        # nodes can be centered without changing the underlying scene geometry.
        self.expand_view_margin()
        self.update_scale_label()

    def expand_view_margin(self):
        bounds = self.scene().sceneRect()
        scale = max(self.transform().m11(), .08)
        margin_x = self.viewport().width() / scale / 2
        margin_y = self.viewport().height() / scale / 2
        self.setSceneRect(bounds.adjusted(-margin_x, -margin_y, margin_x, margin_y))

    def wheelEvent(self, event):
        self.zoom(1.16 if event.angleDelta().y() > 0 else 1 / 1.16)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.itemAt(event.pos()) is None:
            self._pan_start = event.pos()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan_start is not None:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pan_start is not None and event.button() == Qt.MouseButton.LeftButton:
            self._pan_start = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)




class HistoryPanel(QFrame):
    def __init__(self, title, root, family, context, actions):
        super().__init__()
        self.title, self.root, self.family = title, root, family
        self.context, self.node_actions = context, actions
        self.scope_keys = set()
        self.graph = None
        self.items = {}
        self.edges = []
        self.generation = 0
        self.loading = False
        self.pending = False
        self.selected_key = None
        self.fit_next = True
        self._preferred_graph_height = 300
        layout = QVBoxLayout(self)
        theme.mark(self, "caipuHistoryPanel")
        layout.setContentsMargins(8, 6, 8, 8)
        self.toggle = QToolButton()
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setIcon(icon("history_tree"))
        header_widget = QWidget()
        header = QHBoxLayout(header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header_widget.installEventFilter(self)
        self.toggle.setText(self.title)
        header.addWidget(self.toggle)
        self.context_label = QLabel()
        self.context_label.setWordWrap(True)
        self.context_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        theme.mark(self.context_label, "caipuText", "secondary")
        header.addWidget(self.context_label, 1)
        self.context_label.installEventFilter(self)
        layout.addWidget(header_widget)
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.body)
        toolbar = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItems(("当前任务" if family == ("processing",) else "当前分析关系", "全部历史"))
        toolbar.addWidget(self.scope)
        self.scope.currentIndexChanged.connect(self._change_scope)
        self.scene = QGraphicsScene(self)
        self.view = HistoryView(self.scene)
        expand_text = "展开全部流程分支" if family == ("processing",) else "展开全部结果关系"
        collapse_text = "折叠全部流程分支" if family == ("processing",) else "折叠全部结果关系"
        glyphs = dict(zip(("适应", "＋", "－", "100%", "定位当前"),
                          ("graph_fit", "graph_zoom_in", "graph_zoom_out", "graph_actual_size", "graph_locate_current")))
        for name, callback in (
            ("适应", self.fit), ("＋", partial(self.view.zoom, 1.20)),
            ("－", partial(self.view.zoom, 1 / 1.20)), ("100%", self.view.resetTransform),
            ("定位当前", self.focus_current),
        ):
            button = QToolButton()
            decorate(button, glyphs[name], description={"适应": "适应全部节点", "＋": "放大",
                     "－": "缩小", "100%": "恢复原始比例"}.get(name, name))
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        self.view.scale_label = QLabel("100%")
        self.view.scale_label.setAccessibleName("缩放比例")
        self.view.scale_label.setMinimumWidth(46)
        toolbar.addWidget(self.view.scale_label)
        toolbar.addStretch()
        body.addLayout(toolbar)
        scope_actions = QHBoxLayout()
        for name, callback in ((expand_text, self.expand_all), (collapse_text, self.collapse_all)):
            button = QToolButton()
            button.setText(name)
            button.setToolTip(name)
            button.clicked.connect(callback)
            scope_actions.addWidget(button)
        scope_actions.addStretch()
        body.addLayout(scope_actions)
        self.expanded_layout = body
        self.note = QLabel("实线 · 直接来源    虚线 · 辅助输入    点线 · 引用关系")
        self.note.setWordWrap(True)
        body.addWidget(self.note)
        self.overview_card = QFrame()
        theme.mark(self.overview_card, "caipuGraphOverview")
        overview = QVBoxLayout(self.overview_card)
        overview.setContentsMargins(8, 5, 8, 5)
        overview.setSpacing(4)
        overview_row = QHBoxLayout()
        title = QLabel("选择历史处理流程" if family == ("processing",) else "选择历史分析结果")
        theme.heading(title, "section")
        title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        overview_row.addWidget(title)
        self.overview_choice = QComboBox()
        self.overview_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.overview_choice.setMinimumContentsLength(12)
        self.overview_choice.currentIndexChanged.connect(self._overview_changed)
        overview_row.addWidget(self.overview_choice, 1)
        self.overview_info = QLabel()
        self.overview_info.setWordWrap(True)
        self.overview_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        overview.addLayout(overview_row)
        overview.addWidget(self.overview_info)
        self.overview_nodes = {}
        self.selected_overview = None
        self.overview_card.hide()
        self.view.setMinimumHeight(150)
        self.view.setMaximumHeight(720)
        self.graph_splitter = QSplitter(Qt.Orientation.Vertical)
        self.graph_splitter.setObjectName("historyGraphSplitter")
        self.graph_splitter.setChildrenCollapsible(False)
        self.graph_splitter.setHandleWidth(14)
        self.graph_splitter.addWidget(self.view)
        self.graph_splitter.setFixedHeight(530)
        self.graph_splitter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        heights = QHBoxLayout()
        heights.setContentsMargins(0, 0, 0, 0)
        self.height_buttons = []
        for caption, offset in (("缩小图形区域", -60), ("增大图形区域", 60)):
            button = QToolButton()
            button.setText(caption)
            button.setToolTip("只调整历史图可见区域高度，节点位置和缩放比例不变。")
            button.clicked.connect(partial(self.resize_graph, offset))
            heights.addWidget(button)
            self.height_buttons.append(button)
        heights.addStretch()
        self.height_tools = QWidget()
        self.height_tools.setLayout(heights)
        body.addWidget(self.height_tools)
        body.addWidget(self.graph_splitter)
        self.details = QFrame()
        theme.mark(self.details, "caipuCard")
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(8, 6, 8, 8)
        detail_layout.setSpacing(6)
        detail_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.detail_title = QLabel()
        theme.heading(self.detail_title, "section")
        self.detail_title.setWordWrap(True)
        self.detail_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        detail_layout.addWidget(self.overview_card)
        detail_layout.addWidget(self.detail_title)
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMinimumHeight(44)
        self.detail_text.setMaximumHeight(180)
        self.detail_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.detail_text.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        detail_layout.addWidget(self.detail_text)
        self.action_area = QWidget()
        self.action_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.detail_actions = QVBoxLayout(self.action_area)
        self.detail_actions.setContentsMargins(0, 0, 0, 0)
        self.detail_actions.setSpacing(6)
        self.action_buttons = []
        detail_layout.addWidget(self.action_area)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setMinimumHeight(130)
        self.detail_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.detail_scroll.setWidget(self.details)
        self.graph_splitter.addWidget(self.detail_scroll)
        self.graph_splitter.setSizes([300, 216])
        handle = self.graph_splitter.handle(1)
        handle.setCursor(Qt.CursorShape.SizeVerCursor)
        handle.setToolTip("上下拖动，调整图形显示区域高度")
        self.graph_splitter.setStyleSheet("QSplitter::handle:vertical { background: #d7e6ee; border: 1px solid #a9c1d1; border-radius: 4px; } QSplitter::handle:vertical:hover { background: #b8d4e4; }")
        self.graph_splitter.splitterMoved.connect(self._remember_height)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._menu)
        self.scene.selectionChanged.connect(self._selection)
        self.toggle.toggled.connect(self._toggle)
        self.body.hide()
        self._selection()
        self.refresh()

    def add_toolbar_action(self, button):
        row = QHBoxLayout()
        row.addWidget(button)
        row.addStretch()
        self.expanded_layout.insertLayout(1, row)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self.toggle.toggle()
            return True
        return super().eventFilter(watched, event)

    def resize_graph(self, offset):
        self._preferred_graph_height = max(150, min(720, self._preferred_graph_height + offset))
        self._apply_graph_height()

    def _remember_height(self, *_):
        self._preferred_graph_height = self.view.height()
        self._height_changed()

    def _detail_height(self):
        lines=max(1,self.detail_text.document().blockCount())
        text_h=max(44,min(170,(lines+1)*self.detail_text.fontMetrics().lineSpacing()+12))
        self.detail_text.setFixedHeight(text_h)
        return max(self.detail_scroll.minimumHeight(),min(375,30+self.detail_title.sizeHint().height()+text_h+
                            (self.overview_card.sizeHint().height()+8 if not self.overview_card.isHidden() else 0)+
                            (self.action_area.sizeHint().height()+8 if self.action_buttons else 0)))

    def _apply_graph_height(self):
        if self.view.isHidden():
            self.graph_splitter.setFixedHeight(self._detail_height());return
        if not self.body.isVisible():
            return
        target = max(150, min(720, self._preferred_graph_height))
        detail = self._detail_height()
        handle = self.graph_splitter.handle(1)
        handle_height = max(self.graph_splitter.handleWidth(), handle.sizeHint().height(), handle.height())
        self.graph_splitter.setFixedHeight(target + detail + handle_height)
        self.graph_splitter.setSizes([target, detail])
        self._height_changed()

    def _height_changed(self, *_):
        height = self._preferred_graph_height
        self.height_buttons[0].setEnabled(height > 150)
        self.height_buttons[1].setEnabled(height < 720)

    def _toggle(self, expanded):
        if not expanded:self.generation+=1;self.selected_key=None;self.selected_overview=None
        if not expanded and not self.view.isHidden():
            self._preferred_graph_height = self.view.height()
        self.body.setVisible(expanded)
        self.toggle.setIcon(icon("chevron_collapse" if expanded else "history_tree"))
        if expanded:
            QTimer.singleShot(0, self, self._apply_graph_height)
            if self.family == ("processing",) and self.scope.currentIndex() == 0 and not self.context()[0]:
                self.scope.setCurrentIndex(1)
            else:
                self.refresh()

    def _change_scope(self):
        self.scope_keys = set()
        self.fit_next = True
        self.refresh()

    def expand_all(self):
        self.scope.setCurrentIndex(1)
        self.scope_keys = None
        self.fit_next = True
        self.refresh()

    def collapse_all(self):
        self.scope.setCurrentIndex(1)
        self.scope_keys = set()
        self.fit_next = True
        self.refresh()

    def expand(self, key):
        self.scope.setCurrentIndex(1)
        if self.scope_keys is not None:
            self.scope_keys.add(key)
        self.fit_next = True
        self.refresh()

    def detach(self):
        self._detached=True
        self.pending=False
        self.generation+=1

    def refresh(self):
        if getattr(self,"_detached",False):return
        default, current, caption = self.context()
        self.context_label.setText(caption)
        self.context_label.setToolTip(caption)
        self.generation += 1
        if not self.toggle.isChecked():
            return
        if self.loading:
            self.pending = True
            return
        overview = self.scope.currentIndex() == 1 and self.scope_keys == set()
        scope = ((None if self.scope_keys is None else tuple(sorted(self.scope_keys)))
                 if self.scope.currentIndex() == 1 else default)
        ticket = self.generation
        self.loading = True
        self.note.setText("正在读取历史关系…")

        draft_state=self.flow_context() if not overview and self.scope.currentIndex()==0 and hasattr(self,'flow_context') else None

        def receive(graph):
            if ticket == self.generation:
                self._render(graph)

        def finish():
            self.loading = False
            if self.pending and not getattr(self,"_detached",False):
                self.pending = False
                self.refresh()

        start_analysis_task(self, load_graph, self.root, self.family, scope, current, overview,
                            workspace=draft_state,on_result=receive,
                            on_error=lambda message: self.note.setText(message) if ticket == self.generation else None,
                            on_finished=finish, task_title="读取历史关系")

    def _overview_changed(self):
        self.overview_choice.setToolTip(self.overview_choice.currentText())
        node = self.overview_nodes.get(self.overview_choice.currentData())
        if node is None:
            self.overview_info.clear()
            return
        date = node.record.get("created_at") or (node.detail.splitlines()[0] if node.detail else "")
        state = STATUS.get(node.status, node.status)
        self.overview_info.setText(" · ".join(filter(None, (state, local_time(date) if date[:4].isdigit() else ""))))
        self.select_overview()

    def select_overview(self):
        self.scene.clearSelection()
        self.selected_overview = self.overview_nodes.get(self.overview_choice.currentData())
        self._selection(overview=True)

    def _render_overview(self, graph):
        if self.family == ("processing",):
            nodes = [node for node in graph.nodes.values() if node.kind == "task"]
        else:
            outgoing = {edge.source for edge in graph.edges}
            nodes = [node for node in graph.nodes.values()
                     if "version_id" in node.record and node.key not in outgoing]
        previous = self.overview_choice.currentData()
        self.overview_nodes = {node.key: node for node in nodes}
        self.overview_choice.blockSignals(True)
        self.overview_choice.clear()
        for node in nodes:
            self.overview_choice.addItem(node.title, node.key)
        index = self.overview_choice.findData(previous)
        if index < 0:
            current = graph.nodes.get(graph.current)
            key = current.scope if current is not None and self.family == ("processing",) else graph.current
            index = self.overview_choice.findData(key)
        self.overview_choice.setCurrentIndex(max(0, index))
        self.overview_choice.blockSignals(False)
        self.overview_card.setVisible(bool(nodes))
        self.selected_overview = None
        if self.overview_nodes: self._overview_changed()
        else:self.overview_info.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_actions()

    def _layout_actions(self):
        if not hasattr(self, "action_buttons"):
            return
        while self.detail_actions.count():
            item = self.detail_actions.takeAt(0)
            row = item.layout()
            while row.count():
                row.takeAt(0)
            row.deleteLater()
        width = max(1, self.width() - 34)
        used = 0
        row = None
        for button in self.action_buttons:
            needed = button.sizeHint().width()
            if row is None or used + needed + 6 > width:
                if row is not None:
                    row.addStretch()
                row = QHBoxLayout()
                row.setSpacing(6)
                self.detail_actions.addLayout(row)
                used = 0
            row.addWidget(button)
            used += needed + 6
        if row is not None:
            row.addStretch()

    def _render(self, graph):
        center = self.view.mapToScene(self.view.viewport().rect().center())
        self.scene.blockSignals(True)
        self.scene.clear()
        self.graph, self.items, self.edges = graph, {}, []
        self._render_overview(graph)
        flow = {key: node for key, node in graph.nodes.items()
                if node.kind != "task" and not node.record.get("scope_key")}
        positions = graph_positions(replace(graph, nodes=flow, edges=[edge for edge in graph.edges
                                   if edge.source in flow and edge.target in flow]))
        self.view.setVisible(bool(flow))
        self.height_tools.setVisible(bool(flow))
        if not flow:
            self.graph_splitter.setFixedHeight(self._detail_height())
        rails = defaultdict(int)
        for key, node in flow.items():
            item = HistoryNodeItem(node)
            item.current = key == graph.current
            item.setPos(*positions[key])
            self.scene.addItem(item)
            self.items[key] = item
        top_by_scope = {}
        for key, node in flow.items():
            y = positions[key][1]
            top_by_scope[node.scope] = min(y, top_by_scope.get(node.scope, y))
        for edge in graph.edges:
            if edge.source not in positions or edge.target not in positions:
                continue
            sx, sy = positions[edge.source]
            tx, ty = positions[edge.target]
            rail = None
            if tx - sx > COLUMN or tx <= sx:
                scope = graph.nodes[edge.target].scope
                rail = top_by_scope[scope] - 16 - rails[scope] * 8
                rails[scope] += 1
            item = HistoryEdgeItem(edge, QPointF(sx + SIZE[0], sy + SIZE[1] / 2),
                                   QPointF(tx, ty + SIZE[1] / 2), rail)
            self.scene.addItem(item)
            self.edges.append(item)
            if edge.label:
                caption = self.scene.addSimpleText(edge.label)
                font = caption.font()
                font.setPointSize(8)
                caption.setFont(font)
                caption.setBrush(QColor(theme.color("muted")))
                caption.setPos(tx - 15 - min(88, caption.boundingRect().width()), ty + 2)
                caption.setToolTip(edge.label)
                if caption.boundingRect().width() > 88:
                    caption.setText(QFontMetrics(font).elidedText(edge.label, Qt.TextElideMode.ElideRight, 88))
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-20, -20, 20, 20))
        self.view.setSceneRect(self.scene.sceneRect())
        self.scene.blockSignals(False)
        if self.selected_key in self.items:
            self.items[self.selected_key].setSelected(True)
        elif self.overview_nodes:self.select_overview()
        else:
            self._selection()
        self.note.setText("实线 · 直接来源    虚线 · 辅助输入    点线 · 引用关系"
                          if self.items else "选择下方历史概览，查看流程和相关操作。"
                          if self.overview_nodes else "当前范围没有已保存的历史记录。")
        if self.fit_next:
            self.fit_next = False
            self.fit()
        elif self.items:
            self.view.expand_view_margin()
            self.view.centerOn(center)

    def fit(self):
        rect = self.scene.sceneRect()
        if self.items and not rect.isEmpty():
            self.view.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
            if self.view.transform().m11() < 0.58:
                self.view.resetTransform()
                self.view.zoom(0.58)
                self.view.centerOn(self.items.get(self.graph.current, next(iter(self.items.values()))))

    def focus_current(self):
        if self.graph is not None and self.graph.current in self.items:
            self.view.centerOn(self.items[self.graph.current])

    def _actions(self, node):
        key = node.record.get("scope_key") or (node.key if node==self.selected_overview else None)
        if key:
            if self.family == ("processing",):
                return [("展开该流程", partial(self.show_task, key)), *self.node_actions(node)]
            return [("展开关系", partial(self.expand, key)),*self.node_actions(node)]
        return self.node_actions(node)

    def show_task(self, key):
        self.scope.setCurrentIndex(1)
        self.scope_keys = {key}
        self.fit_next = True
        self.refresh()

    def _selection(self, *, overview=False):
        if not overview:
            self.selected_overview = None
        self.selected_key = None
        self.detail_title.setText("节点详情")
        self.detail_text.setPlainText("选择图中的节点，查看来源、状态及可用操作。")
        chosen = [item for item in self.scene.selectedItems() if isinstance(item, HistoryNodeItem)]
        for button in self.action_buttons:
            button.hide()
            button.deleteLater()
        self.action_buttons.clear()
        path = set()
        node = self.selected_overview if overview else (chosen[0].node if chosen else None)
        if node is not None:
            if not overview:self.selected_key = node.key
            path.add(node.key)
            by_target = defaultdict(list)
            for edge in self.edges:
                by_target[edge.edge.target].append(edge)
            pending = [node.key]
            while pending:
                for item in by_target[pending.pop()]:
                    if item.edge.source not in path:
                        path.add(item.edge.source)
                        pending.append(item.edge.source)
            names = [f"{self.graph.nodes[item.edge.source].title} {item.edge.label}".strip()
                     for item in by_target[node.key]]
            self.detail_title.setText(("历史整体摘要：" if overview else "当前节点：")+node.title)
            kinds = {"task": "处理流程", "step": "处理步骤", "raw": "原始光谱", "peak": "寻峰结果",
                     "workbook": "导入工作簿", "ellipse": "椭圆偏振结果", "fit": "拟合结果", "qwp": "旋性结果"}
            lines = [f"类型：{kinds.get(node.kind, node.kind)}", STATUS.get(node.status, node.status), node.detail]
            if names:
                lines.extend(("直接关联来源", *names))
            self.detail_text.setPlainText("\n".join(filter(None, lines)))
            for caption, callback in self._actions(node):
                button = QPushButton(caption, self.action_area)
                button.clicked.connect(callback)
                self.action_buttons.append(button)
        self.action_area.setVisible(bool(self.action_buttons))
        self._layout_actions()
        QTimer.singleShot(0, self, self._apply_graph_height)
        for item in self.edges:
            item.highlight(item.edge.target in path and item.edge.source in path)

    def _menu(self, point):
        item = self.view.itemAt(point)
        if isinstance(item, HistoryNodeItem):
            self.scene.clearSelection()
            item.setSelected(True)
            menu = QMenu(self)
            for caption, callback in self._actions(item.node):
                menu.addAction(caption, callback)
            if not menu.isEmpty():
                menu.exec(self.view.viewport().mapToGlobal(point))
