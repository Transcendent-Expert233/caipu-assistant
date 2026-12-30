# -*- coding: utf-8 -*-

"""Matplotlib 中文字体和长标题换行工具。"""

from __future__ import annotations

import textwrap
from pathlib import Path

import matplotlib
from matplotlib import font_manager


_CJK_FONT_CANDIDATES = (
    "Microsoft YaHei",
    "Microsoft YaHei UI",
    "SimHei",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "PingFang SC",
    "Arial Unicode MS",
)


_CJK_FONT_PATH_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)

_MATH_FONT_CANDIDATES = (
    "Times New Roman",
    "Times",
)

_CONFIGURED = False


def configure_matplotlib_chinese() -> str | None:
    """选择系统中可用的中文字体，使导出图像稳定显示中文字符。"""

    global _CONFIGURED
    if _CONFIGURED:
        fonts = matplotlib.rcParams.get("font.sans-serif", [])
        return fonts[0] if fonts else None

    available = {font.name for font in font_manager.fontManager.ttflist}
    selected = next((name for name in _CJK_FONT_CANDIDATES if name in available), None)

    # 某些 Windows/打包环境中的 Matplotlib 字体缓存没有及时记录系统中文字体。
    # 此时直接从系统字体目录注册字体，不把字体文件打包进项目。
    if selected is None:
        for candidate in _CJK_FONT_PATH_CANDIDATES:
            path = Path(candidate)
            if not path.exists():
                continue
            try:
                font_manager.fontManager.addfont(str(path))
                selected = font_manager.FontProperties(fname=str(path)).get_name()
                if selected:
                    break
            except Exception:
                continue

    if selected:
        # A generic 'sans-serif' entry resolves to *one* font in an Agg
        # Text run, not every font listed under rcParams["font.sans-serif"].
        # Keep an explicit custom family first; expand only the generic default.
        families = matplotlib.rcParams["font.family"]
        if "sans-serif" in families:
            expanded = [item for family in families for item in
                        ((selected, "DejaVu Sans") if family == "sans-serif" else (family,))]
            matplotlib.rcParams["font.family"] = list(dict.fromkeys(expanded))
        existing = list(matplotlib.rcParams.get("font.sans-serif", []))
        matplotlib.rcParams["font.sans-serif"] = [
            selected,
            *[name for name in existing if name != selected],
        ]

    # 公式部分优先采用物理/论文中常用的 Times New Roman。
    # 只调整 Matplotlib mathtext，不改变中文界面的主字体。
    math_font = next((name for name in _MATH_FONT_CANDIDATES if name in available), None)
    if math_font:
        matplotlib.rcParams["mathtext.fontset"] = "custom"
        matplotlib.rcParams["mathtext.rm"] = math_font
        matplotlib.rcParams["mathtext.it"] = f"{math_font}:italic"
        matplotlib.rcParams["mathtext.bf"] = f"{math_font}:bold"
    else:
        matplotlib.rcParams["mathtext.fontset"] = "stix"

    matplotlib.rcParams["axes.unicode_minus"] = False
    _CONFIGURED = True
    return selected


def wrap_spectrum_title(text: str, max_chars: int = 24, max_lines: int = 4) -> str:
    """优先在文件名的连字符处分行，使多图排布中的标题保持清晰间距。"""

    value = str(text or "").strip()
    if not value:
        return ""

    pieces = value.split("-")
    lines: list[str] = []
    current = ""
    for index, piece in enumerate(pieces):
        token = piece if index == len(pieces) - 1 else piece + "-"
        candidate = current + token
        if current and len(candidate) > max_chars:
            lines.append(current)
            current = token
        else:
            current = candidate
    if current:
        lines.append(current)

    expanded: list[str] = []
    for line in lines:
        if len(line) <= max_chars:
            expanded.append(line)
        else:
            expanded.extend(
                textwrap.wrap(
                    line,
                    width=max_chars,
                    break_long_words=True,
                    break_on_hyphens=True,
                )
            )

    if len(expanded) > max_lines:
        kept = expanded[:max_lines]
        kept[-1] = kept[-1].rstrip() + "…"
        expanded = kept
    return "\n".join(expanded)
