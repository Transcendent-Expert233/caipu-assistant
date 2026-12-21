"""Scoped output format for the existing scientific figure writers."""
from utils.windows_paths import disk
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import json
import shutil
from hashlib import sha256

from processing.plot_render import IMAGE_FORMATS

_format = ContextVar("scientific_image_format", default=None)
_codes = ContextVar("scientific_figure_code", default=None)
_images = ContextVar("scientific_write_images", default=True)


@contextmanager
def image_output(format_name, *, code=False, write_images=True):
    if format_name is not None and format_name not in IMAGE_FORMATS:
        raise ValueError("不支持的图像格式。")
    token = _format.set(format_name)
    codes = _codes.set([] if code else None)
    pictures = _images.set(write_images)
    try:
        yield _codes.get()
    finally:
        _images.reset(pictures)
        _codes.reset(codes)
        _format.reset(token)


def images_enabled():
    return _images.get()


def save_figure(figure, path, **options):
    path = Path(path)
    selected = _format.get()
    if selected:
        path = path.with_suffix("." + selected)
        options["format"] = selected
    if _images.get():
        figure.savefig(disk(path), **options)
    else:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        FigureCanvasAgg(figure).draw()
    if _codes.get() is not None:
        folder = path.parent / (path.stem + "-Python")
        if len(str(folder / "figure_data.json")) >= 235:
            token = sha256(path.name.encode("utf-8")).hexdigest()[:12]
            folder = path.parent / ("plot-" + token + "-Python")
        _write_code(figure, folder)
        _codes.get().append(folder)
    return path


def _write_code(figure, folder):
    import numpy as np
    from matplotlib.colors import to_rgba
    from matplotlib.collections import PathCollection, PolyCollection
    from matplotlib.container import BarContainer
    from matplotlib.text import Annotation

    def array(values):
        return np.asarray(values, dtype=float).tolist()

    axes = []
    for ax in figure.axes:
        polar = ax.name == "polar"
        packet = {"position": list(ax.get_position().bounds), "polar": polar, "xlim": list(ax.get_xlim()),
                  "ylim": list(ax.get_ylim()), "xscale": ax.get_xscale(), "yscale": ax.get_yscale(),
                  "xlabel": ax.get_xlabel(), "ylabel": ax.get_ylabel(), "title": ax.get_title(),
                  "label_size": ax.xaxis.label.get_fontsize(), "title_size": ax.title.get_fontsize(),
                  "font": ax.title.get_fontfamily(), "tick_size": (ax.get_xticklabels()[0].get_fontsize()
                  if ax.get_xticklabels() else 10), "spines": {k: v.get_visible() for k,v in ax.spines.items()},
                  "grid": any(line.get_visible() for line in ax.get_xgridlines()), "aspect": ax.get_aspect(),
                  "lines": [], "scatter": [], "polygons": [], "bars": [], "texts": []}
        if polar:
            packet.update(theta_offset=ax.get_theta_offset(), theta_direction=ax.get_theta_direction())
        for line in ax.lines:
            transform = line.get_transform()
            special = ("xaxis" if transform == ax.get_xaxis_transform() else
                       "yaxis" if transform == ax.get_yaxis_transform() else "data")
            packet["lines"].append({"x": array(line.get_xdata(orig=False)), "y": array(line.get_ydata(orig=False)),
                "transform": special, "style": {"label": str(line.get_label()), "color": to_rgba(line.get_color()),
                "linewidth": line.get_linewidth(), "linestyle": line.get_linestyle(),
                "marker": str(line.get_marker()), "markersize": line.get_markersize()}})
        for collection in ax.collections:
            if isinstance(collection, PathCollection):
                xy = np.ma.asarray(collection.get_offsets()).filled(np.nan)
                packet["scatter"].append({"x": array(xy[:,0]), "y": array(xy[:,1]),
                    "style": {"label": str(collection.get_label()), "s": array(collection.get_sizes()),
                              "color": array(collection.get_facecolors())}})
            elif isinstance(collection, PolyCollection):
                packet["polygons"].append({"vertices": [array(path.vertices) for path in collection.get_paths()],
                    "facecolors": array(collection.get_facecolors()), "edgecolors": array(collection.get_edgecolors()),
                    "alpha": collection.get_alpha(), "label": str(collection.get_label())})
        for container in ax.containers:
            if isinstance(container, BarContainer):
                patches = container.patches
                packet["bars"].append({"x": [p.get_x() for p in patches], "height": [p.get_height() for p in patches],
                    "width": [p.get_width() for p in patches], "bottom": [p.get_y() for p in patches],
                    "color": [list(p.get_facecolor()) for p in patches], "label": str(container.get_label())})
        for text in ax.texts:
            annotation = isinstance(text, Annotation)
            packet["texts"].append({"text":text.get_text(), "position": list(text.get_position()),
                 "color": to_rgba(text.get_color()), "size": text.get_fontsize(),
                 "axes_transform": text.get_transform() == ax.transAxes,
                 "ha": text.get_ha(), "va": text.get_va(), "annotation": annotation,
                 "xy": list(text.xy) if annotation else None, "arrow": bool(text.arrow_patch) if annotation else False,
                 "xycoords": text.xycoords if annotation and isinstance(text.xycoords, str) else "data",
                 "textcoords": text.get_anncoords() if annotation and isinstance(text.get_anncoords(), str) else "data"})
        legend = ax.get_legend()
        packet["legend"] = legend is not None
        packet["legend_loc"] = "best" if polar is False else "upper right"
        packet["legend_size"] = legend.get_texts()[0].get_fontsize() if legend and legend.get_texts() else 10
        axes.append(packet)
    disk(folder).mkdir(parents=True, exist_ok=True)
    disk(folder/"figure_data.json").write_text(json.dumps({"size": list(figure.get_size_inches()),
        "dpi":figure.dpi,"axes":axes}, ensure_ascii=False,
            default=lambda value: value.item() if isinstance(value, np.generic) else array(value)), encoding="utf-8")
    shutil.copyfile(disk(Path(__file__).with_name("figure_script.py")), disk(folder/"绘图代码.py"))
    disk(folder/"说明.txt").write_text("需要 Matplotlib 和 NumPy。运行 python 绘图代码.py。数据保存在相邻 JSON 文件中。\n"
        "线条、散点、柱状、轴范围、样式与主要文字可编辑。复杂箭头、精确图例位置及自定义 Matplotlib artist 可能需要人工调整。", encoding="utf-8")
