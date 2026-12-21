"""Connect the existing numerical workers to project processing records."""

from dataclasses import asdict, dataclass
from pathlib import Path

import json

import numpy as np

from application.project_service import ProjectService
from infrastructure.project.files import ProjectError, require_file, sha256_file


@dataclass
class SavedBatch:
    step: str
    status: str
    output: object
    records: list


def _selected(records):
    return [record for record in records if record.is_valid and record.selected]


def plan_inputs(stage, args):
    """Translate the existing page arguments into per-spectrum input groups."""
    if stage == "background_corrected":
        mapping, mode = args
        return [dict((role, record) for role, record in zip(
            ("primary", "ir_background", "nir_background"), item) if record is not None)
                for item in mapping], {"matching": mode}

    records, *settings = args
    groups = [{"primary": record} for record in records]
    if stage == "cosmic_cleaned":
        if any(record.metadata.get("project_cosmic_from_curve") or record.metadata.get("project_pending_excel")
               for record in _selected(records)):
            raise ProjectError("去除宇宙射线需要可核实的原始采集帧。请从相应后续步骤使用平均或处理后的光谱。")
        from .import_cosmic_page import DEFAULT_KERNEL_SIZE, DEFAULT_MAX_WIDTH, DEFAULT_SIGMA_THRESHOLD
        return [{"primary": record} for record in _selected(records)], {
            "sigma_threshold": DEFAULT_SIGMA_THRESHOLD, "kernel_size": DEFAULT_KERNEL_SIZE,
            "max_width": DEFAULT_MAX_WIDTH, "review_mode": "targeted_review",
        }
    if stage == "time_normalized":
        return groups, dict(zip(("manual_enabled", "exposure", "exposures_per_frame",
                                 "combination", "target_seconds"), settings, strict=True))
    if stage == "smoothed":
        return groups, dict(zip(("method", "smoothing", "optical_density"), settings, strict=True))
    if stage == "reference_normalized":
        reference, threshold = settings
        return [{**group, "reference": reference} for group in groups], {"threshold": threshold}
    if stage == "peak":
        return groups, dict(zip(("definitions", "default_nir", "half_area"), settings, strict=True))
    raise ProjectError("未知的光谱处理步骤。")


def cosmic_frames_for_input(record):
    """A chosen result represents its displayed spectrum, with no implied raw frames."""
    from .import_cosmic_page import _detached_record

    copy = _detached_record(record)
    copy.raw_frames = np.asarray([record.spectrum_for_stage()], dtype=float)
    copy.cosmic_masks = copy.cleaned_frames = copy.normalized_frames = None
    copy.metadata["project_cosmic_from_curve"] = True
    return copy


def _cosmic_parameters(record, parameters):
    masks = record.cosmic_masks
    return {**parameters, "project_cosmic_from_curve": bool(record.metadata.get("project_cosmic_from_curve")),
            "reviewed_points": None if masks is None else
            [np.flatnonzero(row).tolist() for row in masks],
            "excluded_frame_indices": list(record.metadata.get("excluded_frame_indices", [])),
            "review_metadata": {key: value for key, value in record.metadata.items()
                                if key.startswith("cosmic_")}}


def _calculate(stage, group, params):
    """Use the same algorithms and result structures as the stand-alone pages."""
    record = group["primary"]
    if stage == "cosmic_cleaned":
        from .import_cosmic_page import _correct_batch, _detached_record
        record = (cosmic_frames_for_input(record) if params.get("project_cosmic_from_curve")
                  else _detached_record(record))
        record.selected = True
        points = params["reviewed_points"]
        if points is not None:
            record.cosmic_masks = np.zeros(record.raw_frames.shape, dtype=bool)
            for row, indices in enumerate(points):
                record.cosmic_masks[row, indices] = True
        record.metadata.update(params["review_metadata"])
        record.metadata["excluded_frame_indices"] = params["excluded_frame_indices"]
        output, reviewed = _correct_batch([record])
        return (output[0] if output else None), {"reviewed": reviewed}
    if stage == "time_normalized":
        from .import_cosmic_page import _detached_record, _normalize_batch
        overrides = params.get("acquisition_override", {})
        source_metadata = record.metadata
        if overrides:
            record = _detached_record(record)
            record.metadata.update(overrides)
        output = _normalize_batch([record], params["manual_enabled"], params["exposure"],
                                  params["exposures_per_frame"], params["combination"], params["target_seconds"])
        for key in overrides:
            if key in source_metadata:
                output[0].metadata[key] = source_metadata[key]
            else:
                output[0].metadata.pop(key, None)
        return output[0], {}
    if stage == "background_corrected":
        from .background_page import _subtract_background_task
        return _subtract_background_task(
            [(record, group.get("ir_background"), group.get("nir_background"))], params["matching"])[0], {}
    if stage == "smoothed":
        from .smoothing_page import _smooth_records_task
        return _smooth_records_task([record], params["method"], params["smoothing"], params["optical_density"])[0], {}
    if stage == "reference_normalized":
        from .reference_page import _reference_normalize_task
        output, thresholds = _reference_normalize_task([record], group["reference"], params["threshold"])
        return output[0], {"thresholds": thresholds}
    if stage == "peak":
        from .peak_page import _peak_search_task, _record_peak_key
        rows, points = _peak_search_task([record], params["definitions"], params["default_nir"], params["half_area"])
        # Preserve the previous version identity until the new version commits.
        output = record.copy_with_spectrum(record.spectrum_for_stage(), record.metadata.get("processing_stage", ""),
                                          {"project_peak_parameters": params})
        return output, {"rows": rows, "points": points.get(_record_peak_key(record), [])}
    if stage == "workbook":
        return record, {}
    raise ProjectError("未知的光谱处理步骤。")


def execute_project_run(root, branch, stage, live, parameters, overrides, input_stage, retry_of=None,
                        positions=None, progress=None):
    with ProjectService._open_locked(root, recover_files=False) as data:
        processing = data.processing
        if retry_of:
            original, groups = processing.retry_groups(retry_of, positions)
            branch, stage, input_stage = original["branch_id"], original["stage"], original["input_stage"]
            parameters = data.load_parameter_snapshot(original["snapshot_id"])["parameters"]
        else:
            groups = {}
            for index, group in enumerate(live):
                refs = {role: processing.reference(record) for role, record in group.items()}
                primary = refs["primary"]
                key = primary.get("spectrum", primary.get("version"))
                effective = {**parameters, **overrides.get(key, {})}
                if stage == "cosmic_cleaned":
                    effective = _cosmic_parameters(group["primary"], effective)
                groups[index] = refs, effective
        step = processing.start(branch, stage, groups, parameters, input_stage=input_stage, retry_of=retry_of)
        records, reviewed, thresholds, peak_rows, peak_points = [], [], [], [], {}
        for count, (index, (refs, params)) in enumerate(groups.items()):
            name = f"第 {index + 1} 条光谱"
            if progress:
                progress(count, len(groups), f"正在处理 {name}")
            try:
                if retry_of:
                    group = {role: processing.load_reference(ref) for role, ref in refs.items()}
                else:
                    group = live[index]
                    for role, ref in refs.items():
                        if "spectrum" in ref:
                            raw = processing.data.spectra.records.spectrum(ref["spectrum"])
                            if raw["status"] != "available":
                                raise ProjectError(f"原始光谱不可用：{group[role].display_name}")
                            if ref["sha256"] != sha256_file(require_file(group[role].source_path)):
                                raise ProjectError(f"原始光谱已修改：{group[role].display_name}")
                        else:
                            processing.validate_result_asset(ref["version"])
                name = group["primary"].display_name
                output, extra = _calculate(stage, group, params)
                if stage == "cosmic_cleaned":
                    reviewed.extend(extra.pop("reviewed"))
                if output is None:
                    processing.mark_item(step, index, "excluded", "人工核验已弃用全部帧。")
                    continue
                metadata = output.metadata
                actually_used = {key: value for key, value in metadata.items()
                                 if key.startswith(("used_", "normalization_", "target_normalization_", "cosmic_"))
                                 or key in {"reference_zero_threshold", "excluded_frame_indices"}}
                processing.complete_item(step, index, output, {"settings": params, "effective": actually_used}, extra)
                records.append(output)
                if stage == "reference_normalized":
                    thresholds.extend(extra["thresholds"])
                if stage == "peak":
                    from .peak_page import _record_peak_key
                    peak_rows.extend(extra["rows"])
                    peak_points.setdefault(_record_peak_key(output), []).extend(extra["points"])
            except Exception as exc:
                processing.report_item_failure(step, index, name, exc)
        status = processing.finish(step)
        if records and stage != "cosmic_cleaned":
            data.save_draft("processing_confirmation", step, {"stage": stage, "results": []})
        if progress:
            progress(len(groups), len(groups), "处理记录已保存")
        output = {"cosmic_cleaned": (records, reviewed), "reference_normalized": (records, thresholds),
                  "peak": (peak_rows, peak_points)}.get(stage, records)
        return SavedBatch(step, status, output, records)


def _raise_preparation_error(message, progress=None):
    raise ProjectError(message)


def project_call(owner, stage, function, *args):
    binding = getattr(owner.session, "project_processing", None)
    if binding is None:
        return function, *args
    try:
        groups, parameters = plan_inputs(stage, args)
        if stage == "background_corrected":
            parameters["pairing_rules"] = [asdict(rule) for rule in owner._rules()]
        binding.require_confirmed_input(stage, groups)
        binding.prepare_execution(stage, groups)
    except (OSError, ProjectError) as exc:
        # Existing asynchronous error paths restore the page's controls.
        return _raise_preparation_error, str(exc)
    return (execute_project_run, binding.root, binding.branch_id, stage, groups, parameters,
            binding.overrides(stage), owner.session.settings.get("current_stage", ""))


def accept_project_batch(owner, result):
    if isinstance(result, SavedBatch):
        owner.session.project_processing.committed(result)
        if result.status in {"failed", "aborted"}:
            return False
    return True


def result_payload(result):
    return result.output if isinstance(result, SavedBatch) else result


def project_skip(owner, stage, records, input_stage):
    binding = getattr(owner.session, "project_processing", None)
    return binding is None or not records or binding.skip(stage, records, input_stage)


def workbook_input_records(path):
    from processing.excel_io import load_records_from_excel
    return load_records_from_excel(path, include_workbook_locator=True, strict=True)


def import_workbook_branch(root, branch, path, selected=None, progress=None):
    with ProjectService._open_locked(root, recover_files=False) as data:
        item = next((row for row in data.spectra.workbooks()
                     if root / row["relative_path"] == Path(path) and row["import_kind"] == "spectra"), None)
        if item is None:
            raise ProjectError("请先在项目数据页导入该光谱工作簿。")
        verified, _, _ = data.spectra.workbook_selection(item["workbook_id"])
        records = workbook_input_records(verified)
        indices = range(len(records)) if selected is None else selected
        records = [(index, records[index]) for index in indices]
        if not records:
            raise ProjectError("此工作簿没有可用的光谱数据。")
        processing = data.processing
        # Workbook identity and import order are stored on each immutable
        # spectrum seed. All subsequent steps reference that seed by UUID.
        step = processing.start(branch, "workbook", {position: ({}, {"sheet_order": index}) for position, (index, _) in enumerate(records)},
                                {"workbook_id": item["workbook_id"], "workbook_sha256": item["sha256"]})
        for position, (index, record) in enumerate(records):
            try:
                record.source_path = verified
                record.metadata["project_workbook_id"] = item["workbook_id"]
                record.metadata["project_workbook_order"] = index
                record.metadata["project_excel_original_path"] = item["source_path"]
                record.metadata["project_excel_imported_at"] = item["imported_at"]
                processing.complete_item(step, position, record,
                                         {"workbook_id": item["workbook_id"], "sheet_order": index})
            except Exception as exc:
                processing.report_item_failure(step, position, record.display_name, exc)
        status = processing.finish(step)
        return SavedBatch(step, status, None, [])


def load_workbook_spectrum(data, workbook_id, index, records_by_book):
    if workbook_id not in records_by_book:
        path, kind = data.spectra.workbook_path(workbook_id)
        if kind != "spectra":
            raise ProjectError("此工作簿未登记为光谱数据。")
        registered = next(row for row in data.spectra.workbooks() if row["workbook_id"] == workbook_id)
        records_by_book[workbook_id] = path, workbook_input_records(path), json.loads(registered["summary_json"])
    path, records, summary = records_by_book[workbook_id]
    if not 0 <= index < min(len(records), len(summary)):
        raise ProjectError("找不到选中的 Excel 光谱数据组。")
    record = records[index]
    entry = summary[index]
    if (entry.get("sheet") and entry["sheet"] != record.metadata.get("project_excel_sheet")
            or entry.get("name") and entry["name"] != record.display_name):
        raise ProjectError("Excel 数据组与登记的工作表不一致，请检查工作簿来源。")
    record.source_path = path
    record.metadata["project_pending_excel"] = (workbook_id, index)
    return record


def materialize_workbook_inputs(data, records):
    """Publish each selected Excel data group once using the existing import step."""
    locators = {}
    for record in records:
        locator = record.metadata.get("project_pending_excel")
        if locator:
            locators.setdefault(tuple(locator), []).append(record)
    if not locators:
        return []
    repository = data.processing
    books = {workbook for workbook, _ in locators}
    available = {}
    for row in repository.sql.execute("""
        SELECT r.result_version_id, json_extract(d.record_json,'$.metadata.project_workbook_id'),
               json_extract(d.record_json,'$.metadata.project_workbook_order')
        FROM result_versions r JOIN processing_result_details d USING(result_version_id)
        JOIN processing_steps s USING(step_id)
        WHERE s.stage='workbook' AND r.status='succeeded' ORDER BY r.created_at,r.result_version_id
    """):
        version, workbook, index = row
        if workbook in books and (workbook, index) in locators:
            try:
                repository.validate_result_asset(version)
            except (ProjectError, OSError):
                continue
            available.setdefault((workbook, index), version)
    for workbook in sorted(books):
        missing = sorted(index for key, index in locators if key == workbook and (key, index) not in available)
        if not missing:
            continue
        path, _ = data.spectra.workbook_path(workbook)
        task = repository.create_task(path.stem)
        branch = repository.create_branch(task, "登记 Excel 光谱来源")
        batch = import_workbook_branch(data.context.root, branch, path, missing)
        for item in repository.items(batch.step):
            if item["status"] == "succeeded":
                version = item["result_version_id"]
                saved, _ = repository.load_result(version)
                available[(workbook, saved.metadata["project_workbook_order"])] = version
    if any(locator not in available for locator in locators):
        raise ProjectError("部分 Excel 数据组未能登记，请检查光谱工作簿。")
    references = []
    for (workbook, index), items in locators.items():
        for record in items:
            record.metadata.pop("project_pending_excel", None)
            record.metadata.update(project_workbook_id=workbook, project_workbook_order=index,
                                   project_result_id=available[(workbook, index)], project_uuid=data.context.project_uuid)
        references.append(repository.reference(items[0]))
    return references


def can_start_project_step(owner):
    binding = getattr(owner.session, "project_processing", None)
    return binding is None or (binding.allow_changes(owner) and binding._idle())


def show_saved_record(page, record):
    if record is None or not any(record is saved for saved in getattr(page, "_saved_preview_records", ())):
        return False
    axis_mode, high_left = page.preview_widget.axis_display()
    wavelength = axis_mode == "wavelength_nm"
    x = record.wavelength_nm if wavelength else record.ir_wavenumber_cm
    page.preview_widget.set_plot_data(
        x, [{"y": record.spectrum_for_stage(), "label": "项目存档结果"}],
        xlabel="SFG Wavelength / nm" if wavelength else "IR Wavenumber / cm⁻¹",
        ylabel="Intensity", status=f"项目存档 · {record.display_name}",
        data_key=(record.metadata.get("project_result_id"), axis_mode, high_left),
    )
    return True


def effective_preview_parameters(page, stage, record, parameters):
    binding = getattr(page.session, "project_processing", None)
    if binding is None:
        return parameters
    key = record.metadata.get("project_result_id") or record.metadata.get("project_spectrum_id")
    return {**parameters, **binding.overrides(stage).get(key, {})}
