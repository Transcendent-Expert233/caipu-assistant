"""Shared range-check gestures and estimates for selecting plotting inputs."""
from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, Signal, Slot
from PySide6.QtWidgets import (QApplication, QDialog, QLabel, QListWidget, QMessageBox,
                               QProgressBar, QPushButton, QStyle, QVBoxLayout)


class CheckRanges(QObject):
    """Apply a check gesture, not a row selection; notify expensive consumers once."""
    toggled = Signal(list, bool)
    finished = Signal()

    def __init__(self, view, *, whole_row=False):
        super().__init__(view)
        self.view = view
        self.whole_row = whole_row
        self.is_list = isinstance(view, QListWidget)
        self.anchor = None
        self.last = None
        self.visited = set()
        self.state = False
        view.viewport().installEventFilter(self)
        view.installEventFilter(self)
        self._viewport = view.viewport()

    def _item(self, row):
        return self.view.item(row) if self.is_list else self.view.item(row, 0)

    def detach(self, *_):
        self.view.viewport().removeEventFilter(self)
        self.view.removeEventFilter(self)
        self.end()

    def reset(self):
        self.end()
        self.anchor = None

    def end(self):
        if self.last is not None:
            self.last = None
            self.visited.clear()
            self.finished.emit()

    def _segment(self, start, end):
        low, high = sorted((start, end))
        rows = [r for r in range(low, high + 1) if r not in self.visited
                and not self.view.isRowHidden(r) and self._item(r) is not None]
        self.visited.update(rows)
        if rows:
            self.toggled.emit(rows, self.state)

    def _check_hit(self, event, index):
        if index.column() != 0:
            return False
        item = self._item(index.row())
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        if self.whole_row or not self.is_list:
            return True
        style = self.view.style()
        width = style.pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth,None,self.view)
        pad = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin,None,self.view)+3
        rect = self.view.visualRect(index)
        x = event.position().toPoint().x()
        distance = rect.right()-x if self.view.isRightToLeft() else x-rect.left()
        return 0 <= distance <= width+2*pad

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.Type.FocusOut, QEvent.Type.Hide, QEvent.Type.UngrabMouse):
            self.end()
        elif kind == QEvent.Type.KeyPress and self.last is not None and event.key() == Qt.Key.Key_Escape:
            self.end()
            return True
        elif watched is self._viewport:
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.end()
                index = self.view.indexAt(event.position().toPoint())
                if index.isValid() and self._check_hit(event, index):
                    row = index.row()
                    base = self.anchor if self.anchor is not None and event.modifiers() & Qt.KeyboardModifier.ShiftModifier else row
                    self.view.setFocus(Qt.FocusReason.MouseFocusReason)
                    self.state = self._item(row).checkState() != Qt.CheckState.Checked
                    self.last = self.anchor = row
                    self._segment(base, row)
                    return True
            elif kind == QEvent.Type.MouseMove and self.last is not None:
                row = self.view.indexAt(event.position().toPoint()).row()
                if row >= 0:
                    self._segment(self.last, row)
                    self.last = row
                return True
            elif kind == QEvent.Type.MouseButtonRelease and self.last is not None and event.button() == Qt.MouseButton.LeftButton:
                row = self.view.indexAt(event.position().toPoint()).row()
                if row >= 0:
                    self._segment(self.last, row)
                self.end()
                return True
        return False

    def set_rows(self, rows, state):
        flag = Qt.CheckState.Checked if state else Qt.CheckState.Unchecked
        with QSignalBlocker(self.view):
            for r in rows:
                item = self._item(r)
                if item is not None and item.checkState() != flag:
                    item.setCheckState(flag)


class PlotImportGuard:
    """One operation's cost acknowledgement; points are never counted as layers."""
    def __init__(self, parent, existing=0):
        self.parent, self.existing = parent, existing
        self.approved_sources = self.approved_layers = 0

    def allow(self, *, sources=0, layers=None, scan=False):
        total = self.existing + layers if layers is not None else None
        costly_read = sources > max(1000, self.approved_sources)
        costly_draw = layers and total > max(200, self.approved_layers)
        if not costly_read and not costly_draw:
            return True
        lines = []
        if sources:
            lines.append(f"已选 {sources:,} 个数据来源。")
        if costly_read:
            lines.append("大量来源的读取可能需要较长时间。")
        if layers is not None:
            lines.append(f"预计新增 {layers:,} 个独立图层，全图共 {total:,} 个。")
        elif scan:
            lines.append("这些来源可组成扫描曲线；测量点数不代表独立图层数。")
        if costly_draw:
            lines.append("绘图及交互可能较慢。")
        # Nest the confirmation in the picker currently being accepted, not behind it.
        host = QApplication.activeModalWidget()
        box = QMessageBox(host if host is not None and
                          (host is self.parent or self.parent.isAncestorOf(host)) else self.parent)
        box.setWindowTitle("确认批量导入")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("\n".join(lines))
        back = box.addButton("返回修改选择", QMessageBox.ButtonRole.RejectRole)
        go = box.addButton("继续导入", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(back)
        box.setEscapeButton(back)
        box.exec()
        confirmed = box.clickedButton() is go
        box.deleteLater()
        if not confirmed:
            return False
        self.approved_sources = max(self.approved_sources, sources)
        self.approved_layers = max(self.approved_layers, total or 0)
        return True


class PlotReadDialog(QDialog):
    """Window-modal progress without QProgressDialog's nested event processing."""

    canceled = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("读取绘图数据")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.message = QLabel("准备读取绘图数据…")
        self.message.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.cancel_button = QPushButton("取消导入")
        self.cancel_button.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.message)
        layout.addWidget(self.bar)
        layout.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignRight)
        self.resize(420, self.sizeHint().height())
        self._active = True
        self.is_current = lambda: True

    @Slot(int, int, str)
    def report(self, count, total, message):
        if not self._active or not self.is_current():
            return
        if message:
            self.message.setText(message)
        self.bar.setRange(0, max(0, total))
        if total > 0:
            self.bar.setValue(max(0, min(count, total)))

    def reject(self):
        if self._active:
            self._active = False
            self.canceled.emit()
        super().reject()

    def retire(self):
        # No modal exec(), processEvents(), reset(), or implicit event loop here.
        # Mark inactive before hiding; queued progress must never reopen the dialog.
        self._active = False
        self.hide()


def start_plot_read(owner, method, args, on_result, *, immediate=False):
    """Keep cancellation cooperative: no killing threads or interrupting DB transactions."""
    from threading import Event
    from time import monotonic
    from PySide6.QtWidgets import QWidget
    from PySide6.QtCore import QTimer
    from shiboken6 import isValid
    from gui.spectrum_analysis.analysis_worker import start_analysis_task
    cancel = Event()
    old = getattr(owner, "_plot_read_token", None)
    if old is not None:
        old.set()
        old_dialog = getattr(owner, "_plot_read_dialog", None)
        if old_dialog is not None and isValid(old_dialog):
            old_dialog.retire()
    owner._plot_read_token = cancel
    data, root, plan, spec = owner.data, owner.root_path, owner.plan, owner.spec
    dialog = PlotReadDialog(owner)
    owner._plot_read_dialog = dialog
    dialog.canceled.connect(cancel.set)
    def invalidate(*_):
        cancel.set()
    owner.destroyed.connect(invalidate)
    class Cancelled(Exception):
        pass

    def load(progress=None):
        last = 0.0
        def tick(done, total, message=""):
            nonlocal last
            if cancel.is_set():
                raise Cancelled()
            now = monotonic()
            if last == 0.0 or done == total or now-last >= .08:
                last = now
                progress(done, total, message)
        try:
            tick(0, 0)
            return method(root, *args, progress=tick)
        except Cancelled:
            return None

    def current():
        return (isValid(owner) and owner._plot_read_token is cancel and owner.data is data and
                owner.root_path == root and owner.plan == plan and owner.spec is spec)
    dialog.is_current = current

    def updating():
        return current() and not cancel.is_set() and isValid(dialog) and dialog._active
    def dispose():
        if isValid(dialog):
            dialog.retire()
    def complete(packet):
        dispose()
        if current():
            if cancel.is_set():
                owner.status.setText("已取消导入，原有图层未更改。")
            elif packet is not None:
                on_result(packet)
    def error(message):
        dispose()
        if current() and not cancel.is_set():
            owner.status.setText(message)
    def finished():
        if isValid(dialog):
            dialog.retire()
            dialog.deleteLater()
        if isValid(owner):
            # Do not retain Events/callbacks after successive small imports.
            try:
                owner.destroyed.disconnect(invalidate)
            except (RuntimeError, TypeError):
                pass
            if getattr(owner,"_plot_read_token",None) is cancel:
                owner._plot_read_token = None
                owner._plot_read_dialog = None

    # Disabling the whole page would also disable a parented cancel dialog if the
    # editor itself is a top-level window. Freeze only the editor's own controls.
    controls = tuple(w for w in owner.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
                     if w is not dialog and w is not owner.progress and not w.isWindow())
    if immediate:
        dialog.show()
    worker = start_analysis_task(owner, load, on_result=complete, on_error=error,
                                 on_finished=finished, progress_bar=owner.progress,
                                 task_title="导入绘图数据", busy_widgets=controls,
                                 on_progress=dialog.report)
    # A single large file can run for seconds between progress callbacks.
    def delayed():
        if updating() and isValid(worker) and worker.isRunning():
            dialog.show()
    QTimer.singleShot(500, dialog, delayed)
    return worker
