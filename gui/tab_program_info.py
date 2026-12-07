# -*- coding: utf-8 -*-

from app_info import APP_NAME, APP_VERSION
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

from gui.widgets.scroll_layout import configure_page_scroll_area
from gui.widgets.button_styles import style_safe_exit_button
from gui.widgets.ui_layouts import add_safe_exit_footer


class ProgramInfoTab(QWidget):
    """独立的程序说明页面。"""

    safe_exit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        # 标题与说明放入页面级滚动区域，避免较小窗口下内容被截断。
        title = QLabel("程序说明")
        title.setStyleSheet("font-size: 14.25pt; font-weight: bold;")
        subtitle = QLabel(
            "采谱小助手用于 LightField 自动化光谱采集、Kinesis 电动波片架控制，"
            "以及实验光谱数据处理与分析。"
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

        # 说明内容采用普通页面内容区，不再使用多余的 QGroupBox 外框。
        content_panel = QWidget()
        content_panel.setObjectName("programInfoContent")
        content_panel.setStyleSheet(
            "QWidget#programInfoContent { background-color: #f3f5f7; }"
        )
        content_layout = QHBoxLayout(content_panel)
        content_layout.setContentsMargins(18, 16, 18, 16)
        content_layout.setSpacing(22)

        text_column = QVBoxLayout()
        text_column.setSpacing(12)

        overview = QLabel(
            "本程序基于 Python 和 PySide6 开发，面向实验室光谱采集、处理与分析工作，"
            "通过 LightField 自动化接口控制 Princeton Instruments 光谱仪，并可联动 "
            "Thorlabs Kinesis PRM1Z8 电动波片架。\n\n"
            "主要功能：\n"
            "• 采集：支持常规光谱采集和波片角度扫描联动采谱；可设置曝光时间、采集帧数及相关采集参数，"
            "并将实验编号、偏振角度、NIR 波长等命名信息与采集元数据关联保存。\n"
            "• 光谱处理：\n"
            "  1. SPE 读取与宇宙射线处理：支持从文件或文件夹导入 SPE，读取配套采集信息；"
            "可自动检测宇宙射线，也可在自动判定后逐 Frame 人工核验与修正，并支持整帧弃用或恢复。\n"
            "  2. 时间归一化与帧平均：依据曝光时间、每帧曝光次数和帧合并方式进行时间归一化，"
            "并对有效 Frame 求平均；缺少采集参数时可检查并使用人工默认值。\n"
            "  3. 背景配对与扣除：支持实验谱分别匹配 IR BG、NIR BG 或两者；可使用自动配对建议，"
            "也可按序号、区间或等差数列制定手动规则，并在执行前预览和确认配对结果。\n"
            "  4. 光谱平滑与缩放：提供移动平均、Savitzky–Golay 和 FFT 低通平滑；支持按收集光路 OD "
            "恢复光谱强度，并通过实时预览检查处理效果。\n"
            "  5. 参考样品归一化：将实验光谱除以参考光谱，参考谱可插值到实验谱坐标；"
            "参考谱接近零的位置以 NaN 处理，避免产生不可靠的比值。\n"
            "  6. 区间寻峰：在指定红外波数或 SFG 波长区间内寻找峰值，输出峰位和峰高；"
            "可选计算 FWHM 区间内的半峰面积，并导出结果表格与标记峰位的光谱图。\n"
            "• 数据分析：\n"
            "  1. 椭圆偏振光分析：读取区间寻峰结果，分析峰高或半峰面积随偏振角的变化，"
            "支持偏振片角度扫描、半波片旋转等测量方式，拟合椭圆偏振参数并绘制理论椭圆；"
            "也可利用 QWP ±45° 数据判断圆偏振旋性。\n"
            "  2. 非线性极化率计算与峰拟合：可根据不同偏振/通道的处理后光谱及参考样品参数计算有效二阶非线性极化率模方，"
            "也可读取已有 χ² Excel；支持多通道复数 Lorentzian/Voigt 多振子拟合、非共振项、"
            "参数联动/自由/固定约束、模型预览、残差检查及结果导出。"
        )
        overview.setWordWrap(True)
        overview.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        overview.setStyleSheet("font-size: 11.25pt; color: #202830;")
        overview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        usage_note = QLabel(
            "使用提示\n"
            "在线采谱前请先关闭手动启动的 LightField，再通过本程序的“连接 LightField”建立连接；关闭程序前，先点击“安全退出并释放资源”。"
        )
        usage_note.setWordWrap(True)
        usage_note.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        usage_note.setStyleSheet(
            "font-size: 11.25pt; color: #34495e;"
            "background-color: #eaf2f8;"
            "border-left: 4px solid #4b86b4;"
            "padding: 9px;"
        )

        manual_link = QLabel(
            '<a href="manual" style="color:red;">'
            "打开程序说明书（PDF）"
            "</a>"
        )
        manual_link.setOpenExternalLinks(False)
        manual_link.linkActivated.connect(self.open_user_manual)
        manual_link.setToolTip("点击后打开程序说明书 PDF。")
        manual_link.setStyleSheet("font-size: 9.75pt;")

        text_column.addWidget(overview)
        text_column.addWidget(usage_note)
        text_column.addWidget(manual_link)
        text_column.addStretch(1)

        # 右侧图片作为头像，开发者、版本和日期紧贴图片下方。
        avatar_column = QVBoxLayout()
        avatar_column.setSpacing(6)
        avatar_column.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        image_label = QLabel()
        image_label.setFixedSize(220, 226)
        image_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        image_label.setAlignment(Qt.AlignCenter)
        image_label.setStyleSheet("QLabel { background: transparent; border: none; }")

        image_path = resource_path("images", "intro_decor.png")
        if image_path.exists():
            pixmap = QPixmap(str(image_path))
            image_label.setPixmap(
                pixmap.scaled(
                    220,
                    226,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
            )
        else:
            image_label.setText("装饰图片未找到")
            image_label.setToolTip(
                "请将图片放到 resources\\\\images\\\\intro_decor.png"
            )

        signature_label = QLabel(
            f"开发者：EXPERT233\n{APP_NAME} {APP_VERSION}\n2026.12.04"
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

        # 第一页保留安全退出入口，与硬件连接设置页调用同一套资源释放流程。
        self.safe_exit_button = QPushButton("安全退出并释放资源")
        style_safe_exit_button(self.safe_exit_button)
        self.safe_exit_button.clicked.connect(self.safe_exit_requested.emit)
        # 安全退出按钮固定在页面底部；与其他主页面共用统一页脚。
        add_safe_exit_footer(outer, self.safe_exit_button)

    def open_user_manual(self):
        manual_path = resource_path("manual", "user_manual.pdf")
        if not manual_path.exists():
            QMessageBox.warning(
                self,
                "说明书不存在",
                f"说明书文件不存在：{manual_path}",
            )
            return
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(manual_path)))
        if not opened:
            QMessageBox.warning(
                self,
                "打开说明书失败",
                "尝试打开说明书 PDF 失败。请检查系统是否安装了默认 PDF 阅读器。",
            )

