"""Durable tasks, branches, and per-spectrum processing results."""

from dataclasses import replace
from datetime import datetime
import json
import math
from pathlib import Path
import traceback
from uuid import uuid4

import numpy as np

from app_info import APP_VERSION
from infrastructure.project.assets import AssetRef, _array_manifest, _read_arrays, _validated_arrays
from infrastructure.project.files import ASSET_DIR, ProjectError, canonical_json, managed_path, require_file, sha256_file
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_files import SpectrumFileBatch
from infrastructure.project.spectrum_repository import entity, log
from processing.spectrum_importer import load_spe_record
from processing.spectrum_models import MetadataConflict, SpectrumRecord
from utils.windows_paths import disk


STAGES = {
    "imported": ("原始光谱", 0),
    "workbook": ("导入光谱 Excel", 4),
    "cosmic_cleaned": ("宇宙射线处理", 0),
    "time_normalized": ("时间归一化与帧平均", 0),
    "background_corrected": ("背景扣除", 1),
    "smoothed": ("光谱平滑与缩放", 2),
    "reference_normalized": ("参考样品归一化", 3),
    "peak": ("区间寻峰", 4),
}
ALGORITHMS = {"cosmic_cleaned": "local_peak_excess_cross_frame_v7 / thumbnail_salience_single_frame_v4"}
ARRAYS = ("wavelength_nm", "ir_wavenumber_cm", "raw_frames", "cosmic_masks",
          "cleaned_frames", "normalized_frames", "final_spectrum")


def json_data(value):
    if isinstance(value, np.ndarray):
        return json_data(value.tolist())
    if isinstance(value, np.generic):
        return json_data(value.item())
    if isinstance(value, dict):
        return {str(key): json_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_data(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return {"__caipu_float__": str(value)}
    if isinstance(value, Path):
        return str(value)
    return value


def decode_data(value):
    if isinstance(value, dict):
        if set(value) == {"__caipu_float__"}:
            return float(value["__caipu_float__"])
        return {key: decode_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_data(item) for item in value]
    return value


def dumps(value):
    return canonical_json(json_data(value))


def loads(value):
    return decode_data(json.loads(value))


class ProjectProcessing:
    def __init__(self, data, repository):
        self.data = data
        self.repository = repository
        self.root = data.context.root

    @property
    def sql(self):
        return self.repository.connection

    def tasks(self):
        return self.sql.execute("SELECT * FROM processing_tasks ORDER BY created_at, rowid").fetchall()

    def branches(self, task):
        return self.sql.execute(
            """SELECT b.*, s.origin_step_id, s.head_step_id, s.raw_selection_json, s.confirmed_nir
               FROM processing_branches b JOIN processing_branch_sources s USING(branch_id)
               WHERE b.processing_task_id=? ORDER BY b.created_at,b.rowid""", (task,),
        ).fetchall()

    def branch(self, branch):
        return self.sql.execute(
            """SELECT * FROM processing_branches JOIN processing_branch_sources USING(branch_id)
               WHERE branch_id=?""", (branch,),
        ).fetchone()

    def runs(self, branch=None):
        query = """SELECT p.*, r.input_stage, r.retry_of, t.name AS task_name, b.name AS branch_name,
                          (SELECT COUNT(*) FROM processing_items i WHERE i.step_id=p.step_id
                           AND i.status='succeeded') AS success_count,
                          (SELECT COUNT(*) FROM processing_items i WHERE i.step_id=p.step_id) AS item_count
                   FROM processing_steps p JOIN processing_run_sources r USING(step_id)
                   JOIN processing_branches b ON b.branch_id=p.branch_id
                   JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id"""
        if branch is not None:
            return self.sql.execute(query + " WHERE p.branch_id=? ORDER BY p.rowid DESC", (branch,)).fetchall()
        return self.sql.execute(query + " ORDER BY p.rowid DESC").fetchall()

    def run_info(self, step):
        row = self.sql.execute(
            "SELECT * FROM processing_steps JOIN processing_run_sources USING(step_id) WHERE step_id=?", (step,),
        ).fetchone()
        if row is None:
            raise ProjectError("找不到处理记录。")
        return row

    def items(self, step):
        return self.sql.execute("SELECT * FROM processing_items WHERE step_id=? ORDER BY position", (step,)).fetchall()

    def branch_for_raw_batch(self, raw_ids, confirmed_nir=None):
        """Reuse an independent task only for an exactly matching registered SPE set."""
        raw_ids = tuple(dict.fromkeys(raw_ids))
        if not raw_ids:
            raise ProjectError("请选择要处理的原始光谱。")
        spectra = [self.data.spectra.records.spectrum(key) for key in raw_ids]
        wanted = set(raw_ids)
        with self.repository.transaction() as sql:
            saved = sql.execute(
                """SELECT b.processing_task_id, s.raw_selection_json FROM processing_branch_sources s
                   JOIN processing_branches b USING(branch_id) ORDER BY b.rowid"""
            )
            task = next((row[0] for row in saved if set(loads(row[1])) == wanted), None)
            if task is None:
                names = list(dict.fromkeys(row["experiment_name"] for row in spectra))
                caption = "、".join(names[:2]) + (" 等" if len(names) > 2 else "")
                task = self._insert_task(sql, f"{caption} 光谱处理 · {datetime.now().date().isoformat()}")
            count = sql.execute(
                "SELECT count(*) FROM processing_branches WHERE processing_task_id=?", (task,),
            ).fetchone()[0]
            name = "原始光谱分支" if count == 0 else f"独立处理 #{count + 1}"
            return self._insert_branch(sql, task, name, raw_ids, confirmed_nir, None, None)

    def create_task(self, name):
        name = str(name).strip()
        if not name:
            raise ProjectError("请输入任务名称。")
        with self.repository.transaction() as sql:
            return self._insert_task(sql, name)

    @staticmethod
    def _insert_task(sql, name):
        task = entity(sql, "processing_task")
        sql.execute("INSERT INTO processing_tasks VALUES (?,?,'new',?)", (task, name, utc_now()))
        log(sql, "create_task", name, category="processing", entity_id=task)
        return task

    def create_branch(self, task, name, *, raw_ids=(), confirmed_nir=None, origin_step=None,
                      origin_result=None):
        name = str(name).strip()
        if not name:
            raise ProjectError("请输入分支名称。")
        raw_ids = list(dict.fromkeys(raw_ids))
        if raw_ids and (origin_step or origin_result):
            raise ProjectError("请选择一个分支起点。")
        if origin_result:
            row = self._result_row(origin_result)
            if origin_step is None:
                origin_step = row["step_id"]
            elif not self.contains_version(origin_step, origin_result):
                raise ProjectError("所选版本与执行记录不一致。")
        if origin_step:
            run = self.run_info(origin_step)
            if run["status"] not in {"succeeded", "partial", "skipped"}:
                raise ProjectError("此执行记录没有可用的输出。")
        for spectrum in raw_ids:
            self.data.spectra.records.spectrum(spectrum)
        with self.repository.transaction() as sql:
            return self._insert_branch(sql, task, name, raw_ids, confirmed_nir, origin_step, origin_result)

    @staticmethod
    def _insert_branch(sql, task, name, raw_ids, confirmed_nir, origin_step, origin_result):
        branch = entity(sql, "processing_branch")
        sql.execute("INSERT INTO processing_branches VALUES (?,?,?,?,'new',?)",
                    (branch, task, name, origin_result, utc_now()))
        sql.execute("INSERT INTO processing_branch_sources VALUES (?,?,NULL,?,?)",
                    (branch, origin_step, dumps(raw_ids), confirmed_nir))
        log(sql, "create_branch", name, category="processing", entity_id=branch)
        return branch

    def rename(self, kind, identifier, name):
        name = str(name).strip()
        if not name:
            raise ProjectError("请输入名称。")
        statements = {
            "task": "UPDATE processing_tasks SET name=? WHERE processing_task_id=?",
            "branch": "UPDATE processing_branches SET name=? WHERE branch_id=?",
        }
        with self.repository.transaction() as sql:
            if not sql.execute(statements[kind], (name, identifier)).rowcount:
                raise ProjectError("找不到此次要修改名称的记录。")
            log(sql, "rename_processing", name, category="processing", entity_id=identifier)

    def raw_records(self, ids, confirmed_nir=None, *, manual_nir=None):
        return [load_spe_record(item.path, manual_nir if manual_nir is not None else confirmed_nir,
                                manual_override=manual_nir is not None, registered=item)
                for item in self.data.spectra.analysis_inputs(ids, refresh=False)]

    def reference(self, record):
        metadata = record.metadata
        if metadata.get("project_uuid") != self.data.context.project_uuid:
            raise ProjectError(f"请先在项目数据页登记光谱来源：{record.display_name}")
        version = metadata.get("project_result_id")
        if version:
            row = self._result_row(version)
            return {"version": version, "sha256": row["sha256"]}
        spectrum = metadata.get("project_spectrum_id")
        if not spectrum:
            raise ProjectError(f"光谱尚未登记：{record.display_name}")
        row = self.data.spectra.records.spectrum(spectrum)
        if row["sha256"] != metadata.get("project_source_sha256"):
            raise ProjectError(f"原始光谱身份已变化：{record.display_name}")
        return {"spectrum": spectrum, "sha256": row["sha256"],
                "nir": metadata.get("nir_wavelength_nm"), "nir_source": metadata.get("nir_wavelength_source", ""),
                "manual_override": bool(metadata.get("nir_wavelength_manual_override"))}

    def load_reference(self, ref):
        if "version" in ref:
            row = self._result_row(ref["version"])
            if ref["sha256"] != row["sha256"]:
                raise ProjectError("处理结果的来源校验值不一致。")
            return self.load_result(ref["version"], row=row)[0]
        item, = self.data.spectra.analysis_inputs([ref["spectrum"]], refresh=False)
        if ref["sha256"] != sha256_file(item.path):
            raise ProjectError(f"原始光谱已修改：{item.display_name}")
        override = ref.get("manual_override", False)
        if not override and item.metadata.get("nir_wavelength_nm") != ref["nir"]:
            item = replace(item, metadata={**item.metadata, "nir_wavelength_nm": ref["nir"]})
        record = load_spe_record(item.path, ref["nir"], manual_override=override, registered=item)
        if not record.is_valid:
            raise ProjectError(record.error)
        record.metadata["nir_wavelength_source"] = ref.get("nir_source", "")
        return record

    def _result_row(self, version):
        row = self.sql.execute(
            """SELECT v.*, d.record_json, a.sha256, a.asset_id FROM result_versions v
               JOIN processing_result_details d USING(result_version_id)
               JOIN result_assets r USING(result_version_id)
               JOIN data_assets a USING(asset_id)
               WHERE v.result_version_id=? AND v.status='succeeded' AND r.role='spectrum'""", (version,),
        ).fetchone()
        if row is None:
            raise ProjectError("找不到可用的光谱结果版本。")
        return row

    def validate_result_asset(self, version):
        row = self._result_row(version)
        asset = self.data.spectra.records.asset(row["asset_id"])
        path = require_file(managed_path(self.root, asset["relative_path"]))
        info = disk(path).stat()
        if (info.st_size != asset["file_size"] or
                (info.st_mtime_ns != asset["modified_ns"] and sha256_file(path) != asset["sha256"])):
            raise ProjectError("历史结果资产已变化，请重新载入来源。")

    def load_result(self, version, *, row=None):
        row = self._result_row(version) if row is None else row
        details = loads(row["record_json"])
        arrays = self.data.read_arrays(AssetRef(self.data.context.project_uuid, row["asset_id"]), verify_hash=True)
        source = (managed_path(self.root, details["relative_source"]) if details["relative_source"]
                  else Path(details["display_name"]).name)
        metadata = details["metadata"]
        from processing.controller_identity import needs_identity_projection, inherit_primary_identity
        if row["spectrum_id"] and needs_identity_projection(metadata):
            raw = self.data.spectra.records.spectrum(row["spectrum_id"])
            inherit_primary_identity(metadata, self.data.spectra.project_metadata(raw))
        metadata["project_uuid"] = self.data.context.project_uuid
        metadata["project_result_id"] = version
        metadata["spe_path"] = str(source)
        sidecar = metadata.get("sidecar_json_path")
        metadata["sidecar_json_path"] = str(managed_path(self.root, sidecar)) if sidecar else ""
        record = SpectrumRecord(source_path=Path(source), display_name=details["display_name"], metadata=metadata,
                                conflicts=[MetadataConflict(**item) for item in details["conflicts"]], **arrays)
        if row["spectrum_id"]:
            raw=self.data.spectra.records.spectrum(row["spectrum_id"])
            ident=self.data.spectra.project_experiment(raw)
            record.project_experiment=ident
            # Read-time projection leaves the archived NPZ, SQLite JSON and parameters untouched.
            metadata.update(experiment_type_number=ident.number, experiment_type_name=ident.name,
                            project_experiment_type_id=ident.experiment, source_experiment_type_number=ident.source_number,
                            source_experiment_type_name=ident.source_name)
        extra = details["extra"]
        for peak in extra.get("rows", []):
            if (peak.get("file") in {details["display_name"], Path(source).name, Path(source).stem}
                    and (not peak.get("processing_stage") or peak["processing_stage"]==metadata.get("processing_stage"))):
                inherit_primary_identity(peak, metadata)
            peak["source_file"] = str(source)
        return record, extra

    def _portable(self, path):
        if not path:
            return ""
        try:
            return Path(path).relative_to(self.root).as_posix()
        except ValueError:
            return ""

    def start(self, branch, stage, groups, parameters, *, input_stage="", retry_of=None):
        if stage not in STAGES or not groups or self.branch(branch) is None:
            raise ProjectError("请选择有效的处理分支和输入。")
        with self.repository.transaction() as sql:
            if sql.execute("SELECT 1 FROM processing_steps WHERE status='running' LIMIT 1").fetchone():
                raise ProjectError("有光谱步骤正在处理，请等待完成。")
            step = entity(sql, "processing_step")
            snapshot = self.repository.save_snapshot_in(sql, f"processing/{stage}", json_data(parameters), 1)
            seq = sql.execute(
                "SELECT coalesce(max(run_sequence),0)+1 FROM processing_steps WHERE branch_id=? AND stage=?",
                (branch, stage),
            ).fetchone()[0]
            sql.execute(
                """INSERT INTO processing_steps(step_id,branch_id,stage,run_sequence,snapshot_id,app_version,
                   algorithm_version,status,started_at) VALUES (?,?,?,?,?,?,?,'running',?)""",
                (step, branch, stage, seq, snapshot, APP_VERSION, ALGORITHMS.get(stage, "v1.0.51"), utc_now()),
            )
            sql.execute("INSERT INTO processing_run_sources VALUES (?,?,?)", (step, input_stage, retry_of))
            refs = {}
            for position, (group, effective) in groups.items():
                sql.execute(
                    """INSERT INTO processing_items(step_id,position,input_json,parameters_json,status)
                       VALUES (?,?,?,?,'queued')""", (step, position, dumps(group), dumps(effective)),
                )
                for role, ref in group.items():
                    kind = "background" if role in {"ir_background", "nir_background"} else role
                    key = (kind, ref.get("spectrum"), ref.get("version"), ref["sha256"])
                    refs[key] = None
            for position, (role, spectrum, version, digest) in enumerate(refs):
                sql.execute("INSERT INTO processing_step_inputs VALUES (?,?,?,?,?,?)",
                            (step, position, role, spectrum, version, digest))
            self._update_branch(sql, branch, "running")
        return step

    def _update_branch(self, sql, branch, status):
        sql.execute("UPDATE processing_branches SET status=? WHERE branch_id=?", (status, branch))
        task = sql.execute("SELECT processing_task_id FROM processing_branches WHERE branch_id=?", (branch,)).fetchone()[0]
        statuses = [row[0] for row in sql.execute(
            "SELECT status FROM processing_branches WHERE processing_task_id=?", (task,),
        )]
        if "running" in statuses:
            task_status = "running"
        elif all(state == "completed" for state in statuses):
            task_status = "completed"
        elif "partial" in statuses or "completed" in statuses or ("failed" in statuses and "new" in statuses):
            task_status = "partial"
        else:
            task_status = "failed" if "failed" in statuses else "new"
        sql.execute("UPDATE processing_tasks SET status=? WHERE processing_task_id=?", (task_status, task))

    def complete_item(self, step, position, record, effective, extra=None):
        item = self.sql.execute("SELECT * FROM processing_items WHERE step_id=? AND position=?",
                                (step, position)).fetchone()
        if item is None or item["status"] != "queued":
            raise ProjectError("该条处理记录已提交。")
        refs = loads(item["input_json"])
        primary = refs.get("primary", {})
        raw_id = primary.get("spectrum")
        if "version" in primary:
            raw_id = self._result_row(primary["version"])["spectrum_id"]
        metadata = dict(record.metadata)
        metadata.pop("project_result_id", None)
        metadata.pop("project_uuid", None)
        metadata.pop("spe_path", None)
        metadata["sidecar_json_path"] = self._portable(metadata.get("sidecar_json_path"))
        extra = dict(extra or {})
        if "rows" in extra:
            extra["rows"] = [{**row, "source_file": self._portable(record.source_path)} for row in extra["rows"]]
        details = {"relative_source": self._portable(record.source_path), "display_name": record.display_name,
                   "metadata": metadata, "conflicts": [c.as_dict() for c in record.conflicts], "extra": extra}
        arrays = _validated_arrays({key: getattr(record, key) for key in ARRAYS
                                    if getattr(record, key) is not None}, "npz")
        manifest = _array_manifest(arrays)
        asset_id = str(uuid4())
        relative = f"{ASSET_DIR}/{asset_id}.npz"
        with SpectrumFileBatch(self.root, self.repository) as batch:
            target, asset = batch.add_generated(relative, lambda handle: np.savez_compressed(handle, **arrays))
            with disk(target).open("rb") as handle:
                _read_arrays(handle, "npz", manifest, validate_only=True)

            def publish(sql):
                version = entity(sql, "result_version")
                snapshot = self.repository.save_snapshot_in(sql, "processing/spectrum", json_data(effective), 1)
                now = utc_now()
                sql.execute("INSERT INTO result_versions VALUES (?,?,?,?,'succeeded',?)",
                            (version, step, raw_id, snapshot, now))
                sql.execute("INSERT INTO processing_result_details VALUES (?,?)", (version, dumps(details)))
                sql.execute(
                    """INSERT INTO data_assets(asset_id,asset_type,relative_path,path_key,original_filename,
                       format,file_size,modified_ns,sha256,arrays_json,source_type,created_at,last_verified_at)
                       VALUES (?,'array',?,?,?,'npz',?,?,?,?,'generated',?,?)""",
                    (asset_id, relative, relative.casefold(), Path(relative).name, asset.size,
                     asset.modified_ns, asset.sha256, dumps(manifest), now, now),
                )
                sql.execute("INSERT INTO result_assets VALUES (?,?,'spectrum',0)", (version, asset_id))
                sql.execute("""UPDATE processing_items SET status='succeeded',result_version_id=?
                               WHERE step_id=? AND position=? AND status='queued'""", (version, step, position))
                return version

            version = batch.commit(publish)
        record.metadata["project_uuid"] = self.data.context.project_uuid
        record.metadata["project_result_id"] = version
        return version

    def mark_item(self, step, position, status, summary, detail=""):
        with self.repository.transaction() as sql:
            sql.execute("""UPDATE processing_items SET status=?,error_summary=?,error_detail=?
                           WHERE step_id=? AND position=? AND status='queued'""",
                        (status, summary, detail, step, position))

    def finish(self, step, *, interrupted=False, skipped=False):
        run = self.run_info(step)
        if run["status"] != "running":
            return run["status"]
        with self.repository.transaction() as sql:
            sql.execute(
                """UPDATE processing_items SET status=?, error_summary=?
                   WHERE step_id=? AND status='queued'""",
                ("skipped" if skipped else "aborted", "" if skipped else "此条光谱尚未处理完毕。", step),
            )
            counts = {}
            for item in self.effective_items(step).values():
                counts[item["status"]] = counts.get(item["status"], 0) + 1
            good = counts.get("succeeded", 0)
            unsuccessful = sum(counts.get(key, 0) for key in ("failed", "aborted", "excluded"))
            if skipped:
                status = "skipped"
            elif good:
                status = "partial" if unsuccessful else "succeeded"
            elif interrupted or counts.get("aborted"):
                status = "aborted"
            else:
                status = "failed"
            summary = f"已保存 {good} 条，失败 {counts.get('failed', 0)} 条，中断 {counts.get('aborted', 0)} 条，排除 {counts.get('excluded', 0)} 条"
            if skipped:
                summary = "已原样传递步骤输入"
            sql.execute("UPDATE processing_steps SET status=?,finished_at=?,error_summary=? WHERE step_id=?",
                        (status, utc_now(), summary, step))
            branch = run["branch_id"]
            head = self.branch(branch)["head_step_id"]
            # Retrying a historical run must preserve the newer active path.
            if status in {"succeeded", "partial", "skipped"} and (
                not run["retry_of"] or head in {None, run["retry_of"]}
            ):
                sql.execute("UPDATE processing_branch_sources SET head_step_id=? WHERE branch_id=?", (step, branch))
            branch_status = ("partial" if status == "partial" else "failed" if status in {"failed", "aborted"}
                             else "completed" if run["stage"] == "peak" else "new")
            self._update_branch(sql, branch, branch_status)
            log(sql, "step", f"{STAGES[run['stage']][0]} · {summary}", entity_id=step, category="processing",
                level="WARNING" if status in {"partial", "failed", "aborted"} else "INFO")
        return status

    def recover_interrupted(self):
        running = self.sql.execute(
            "SELECT s.step_id FROM processing_steps s JOIN processing_run_sources USING(step_id) WHERE status='running'",
        ).fetchall()
        for row in running:
            self.finish(row["step_id"], interrupted=True)

    def skip(self, branch, stage, refs, input_stage):
        groups = {i: ({"primary": ref}, {}) for i, ref in enumerate(refs)}
        step = self.start(branch, stage, groups, {}, input_stage=input_stage)
        self.finish(step, skipped=True)
        return step

    def restore_run(self, step, version=None):
        run = self.run_info(step)
        records, extras = [], []
        if version:
            if not self.contains_version(step, version):
                raise ProjectError("所选版本与执行记录不一致。")
            return run, [self.load_result(version)]
        for _, item in sorted(self.effective_items(step).items()):
            if item["status"] == "succeeded":
                records.append(self.load_result(item["result_version_id"]))
            elif item["status"] == "skipped":
                ref = loads(item["input_json"])["primary"]
                records.append((self.load_reference(ref), {}))
        return run, records

    def contains_version(self, step, version):
        return any(item["result_version_id"] == version for item in self.effective_items(step).values())

    def effective_items(self, step):
        chain = []
        while step:
            chain.append(step)
            step = self.run_info(step)["retry_of"]
        items = {}
        for run_id in reversed(chain):
            items.update({item["position"]: item for item in self.items(run_id)})
        return items

    def retry_groups(self, step, positions=None):
        run = self.run_info(step)
        if run["status"] not in {"partial", "failed", "aborted"} or run["stage"] == "workbook":
            raise ProjectError("这次执行没有可重试的光谱。")
        groups = {position: (loads(item["input_json"]), loads(item["parameters_json"]))
                  for position, item in self.effective_items(step).items()
                  if item["status"] in {"failed", "aborted"}
                  and (positions is None or position in positions)}
        if not groups:
            raise ProjectError("请选择失败或中断的光谱。")
        return run, groups

    def report_item_failure(self, step, position, name, exc):
        self.mark_item(step, position, "failed", f"{name}：{exc}", traceback.format_exc())
