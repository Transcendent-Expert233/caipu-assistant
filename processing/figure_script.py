"""Portable numeric reconstruction of the application's Matplotlib figures.

This module is also copied beside each figure_data.json file. It requires only
Matplotlib and NumPy, and preserves the principal line/scatter/bar axes,
annotations, units and layout without importing the application.
"""
import json
from pathlib import Path


def redraw(packet):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=packet["size"], dpi=packet["dpi"])
    FigureCanvasAgg(fig)
    for item in packet["axes"]:
        ax = fig.add_axes(item["position"], projection="polar" if item["polar"] else None)
        for line in item["lines"]:
            style = line["style"]
            if line["transform"] == "xaxis":
                ax.axvline(line["x"][0], ymin=line["y"][0], ymax=line["y"][-1], **style)
            elif line["transform"] == "yaxis":
                ax.axhline(line["y"][0], xmin=line["x"][0], xmax=line["x"][-1], **style)
            else:
                ax.plot(line["x"], line["y"], **style)
        for scatter in item["scatter"]:
            ax.scatter(scatter["x"], scatter["y"], **scatter["style"])
        from matplotlib.collections import PolyCollection
        for polygon in item.get("polygons", []):
            ax.add_collection(PolyCollection(polygon["vertices"], facecolors=polygon["facecolors"],
                            edgecolors=polygon["edgecolors"], alpha=polygon["alpha"], label=polygon["label"]))
        for bars in item["bars"]:
            ax.bar(bars["x"], bars["height"], width=bars["width"], align="edge",
                   color=bars["color"], label=bars["label"], bottom=bars["bottom"])
        for text in item["texts"]:
            if text["annotation"]:
                ax.annotate(text["text"], xy=text["xy"], xytext=text["position"],
                            color=text["color"], fontsize=text["size"],
                            xycoords=text.get("xycoords", "data"), textcoords=text.get("textcoords", "data"),
                            arrowprops={"arrowstyle": "->"} if text.get("arrow") else None)
            else:
                ax.text(*text["position"], text["text"], color=text["color"], fontsize=text["size"],
                        transform=ax.transAxes if text["axes_transform"] else ax.transData,
                        ha=text["ha"], va=text["va"])
        ax.set_xscale(item["xscale"])
        ax.set_yscale(item["yscale"])
        ax.set_xlim(item["xlim"])
        ax.set_ylim(item["ylim"])
        if item["polar"]:
            ax.set_theta_offset(item["theta_offset"])
            ax.set_theta_direction(item["theta_direction"])
        elif item["aspect"] != "auto":
            ax.set_aspect(item["aspect"], adjustable="box")
        ax.set_xlabel(item["xlabel"], fontsize=item["label_size"], fontfamily=item["font"])
        ax.set_ylabel(item["ylabel"], fontsize=item["label_size"], fontfamily=item["font"])
        ax.set_title(item["title"], fontsize=item["title_size"], fontfamily=item["font"])
        ax.tick_params(labelsize=item["tick_size"])
        for spine, visible in item["spines"].items():
            if spine in ax.spines:
                ax.spines[spine].set_visible(visible)
        ax.grid(item["grid"])
        if item["legend"]:
            handles, labels = ax.get_legend_handles_labels()
            if handles:
                ax.legend(handles, labels, loc=item["legend_loc"], fontsize=item["legend_size"])
    return fig


def main():
    import argparse
    parser = argparse.ArgumentParser(description="重绘本目录的科研图形数据")
    parser.add_argument("--format", default="png", choices=("png", "jpg", "tiff", "svg", "pdf"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    fig = redraw(json.loads((root/"figure_data.json").read_text(encoding="utf-8")))
    fig.savefig(root/("重绘结果." + args.format), format=args.format)


if __name__ == "__main__":
    main()
