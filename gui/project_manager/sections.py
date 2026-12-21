"""Project section titles and shared navigation/shortcut visuals."""

from functools import lru_cache

from PySide6.QtGui import QIcon

from utils.app_paths import resource_path

SECTIONS = {
    "overview": "项目总览", "hardware": "硬件与设备", "acquisition": "光谱采集",
    "processing": "光谱处理", "ellipse": "椭圆偏振分析", "fitting": "非线性极化率与峰拟合",
    "plotting": "自由绘图", "data": "项目数据", "logs": "项目日志", "help": "程序说明",
}

SHORTCUTS = {
    "hardware": "连接并确认实验设备", "acquisition": "普通采谱与波片联动",
    "processing": "预处理、归一化与寻峰", "ellipse": "拟合偏振椭圆参数",
    "fitting": "计算极化率并拟合谱峰", "plotting": "组织图层与导出图形",
    "data": "检索光谱与分析结果", "logs": "查看项目操作与状态",
}

@lru_cache
def section_icon(key, selected=False):
    filename = f"{key}{'_active' if selected else ''}.svg"
    return QIcon(str(resource_path("icons", "navigation", filename)))
