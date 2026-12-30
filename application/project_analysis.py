"""Immutable professional analysis and stable project input references."""

from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from uuid import uuid4
import json

import numpy as np

from app_info import APP_VERSION
from application.project_processing import dumps, loads
from infrastructure.project.assets import AssetRef, _array_manifest, _read_arrays, _validated_arrays
from infrastructure.project.files import ASSET_DIR, ProjectError, managed_path, sha256_file
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_files import SpectrumFileBatch
from infrastructure.project.spectrum_repository import log
from processing.excel_io import load_records_from_excel
from processing.nonlinear_fit import (
    Chi2ChannelRecord, FitResult, ReferenceChi2Spec, calculate_effective_chi2, fit_global_chi2,
    load_chi2_workbook,
)
from processing.polarization_analysis import (
    HandednessResult, PeakDatum, PolarizationFitResult, load_peak_results_excel, peak_data_from_project_rows,
    set_imin_data_min_override,
)
from processing.polarization_tasks import calculate_handedness, fit_selected_peak_data
from processing.spectrum_models import MetadataConflict, SpectrumRecord
from utils.windows_paths import disk, external, resolved

KINDS = {"ellipse": "椭圆偏振分析", "qwp": "QWP 旋性判断", "chi2": "有效 χ² 计算", "fit": "非线性拟合"}
ALGORITHM_VERSION = "v1.0.51"
TYPES = {cls.__name__: cls for cls in (
    Chi2ChannelRecord, FitResult, ReferenceChi2Spec, HandednessResult, PeakDatum, PolarizationFitResult,
    MetadataConflict, SpectrumRecord,
)}
PATH_FIELDS = {"workbook", "source_file", "excel_path", "spe_path", "sidecar_json_path",
               "imported_processing_excel", "imported_chi2_file"}
BOOK_LOADERS = {"peak": load_peak_results_excel, "spectra": load_records_from_excel, "chi2": load_chi2_workbook}


from application.project_activity import structural, starting_capture

class PayloadCodec:
    """Separate numeric arrays and re-root project paths when opening a version."""

    def __init__(self, root, arrays=None):
        self.root = root
        self.arrays = {} if arrays is None else arrays

    def encode(self, value, field_name=""):
        if isinstance(value, np.ndarray):
            key = f"array_{len(self.arrays)}"
            self.arrays[key] = value
            return {"__analysis_array__": key}
        if isinstance(value, Path) or (field_name in PATH_FIELDS and isinstance(value, str) and value):
            path = Path(value)
            relative = path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else None
            return {"__analysis_path__": relative, "original": str(path) if relative is None else None,
                    "typed": isinstance(value, Path)}
        if is_dataclass(value):
            return {"__analysis_type__": type(value).__name__,
                    "fields": {field.name: self.encode(getattr(value, field.name), field.name) for field in fields(value) if field.name!='project_experiment'}}
        if isinstance(value, dict):
            return {key: self.encode(item, key) for key, item in value.items()}
        if isinstance(value, tuple):
            return {"__analysis_tuple__": [self.encode(item) for item in value]}
        if isinstance(value, list):
            return [self.encode(item) for item in value]
        return value

    def decode(self, value):
        if isinstance(value, list):
            return [self.decode(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "__analysis_array__" in value:
            return self.arrays[value["__analysis_array__"]]
        if "__analysis_path__" in value:
            relative = value["__analysis_path__"]
            path = str(managed_path(self.root, relative)) if relative else value["original"]
            return Path(path) if value["typed"] else path
        if "__analysis_tuple__" in value:
            return tuple(self.decode(item) for item in value["__analysis_tuple__"])
        if "__analysis_type__" in value:
            cls = TYPES[value["__analysis_type__"]]
            return cls(**{key: self.decode(item) for key, item in value["fields"].items()})
        return {key: self.decode(item) for key, item in value.items()}


class ProjectAnalysis:
    def __init__(self, data, repository):
        self.data = data
        self.root = data.context.root
        self.database = repository

    @property
    def sql(self):
        return self.database.connection

    def _workbook_row(self, identifier):
        row = next((row for row in self.data.spectra.workbooks() if row["workbook_id"] == identifier), None)
        if row is None:
            raise ProjectError("找不到已登记的分析工作簿。")
        return row

    def register_workbook(self, path, kind, *, expected_sha256=None, **options):
        path = resolved(external(path), strict=True)
        digest = sha256_file(path)
        if expected_sha256 is not None and expected_sha256 != digest:
            raise ProjectError("Excel 内容与打开时不一致，请重新读取。")
        for row in self.data.spectra.workbooks():
            managed = self.root / row["relative_path"]
            if path == managed or row["sha256"] == digest:
                from application.catalog_recycle import hidden
                if hidden(self.data.catalog,row["workbook_id"]):raise ProjectError("相同工作簿已在项目回收站，请先恢复，不会重复登记。")
                if row["sha256"] != digest:
                    raise ProjectError(f"项目工作簿已修改：{path.name}")
                if row["import_kind"] != kind and kind not in {"chi2_reference", "plot","auto"}:
                    raise ProjectError(f"{path.name} 已作为其他类型登记，请从工作簿预览选择“重新识别数据类型”。")
                self.data.spectra.workbook_path(row["workbook_id"])
                if kind == "chi2":
                    _, _, previous = self.data.spectra.workbook_selection(row["workbook_id"])
                    selected = options.get("coordinate_mode")
                    new_nir = options.get("default_nir")
                    if selected == "wavelength_nm" and new_nir is not None and float(new_nir) != previous.get("default_nir_wavelength_nm"):
                        raise ProjectError("同内容 χ² 工作簿已按其他 NIR 波长登记，请核对原始解释。")
                    if selected is not None and selected != previous.get("coordinate_mode"):
                        raise ProjectError("同内容 χ² 工作簿已按其他横坐标解释登记，请使用已登记版本。")
                return row["workbook_id"]
        return self.data.spectra.import_workbook(path, kind=kind, expected_sha256=expected_sha256, **options)

    def workbook_records(self, identifier, kind, **options):
        path, actual_kind, registered = self.data.spectra.workbook_selection(identifier)
        if kind != actual_kind:
            raise ProjectError("工作簿类型与分析输入不一致。")
        if kind == "chi2":
            settings = {**registered, **{key: val for key, val in options.items() if val is not None}}
            original_label = Path(self._workbook_row(identifier)["original_filename"]).stem
            records = BOOK_LOADERS[kind](path, coordinate_mode=settings.get("coordinate_mode"), channel_label=original_label,
                                         default_nir_wavelength_nm=settings.get("default_nir_wavelength_nm", 800.0))
        else:
            settings = {}
            kwargs = {"include_workbook_locator": True, "strict": True} if kind == "spectra" else {}
            if kind == "peak" and options.get("checkpoint"):
                kwargs["checkpoint"] = options["checkpoint"]
            records = BOOK_LOADERS[kind](path, **kwargs)
        groups = {}
        for index, record in enumerate(records):
            metadata = record.metadata
            locator = {"index": index, "interpretation": settings}
            if kind == "peak":
                group = groups.setdefault(record.source_file or record.display_name, len(groups))
                locator.update(sheet=record.workbook_sheet, row=record.row_number, peak=record.peak_key,
                               spectrum_group=group)
            else:
                sheet = (metadata.get("chi2_excel_sheet") or metadata.get("simple_excel_sheet")
                         or metadata.get("project_excel_sheet") or record.display_name)
                locator["sheet"] = sheet
                if kind == "spectra" and "project_excel_summary_row" in metadata:
                    locator["summary_row"] = metadata["project_excel_summary_row"]
            metadata["analysis_source"] = {"workbook": identifier, "locator": locator}
            # Keep any legacy source label for exports. The actual source is the managed workbook.
            if kind == "spectra":
                metadata["imported_processing_excel"] = str(path)
        return records

    @structural
    def apply_workbook_affiliations(self, identifier, approval):
        experiments = list(approval["experiments"])
        new = approval.get("new_experiment")
        if new:
            number, name = new
            available = next((row for row in self.data.spectra.records.experiments()
                              if row["number"] == number), None)
            if available:
                if available["name"] != name:
                    raise ProjectError("新建实验类型编号已被使用，请重新选择归属。")
                experiment = available["experiment_type_id"]
            else:
                experiment, _ = self.data.spectra.add_experiment(number, name)
            experiments.append(experiment)
        self.data.catalog.assign_workbook_affiliations(identifier, experiments)

    @structural
    def import_inputs(self, paths, kind, progress=None, **options):
        records, managed, errors = [], [], []
        for index, path in enumerate(paths):
            if progress:
                progress(index, len(paths), f"读取 {Path(path).name}")
            try:
                work_opts = {"coordinate_mode": options.get("coordinate_mode"),
                             "default_nir": options.get("default_nir_wavelength_nm")} if kind == "chi2" else {}
                approval = options.get("approvals", {}).get(str(path))
                identifier = self.register_workbook(path, kind, expected_sha256=approval["sha256"] if approval else None, **work_opts)
                actual_path, _ = self.data.spectra.workbook_path(identifier)
                if actual_path in managed:
                    continue
                loaded = self.workbook_records(identifier, kind, **options)
                if approval is not None:
                    self.apply_workbook_affiliations(identifier, approval)
                records.extend(loaded)
                managed.append(actual_path)
            except (ValueError, OSError, ProjectError, ImportError) as exc:
                errors.append(f"{Path(path).name}：{exc}")
        if progress:
            progress(len(paths), len(paths), "项目输入读取完成")
        return records, managed, errors

    def processing_choices(self, kind):
        rows = self.sql.execute(
            """SELECT v.result_version_id AS version_id, s.stage, s.run_sequence,
                      d.record_json, t.name AS task, b.name AS branch,
                      t.processing_task_id AS task_id,b.branch_id,e.experiment_type_id AS experiment_id,
                      e.name AS experiment, e.number AS experiment_number
               FROM result_versions v JOIN processing_result_details d USING(result_version_id)
               JOIN processing_steps s ON s.step_id=v.step_id
               JOIN processing_branches b ON b.branch_id=s.branch_id
               JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id
               LEFT JOIN spectra raw ON raw.spectrum_id=v.spectrum_id
               LEFT JOIN acquisition_tasks a ON a.acquisition_task_id=raw.acquisition_task_id
               LEFT JOIN experiment_types e ON e.experiment_type_id=a.experiment_type_id
               WHERE v.status='succeeded' AND s.status<>'running' AND NOT EXISTS(SELECT 1 FROM catalog_recycle h WHERE h.object_id=v.result_version_id)
               ORDER BY e.number,e.name,t.created_at,b.created_at,s.rowid,d.rowid"""
        )
        for row in rows:
            if kind == "peak" and row["stage"] != "peak":
                continue
            if kind == "spectra" and row["stage"] in {"peak", "cosmic_cleaned"}:
                continue
            details = loads(row["record_json"])
            peaks = [{"index": pos, "label": self._peak_label(entry)}
                     for pos, entry in enumerate(details["extra"].get("rows", []))
                     if self._usable_peak(entry)] if kind == "peak" else []
            if kind == "peak" and not peaks:
                continue
            yield {**{key: row[key] for key in row.keys() if key != "record_json"},
                   "name": details["display_name"], "peaks": peaks}

    @staticmethod
    def _peak_label(row):
        return f"{row['range_name']} [{row['ir_lower']:.3f}–{row['ir_upper']:.3f} cm⁻¹]"

    @staticmethod
    def _usable_peak(row):
        value = row.get("peak_intensity")
        return isinstance(value, (int, float)) and bool(np.isfinite(value))

    def processing_peaks(self, version, indices=None):
        row = self.data.processing._result_row(version)
        details = loads(row["record_json"])
        entries = details["extra"].get("rows", [])
        requested = range(len(entries)) if indices is None else indices
        result = []
        path = self.root / ASSET_DIR / version
        source = details.get("relative_source")
        source_label = str(managed_path(self.root, source)) if source else details["display_name"]
        from processing.scan_basis import KEY, encode, infer
        from application.scan_lineage import stored_basis
        parent_meta = details.get("metadata", {})
        from processing.controller_identity import needs_identity_projection, inherit_primary_identity
        if row["spectrum_id"] and needs_identity_projection(parent_meta):
            parent_meta = dict(parent_meta)
            inherit_primary_identity(parent_meta,self.data.spectra.project_metadata(self.data.spectra.records.spectrum(row["spectrum_id"])))
        parent_basis = stored_basis(self.data, version, details)
        for index in requested:
            entry = entries[index]
            if not self._usable_peak(entry):
                continue
            datum, = peak_data_from_project_rows(path, [{**entry, "source_file": source_label}])
            datum = replace(datum, row_number=index + 1)
            datum.metadata.update(
                project_peak_version=version,
                analysis_source={"processing": version, "locator": {"index": index, "peak": datum.peak_key}},
            )
            # A saved record represents one spectrum; never spread its scale to
            # foreign rows of a heterogeneous/hand-assembled historical record.
            row_basis = infer(entry)
            own = (entry.get("file") in {details.get("display_name"), Path(source_label).name, Path(source_label).stem} and
                   (not entry.get("processing_stage") or not parent_meta.get("processing_stage") or
                    entry["processing_stage"] == parent_meta["processing_stage"]))
            if own and row["spectrum_id"]:
                identity=self.data.spectra.project_experiment(self.data.spectra.records.spectrum(row["spectrum_id"]))
                datum.project_experiment=identity
                datum.metadata.update(experiment_type_number=identity.number,experiment_type_name=identity.name,
                    source_experiment_type_number=identity.source_number,source_experiment_type_name=identity.source_name)
            if own and needs_identity_projection(entry):
                inherit_primary_identity(datum.metadata, parent_meta)
            if own:
                from processing.position_identity import geometry,series_role,series_fields,ROLE_KEY,UNKNOWN_ROLE
                if geometry(datum.metadata):
                    # The stored primary spectrum and its immutable processing
                    # snapshot are authoritative for legacy rows lacking a role.
                    # Do not spread this identity to unrelated historical rows.
                    fields=series_fields(parent_meta)
                    expected=fields[ROLE_KEY];actual=series_role(datum.metadata)
                    if actual!=UNKNOWN_ROLE and expected!=UNKNOWN_ROLE and actual!=expected:
                        datum.metadata[ROLE_KEY]=UNKNOWN_ROLE
                    elif ROLE_KEY not in entry and "background_type" not in entry:
                        datum.metadata[ROLE_KEY]=expected
                    elif "background_type" in (parent_meta.get("background_pairing_conflicts") or []):
                        datum.metadata[ROLE_KEY]=UNKNOWN_ROLE
                    for key,val in fields.items():
                        if key!=ROLE_KEY and key not in datum.metadata:datum.metadata[key]=val
            basis = row_basis
            if own and parent_basis is not None:
                if KEY not in entry and row_basis is None and not entry.get("target_normalization_seconds"):
                    basis = parent_basis
                elif row_basis != parent_basis:
                    basis = None
            datum.metadata[KEY] = encode(basis)
            if basis and basis[0] == "time":
                datum.metadata["target_normalization_seconds"] = basis[1]
            result.append(datum)
        return result

    def processing_spectrum(self, version):
        record, _ = self.data.processing.load_result(version)
        record.metadata["analysis_source"] = {"processing": version, "locator": {}}
        return record

    def resolve_source(self, reference, kind):
        locator = reference.get("locator", {})
        index = locator.get("index", 0)
        if reference.get("workbook"):
            return self.workbook_records(reference["workbook"], kind,
                                         **locator.get("interpretation", {}))[index]
        if reference.get("professional"):
            return self.chi2_channels(reference["professional"])[index]
        if reference.get("processing"):
            if kind == "peak":
                datum, = self.processing_peaks(reference["processing"], [index])
                return datum
            return self.processing_spectrum(reference["processing"])
        raise ProjectError("分析来源不存在。")

    def resolve_sources(self, references, kind):
        cache = {}
        result = []
        for ref in references:
            if ref.get("workbook"):
                locator = ref["locator"]
                interpretation = locator.get("interpretation", {})
                key = (ref["workbook"], dumps(interpretation))
                if key not in cache:
                    cache[key] = self.workbook_records(ref["workbook"], kind, **interpretation)
                result.append(cache[key][locator.get("index", 0)])
            else:
                result.append(self.resolve_source(ref, kind))
        return result

    def result(self, version):
        row = self.sql.execute("SELECT * FROM professional_results WHERE version_id=?", (version,)).fetchone()
        if row is None:
            raise ProjectError("分析结果版本不存在。")
        return row

    def history(self, kinds):
        return [dict(row) for row in self.sql.execute(
            "SELECT version_id,kind,status,created_at FROM professional_results ORDER BY rowid DESC",
        ) if row["kind"] in kinds]

    def inputs(self, version):
        rows = self.sql.execute("SELECT * FROM professional_inputs WHERE version_id=? ORDER BY position", (version,))
        return [{"role": row["role"], "processing": row["processing_version_id"],
                 "professional": row["professional_version_id"], "workbook": row["workbook_id"],
                 "locator": loads(row["locator_json"])} for row in rows]

    def named_history_inputs(self,version,sources):
        """Read legacy source labels from frozen payload metadata, never from current Excel files."""
        if not any(ref.get("workbook") and not ref["locator"].get("name") for ref in sources):
            return sources
        payload=loads(self.result(version)["payload_json"])
        names={}
        codec=PayloadCodec(self.root)
        for section in ("records","inputs","plus","minus"):
            for raw in payload.get(section,()):
                fields=raw.get("fields",{}) if isinstance(raw,dict) else {}
                ref=codec.decode((fields.get("metadata") or {}).get("analysis_source") or {})
                loc=ref.get("locator") or {}
                title=fields.get("display_name") or fields.get("channel")
                if ref.get("workbook") and title:
                    names[(ref["workbook"],loc.get("index"),loc.get("sheet"))]=str(title)
        return [{**ref,"_name":names.get((ref.get("workbook"),ref["locator"].get("index"),ref["locator"].get("sheet")))}
                if ref.get("workbook") and not ref["locator"].get("name") else ref for ref in sources]

    def snapshot(self, version):
        row = self.result(version)
        snapshot = self.data.load_parameter_snapshot(row["snapshot_id"])["parameters"]
        return PayloadCodec(self.root).decode(loads(dumps(snapshot)))

    def load(self, version):
        row = self.result(version)
        arrays = self.data.read_arrays(AssetRef(self.data.context.project_uuid, row["asset_id"]),
                                       verify_hash=True) if row["asset_id"] else {}
        return PayloadCodec(self.root, arrays).decode(loads(row["payload_json"]))

    def chi2_channels(self, version):
        if self.result(version)["kind"] != "chi2":
            raise ProjectError("当前版本不是有效 χ² 计算结果。")
        records = self.load(version)["records"]
        for index, record in enumerate(records):
            record.metadata["analysis_source"] = {"professional": version,
                                                  "locator": {"index": index, "channel": record.channel}}
        return records

    def save(self, kind, payload, settings, sources, *, status="completed"):
        codec = PayloadCodec(self.root)
        encoded = dumps(codec.encode(payload))
        options = json.loads(dumps(PayloadCodec(self.root).encode(settings)))
        version = str(uuid4())

        def publish(sql, asset_id=None):
            snapshot = self.database.save_snapshot_in(sql, f"professional/{kind}", options, 1)
            sql.execute("INSERT INTO professional_results VALUES (?,?,?,?,?,?,?,?,?)",
                        (version, kind, snapshot, asset_id, encoded, status,
                         APP_VERSION, ALGORITHM_VERSION, utc_now()))
            for position, reference in enumerate(sources):
                sql.execute("INSERT INTO professional_inputs VALUES (?,?,?,?,?,?,?)",
                            (version, position, reference["role"], reference.get("processing"),
                             reference.get("professional"), reference.get("workbook"),
                             dumps(reference.get("locator", {}))))
            log(sql, "save_analysis", f"{KINDS[kind]} · {version} · {len(sources)} 个来源",
                category="ellipse" if kind in {"ellipse", "qwp"} else "nonlinear",
                level="INFO" if status == "completed" else "WARNING",
                details={"object_kind": kind, "object_id": version, "status": status})
            return version

        if not codec.arrays:
            with self.database.transaction() as sql:
                return publish(sql)
        arrays = _validated_arrays(codec.arrays, "npz")
        manifest = _array_manifest(arrays)
        asset_id = str(uuid4())
        relative = f"{ASSET_DIR}/{asset_id}.npz"
        with SpectrumFileBatch(self.root, self.database) as batch:
            temporary, entry = batch.add_generated(relative, lambda handle: np.savez_compressed(handle, **arrays))
            with disk(temporary).open("rb") as handle:
                _read_arrays(handle, "npz", manifest, validate_only=True)

            def register(sql):
                now = utc_now()
                sql.execute(
                    """INSERT INTO data_assets(asset_id,asset_type,relative_path,path_key,original_filename,
                       format,file_size,modified_ns,sha256,arrays_json,source_type,created_at,last_verified_at)
                       VALUES (?,'array',?,?,?,'npz',?,?,?,?,'generated',?,?)""",
                    (asset_id, relative, relative.casefold(), Path(relative).name, entry.size,
                     entry.modified_ns, entry.sha256, dumps(manifest), now, now),
                )
                return publish(sql, asset_id)

            return batch.commit(register)

    @staticmethod
    def _source(record, role):
        ref = record.metadata.get("analysis_source")
        if not ref:
            raise ProjectError(f"请从项目结果或已登记工作簿载入 {record.display_name}。")
        loc=dict(ref.get("locator") or {})
        name=getattr(record,"display_name",None) or getattr(record,"channel",None)
        if name:loc.setdefault("name",str(name))
        from processing.controller_identity import fields
        loc.update(fields(record.metadata))
        return {**ref, "role": role, "locator":loc}

    def ellipse(self, records, angles, settings, progress=None, *, defer_publish=False):
        refs = [self._source(record, "peak") for record in records]
        fits, rows, errors = fit_selected_peak_data(records, angles, settings["measurement_mode"],
                                                    settings["metric"], progress=progress)
        overrides = set(settings.get("imin_overrides", []))
        for fit in fits:
            if fit.peak_key in overrides:
                set_imin_data_min_override(fit, True)
        payload = {"results": fits, "input_rows": rows, "errors": errors, "records": records,
                   "angles": [(key, value) for key, value in angles.items()]}
        proposal=(payload,settings,refs) if fits else None
        version=proposal if defer_publish else self.publish_ellipse(proposal)
        return version, (fits, rows, errors)

    def publish_ellipse(self, proposal):
        if proposal is None:return None
        payload,settings,refs=proposal
        return self.save("ellipse",payload,settings,refs,status="partial" if payload["errors"] else "completed")

    def ellipse_batch(self, groups, angles, settings, progress=None, *, cancelled=None, defer_publish=False):
        """Use the existing fit and version registration independently for each experiment."""
        results = []
        for index, (label, records, *override) in enumerate(groups, 1):
            if cancelled and cancelled():
                results.append((label, (None, ([], [], ["用户已停止，未执行该组。"]))))
                continue
            if progress:
                progress(index - 1, len(groups), f"正在拟合 {label}")
            missing = [record.display_name for record in records if record.source_key not in angles]
            if missing:
                results.append((label, (None, ([], [], [f"以下数据缺少有效机械角度：{'、'.join(missing[:5])}"]))))
                continue
            relevant = {record.source_key: angles[record.source_key] for record in records}
            observed = set()
            repeated = False
            for record in records:
                identity = record.peak_key, round(relevant[record.source_key][0], 7)
                if identity in observed:
                    repeated = True
                    break
                observed.add(identity)
            if repeated:
                output = None, ([], [], ["同一峰区间存在重复机械角。请只选择一个采集轮次，或关闭分组后明确合并。"])
            else:
                try:
                    output = self.ellipse(records, relevant, {**settings, **(override[0] if override else {}), "group_label": label},defer_publish=defer_publish)
                except (OSError, ProjectError, ValueError) as exc:
                    output = None, ([], [], [str(exc)])
            results.append((label, output))
        return results

    def qwp(self, plus, minus, settings, ellipse_version=None, progress=None, *, defer_publish=False):
        refs = [self._source(record, role) for role, records in (("plus_45", plus), ("minus_45", minus))
                for record in records]
        if ellipse_version:
            if self.result(ellipse_version)["kind"] != "ellipse":
                raise ProjectError("旋性关联对象必须是椭圆拟合版本。")
            refs.append({"role": "ellipse", "professional": ellipse_version})
        results = calculate_handedness(plus, minus, settings["threshold"], settings["use_threshold"],
                                       settings["metric"], progress=progress)
        proposal=({"results":results,"plus":plus,"minus":minus},settings,refs) if results else None
        version=proposal if defer_publish else self.publish_qwp(proposal)
        return version,results

    def publish_qwp(self, proposal):
        if proposal is None:return None
        payload,settings,refs=proposal
        return self.save("qwp",payload,settings,refs)

    def link_ellipse_handedness(self, ellipse_version, qwp_version):
        ellipse_row = self.result(ellipse_version)
        if ellipse_row["kind"] != "ellipse" or self.result(qwp_version)["kind"] != "qwp":
            raise ProjectError("请选择椭圆拟合版本与 QWP 旋性结果。")
        ellipse, qwp = self.load(ellipse_version), self.load(qwp_version)
        accepted = {(item.peak_key, item.analysis_metric) for item in ellipse["results"]}
        links = [(item.peak_key, item.judgement) for item in qwp["results"]
                 if (item.peak_key, item.analysis_metric) in accepted
                 and item.judgement in {"RCP / 右旋", "LCP / 左旋"}]
        if not links:
            raise ProjectError("没有峰区间和分析量一致、且旋性明确的结果。请核对两组来源。")
        previous = self.inputs(ellipse_version)
        if ellipse.get("qwp_links") == links and any(
                ref["role"] == "qwp_association" and ref["professional"] == qwp_version for ref in previous):
            return ellipse_version, links
        ellipse["qwp_links"] = links
        sources = [ref for ref in previous if ref["role"] not in {"qwp_association", "derived_from"}]
        sources.extend([{"role": "qwp_association", "professional": qwp_version},
                        {"role": "derived_from", "professional": ellipse_version}])
        linked = self.save("ellipse", ellipse, self.snapshot(ellipse_version), sources, status=ellipse_row["status"])
        return linked, links

    def update_ellipse(self, previous, peak_index, enabled, plot_settings):
        if self.result(previous)["kind"] != "ellipse":
            raise ProjectError("只能修改椭圆版本的最小值设置。")
        payload = self.load(previous)
        settings = self.snapshot(previous)
        result = payload["results"][peak_index]
        if result.use_data_min_for_ellipse == enabled:
            return previous
        set_imin_data_min_override(result, enabled)
        settings.update(plot_settings)
        settings["imin_overrides"] = [fit.peak_key for fit in payload["results"] if fit.use_data_min_for_ellipse]
        sources = [source for source in self.inputs(previous) if source["role"] != "derived_from"]
        sources.append({"role": "derived_from", "professional": previous})
        return self.save("ellipse", payload, settings, sources, status=self.result(previous)["status"])

    def effective_chi2(self, records, labels, specs, default_nir, plot_settings=None, progress=None, *, defer_publish=False):
        refs = [self._source(record, "spectrum") for record in records]
        managed_specs = []
        workbooks = {}
        for spec in specs:
            if spec.mode == "excel":
                original = Path(spec.excel_path)
                if original not in workbooks:
                    identifier = self.register_workbook(original, "chi2_reference")
                    managed, _ = self.data.spectra.workbook_path(identifier)
                    workbooks[original] = (identifier, managed)
                identifier, managed = workbooks[original]
                spec = replace(spec, excel_path=managed)
            managed_specs.append(spec)
        result = calculate_effective_chi2(records, labels, managed_specs, default_nir, progress=progress)
        for channel, original in zip(result, specs, strict=True):
            if original.mode == "excel":
                identifier, _ = workbooks[Path(original.excel_path)]
                reference = channel.metadata["chi2_reference"]
                refs.append({"role": "reference", "workbook": identifier,
                             "locator": {"channel": channel.channel, "sheet": reference["excel_sheet"],
                                         "columns": [1, 2], "coordinate_mode": original.coordinate_mode}})
        settings = {"labels": labels, "reference_specs": managed_specs, "default_nir": default_nir,
                    "interpolation": "linear_no_extrapolation", "plot": plot_settings or {}}
        proposal=({"records":result,"inputs":records},settings,refs)
        return (proposal,result) if defer_publish else (self.publish_chi2(proposal),result)

    def publish_chi2(self,proposal):
        payload,settings,refs=proposal
        version=self.save("chi2",payload,settings,refs)
        for index, channel in enumerate(payload["records"]):
            channel.metadata["analysis_source"] = {"professional": version,
                                                    "locator": {"index": index, "channel": channel.channel}}
        return version

    def fit(self, records, config, plot_settings=None, initial_version=None, progress=None, *, defer_publish=False):
        refs = [self._source(record, "chi2_channel") for record in records]
        if initial_version:
            if self.result(initial_version)["kind"] != "fit":
                raise ProjectError("历史初值必须来自拟合结果。")
            refs.append({"role": "initial_model", "professional": initial_version})
        result = fit_global_chi2(records, config, progress=progress)
        proposal=({"result":result,"records":records},{"config":config,"plot":plot_settings or {}},refs)
        return (proposal,result) if defer_publish else (self.publish_fit(proposal),result)

    def publish_fit(self,proposal):
        payload,settings,refs=proposal
        return self.save("fit",payload,settings,refs,status="completed" if payload["result"].success else "nonconverged")
