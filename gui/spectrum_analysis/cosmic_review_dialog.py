# -*- coding: utf-8 -*-

"""宇宙射线自动判定结果的多图核验与单谱点选编辑。"""

from __future__ import annotations

import math

import numpy as np
from matplotlib.backend_bases import MouseButton
from gui.widgets.plot_canvas import FigureCanvasQTAgg as FigureCanvas
from gui.widgets.button_styles import style_primary_action_button
from gui.widgets.table_layout import configure_scrollable_table, configure_table_height_policy
from gui.widgets.matplotlib_toolbar import SvgPreferredNavigationToolbar as NavigationToolbar
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QButtonGroup,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from processing.cosmic_ray import correct_cosmic_rays
from gui.widgets.message_boxes import ask_yes_no
from processing.plot_style import configure_matplotlib_chinese, wrap_spectrum_title
from processing.axis_conversion import spectrum_display_axis, ir_limits_to_display_limits


def _display_indices(values: np.ndarray, max_points: int) -> np.ndarray:
    """为界面绘图进行保峰抽样，降低大量点重绘时的卡顿。"""

    values = np.asarray(values, dtype=float)
    point_count = int(values.size)
    max_points = max(100, int(max_points))
    if point_count <= max_points:
        return np.arange(point_count, dtype=int)

    # 每个抽样段同时保留最小值和最大值，使窄尖峰在缩略图中保持可见。
    bin_count = max(2, max_points // 2)
    edges = np.linspace(0, point_count, bin_count + 1, dtype=int)
    kept = {0, point_count - 1}
    for start, end in zip(edges[:-1], edges[1:]):
        if end <= start:
            continue
        segment = values[start:end]
        finite_positions = np.flatnonzero(np.isfinite(segment))
        if finite_positions.size == 0:
            continue
        finite_values = segment[finite_positions]
        kept.add(start + int(finite_positions[int(np.argmin(finite_values))]))
        kept.add(start + int(finite_positions[int(np.argmax(finite_values))]))
    return np.asarray(sorted(kept), dtype=int)


def _add_outer_selection_frame(axis, pad_points: float = 4.0, linewidth: float = 2.4):
    """在坐标轴外侧绘制闭合的选中框，避免四条外移 spine 在角点断开。

    pad_points 使用物理点数定义，再按当前 Axes 的实际英寸尺寸换算为
    axes fraction，因此四条边由同一个 Rectangle patch 构成，四角连续。
    """
    position = axis.get_position()
    figure = axis.figure
    axes_width_inches = float(position.width) * float(figure.get_figwidth())
    axes_height_inches = float(position.height) * float(figure.get_figheight())
    if axes_width_inches <= 0 or axes_height_inches <= 0:
        return None

    pad_inches = float(pad_points) / 72.0
    pad_x = pad_inches / axes_width_inches
    pad_y = pad_inches / axes_height_inches

    frame = Rectangle(
        (-pad_x, -pad_y),
        1.0 + 2.0 * pad_x,
        1.0 + 2.0 * pad_y,
        transform=axis.transAxes,
        fill=False,
        edgecolor="black",
        linewidth=float(linewidth),
        clip_on=False,
        zorder=12,
        joinstyle="miter",
    )
    axis.add_patch(frame)
    return frame


class CosmicReviewDialog(QDialog):
    """每一项对应一个 SPE 文件中的一个 frame。"""

    DELETE_HIT_RADIUS_PX = 30.0
    GRID_ROWS = 2
    GRID_COLUMNS = 5

    def __init__(
        self,
        records,
        x_limits=None,
        high_on_left=False,
        axis_mode="ir_wavenumber_cm",
        parent=None,
    ):
        super().__init__(parent)
        configure_matplotlib_chinese()
        self.setWindowTitle("核验宇宙射线点")
        self._set_large_initial_size()

        self.records = records
        # 总览固定为 2 行 × 5 列，使各批次标题和图像尺寸保持一致。
        self.rows = self.GRID_ROWS
        self.columns = self.GRID_COLUMNS
        self.page_size = self.rows * self.columns
        self.x_limits = x_limits
        self.high_on_left = bool(high_on_left)
        self.page_index = 0
        self.selected_flat_index = 0

        self.all_entries = [
            (ri, fi) for ri, record in enumerate(records)
            for fi in range(record.frame_count)
        ]
        self.review_reasons = [
            record.metadata.get("cosmic_review_reasons", {}) for record in records
        ]
        self.review_entries = [
            entry for entry in self.all_entries if self.review_reasons[entry[0]]
        ]
        self._set_frame_scope(False)

        self.original_masks = [
            None if record.cosmic_masks is None else record.cosmic_masks.copy()
            for record in records
        ]
        self.original_excluded_frames = [
            list(record.metadata.get("excluded_frame_indices", []) or [])
            for record in records
        ]

        self.grid_figure = Figure(figsize=(15, 5.4), dpi=100)
        self.grid_canvas = FigureCanvas(self.grid_figure)
        self.detail_figure = Figure(figsize=(12, 7), dpi=100)
        self.detail_canvas = FigureCanvas(self.detail_figure)
        self.detail_toolbar = NavigationToolbar(self.detail_canvas, self)
        self.detail_toolbar.setToolTip(
            "可使用放大、平移和复位工具观察局部谱线。启用放大或平移时，"
            "鼠标点击不会增删宇宙射线点。"
        )

        self.page_label = QLabel()
        self.selection_label = QLabel()
        self.selection_label.setWordWrap(True)
        self.help_label = QLabel(
            "在大图中左键添加待去除点，右键删除红点附近的点；也可输入单个索引或起止索引批量增删（索引从 0 开始）。"
            "“全部取消”清空当前 Frame 的待去除点，“恢复自动判定”重新载入自动结果。"
            "若 Frame 整体失效，可点击“弃用当前 Frame”将其排除出后续时间归一化和帧平均；再次点击可恢复。"
            "图中曲线为修复预览，红点为待去除的原始数据点。"
        )
        self.help_label.setWordWrap(True)

        self.cursor_info_label = QLabel(
            "光标位置：将鼠标移动到下方大图上，可查看最近的数据点索引。"
        )
        self.cursor_info_label.setWordWrap(True)
        self.cursor_info_label.setStyleSheet("color: #1f4e79;")

        self.operation_status_label = QLabel("请选择一张谱进行核验。")
        self.operation_status_label.setWordWrap(True)
        self.operation_status_label.setStyleSheet("color: #555555;")

        self.previous_button = QPushButton("上一页")
        self.previous_button.setToolTip("查看前一页待核验光谱。")
        self.next_button = QPushButton("下一页")
        self.next_button.setToolTip("查看后一页待核验光谱。")
        self.exclude_frame_button = QPushButton("弃用当前帧")
        self.exclude_frame_button.setToolTip(
            "将当前 Frame 排除出后续处理；再次点击可恢复。原始 SPE 文件不会被修改。"
        )
        self.axis_mode_combo = QComboBox()
        self.axis_mode_combo.addItem("红外波数 / cm⁻¹", "ir_wavenumber_cm")
        self.axis_mode_combo.addItem("SFG 波长 / nm", "wavelength_nm")
        self.axis_mode_combo.setToolTip("选择核验总览图和大图的横坐标；默认红外波数。")
        axis_index = self.axis_mode_combo.findData(str(axis_mode or "ir_wavenumber_cm"))
        if axis_index >= 0:
            self.axis_mode_combo.setCurrentIndex(axis_index)
        self.high_wavenumber_left_checkbox = QCheckBox("高波数在左侧")
        self.high_wavenumber_left_checkbox.setChecked(bool(high_on_left))
        self.high_wavenumber_left_checkbox.setToolTip(
            "仅在红外波数横坐标下生效。勾选后高波数显示在左侧；"
            "该选择会同步到第一阶段正式导出的谱图。"
        )

        self.zoom_corrected_y_checkbox = QCheckBox("纵轴按去除后谱线缩放")
        self.zoom_corrected_y_checkbox.setChecked(False)
        self.zoom_corrected_y_checkbox.setToolTip(
            "勾选后，纵坐标范围只根据去除宇宙射线后的预览谱线计算，忽略红色原始待去除点的极高强度。"
            "适合在强宇宙射线峰已经标记后检查剩余肩部是否清除完整。过高的红点可能暂时超出显示范围。"
        )
        self.accept_button = QPushButton("接受当前核验结果")
        style_primary_action_button(self.accept_button)
        self.accept_button.setToolTip(
            "保存当前红点选择，并据此进行宇宙射线插值修复。"
        )
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setToolTip("取消本次核验，不执行宇宙射线修复。")

        self.point_table = QTableWidget(0, 3)
        self.point_table.setHorizontalHeaderLabels(
            ["数据点索引", "红外波数 (cm⁻¹)", "原始强度"]
        )
        self.point_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.point_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.point_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.point_table.verticalHeader().setVisible(False)
        configure_scrollable_table(
            self.point_table,
            {0: 110, 1: 190, 2: 190},
        )
        configure_table_height_policy(self.point_table, populated_min_height=150)
        self.point_table.setToolTip(
            "列出当前 Frame 中准备去除的全部数据点。第一列就是谱线实际数据索引，"
            "不会因增删其他点而重新编号。"
        )

        self.delete_selected_button = QPushButton("移除列表中选中的点")
        self.delete_selected_button.setToolTip(
            "将坐标列表中当前选中的数据点从待去除集合中移除。"
        )
        self.delete_selected_button.setEnabled(False)
        self.clear_all_points_button = QPushButton("全部取消")
        self.clear_all_points_button.setToolTip(
            "清空当前 Frame 的全部待去除点，使这一 Frame 保留原始谱线数据。"
        )
        self.clear_all_points_button.setEnabled(False)
        self.restore_current_frame_button = QPushButton("恢复自动判定")
        self.restore_current_frame_button.setToolTip(
            "将当前 Frame 的待去除点恢复为程序进入人工核验前的自动判定结果。"
            "其他 Frame 已完成的人工核验不会受到影响。"
        )
        self.restore_current_frame_button.setEnabled(False)

        self.data_index_label = QLabel("输入单个数据点索引：")
        self.data_index_spin = QSpinBox()
        self.data_index_spin.setRange(0, 0)
        self.data_index_spin.setFixedWidth(92)
        self.data_index_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.data_index_spin.setToolTip(
            "输入谱线中的实际数据点索引，索引从 0 开始。"
            "当自动判定宽度不够时，可输入相邻索引并加入待去除集合。"
        )
        self.add_index_button = QPushButton("加入待去除")
        self.add_index_button.setToolTip(
            "把输入的数据点索引加入待去除集合，适合补充宇宙射线尖峰两侧漏掉的点。"
        )
        self.remove_index_button = QPushButton("从待去除中移除")
        self.remove_index_button.setToolTip(
            "把输入的数据点索引从待去除集合中移除。"
        )

        self.range_index_label = QLabel("输入数据点索引段：")
        self.range_start_spin = QSpinBox()
        self.range_start_spin.setRange(0, 0)
        self.range_start_spin.setFixedWidth(82)
        self.range_start_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.range_start_spin.setToolTip(
            "输入要整段处理的起始数据点索引，起始和终止索引都包含在处理范围内。"
        )
        self.range_to_label = QLabel("至")
        self.range_end_spin = QSpinBox()
        self.range_end_spin.setRange(0, 0)
        self.range_end_spin.setFixedWidth(82)
        self.range_end_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.range_end_spin.setToolTip(
            "输入要整段处理的终止数据点索引。若小于起始索引，程序会自动交换两者。"
        )
        self.add_range_button = QPushButton("整段加入待去除")
        self.add_range_button.setToolTip(
            "将起始索引到终止索引之间的全部数据点加入待去除集合，范围包含两端。"
        )
        self.remove_range_button = QPushButton("整段取消去除")
        self.remove_range_button.setToolTip(
            "将起始索引到终止索引之间的全部数据点从待去除集合中移除，范围包含两端。"
        )

        navigation = QHBoxLayout()
        scope_switch = QWidget()
        scope_layout = QHBoxLayout(scope_switch)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        scope_layout.setSpacing(0)
        self.doubtful_frames_button = QPushButton("仅核验疑难帧")
        self.all_frames_button = QPushButton("显示全部帧")
        self.frame_scope_group = QButtonGroup(self)
        self.frame_scope_group.setExclusive(True)
        for button, side in (
            (self.doubtful_frames_button, "left"),
            (self.all_frames_button, "right"),
        ):
            button.setCheckable(True)
            button.setMinimumHeight(32)
            self.frame_scope_group.addButton(button)
            scope_layout.addWidget(button)
            button.setStyleSheet(
                "QPushButton { background: #edf0f3; color: #465566;"
                "border: 1px solid #aebac7; padding: 4px 12px;"
                f"border-top-{side}-radius: 7px; border-bottom-{side}-radius: 7px;"
                "}"
                "QPushButton:hover:!checked { background: #dfe7ef; }"
                "QPushButton:checked { background: #2166ac; color: white;"
                "border-color: #2166ac; font-weight: bold; }"
                "QPushButton:focus { border-color: #133759; }"
            )
        self.doubtful_frames_button.setChecked(True)
        self.all_frames_button.toggled.connect(self._change_frame_scope)
        navigation.addWidget(scope_switch)
        navigation.addWidget(self.previous_button)
        navigation.addWidget(self.page_label)
        navigation.addWidget(self.next_button)
        navigation.addSpacing(18)
        navigation.addWidget(QLabel("预览横坐标："))
        navigation.addWidget(self.axis_mode_combo)
        navigation.addWidget(self.high_wavenumber_left_checkbox)
        navigation.addSpacing(12)
        navigation.addWidget(self.zoom_corrected_y_checkbox)
        navigation.addSpacing(12)
        navigation.addWidget(self.exclude_frame_button)
        navigation.addStretch()

        data_index_layout = QHBoxLayout()
        data_index_layout.addWidget(self.data_index_label)
        data_index_layout.addWidget(self.data_index_spin)
        data_index_layout.addWidget(self.add_index_button)
        data_index_layout.addWidget(self.remove_index_button)
        data_index_layout.addStretch()

        data_range_layout = QHBoxLayout()
        data_range_layout.addWidget(self.range_index_label)
        data_range_layout.addWidget(self.range_start_spin)
        data_range_layout.addWidget(self.range_to_label)
        data_range_layout.addWidget(self.range_end_spin)
        data_range_layout.addWidget(self.add_range_button)
        data_range_layout.addWidget(self.remove_range_button)
        data_range_layout.addStretch()

        point_panel = QWidget()
        point_panel_layout = QVBoxLayout(point_panel)
        point_panel_layout.setContentsMargins(8, 0, 0, 0)
        point_panel_layout.addWidget(QLabel("当前待去除点坐标"))
        point_panel_layout.addWidget(self.point_table, 1)
        point_panel_layout.addLayout(data_index_layout)
        point_panel_layout.addLayout(data_range_layout)
        point_action_layout = QHBoxLayout()
        point_action_layout.addWidget(self.delete_selected_button)
        point_action_layout.addWidget(self.clear_all_points_button)
        point_action_layout.addWidget(self.restore_current_frame_button)
        point_action_layout.addStretch(1)
        point_panel_layout.addLayout(point_action_layout)

        detail_panel = QWidget()
        detail_panel_layout = QVBoxLayout(detail_panel)
        detail_panel_layout.setContentsMargins(0, 0, 8, 0)
        detail_panel_layout.addWidget(self.detail_toolbar)
        detail_panel_layout.addWidget(self.detail_canvas, 1)

        lower_splitter = QSplitter(Qt.Orientation.Horizontal)
        lower_splitter.addWidget(detail_panel)
        lower_splitter.addWidget(point_panel)
        lower_splitter.setStretchFactor(0, 6)
        lower_splitter.setStretchFactor(1, 2)
        lower_splitter.setSizes([1200, 560])

        overview_panel = QWidget()
        overview_layout = QVBoxLayout(overview_panel)
        overview_layout.setContentsMargins(0, 0, 0, 0)
        overview_layout.addWidget(self.grid_canvas, 1)

        main_splitter = QSplitter(Qt.Orientation.Vertical)
        main_splitter.addWidget(overview_panel)
        main_splitter.addWidget(lower_splitter)
        main_splitter.setStretchFactor(0, 3)
        main_splitter.setStretchFactor(1, 6)
        main_splitter.setSizes([360, 680])

        action = QHBoxLayout()
        action.addStretch()
        action.addWidget(self.accept_button)
        action.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addLayout(navigation)
        layout.addWidget(main_splitter, 1)
        layout.addWidget(self.selection_label)
        layout.addWidget(self.help_label)
        layout.addWidget(self.cursor_info_label)
        layout.addWidget(self.operation_status_label)
        layout.addLayout(action)

        self.previous_button.clicked.connect(self._previous_page)
        self.next_button.clicked.connect(self._next_page)
        self.exclude_frame_button.clicked.connect(self._toggle_current_frame_exclusion)
        self.zoom_corrected_y_checkbox.toggled.connect(self._on_y_zoom_toggled)
        self.axis_mode_combo.currentIndexChanged.connect(self._on_axis_mode_changed)
        self.high_wavenumber_left_checkbox.toggled.connect(self._on_high_wavenumber_left_changed)
        self.accept_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        self.delete_selected_button.clicked.connect(self._delete_selected_table_point)
        self.clear_all_points_button.clicked.connect(self._clear_current_frame_points)
        self.restore_current_frame_button.clicked.connect(self._restore_current_frame_auto_mask)
        self.add_index_button.clicked.connect(self._add_input_index)
        self.remove_index_button.clicked.connect(self._remove_input_index)
        self.add_range_button.clicked.connect(self._add_input_range)
        self.remove_range_button.clicked.connect(self._remove_input_range)
        self.data_index_spin.lineEdit().returnPressed.connect(self._add_input_index)
        self.range_start_spin.lineEdit().returnPressed.connect(self._add_input_range)
        self.range_end_spin.lineEdit().returnPressed.connect(self._add_input_range)
        self.point_table.itemSelectionChanged.connect(
            self._on_point_table_selection_changed
        )
        self.grid_canvas.mpl_connect("button_press_event", self._on_grid_click)
        self.detail_canvas.mpl_connect("button_press_event", self._on_detail_click)
        self.detail_canvas.mpl_connect("motion_notify_event", self._on_detail_motion)

        if not self.entries:
            self.accept_button.setEnabled(bool(self.all_entries))
            self.data_index_spin.setEnabled(False)
            self.add_index_button.setEnabled(False)
            self.remove_index_button.setEnabled(False)
            self.range_start_spin.setEnabled(False)
            self.range_end_spin.setEnabled(False)
            self.add_range_button.setEnabled(False)
            self.remove_range_button.setEnabled(False)
            self.clear_all_points_button.setEnabled(False)
            self.restore_current_frame_button.setEnabled(False)
            self.exclude_frame_button.setEnabled(False)
        self._update_axis_option_state()
        self._draw_page()
        self._draw_detail()

    def _set_large_initial_size(self):
        """尽量使用屏幕可用区域，给单谱点选留出足够空间。"""

        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1750, 1050)
            self.setMinimumSize(1250, 820)
            return
        geometry = screen.availableGeometry()
        width = max(1150, int(geometry.width() * 0.95))
        height = max(780, int(geometry.height() * 0.92))
        width = min(width, geometry.width())
        height = min(height, geometry.height())
        self.resize(width, height)
        self.setMinimumSize(
            min(1250, geometry.width()),
            min(800, geometry.height()),
        )

    def _set_frame_scope(self, show_all):
        current = (
            self.entries[self.selected_flat_index]
            if getattr(self, "entries", None) else None
        )
        self.show_all_frames = show_all
        self.entries = self.all_entries if show_all else self.review_entries
        # 在当前视图按文件轮换颜色，筛选跳过文件时也保持相邻文件颜色不同。
        record_order = dict.fromkeys(ri for ri, _ in self.entries)
        self.record_colors = {
            ri: ("#2166ac", "#0d765d")[i % 2]
            for i, ri in enumerate(record_order)
        }
        if current in self.entries:
            self.selected_flat_index = self.entries.index(current)
        else:
            self.selected_flat_index = next(
                (i for i, (ri, fi) in enumerate(self.entries)
                 if str(fi) in self.review_reasons[ri]), 0
            )
        self.page_index = self.selected_flat_index // self.page_size

    def _change_frame_scope(self, show_all):
        self._set_frame_scope(show_all)
        self.point_table.clearSelection()
        self._draw_page()
        self._draw_detail()

    def _page_count(self):
        return max(1, math.ceil(len(self.entries) / self.page_size))

    def _current_page_entries(self):
        start = self.page_index * self.page_size
        return list(enumerate(self.entries[start:start + self.page_size], start=start))

    @staticmethod
    def _corrected_frame(record, frame_index):
        original = np.asarray(record.raw_frames[frame_index], dtype=float)
        mask = np.asarray(record.cosmic_masks[frame_index], dtype=bool)
        corrected = correct_cosmic_rays(
            original.reshape(1, -1), mask.reshape(1, -1)
        )[0]
        return original, mask, corrected

    def _original_frame_mask(self, record_index, frame_index, shape):
        """返回当前 Frame 进入人工核验时的自动判定掩膜。"""

        original = self.original_masks[record_index]
        if original is None:
            return np.zeros(shape, dtype=bool)
        return np.asarray(original[frame_index], dtype=bool).copy()

    @staticmethod
    def _excluded_frame_indices(record):
        values = record.metadata.get("excluded_frame_indices", []) or []
        result = set()
        for value in values:
            try:
                index = int(value)
            except Exception:
                continue
            if 0 <= index < record.frame_count:
                result.add(index)
        return result

    @classmethod
    def _is_frame_excluded(cls, record, frame_index):
        return int(frame_index) in cls._excluded_frame_indices(record)

    @classmethod
    def _set_frame_excluded(cls, record, frame_index, excluded):
        indices = cls._excluded_frame_indices(record)
        if excluded:
            indices.add(int(frame_index))
        else:
            indices.discard(int(frame_index))
        record.metadata["excluded_frame_indices"] = sorted(indices)
        record.metadata["excluded_frame_count"] = len(indices)

    def _axis_mode(self):
        return str(self.axis_mode_combo.currentData() or "ir_wavenumber_cm")

    def axis_mode(self):
        """返回用户在核验窗口最终选择的横坐标模式。"""
        return self._axis_mode()

    def high_wavenumber_on_left(self):
        """返回核验窗口最终的红外波数显示方向。"""
        return bool(
            self._axis_mode() == "ir_wavenumber_cm"
            and self.high_wavenumber_left_checkbox.isChecked()
        )

    def _display_x(self, record):
        return np.asarray(spectrum_display_axis(record, self._axis_mode(), 800.0), dtype=float)

    def _display_x_limits(self, record):
        return ir_limits_to_display_limits(record, self.x_limits, self._axis_mode(), 800.0)

    def _update_axis_option_state(self):
        is_ir = self._axis_mode() == "ir_wavenumber_cm"
        self.high_wavenumber_left_checkbox.setEnabled(is_ir)
        self.high_on_left = bool(is_ir and self.high_wavenumber_left_checkbox.isChecked())

    def _on_axis_mode_changed(self, _index):
        self._update_axis_option_state()
        if self._axis_mode() == "wavelength_nm":
            self.point_table.setHorizontalHeaderLabels(["数据点索引", "SFG 波长 (nm)", "原始强度"])
        else:
            self.point_table.setHorizontalHeaderLabels(["数据点索引", "红外波数 (cm⁻¹)", "原始强度"])
        self.operation_status_label.setText("已切换预览横坐标。" if self.entries else "没有可显示的 Frame。")
        self._draw_page()
        self._draw_detail()

    def _on_high_wavenumber_left_changed(self, _checked):
        self._update_axis_option_state()
        self.operation_status_label.setText(
            "已更新红外波数显示方向。" if self.entries else "没有可显示的 Frame。"
        )
        self._draw_page()
        self._draw_detail()

    @staticmethod
    def _set_corrected_ylim(axis, x, corrected, x_limits=None):
        """按当前可见横坐标范围内的修复后谱线设置纵轴，忽略红色原始异常点。"""

        x = np.asarray(x, dtype=float)
        corrected = np.asarray(corrected, dtype=float)
        finite = np.isfinite(x) & np.isfinite(corrected)
        if x_limits is not None:
            lower, upper = sorted((float(x_limits[0]), float(x_limits[1])))
            finite &= (x >= lower) & (x <= upper)
        values = corrected[finite]
        if values.size == 0:
            return
        y_min = float(np.nanmin(values))
        y_max = float(np.nanmax(values))
        span = y_max - y_min
        if not np.isfinite(span):
            return
        if span <= 0:
            margin = max(abs(y_max) * 0.05, 1.0)
        else:
            margin = max(span * 0.06, 1e-12)
        axis.set_ylim(y_min - margin, y_max + margin)

    def _on_y_zoom_toggled(self, _checked):
        self.operation_status_label.setText(
            "已更新纵坐标缩放方式。" if self.entries else "没有可显示的 Frame。"
        )
        self._draw_page()
        self._draw_detail()

    def _draw_overview_axis(self, axis, flat_index, record_index, frame_index):
        axis.clear()
        axis.set_visible(True)
        record = self.records[record_index]
        excluded = self._is_frame_excluded(record, frame_index)
        x = self._display_x(record)
        display_limits = self._display_x_limits(record)
        original, mask, corrected = self._corrected_frame(record, frame_index)
        plot_indices = _display_indices(corrected, max_points=1800)
        axis.plot(x[plot_indices], corrected[plot_indices], linewidth=0.75, color=self.record_colors[record_index])
        if np.any(mask):
            axis.scatter(x[mask], original[mask], color="red", s=20, zorder=4)
        if excluded:
            axis.text(
                0.5, 0.5, "已弃用", ha="center", va="center",
                transform=axis.transAxes, fontsize=12, fontweight="bold", alpha=0.72,
            )

        # 标题放在子图外部上方。文件名优先按“-”分成最多两行，Frame 信息
        # 合并到最后一行；配合固定 2×5 排布和较大行距，不遮挡谱线或相邻子图。
        wrapped_name = wrap_spectrum_title(
            record.display_name,
            max_chars=18,
            max_lines=2,
        )
        title_lines = wrapped_name.splitlines() or [record.display_name]
        reason = self.review_reasons[record_index].get(str(frame_index), "")
        role = "疑难帧" if reason else ("参考帧" if not self.show_all_frames else "")
        state_suffix = "".join(f"  |  {label}" for label in (role, "已弃用" if excluded else "") if label)
        title_lines[-1] = f"{title_lines[-1]}  |  Frame {frame_index + 1}{state_suffix}"
        axis.set_title(
            "\n".join(title_lines),
            fontsize=7,
            color=self.record_colors[record_index],
            fontweight="bold" if reason else "normal",
            pad=4,
            linespacing=1.0,
            loc="center",
        )
        axis.tick_params(labelsize=7)
        axis.grid(True, alpha=0.2)
        if display_limits is not None:
            axis.set_xlim(*display_limits)
        if self._axis_mode() != "wavelength_nm" and self.high_on_left:
            axis.invert_xaxis()
        if self.zoom_corrected_y_checkbox.isChecked():
            self._set_corrected_ylim(axis, x, corrected, display_limits)
        # 红框表示该 Frame 存在待去除点；黑框表示当前选中项。
        # 两种状态同时存在时，红色 spines 保留在坐标轴边缘；黑色选中框
        # 使用单个向外扩展的 Rectangle patch 绘制，四边共享同一闭合路径，
        # 避免分别外移四条 spine 时在角点产生断口。
        has_cosmic_removal = bool(np.any(mask))
        is_selected = flat_index == self.selected_flat_index
        for spine in axis.spines.values():
            # 每次重绘都将 spines 恢复到坐标轴边缘，避免遗留旧位置。
            spine.set_position(("outward", 0))
            if has_cosmic_removal:
                spine.set_color("#d00000")
                spine.set_linewidth(3.0)
            else:
                spine.set_color("black")
                spine.set_linewidth(2.4 if is_selected else 0.8)

        if has_cosmic_removal and is_selected:
            _add_outer_selection_frame(axis, pad_points=4.0, linewidth=2.4)

    def _draw_page(self):
        self.grid_figure.clear()
        axes = self.grid_figure.subplots(self.rows, self.columns, squeeze=False)
        self.grid_figure.subplots_adjust(
            left=0.045,
            right=0.992,
            bottom=0.09,
            top=0.90,
            hspace=0.92,
            wspace=0.34,
        )
        page_entries = self._current_page_entries()
        axis_to_flat = {}
        flat_to_axis = {}

        for axis in axes.flat:
            axis.set_visible(False)

        for axis, (flat_index, (record_index, frame_index)) in zip(
            axes.flat, page_entries
        ):
            self._draw_overview_axis(axis, flat_index, record_index, frame_index)
            axis_to_flat[axis] = flat_index
            flat_to_axis[flat_index] = axis

        self._axis_to_flat = axis_to_flat
        self._flat_to_axis = flat_to_axis
        self.grid_canvas.draw_idle()
        self.page_label.setText(
            f"第 {self.page_index + 1}/{self._page_count()} 页 · {len(self.entries)} 帧"
        )
        self.previous_button.setEnabled(self.page_index > 0)
        self.next_button.setEnabled(self.page_index + 1 < self._page_count())

    def _refresh_selected_overview(self):
        axis = getattr(self, "_flat_to_axis", {}).get(self.selected_flat_index)
        if axis is None or not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        self._draw_overview_axis(
            axis,
            self.selected_flat_index,
            record_index,
            frame_index,
        )
        self.grid_canvas.draw_idle()

    @staticmethod
    def _visible_index_ticks(x: np.ndarray, axis, tick_count=7) -> np.ndarray:
        x = np.asarray(x, dtype=float)
        finite = np.isfinite(x)
        if not np.any(finite):
            return np.array([], dtype=int)
        left, right = axis.get_xlim()
        lower, upper = sorted((float(left), float(right)))
        visible = np.flatnonzero(finite & (x >= lower) & (x <= upper))
        if visible.size == 0:
            visible = np.flatnonzero(finite)
        positions = np.linspace(0, visible.size - 1, min(tick_count, visible.size))
        return np.unique(visible[np.rint(positions).astype(int)])

    def _draw_data_index_axis(self, axis, x):
        """在主坐标轴顶部标注若干实际数据索引，不创建覆盖主图的第二坐标轴。"""

        tick_indices = self._visible_index_ticks(x, axis)
        transform = axis.get_xaxis_transform()
        for data_index in tick_indices:
            x_value = float(x[data_index])
            axis.plot(
                [x_value, x_value],
                [1.0, 1.012],
                transform=transform,
                color="black",
                linewidth=0.7,
                clip_on=False,
            )
            axis.text(
                x_value,
                1.018,
                str(int(data_index)),
                transform=transform,
                ha="center",
                va="bottom",
                fontsize=8,
                clip_on=False,
            )
        axis.text(
            0.5,
            1.09,
            "数据点索引（0 起始）",
            transform=axis.transAxes,
            ha="center",
            va="bottom",
            fontsize=9,
        )

    def _draw_detail(self):
        self.detail_figure.clear()
        axis = self.detail_figure.add_subplot(111)
        if not self.entries:
            message = "本批没有疑难帧。可接受自动结果，或切换为显示全部帧。"
            axis.text(0.5, 0.5, message, ha="center", va="center", transform=axis.transAxes)
            self.selection_label.setText(message)
            self.exclude_frame_button.setEnabled(False)
            self.point_table.setRowCount(0)
            self.delete_selected_button.setEnabled(False)
            self.clear_all_points_button.setEnabled(False)
            self.restore_current_frame_button.setEnabled(False)
            self.data_index_spin.setEnabled(False)
            self.add_index_button.setEnabled(False)
            self.remove_index_button.setEnabled(False)
            self.range_start_spin.setEnabled(False)
            self.range_end_spin.setEnabled(False)
            self.add_range_button.setEnabled(False)
            self.remove_range_button.setEnabled(False)
            self.detail_canvas.draw_idle()
            return

        self.selected_flat_index = max(
            0, min(self.selected_flat_index, len(self.entries) - 1)
        )
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        excluded = self._is_frame_excluded(record, frame_index)
        x = self._display_x(record)
        display_limits = self._display_x_limits(record)
        original, mask, corrected = self._corrected_frame(record, frame_index)
        plot_indices = _display_indices(corrected, max_points=12000)

        axis.plot(
            x[plot_indices],
            corrected[plot_indices],
            linewidth=1.0,
            color=self.record_colors[record_index],
            label="去除后预览",
        )
        if np.any(mask):
            axis.scatter(
                x[mask],
                original[mask],
                color="red",
                s=55,
                zorder=5,
                label="待去除点",
            )
        if excluded:
            axis.text(
                0.5, 0.52,
                "当前 Frame 已弃用\n不会进入后续时间归一化与帧平均",
                ha="center", va="center", transform=axis.transAxes,
                fontsize=13, fontweight="bold", alpha=0.78,
            )
        axis.set_xlabel("SFG Wavelength (nm)" if self._axis_mode() == "wavelength_nm" else "IR Wavenumber (cm$^{-1}$)")
        axis.set_ylabel("Intensity")
        axis.grid(True, alpha=0.25)
        axis.legend(loc="best")
        if display_limits is not None:
            axis.set_xlim(*display_limits)
        if self._axis_mode() != "wavelength_nm" and self.high_on_left:
            axis.invert_xaxis()
        if self.zoom_corrected_y_checkbox.isChecked():
            self._set_corrected_ylim(axis, x, corrected, display_limits)
        self._draw_data_index_axis(axis, x)

        # 详细核验图也同步显示红框，避免只在缩略图中提示去除状态。
        has_cosmic_removal = bool(np.any(mask))
        for spine in axis.spines.values():
            spine.set_color("#d00000" if has_cosmic_removal else "black")
            spine.set_linewidth(3.0 if has_cosmic_removal else 0.8)

        self._detail_axis = axis
        comparison_text = (
            "已使用同一 SPE 的其余 frame 进行帧间比较"
            if record.frame_count > 1
            else "单 frame 局部判定"
        )
        state_text = "已弃用，不参与后续平均" if excluded else "保留"
        reason = record.metadata.get("cosmic_review_reasons", {}).get(str(frame_index), "")
        self.selection_label.setText(
            f"当前：{record.display_name} / Frame {frame_index + 1}；"
            f"状态：{state_text}；待去除点数：{int(np.count_nonzero(mask))}；"
            f"数据索引范围：0～{max(0, record.point_count - 1)}；"
            f"判定方式：{comparison_text}。"
            + (f" 请查看：{reason}。" if reason else "")
        )
        self.exclude_frame_button.setEnabled(True)
        self.exclude_frame_button.setText("恢复当前帧" if excluded else "弃用当前帧")
        self._refresh_point_table(x, original, mask)
        max_index = max(0, int(record.point_count) - 1)
        previous_value = int(self.data_index_spin.value())
        self.data_index_spin.setRange(0, max_index)
        self.data_index_spin.setValue(min(previous_value, max_index))
        self.data_index_spin.setEnabled(record.point_count > 0 and not excluded)
        self.add_index_button.setEnabled(record.point_count > 0 and not excluded)
        self.remove_index_button.setEnabled(record.point_count > 0 and not excluded)

        previous_start = int(self.range_start_spin.value())
        previous_end = int(self.range_end_spin.value())
        self.range_start_spin.setRange(0, max_index)
        self.range_end_spin.setRange(0, max_index)
        self.range_start_spin.setValue(min(previous_start, max_index))
        self.range_end_spin.setValue(min(previous_end, max_index))
        self.range_start_spin.setEnabled(record.point_count > 0 and not excluded)
        self.range_end_spin.setEnabled(record.point_count > 0 and not excluded)
        self.add_range_button.setEnabled(record.point_count > 0 and not excluded)
        self.remove_range_button.setEnabled(record.point_count > 0 and not excluded)
        self.clear_all_points_button.setEnabled(bool(np.any(mask)) and not excluded)
        original_mask = self._original_frame_mask(record_index, frame_index, mask.shape)
        self.restore_current_frame_button.setEnabled(
            not excluded and not np.array_equal(mask, original_mask)
        )
        self.detail_figure.subplots_adjust(
            left=0.08,
            right=0.985,
            bottom=0.13,
            top=0.88,
        )
        self.detail_canvas.draw_idle()

    def _refresh_point_table(self, x, original, mask):
        """刷新当前 Frame 的待去除点坐标列表。"""

        marked_indices = np.flatnonzero(mask)
        self.point_table.blockSignals(True)
        self.point_table.clearSelection()
        self.point_table.setUpdatesEnabled(False)
        try:
            self.point_table.setRowCount(len(marked_indices))
            for row, data_index in enumerate(marked_indices):
                values = (
                    str(int(data_index)),
                    f"{float(x[data_index]):.6f}",
                    f"{float(original[data_index]):.6g}",
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, int(data_index))
                    self.point_table.setItem(row, column, item)
        finally:
            self.point_table.setUpdatesEnabled(True)
            self.point_table.blockSignals(False)

        self.delete_selected_button.setEnabled(False)

    def _on_grid_click(self, event):
        if event.inaxes not in getattr(self, "_axis_to_flat", {}):
            return
        self.selected_flat_index = self._axis_to_flat[event.inaxes]
        self.operation_status_label.setText("已切换当前核验光谱。")
        self._draw_page()
        self._draw_detail()

    def _toolbar_is_active(self) -> bool:
        return bool(getattr(self.detail_toolbar, "mode", ""))

    def _on_detail_click(self, event):
        if self._toolbar_is_active():
            return
        if self.entries:
            record_index, frame_index = self.entries[self.selected_flat_index]
            if self._is_frame_excluded(self.records[record_index], frame_index):
                self.operation_status_label.setText(
                    "当前 Frame 已弃用；如需编辑宇宙射线点，请先恢复该 Frame。"
                )
                return
        if (
            event.inaxes is None
            or event.xdata is None
            or event.ydata is None
            or not self.entries
            or event.inaxes is not getattr(self, "_detail_axis", None)
        ):
            return

        if event.button == MouseButton.LEFT:
            self._add_point_from_click(event)
        elif event.button == MouseButton.RIGHT:
            self._remove_point_from_click(event)

    def _nearest_data_index(self, x_value: float) -> int:
        record_index, _ = self.entries[self.selected_flat_index]
        x = self._display_x(self.records[record_index])
        return int(np.nanargmin(np.abs(x - float(x_value))))

    def _on_detail_motion(self, event):
        if (
            not self.entries
            or event.inaxes is not getattr(self, "_detail_axis", None)
            or event.xdata is None
        ):
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        index = self._nearest_data_index(event.xdata)
        x = self._display_x(record)
        y = np.asarray(record.raw_frames[frame_index], dtype=float)
        coord_label = "SFG 波长" if self._axis_mode() == "wavelength_nm" else "红外波数"
        coord_unit = "nm" if self._axis_mode() == "wavelength_nm" else "cm⁻¹"
        self.cursor_info_label.setText(
            f"光标附近：数据点索引 {index}；{coord_label} {x[index]:.6f} {coord_unit}；"
            f"原始强度 {y[index]:.6g}。"
        )

    def _add_data_index(self, data_index: int, action_text: str):
        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        if self._is_frame_excluded(self.records[record_index], frame_index):
            self.operation_status_label.setText(
                "当前 Frame 已弃用；如需编辑宇宙射线点，请先恢复该 Frame。"
            )
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        x = self._display_x(record)
        data_index = int(data_index)
        if not (0 <= data_index < record.cosmic_masks.shape[1]):
            self.operation_status_label.setText("输入的数据点索引超出当前谱线范围。")
            return
        if bool(record.cosmic_masks[frame_index, data_index]):
            self.operation_status_label.setText(
                f"数据点索引 {data_index} 已在待去除集合中。"
            )
            return

        record.cosmic_masks[frame_index, data_index] = True
        self.data_index_spin.setValue(data_index)
        self.operation_status_label.setText(
            f"{action_text}：数据点索引 {data_index}，"
            f"{'SFG 波长' if self._axis_mode() == 'wavelength_nm' else '红外波数'} "
            f"{x[data_index]:.6f} {'nm' if self._axis_mode() == 'wavelength_nm' else 'cm⁻¹'}。"
        )
        self._draw_detail()
        self._refresh_selected_overview()

    def _remove_data_index(self, data_index: int, action_text: str):
        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        if self._is_frame_excluded(self.records[record_index], frame_index):
            self.operation_status_label.setText(
                "当前 Frame 已弃用；如需编辑宇宙射线点，请先恢复该 Frame。"
            )
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        x = self._display_x(record)
        data_index = int(data_index)
        if not (0 <= data_index < record.cosmic_masks.shape[1]):
            self.operation_status_label.setText("输入的数据点索引超出当前谱线范围。")
            return
        if not bool(record.cosmic_masks[frame_index, data_index]):
            self.operation_status_label.setText(
                f"数据点索引 {data_index} 当前不在待去除集合中。"
            )
            return

        record.cosmic_masks[frame_index, data_index] = False
        self.data_index_spin.setValue(data_index)
        self.operation_status_label.setText(
            f"{action_text}：数据点索引 {data_index}，"
            f"{'SFG 波长' if self._axis_mode() == 'wavelength_nm' else '红外波数'} "
            f"{x[data_index]:.6f} {'nm' if self._axis_mode() == 'wavelength_nm' else 'cm⁻¹'}。"
        )
        self._draw_detail()
        self._refresh_selected_overview()

    def _add_point_from_click(self, event):
        index = self._nearest_data_index(event.xdata)
        self._add_data_index(index, "已通过大图左键加入待去除")

    def _remove_point_from_click(self, event):
        """右键删除鼠标附近的已有红点，操作范围限定在当前局部候选点。"""

        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        x = self._display_x(record)
        y = np.asarray(record.raw_frames[frame_index])
        mask = np.asarray(record.cosmic_masks[frame_index], dtype=bool)
        marked_indices = np.flatnonzero(mask)

        if marked_indices.size == 0:
            self.operation_status_label.setText("当前 Frame 没有可移除的待去除点。")
            return

        axis = getattr(self, "_detail_axis", event.inaxes)
        display_points = axis.transData.transform(
            np.column_stack((x[marked_indices], y[marked_indices]))
        )
        click_point = np.array([float(event.x), float(event.y)])
        distances = np.linalg.norm(display_points - click_point, axis=1)
        nearest_position = int(np.argmin(distances))
        nearest_distance = float(distances[nearest_position])

        if nearest_distance > self.DELETE_HIT_RADIUS_PX:
            self.operation_status_label.setText(
                "未移除任何点：请在红点附近单击鼠标右键，"
                "或在右侧输入实际数据点索引后移除。"
            )
            return

        index = int(marked_indices[nearest_position])
        self._remove_data_index(index, "已通过大图右键移除")

    def _on_point_table_selection_changed(self):
        selected_rows = self.point_table.selectionModel().selectedRows()
        excluded = False
        if self.entries:
            record_index, frame_index = self.entries[self.selected_flat_index]
            excluded = self._is_frame_excluded(self.records[record_index], frame_index)
        self.delete_selected_button.setEnabled(len(selected_rows) == 1 and not excluded)
        if len(selected_rows) == 1:
            first_item = self.point_table.item(selected_rows[0].row(), 0)
            if first_item is not None:
                data_index = first_item.data(Qt.ItemDataRole.UserRole)
                if data_index is not None:
                    self.data_index_spin.setValue(int(data_index))

    def _delete_selected_table_point(self):
        selected_rows = self.point_table.selectionModel().selectedRows()
        if len(selected_rows) != 1 or not self.entries:
            return
        first_item = self.point_table.item(selected_rows[0].row(), 0)
        if first_item is None:
            return
        data_index = first_item.data(Qt.ItemDataRole.UserRole)
        if data_index is not None:
            self._remove_data_index(data_index, "已从选中列表行移除")

    def _clear_current_frame_points(self):
        """取消当前 Frame 的全部待去除点。"""

        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        if self._is_frame_excluded(record, frame_index):
            self.operation_status_label.setText(
                "当前 Frame 已弃用；如需编辑宇宙射线点，请先恢复该 Frame。"
            )
            return
        mask = np.asarray(record.cosmic_masks[frame_index], dtype=bool)
        point_count = int(np.count_nonzero(mask))
        if point_count == 0:
            self.operation_status_label.setText("当前 Frame 没有待去除点。")
            return
        record.cosmic_masks[frame_index, :] = False
        self.operation_status_label.setText(
            f"已取消当前 Frame 的全部 {point_count} 个待去除点，原始谱线数据将全部保留。"
        )
        self._draw_detail()
        self._refresh_selected_overview()

    def _restore_current_frame_auto_mask(self):
        """恢复当前 Frame 进入人工核验时的自动判定点。"""

        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        if self._is_frame_excluded(record, frame_index):
            self.operation_status_label.setText(
                "当前 Frame 已弃用；如需编辑宇宙射线点，请先恢复该 Frame。"
            )
            return

        current_mask = np.asarray(record.cosmic_masks[frame_index], dtype=bool)
        original_mask = self._original_frame_mask(
            record_index, frame_index, current_mask.shape
        )
        if np.array_equal(current_mask, original_mask):
            self.operation_status_label.setText(
                "当前 Frame 已经采用程序的自动判定结果。"
            )
            return

        record.cosmic_masks[frame_index, :] = original_mask
        point_count = int(np.count_nonzero(original_mask))
        self.operation_status_label.setText(
            f"已恢复当前 Frame 的自动判定，共 {point_count} 个待去除点；其他 Frame 保持当前核验结果。"
        )
        self._draw_detail()
        self._refresh_selected_overview()

    def _add_input_index(self):
        self._add_data_index(
            int(self.data_index_spin.value()),
            "已按输入的数据点索引加入待去除",
        )

    def _remove_input_index(self):
        self._remove_data_index(
            int(self.data_index_spin.value()),
            "已按输入的数据点索引移除",
        )

    def _set_input_range(self, marked: bool):
        """按包含两端的数据点索引段批量加入或取消待去除。"""

        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        point_count = int(record.cosmic_masks.shape[1])
        if point_count <= 0:
            return

        start = int(self.range_start_spin.value())
        end = int(self.range_end_spin.value())
        lower, upper = sorted((start, end))
        lower = max(0, min(lower, point_count - 1))
        upper = max(0, min(upper, point_count - 1))
        record.cosmic_masks[frame_index, lower:upper + 1] = bool(marked)
        self.range_start_spin.setValue(lower)
        self.range_end_spin.setValue(upper)
        action = "加入待去除" if marked else "取消去除"
        self.operation_status_label.setText(
            f"已将数据点索引段 {lower}～{upper}（共 {upper - lower + 1} 个点）{action}。"
        )
        self._draw_detail()
        self._refresh_selected_overview()

    def _add_input_range(self):
        self._set_input_range(True)

    def _remove_input_range(self):
        self._set_input_range(False)

    def _toggle_current_frame_exclusion(self):
        if not self.entries:
            return
        record_index, frame_index = self.entries[self.selected_flat_index]
        record = self.records[record_index]
        currently_excluded = self._is_frame_excluded(record, frame_index)

        if not currently_excluded:
            excluded = self._excluded_frame_indices(record)
            remaining_after = record.frame_count - len(excluded) - 1
            if remaining_after <= 0:
                if record.frame_count == 1:
                    message = (
                        f"{record.display_name} 只有这一帧。\n\n"
                        "弃用后，该 SPE 将没有任何可用 Frame，并会从后续时间归一化、"
                        "帧平均、背景扣除等处理流程中排除。\n"
                        "原始 SPE 文件不会被删除或修改。\n\n确认弃用吗？"
                    )
                else:
                    message = (
                        f"{record.display_name} 的其他 Frame 已全部弃用。\n\n"
                        "继续后该 SPE 将没有任何可用 Frame，并会从后续分析中排除。\n"
                        "原始 SPE 文件不会被删除或修改。\n\n确认弃用最后一个可用 Frame 吗？"
                    )
                if not ask_yes_no(
                    self,
                    "该 SPE 将没有可用 Frame",
                    message,
                    warning=True,
                ):
                    return

        self._set_frame_excluded(record, frame_index, not currently_excluded)
        if currently_excluded:
            self.operation_status_label.setText(
                f"已恢复 {record.display_name} / Frame {frame_index + 1}，它将重新参与后续处理。"
            )
        else:
            self.operation_status_label.setText(
                f"已弃用 {record.display_name} / Frame {frame_index + 1}，它不会进入后续时间归一化和帧平均。"
            )
        self._draw_page()
        self._draw_detail()

    def _previous_page(self):
        if self.page_index > 0:
            self.page_index -= 1
            self.selected_flat_index = self.page_index * self.page_size
            self.operation_status_label.setText("已切换至上一页。")
            self._draw_page()
            self._draw_detail()

    def _next_page(self):
        if self.page_index + 1 < self._page_count():
            self.page_index += 1
            self.selected_flat_index = self.page_index * self.page_size
            self.operation_status_label.setText("已切换至下一页。")
            self._draw_page()
            self._draw_detail()

    def reject(self):
        # 取消核验时恢复进入窗口前的候选点和 Frame 状态，本次编辑不提交。
        for record, mask, excluded in zip(
            self.records, self.original_masks, self.original_excluded_frames
        ):
            if mask is not None:
                record.cosmic_masks = mask.copy()
            record.metadata["excluded_frame_indices"] = list(excluded)
            record.metadata["excluded_frame_count"] = len(excluded)
        super().reject()
