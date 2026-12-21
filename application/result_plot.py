"""Editable plot plans sourced from immutable project result versions."""

from application.project_plots import default_spec, layer_for
from infrastructure.project.files import ProjectError


def result_plot(data, requests, *, title="", polar=False, equal=False, reverse=False, size=None, source_labels=False):
    spec = default_spec(use_origin=False)
    options = spec["settings"]
    options.update(title=title, kind="polar" if polar else "cartesian", equal_axes=equal)
    if size:
        options["size"] = list(size)
    options["axes"]["x"]["reverse"] = bool(reverse and not polar)
    if equal:
        options["axes"]["x"]["limits"] = [-1.15, 1.15]
        options["axes"]["left"]["limits"] = [-1.15, 1.15]
    datasets = []
    for request in requests:
        reference = {"kind": request["kind"], "id": request["id"]}
        if request["kind"] == "spectrum" and request.get("series") == "mean":
            reference["series"] = "mean"
        sources = data.plots.datasets(reference)
        series = request.get("series")
        selected = [source for source in sources if series is None or str(source.source["series"]) == str(series)]
        for dataset in selected:
            for field in request.get("fields") or (dataset.preferred[1],):
                x = request.get("axis") or dataset.preferred[0]
                if x not in dataset.fields or field not in dataset.fields:
                    raise ProjectError(f"当前图形的坐标字段无法从「{dataset.name}」读取。")
                name = dataset.name if source_labels else dataset.figure_name
                caption = dataset.fields[field].label if source_labels else dataset.fields[field].figure_label
                label = f"{name} · {caption}" if request.get("fields") else name
                if request.get("group_label"):
                    label=str(request["group_label"])+" · "+label
                layer = layer_for(dataset, len(datasets), x=x, y=field, label=label)
                if request.get("fields") and not source_labels:
                    layer["generated_field_legend"] = label
                if request.get("points") or field == "measured" and not polar:
                    layer["mode"] = "points"
                for key in ("color", "mode", "line", "width"):
                    if request.get(key):
                        layer[key] = request[key]
                spec["layers"].append(layer)
                datasets.append(dataset)
    if not datasets:
        raise ProjectError("该结果没有可转入的数值系列，请检查已选图形。")
    return spec, datasets
