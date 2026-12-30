# -*- coding: utf-8 -*-

from app_info import APP_AUTHOR, APP_NAME, APP_VERSION
from utils.app_paths import resource_path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QPixmap, QDesktopServices
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QMessageBox,
)

from gui.widgets import theme
from gui.widgets.scroll_layout import configure_page_scroll_area


class ProgramInfoTab(QWidget):
    """独立的程序说明页面。"""


    def __init__(self, parent=None, *, project_mode=False):
        super().__init__(parent)
        self._build_ui(project_mode)

    def _build_ui(self, project_mode):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        # 标题与说明放入页面级滚动区域，避免较小窗口下内容被截断。
        title = QLabel("程序说明")
        theme.heading(title)
        subtitle = QLabel(
            "采谱小助手按实验项目组织光谱、处理参数和分析结果。"
            "打开项目后，从左侧导航进入项目总览、光谱处理或专业分析。"
            if project_mode else
            "采谱小助手用于 LightField 自动化光谱采集、Kinesis 电动波片架控制，"
            "ELL14K 和 ESP301 联动采谱，以及离线光谱处理、分析与绘图。"
        )
        subtitle.setWordWrap(True)
        scroll = QScrollArea(self)
        configure_page_scroll_area(scroll)
        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(4, 4, 4, 4)
        scroll_layout.setSpacing(10)
        scroll_layout.addWidget(title)
        scroll_layout.addWidget(subtitle)

        content_panel = QWidget()
        content_panel.setObjectName("programInfoContent")
        theme.mark(content_panel, "caipuSurface", "panel")
        content_layout = QHBoxLayout(content_panel)
        content_layout.setContentsMargins(18, 16, 18, 16)
        content_layout.setSpacing(22)

        text_column = QVBoxLayout()
        text_column.setSpacing(12)

        modules = (
            ("项目管理", "新建、打开或复制项目。导入外部项目，或更新同一项目的保存版本。可导出项目文件夹或 ZIP。"),
            ("硬件与设备", "连接 LightField，管理 Experiment、光栅和光谱中心。按需展开并连接 Kinesis PRM1Z8、ELL14K 或 ESP301。移动与采集操作在各自的采谱页。"),
            ("光谱采集", "普通采谱：按设定参数直接采谱。PRM1Z8 联动：按设定角度联动采谱。ELL14K 联动：按设定角度联动采谱。ESP301 联动：支持定点及位移扫描采谱。各模式均支持 STOP 和多谱预览（各保留最近 40 条，最多同时选择 10 条）。"),
            ("光谱处理", "导入 SPE 并核验宇宙射线尖点，进行时间归一化与帧平均。可配对扣除背景、平滑与 OD 缩放、按参考样品归一化，以及在指定区间寻峰。"),
            ("椭圆偏振分析", "按实验来源和峰区间选择峰高或半峰面积，分别拟合偏振椭圆。使用 QWP ±45° 数据判断旋性。"),
            ("非线性极化率与峰拟合", "计算或导入有效 χ²。对多个通道进行 Lorentzian 或 Voigt 多振子拟合，查看曲线、参数和残差。"),
            ("数据浏览、绘图与日志", "浏览原始谱、处理结果和分析结果，使用项目检索追溯数据关系。在直角、极坐标或独立位移扫描页组织曲线并保存方案。在极坐标和位移扫描页，可从项目寻峰结果或寻峰 Excel 导入，选中扫描曲线后编辑、追加或合并。极坐标也可添加其他绘图数据。位移扫描使用实测或目标位置绘图；可设置绘图零点并切换 mm/μm，不改变原记录。项目日志可查阅操作记录。"),
        )
        for name, text in modules:
            caption = QLabel(name)
            theme.heading(caption, "section")
            body = QLabel(text)
            body.setWordWrap(True)
            text_column.addWidget(caption)
            text_column.addWidget(body)

        usage_note = QLabel("项目浏览、光谱处理、分析及绘图不需要连接硬件。采谱前请确认设备连接、当前 Experiment 和 LightField 设置。")
        usage_note.setWordWrap(True)
        theme.mark(usage_note, "caipuText", "secondary")

        manual_link = QLabel(
            '<a href="manual" style="color:red;">'
            "打开程序说明书（PDF）"
            "</a>"
        )
        manual_link.setOpenExternalLinks(False)
        manual_link.linkActivated.connect(self.open_user_manual)

        manual_link.setStyleSheet("font-size: 9.75pt;")

        text_column.addWidget(usage_note)
        text_column.insertWidget(0, manual_link)
        text_column.addStretch(1)

        avatar_column = QVBoxLayout()
        avatar_column.setSpacing(6)
        avatar_column.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        image_label = QLabel()
        image_label.setFixedSize(220, 226)
        image_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        image_label.setAlignment(Qt.AlignCenter)
        image_label.setStyleSheet("QLabel { background: transparent; border: none; }")

        image_label.setPixmap(QPixmap(str(resource_path("icons", "app.png"))).scaled(
            220, 226, Qt.KeepAspectRatio, Qt.SmoothTransformation
        ))
        signature_label = QLabel(
            f"开发者：{APP_AUTHOR}\n{APP_NAME} {APP_VERSION}"
        )
        signature_label.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        signature_label.setStyleSheet(
            "font-size: 9.75pt; color: #666666; line-height: 130%;"
        )

        avatar_column.addWidget(image_label, 0, Qt.AlignHCenter)
        avatar_column.addWidget(signature_label, 0, Qt.AlignHCenter)

        content_layout.addLayout(text_column, 1)
        content_layout.addLayout(avatar_column, 0)
        scroll_layout.addWidget(content_panel)
        scroll_layout.addStretch(1)
        scroll.setWidget(scroll_content)
        outer.addWidget(scroll, 1)


    def open_user_manual(self):
        from gui.widgets.user_manual import open_manual
        ok, title, message = open_manual()
        if not ok:
            QMessageBox.warning(self, title, message)

