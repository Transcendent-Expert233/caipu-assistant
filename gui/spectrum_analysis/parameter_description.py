"""Present recorded batch parameters without exposing the storage format."""

from application.project_processing import STAGES

ENUMS = {
    "average": "平均", "sum": "求和", "none": "不合并",
    "display_order_rules": "按列表序号应用配对规则", "manual": "手动配对", "auto": "自动配对", "single": "单背景谱",
    "moving_average": "移动平均", "savitzky_golay": "Savitzky–Golay 平滑",
    "fft": "FFT 低通", "fft_lowpass": "FFT 低通", "targeted_review": "定向人工核查",
}

FIELDS = {
    "cosmic_cleaned": (("sigma_threshold", "检测阈值", " σ"), ("kernel_size", "局部窗口", " 点"),
                       ("max_width", "最大尖峰宽度", " 点"), ("review_mode", "核查方式", "")),
    "time_normalized": (("manual_enabled", "启用手动采集默认值", ""), ("exposure", "默认曝光时间", " s"),
                        ("exposures_per_frame", "每帧曝光次数", " 次"), ("combination", "帧合并方式", ""),
                        ("target_seconds", "目标归一化时间", " s")),
    "background_corrected": (("matching", "背景配对方式", ""),),
    "smoothed": (("method", "平滑方法", ""), ("optical_density", "收集光路 OD", "")),
    "reference_normalized": (("threshold", "参考谱除零阈值", ""),),
    "peak": (("default_nir", "默认近红外波长", " nm"), ("half_area", "计算半峰面积", "")),
    "workbook": (),
}


def _fields(packet, fields):
    for key, caption, unit in fields:
        value = packet.get(key)
        if isinstance(value, bool):
            shown = "启用" if value else "未启用"
        elif isinstance(value, (int, float)):
            shown = f"{value:g}{unit}"
        elif isinstance(value, str) and value in ENUMS:
            shown = ENUMS[value]
        elif value is not None:
            shown = "旧版选项"
        else:
            continue
        yield f"{caption}：{shown}"


def describe_parameters(stage, packet):
    heading = STAGES.get(stage, ("历史处理步骤",))[0]
    lines = list(_fields(packet, FIELDS.get(stage, ())))
    if stage == "smoothed":
        values = packet.get("smoothing")
        if isinstance(values, dict):
            lines.extend(_fields(values, (("window", "平滑窗口", " 点"), ("polyorder", "多项式阶数", " 阶"),
                                         ("cutoff_percent", "截止频率比例", " %"),
                                         ("transition_percent", "过渡带比例", " %"))))
    elif stage == "background_corrected":
        for i, rule in enumerate(packet.get("pairing_rules") or (), 1):
            if isinstance(rule, dict):
                values = [f"{label} {rule[key]}" for key, label in
                          (("experiment", "实验谱"), ("ir", "IR 背景"), ("nir", "NIR 背景"))
                          if isinstance(rule.get(key), str) and all(
                          c.isdecimal() or c in " ,，-–、" for c in rule[key]) and rule[key]]
                if values:
                    lines.append(f"配对规则 {i}：" + "；".join(values))
    elif stage == "peak":
        for i, definition in enumerate(packet.get("definitions") or (), 1):
            if not isinstance(definition, dict):
                continue
            lo, hi = (definition.get(key) for key in ("lower", "upper"))
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                unit = "nm" if definition.get("unit") in {"wavelength_nm", "sfg_wavelength_nm"} else "cm⁻¹"
                lines.append(f"区间 {i}（{definition.get('name') or '未命名'}）：{lo:g} 至 {hi:g} {unit}")
    elif stage == "workbook":
        lines.append("输入来源：项目 Excel 光谱。工作簿与工作表可在历史图或结果来源中查看。")
    if not lines:
        lines.append("此步骤没有可显示的批次参数。")
    return "\n".join([heading, "", *lines])
