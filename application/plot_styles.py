"""Original research-style presets for Caipu Assistant.

Presets use local Matplotlib parameters. No external style file or brand
artwork is required.
"""
from copy import deepcopy

# Every preset changes appearance only. Units, axis limits, layer modes,
# scientific annotations and output dimensions remain in the original plan.
PRESETS = {
    "origin": ("Origin 风格（默认）", dict(font="DejaVu Sans", font_size=11, tick_direction="in", grid=False,
              spine_width=1.1, tick_length=5, tick_width=1.0, top_right=True, legend_frame=False),
              ("#185A9D", "#B53C36", "#277D68", "#805189", "#C08123"), 1.7, 4.2),
    "science": ("Science 科研简洁风格", dict(font="DejaVu Serif", font_size=10, tick_direction="in", grid=False,
                spine_width=.8, tick_length=3.5, tick_width=.8, top_right=True, legend_frame=False),
                ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00"), 1.15, 3.4),
    "nature": ("Nature 风格", dict(font="Arial", font_size=9, tick_direction="out", grid=False,
               spine_width=.75, tick_length=3.0, tick_width=.75, top_right=False, legend_frame=False),
               ("#336D91", "#D26947", "#48916B", "#8767A2", "#A98746"), 1.25, 3.6),
    "physical_review": ("Physical Review 风格", dict(font="STIXGeneral", font_size=11, tick_direction="in", grid=False,
                        spine_width=.9, tick_length=5.0, tick_width=.9, top_right=True, legend_frame=True),
                        ("#161616", "#395C89", "#9A4135", "#34674F", "#71648B"), 1.35, 3.7),
    "report": ("科研报告风格", dict(font="DejaVu Sans", font_size=15, tick_direction="out", grid=True,
               spine_width=1.3, tick_length=6.0, tick_width=1.2, top_right=False, legend_frame=False),
               ("#1261A4", "#C74130", "#25865D", "#8056A4", "#D28B18"), 2.4, 6.0),
}


def style_layer(layer, key, index):
    _, _, colors, width, marker_size = PRESETS[key]
    layer.update(color=colors[index % len(colors)], width=width, marker_size=marker_size)
    if key in {"physical_review", "science"} and layer["mode"] in {"line", "both"} and layer["line"] == "-":
        layer["line"] = ("-", "--", "-.", ":")[index % 4]
    return layer


def apply_builtin(spec, key):
    result = deepcopy(spec)
    _, appearance, _, _, _ = PRESETS[key]
    if result["settings"].get("kind")=="polar":
        appearance = {k:v for k,v in appearance.items() if k!="grid"}
    result["settings"].update(appearance)
    result["settings"]["builtin_style"] = key
    for index, layer in enumerate(result["layers"]):
        style_layer(layer, key, index)
    return result



def example_plot(key="origin"):
    import numpy as np
    from application.project_plots import Dataset, Field, default_spec, layer_for, paint_series
    spec = default_spec(use_origin=False)
    x = np.linspace(900, 1300, 241)
    datasets = []
    fields = {"ir": Field("IR Wavenumber", "cm⁻¹", "wavenumber"),
              "intensity": Field("Intensity", "a.u.", "intensity")}
    for index, (center, height) in enumerate(((1060, 90), (1110, 72), (1160, 55))):
        y = 8 + height * np.exp(-((x-center)/32)**2) + 18*np.exp(-((x-1220)/45)**2)
        dataset = Dataset({"kind": "example", "series": str(index)}, f"Sample {index+1}", fields,
                          {"ir": x, "intensity": y}, ("ir", "intensity"))
        datasets.append(dataset)
        spec["layers"].append(layer_for(dataset, index))
    spec["settings"]["axes"]["x"]["reverse"] = True
    spec = apply_builtin(spec, key)
    return spec, datasets
