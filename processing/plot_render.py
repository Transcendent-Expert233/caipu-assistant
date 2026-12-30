"""Render a scientific figure from numeric series and editable plot settings.

In the standalone export this same module runs as 绘图代码.py with its adjacent
plot_manifest.json and data files. NumPy and Matplotlib are the only dependencies.
"""

import argparse
import json
import os
from pathlib import Path, PureWindowsPath
import re

import matplotlib
from matplotlib import ticker, font_manager
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
import numpy as np

CJK_FONTS = ("Microsoft YaHei", "Noto Sans CJK SC", "Noto Sans CJK JP", "SimHei", "PingFang SC")
MARKERS = ("o", "s", "^", "v", "D", "+", "x", ".", "*")
LINE_STYLES = ("-", "--", "-.", ":")
IMAGE_FORMATS = ("png", "jpg", "tiff", "pdf", "svg")


def _selected_font(requested):
    available = {entry.name for entry in font_manager.fontManager.ttflist}
    candidates = [requested] if requested else []
    candidates.extend(CJK_FONTS)
    candidates.append("DejaVu Sans")
    return list(dict.fromkeys(font for font in candidates if font in available)) or ["DejaVu Sans"]


def _display_text(text):
    # Format only standard wave-number units for rendering, retaining the source text.
    # The Unicode text path supports the CJK/DejaVu fallback without putting
    # Chinese labels through MathText, which would lose their own font.
    if any("\u3400" <= char <= "\u9fff" for char in text):
        return text
    if "$" in text:
        return text
    return text.replace("cm⁻¹", "cm$^{-1}$").replace("|χ⁽²⁾|²", r"$|\chi^{(2)}|^2$")


def _theta_display(options, source_unit):
    aliases = {"deg":"deg", "degree":"deg", "degrees":"deg", "°":"deg", "度":"deg",
               "rad":"rad", "radian":"rad", "radians":"rad", "弧度":"rad"}
    explicit = options.get("unit", "").strip().casefold()
    if explicit and explicit not in aliases:
        raise ValueError("极坐标角轴的显示单位须为 deg（°）或 rad。")
    label = options.get("label", "")
    # Respect manual prose; only interpret an unambiguous unit token.
    tokens = re.findall(r"(?<![a-zA-Z])(?:radians?|rad|degrees?|deg)(?![a-zA-Z])|°|弧度|(?<![角强温浓精高])度(?=[）)])", label, re.I)
    stated = {aliases[t.casefold()] for t in tokens}
    if len(stated) > 1 or (explicit and stated and aliases[explicit] not in stated):
        raise ValueError("极坐标角轴标题与显示单位不一致，请只选用一种角度单位。")
    return aliases.get(explicit) or next(iter(stated), source_unit), bool(stated)


def log_radius_mask(theta, radius):
    """A log radius is defined only for finite angle / positive finite radius pairs."""
    return np.isfinite(theta) & np.isfinite(radius) & (np.asarray(radius) > 0)


class _RingNumbers(ticker.Formatter):
    """Trim binary round-off without printing the same label on distinct rings."""
    def set_locs(self, locs):
        super().set_locs(locs)
        self.precision = next((n for n in range(5, 17) if len({format(float(t), f".{n}g") for t in locs}) == len(locs)), 17)

    def __call__(self, value, pos=None):
        return format(float(value), f".{getattr(self, 'precision', 6)}g")


class _PolarLogRings(ticker.LogLocator):
    """Place readable rings inside the visible interval, even within one decade."""
    def __call__(self):
        return self.tick_values(*self.axis.get_view_interval())

    def tick_values(self, vmin, vmax):
        low, high = sorted((vmin, vmax))
        if not (0 < low < high and np.isfinite(high)):
            return []
        # Prefer powers of ten; then 1, 2, 5. Never pad data or change limits.
        start = max(-323, int(np.floor(np.log10(low))))
        end = min(308, int(np.floor(np.log10(high))))
        powers = 10.0 ** np.arange(start, end + 1, dtype=float)
        for factors in ((1.,), (1., 2., 5.)):
            with np.errstate(over="ignore"):
                values = np.sort(np.multiply.outer(powers, factors).ravel())
            inner = values[(values > low) & (values < high)]
            if len(inner) >= 3:
                return inner[::max(1, int(np.ceil(len(inner) / 7)))]
        values = ticker.MaxNLocator(nbins=5).tick_values(low, high)
        return values[(values > low) & (values < high)]


def _display_vector(values):
    """Masked values are gaps, not hidden numeric samples to include in limits."""
    return np.ma.asarray(values, dtype=float).filled(np.nan)


def _pair_data(item, xlog, ylog):
    x, y = _display_vector(item["x"]), _display_vector(item["y"])
    valid = np.isfinite(x) & np.isfinite(y)
    if xlog:
        valid &= x > 0
    if ylog:
        valid &= y > 0
    return x, y, valid


def _bar_width(x):
    ux = np.unique(x[np.isfinite(x)])
    return .35 * np.min(np.diff(ux)) if ux.size > 1 else .36


def _extent(parts, log, *, floor_zero=False):
    """Finite data extrema with a small non-singular margin in display space."""
    ranges = [(float(np.min(a)), float(np.max(a))) for a in parts if np.size(a)]
    if not ranges:
        return (1., 10.) if log else (0., 1.)
    lo = min(v[0] for v in ranges)
    hi = max(v[1] for v in ranges)
    if log:
        a, b = np.log10([lo, hi])
        pad = .05 * (b-a) if b > a else .1
        with np.errstate(over="ignore", under="ignore"):
            lim = 10. ** np.clip([a-pad, b+pad], -323.3, 308.2547)
        return min(lo, max(np.nextafter(0., 1.), lim[0])), max(hi, min(np.finfo(float).max, lim[1]))
    pad = (hi*.05 - lo*.05) if hi > lo else (abs(lo)*.05 or .05)
    with np.errstate(over="ignore"):
        a, b = np.clip([lo-pad, hi+pad], -np.finfo(float).max, np.finfo(float).max)
    return (max(0., a) if floor_zero and lo >= 0 else a), b


def auto_bounds(settings, series):
    """Limits from displayed data only; never slice exported arrays or mutate a spec.

    Clip each continuous line at both horizontal view edges in axis-transformed
    coordinates. Adjacent valid pairs only: no interpolating scatter or gaps.
    """
    options = settings["axes"]
    polar = settings["kind"] == "polar"
    xlog = options["x"]["scale"] == "log"
    axes_data = []
    xparts = []
    for item in series:
        if not item["visible"]:
            continue
        side = item["side"]
        ylog = options[side]["scale"] == "log"
        x, y, valid = _pair_data(item, xlog, ylog)
        mode = "points" if settings["kind"] == "scatter" else item["mode"]
        width = _bar_width(x) if mode == "bars" and not polar else 0.
        if mode == "arrow" and not polar and x.size > 1:
            x, y, valid = x[[0,-1]], y[[0,-1]], valid[[0,-1]]
            if not valid.all():
                valid[:] = False
        xv = x[valid]
        xparts.append(xv)
        if width and xv.size:
            edges = np.r_[xv-width/2, xv+width/2]
            xparts.append(edges[edges > 0] if xlog else edges)
        axes_data.append((side, mode, width, x, y, valid))
    xlim = options["x"].get("limits")
    xa, xb = sorted(xlim or _extent(xparts, xlog))
    parts = {"left": [], "right": []}
    for side, mode, width, x, y, valid in axes_data:
        ylog = options[side]["scale"] == "log"
        if polar or options[side].get("auto_scope") == "full":
            parts[side].append(y[valid])
            continue
        inside = valid & (x >= xa-width/2) & (x <= xb+width/2)
        if np.any(inside):
            parts[side].append(y[inside])
            if width and not ylog:
                parts[side].append([0.])
        if mode not in {"line", "both", "arrow"} or x.size < 2:
            continue
        adj = valid[:-1] & valid[1:]
        for edge in (xa, xb):
            hit = adj & (((x[:-1] < edge) & (x[1:] > edge)) |
                         ((x[:-1] > edge) & (x[1:] < edge)))
            if not np.any(hit):
                continue
            x0, x1, y0, y1 = x[:-1][hit], x[1:][hit], y[:-1][hit], y[1:][hit]
            if xlog:
                x0, x1, edge = np.log10(x0), np.log10(x1), np.log10(edge)
            if ylog:
                y0, y1 = np.log10(y0), np.log10(y1)
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                t = (edge-x0)/(x1-x0)
                cut = (1-t)*y0 + t*y1
                if ylog:
                    cut = 10.**cut
            parts[side].append(cut[np.isfinite(cut)])
    bounds = {"x": (xa, xb)}
    empty = []
    for side, data in parts.items():
        bounds[side] = _extent(data, options[side]["scale"] == "log", floor_zero=polar)
        if not any(np.size(chunk) for chunk in data):
            empty.append(side)
    return bounds, empty


def _configure_axis(axis, options, fallback_label, settings, *, kind="cartesian", coord="x", unit="", fallback_name=None):
    label = options.get("label") or fallback_label
    override_unit = options.get("unit", "").strip()
    if override_unit:
        label = f"{options.get('label') or (fallback_name if fallback_name is not None else fallback_label)} ({override_unit})"
    font = _selected_font(settings.get("font"))
    text_style = {"fontsize": settings["font_size"], "fontfamily": font}
    scale = options.get("scale", "linear")
    if kind == "polar" and coord == "x":
        # Bounds/spacing are in the displayed angular unit; the data always
        # remain in their source units and the projection still gets radians.
        unit, title_has_unit = _theta_display(options, unit)
        if title_has_unit:
            label = options["label"]
        setter = axis.set_thetalim
        if options.get("reverse"):
            axis.set_theta_direction(-1)
    else:
        if scale == "log":
            if options.get("limits") is not None:
                getattr(axis, f"set_{coord}lim")(*options["limits"])
            getattr(axis, f"set_{coord}scale")(scale, nonpositive="mask")
        setter = getattr(axis, f"set_{coord}lim")
        inverting = getattr(axis, f"invert_{coord}axis")
    limits = options.get("limits")
    primary = options.get("major")
    minor = options.get("minor")
    if coord == "x" and kind == "polar" and unit == "deg":
        limits = None if limits is None else tuple(np.deg2rad(limits))
        primary = None if primary is None else float(np.deg2rad(primary))
        minor = None if minor is None else float(np.deg2rad(minor))
    if limits is not None:
        setter(*limits)
    if options.get("reverse") and not (kind == "polar" and coord == "x"):
        inverting()
    if label:
        getattr(axis, f"set_{coord}label")(_display_text(label), **text_style)
    model = axis.xaxis if coord == "x" else axis.yaxis
    if kind == "polar" and coord == "y" and scale == "log":
        model.set_major_locator(_PolarLogRings())
        model.set_major_formatter(_RingNumbers())
        model.set_minor_formatter(ticker.NullFormatter())
    if scale == "linear":
        bounds = getattr(axis, f"get_{coord}lim")()
        spacing = [value for value in (primary, minor if settings["minor_ticks"] else None) if value is not None]
        span = abs(bounds[1] - bounds[0])
        if any(span / value > 750 for value in spacing):
            raise ValueError(f"{coord.upper()} 轴的刻度过密，请提高刻度间距。")
    if primary is not None and scale == "linear":
        model.set_major_locator(ticker.MultipleLocator(primary))
    if kind == "polar" and coord == "x":
        if unit == "rad":
            model.set_major_formatter(ticker.FuncFormatter(lambda radians, pos: f"{radians:.4g}"))
        elif primary is not None:
            model.set_major_formatter(ticker.FuncFormatter(lambda radians, pos: f"{np.rad2deg(radians):g}°"))
    if settings.get("minor_ticks", False):
        if minor is not None and scale == "linear":
            model.set_minor_locator(ticker.MultipleLocator(minor))
        elif scale == "linear" and kind != "polar":
            model.set_minor_locator(ticker.AutoMinorLocator())
    else:
        model.set_minor_locator(ticker.NullLocator())
    axis.tick_params(axis=coord, which="both", direction=settings.get("tick_direction", "out"),
                     labelsize=max(settings["font_size"]-1, 5),
                     length=settings.get("tick_length", 3.5), width=settings.get("tick_width", .8))


def _axis_label(series, side, *, with_unit=True):
    # Independently exported manifests carry both GUI/source metadata and the
    # figure-only name. Old manifests have no such name: keep their label.
    attached = [item for item in series if side == "x" or item["side"] == side]
    key = "x_field" if side == "x" else "y_field"
    types = {(item[key]["dimension"], item[key]["unit"]) for item in attached}
    if len(types) != 1:
        return ""
    field = attached[0][key]
    labels = {item[key].get("plot_label") or item[key]["label"] for item in attached}
    if len(labels) == 1:
        name = next(iter(labels))
    elif field["dimension"] == "normalized":
        name = "Normalized Value"
    else:
        # Multiple curves may be different measures with compatible units;
        # do not promote the first curve's label to all the others.
        name = " / ".join(dict.fromkeys(item[key].get("plot_label") or item[key]["label"] for item in attached))
    unit = "°" if field["unit"] == "deg" and field.get("plot_label") else field["unit"]
    return f"{name} ({unit})" if unit and with_unit else name



def draw_annotation(item, axes, polar, unit, settings):
    """Draw in scientific coordinates, or axes fractions for free text only.

    Returns disposable artists for the dialog's draft preview. The original
    dataset limits remain authoritative, even when annotations lie off screen.
    """
    if not item.get("visible", True):
        return []
    side = item.get("side", "left")
    if side == "right" and axes["right"] is axes["left"]:
        return []
    target = axes[side]
    kind = item["kind"]
    relative = kind == "text" and item.get("coordinate_mode") == "axes_fraction"
    x, y = item.get("x", 0), item.get("y", 0)
    if polar and not relative and item.get("angle_unit", unit) == "deg":
        x = np.deg2rad(x)
    style = {"color": item.get("color", "#444444"), "linestyle": item.get("line", "--"),
             "linewidth": item.get("width", 1), "alpha": item.get("alpha", 1)}
    xlim, ylim = target.get_xlim(), target.get_ylim()
    data_limits = target.dataLim.frozen()
    autoscale = target.get_autoscalex_on(), target.get_autoscaley_on()
    artists = []
    try:
        if kind in {"vertical", "radial", "peak"}:
            artists.append(target.axvline(x, **style))
        elif kind == "horizontal":
            artists.append(target.axhline(y, **style))
        elif kind == "circle":
            artists.extend(target.plot(np.linspace(0, 2*np.pi, 361), np.full(361, y), **style))
        elif kind == "segment":
            artists.extend(target.plot([x, item["x2"]], [y, item["y2"]], **style))
        if kind in {"text", "peak"}:
            label = target.text(x, y, _display_text(item.get("text", "")), color=style["color"],
                                alpha=style["alpha"], fontsize=item.get("font_size", 11),
                                transform=target.transAxes if relative else target.transData,
                                ha=item.get("align", "left"), clip_on=not relative,
                                fontfamily=_selected_font(item.get("font") or settings.get("font")))
            label.set_in_layout(False)
            artists.append(label)
        return artists
    except Exception:
        for artist in artists:
            artist.remove()
        raise
    finally:
        target.dataLim.set(data_limits)
        target.set_xlim(xlim, auto=autoscale[0])
        target.set_ylim(ylim, auto=autoscale[1])


def _draw_annotations(spec, axes, polar, unit):
    for item in spec.get("annotations", []):
        draw_annotation(item, axes, polar, unit, spec["settings"])


# Isolate project figures from global font settings in other plotting pages.
# A generated standalone script starts in a fresh process and must agree.
_PLOT_RC = {
    **{key: matplotlib.rcParamsDefault[key] for key in
       ("font.family", "font.sans-serif", "mathtext.rm", "mathtext.it", "mathtext.bf")},
    "mathtext.fontset": "stix",
    "axes.unicode_minus": False,
}


def render_figure(spec, series, figure=None, *, display_dpi=None):
    with matplotlib.rc_context(_PLOT_RC):
        return _render_figure(spec, series, figure, display_dpi=display_dpi)


def fit_polar_legend(legend, width_inches):
    """Wrap only an automatic outside polar legend, never abbreviate source labels."""
    raw = getattr(legend, "_caipu_polar_labels", None)
    if raw is None:
        return
    from matplotlib.textpath import TextToPath
    labels, columns = raw
    texts = legend.get_texts()
    if not texts:
        return
    font = texts[0].get_fontproperties()
    key = round(width_inches, 2), font.get_size_in_points()
    if getattr(legend, "_caipu_wrap_key", None) == key:
        return
    legend._caipu_wrap_key = key
    # Budget the line handles, column gaps and border in typographic points.
    budget = max(45, width_inches * 72 * .90 / min(len(texts), columns) - 4 * font.get_size_in_points())
    metric = TextToPath()
    from matplotlib.cbook import is_math_text
    def size(value):
        return metric.get_text_width_height_descent(value, font, ismath=is_math_text(value))[0]
    def wrap(line):
        parts = []
        while len(line) > 1 and size(line) > budget:
            # A mathematics expression is one unbreakable token, but ordinary
            # text before/after it (e.g. filenames plus cm⁻¹) may still wrap.
            safe = set(range(1, len(line) + 1))
            if is_math_text(line):
                dollars = [m.start() for m in re.finditer(r"(?<!\\)\$", line)]
                for i, j in zip(dollars[::2], dollars[1::2]):
                    safe.difference_update(range(i + 1, j + 1))
            ends = sorted(safe)
            low, high = 0, len(ends)
            while low + 1 < high:
                middle = (low + high) // 2
                if size(line[:ends[middle]]) <= budget:
                    low = middle
                else:
                    high = middle
            n = ends[low]
            boundary = max((i for i in ends[:low + 1] if i >= n * .65 and line[i-1] in " ·_-"), default=n)
            parts.append(line[:boundary])
            line = line[boundary:]
        return "\n".join([*parts, line])
    for txt, original in zip(texts, labels):
        txt.set_text("\n".join(wrap(line) for line in original.split("\n")))


def _render_figure(spec, series, figure=None, *, display_dpi=None):
    """Draw a full figure. Series are in display order and contain aligned X/Y arrays."""
    settings = spec["settings"]
    kind = settings["kind"]
    is_polar = kind == "polar"
    fig = figure if figure is not None else Figure()
    fig.clear()
    fig.set_size_inches(*settings["size"], forward=False)
    fig.set_dpi(settings["dpi"] if display_dpi is None else display_dpi)
    fig.set_layout_engine("constrained")
    axis = fig.add_subplot(111, projection="polar" if is_polar else None)
    if is_polar:
        axis.set_theta_zero_location(settings.get("theta_zero", "E"))
    if settings.get("equal_axes") and not is_polar:
        axis.set_aspect("equal", adjustable="box")
    visible = [item for item in series if item["visible"]]
    radial_log = is_polar and settings["axes"]["left"]["scale"] == "log"
    if radial_log:
        if visible and not any(np.any(log_radius_mask(s["x"], s["y"])) for s in visible):
            raise ValueError("可见图层没有角度有效且半径大于零的有限数据点。请使用线性径向轴，或选择含正半径的图层。")
        if not visible and settings["axes"]["left"].get("limits") is None:
            # Empty editor / all layers hidden: positive viewport, no synthetic data.
            axis.set_ylim(1, 10)
    right = axis.twinx() if not is_polar and any(item["side"] == "right" for item in visible) else None
    right = right if right is not None else axis
    axes = {"left": axis, "right": right}
    if "spine_width" in settings:
        for target in {axis, right}:
            for spine in target.spines.values():
                spine.set_linewidth(settings["spine_width"])
        if not is_polar and not settings.get("top_right", True):
            axis.spines["top"].set_visible(False)
            if right is axis:
                axis.spines["right"].set_visible(False)
        if not is_polar and settings.get("top_right", False):
            axis.tick_params(top=True, right=right is axis)
    handles, names = [], []
    for item in visible:
        target = axes[item["side"]]
        x = _display_vector(item["x"])
        y = _display_vector(item["y"])
        unit = item["x_field"]["unit"]
        if is_polar and unit == "deg":
            x = np.deg2rad(x)
        # Keep missing points as gaps in a line.
        valid = np.isfinite(x) & np.isfinite(y)
        if settings["axes"]["x"]["scale"] == "log":
            valid &= x > 0
        if settings["axes"][item["side"]]["scale"] == "log":
            valid &= y > 0
        y = np.where(valid, y, np.nan)
        x = np.where(np.isfinite(x), x, np.nan)
        mode = "points" if kind == "scatter" else item["mode"]
        if mode == "arrow" and not is_polar and len(x) > 1:
            target.annotate("", xy=(x[-1], y[-1]), xytext=(x[0], y[0]),
                            arrowprops={"arrowstyle": "->", "color": item["color"], "linewidth": item["width"]})
            from matplotlib.lines import Line2D
            line = Line2D([], [], color=item["color"], linewidth=item["width"])
        elif mode == "bars" and not is_polar:
            valid_x = np.sort(np.unique(x[np.isfinite(x)]))
            width = _bar_width(x)
            line = target.bar(x, y, width=width, label=item["label"], color=item["color"])
            if len(valid_x) <= 12:
                target.set_xticks(valid_x)
        else:
            line, = target.plot(x, y, label=item["label"], color=item["color"],
                                linestyle=item["line"] if mode != "points" else "None",
                                linewidth=item["width"], marker=item["marker"] if mode != "line" else "None",
                                markersize=item["marker_size"])
        if item["label"]:
            handles.append(line)
            names.append(_display_text(item["label"]))
    angle_units = {s["x_field"]["unit"] for s in visible} if is_polar else set()
    polar_unit = next(iter(angle_units)) if len(angle_units) == 1 else "deg"
    xlabel, xname = _axis_label(visible, "x"), _axis_label(visible, "x", with_unit=False)
    if len(angle_units) > 1:
        xlabel, xname = "Angle (°)", "Angle"
    bounds, empty = auto_bounds(settings, series)
    fig._caipu_empty_auto_axes = tuple(k for k in empty if settings["axes"][k].get("limits") is None
                                       and (k == "left" or right is not axis))
    def effective(key):
        opt = settings["axes"][key]
        if opt.get("limits") is not None or (is_polar and key == "x"):
            return opt
        return {**opt, "limits": bounds[key]}
    _configure_axis(axis, effective("x"), xlabel, settings,
                    kind=kind, unit=polar_unit, fallback_name=xname)
    left_options = effective("left")
    normalized = is_polar and settings.get("polar_normalization", "none") != "none"
    if normalized:
        # A stored dimensional source label/unit is unsafe for a normalized
        # radius; retain it in the spec for the raw view, not on this axis.
        custom = left_options.get("label") if left_options.get("unit", "") in {"", "1"} else ""
        left_options = {**left_options, "unit": "", "label": custom or _axis_label(visible, "left") or "Normalized Value"}
    _configure_axis(axis, left_options, _axis_label(visible, "left"), settings,
                    kind=kind, coord="y", fallback_name=_axis_label(visible, "left", with_unit=False))
    if is_polar:
        # Leave 180° and nearby angular tick labels clear of the radial title.
        axis.yaxis.labelpad = 12
        axis.yaxis.set_label_coords(-.23, .5)
    if right is not axis:
        _configure_axis(right, effective("right"), _axis_label(visible, "right"), settings, coord="y",
                        fallback_name=_axis_label(visible, "right", with_unit=False))
    _draw_annotations(spec, axes, is_polar, polar_unit)
    font = _selected_font(settings.get("font"))
    axis.set_title(_display_text(settings.get("title", "")), fontfamily=font, fontsize=settings["font_size"]+2)
    for target in {axis, right}:
        for tick in target.get_xticklabels() + target.get_yticklabels():
            tick.set_fontfamily(font)
    if is_polar:
        for coordinate, key in ((axis.yaxis,"polar_rings"),(axis.xaxis,"polar_spokes")):
            enabled = bool(settings.get(key,settings.get("grid",True)))
            for level,visible,opacity in (("major",enabled,.38),
                    ("minor",enabled and settings.get("minor_ticks",False) and settings.get("minor_grid",False),.19)):
                if visible:
                    coordinate.grid(True,which=level,alpha=opacity)
                else:
                    coordinate.grid(False,which=level)
        if not settings.get("polar_radial_values",True):
            axis.tick_params(axis="y", which="both", labelleft=False, labelright=False)
    else:
        if settings.get("grid", True):
            axis.grid(True, which="major", alpha=.38)
        else:
            axis.grid(False, which="major")
        if settings.get("minor_ticks", False) and settings.get("minor_grid", False):
            axis.grid(True, which="minor", alpha=.19)
    if handles and settings.get("legend_visible", True) and settings.get("legend", "best") != "none":
        # Put the combined legend above both y-axes.
        legend_options = {"loc": settings["legend"]}
        if is_polar and settings.get("polar_legend_outside") and settings["legend"] == "best":
            legend_options = {"loc": "lower center", "bbox_to_anchor": (.5, 1.12)}
        legend = right.legend(handles, names, **legend_options,
                     ncols=settings.get("legend_columns", 1),
                     prop={"family": font, "size": settings.get("legend_size") or settings["font_size"]}, **({"frameon": settings["legend_frame"]} if "legend_frame" in settings else {}))
        if "bbox_to_anchor" in legend_options:
            legend._caipu_polar_labels = tuple(names), settings.get("legend_columns", 1)
            fit_polar_legend(legend, fig.get_figwidth())
    return fig


def save_image(spec, series, output, image_format):
    """Save the same figure as PNG, TIFF, vector PDF or editable-text SVG."""
    width, height = spec["settings"]["size"]
    dpi = spec["settings"]["dpi"]
    if image_format in {"png", "jpg", "tiff"} and width * height * dpi ** 2 > 100_000_000:
        raise ValueError("光栅图片超过 1 亿像素。请降低 DPI 或尺寸，或选用 PDF/SVG。")
    with matplotlib.rc_context({**_PLOT_RC, "svg.fonttype": "none", "pdf.fonttype": 42}):
        fig = render_figure(spec, series)
        FigureCanvasAgg(fig)
        fig.savefig(output, dpi=spec["settings"]["dpi"], format=image_format)


def _package_disk(path):
    """Standalone file I/O: the exported script need not import CaipuAssistant."""
    path = Path(path)
    if os.name != "nt":
        return path
    absolute = path.absolute()
    text = str(absolute)
    prefix = "\\\\?\\"
    if text.startswith(prefix) or len(text.encode("utf-16-le", "surrogatepass")) // 2 < 224:
        return path
    if ".." in absolute.parts:
        # Keep relative CLI navigation valid without sending literal '..'
        # components to the extended Windows filesystem API.
        absolute = PureWindowsPath(os.path.normpath(text))
        text = str(absolute)
    if not absolute.is_absolute() or any(
        part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
        or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part) for part in absolute.parts[1:]
    ):
        raise ValueError(f"无效的 Windows 文件路径：{path}")
    return Path(prefix + "UNC\\" + text[2:] if text.startswith("\\\\") else prefix + text)


def read_plot_package(directory):
    directory = Path(directory)
    manifest = json.loads(_package_disk(directory / "plot_manifest.json").read_text(encoding="utf-8"))
    series = []
    for layer in manifest["layers"]:
        with _package_disk(directory / layer["data_file"]).open("r", encoding="utf-8") as stream:
            data = np.loadtxt(stream, delimiter=",", skiprows=1, ndmin=2)
        if data.shape[1] >= 3 and layer.get("normalization_factor"):
            source_y = data[:, 2]
            series.append({**layer, "x": data[:, 0], "source_y": source_y,
                           "y": source_y / float(layer["normalization_factor"])})
        elif data.shape[1] >= 3 and "y_offset" in layer:
            source_y = data[:, 2]
            series.append({**layer, "x": data[:, 0], "source_y": source_y, "y": source_y + float(layer["y_offset"])})
        else:
            series.append({**layer, "x": data[:, 0], "y": data[:, 1]})
    return manifest["spec"], series


def main():
    parser = argparse.ArgumentParser(description="重绘配套 CSV 中的光谱或分析数据")
    parser.add_argument("--format", choices=IMAGE_FORMATS, default="png")
    parser.add_argument("--output", type=Path, help="图片输出文件")
    parser.add_argument("--package-dir", type=Path, help="绘图包目录（默认与脚本同目录）")
    args = parser.parse_args()
    directory = args.package_dir or Path(__file__).absolute().parent
    spec, series = read_plot_package(directory)
    output = args.output or directory / f"重绘结果.{args.format}"
    save_image(spec, series, _package_disk(output), args.format)
    print(output)


if __name__ == "__main__":
    main()
