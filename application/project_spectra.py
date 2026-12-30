"""Project-local experiment folders, legacy inputs, and original SPE lifecycle."""

from utils.windows_paths import component_limit, fit_stem, problem, utf16_units
from utils.windows_paths import children, disk, exists_checked, external, logical, resolved
import json
import hashlib
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from infrastructure.project.files import ProjectError, file_info, managed_path, require_file, sha256_file, sync_directory
from infrastructure.project.lease import rename_without_replacement
from infrastructure.project.spectrum_files import (
    CommittedCleanupPending, FileEntry, REMOVED_DIR, SpectrumFileBatch, WORKBOOK_DIR, capture_publication, pending_publications,
)
from infrastructure.project.spectrum_repository import SpectrumRepository, log
from infrastructure.project.transfers import report_nothing
from processing.metadata_resolver import (
    index_manifest_rows, merge_manifest_rows, parse_filename_metadata, resolve_import_display_name, resolve_metadata,
)
from processing.spe_reader import SpeReadError, SpeReader, load_sidecar_json
from processing.spectrum_importer import RegisteredSpe
from utils.acquisition_naming import resolve_experiment_folder


from application.project_activity import structural, starting_capture

class RestoreConflict(ProjectError):
    """An occupied restore destination, eligible for explicit renaming."""


@dataclass(frozen=True)
class ImportOutcome:
    source: Path
    status: str
    message: str
    spectrum_id: str | None = None
    conflict_count: int = 0
    renamed_to: str = ""


def _number(value):
    try:
        candidate = float(value)
        return int(candidate) if candidate > 0 and candidate.is_integer() else None
    except (ValueError, TypeError, OverflowError):
        return None


def _json_values(value):
    if isinstance(value, dict):
        return {str(key): _json_values(item) for key, item in value.items() if key is not None}
    if isinstance(value, (list, tuple)):
        return [_json_values(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _sidecar_index(directory):
    result = {}
    for path in sorted(children(directory), key=lambda item: item.name):
        if (path.suffix.casefold() in {".json", ".jso"} and disk(path).is_file()
                and not path.name.casefold().startswith("waveplate_scan_summary_")):
            result.setdefault(path.stem.casefold(), []).append(path)
    return result


def _choose_sidecar(source, index):
    matches = index.get(source.stem.casefold(), [])
    for extension in (".json", ".JSON", ".jso", ".JSO"):
        exact = source.with_suffix(extension)
        if exact in matches:
            return exact
    return min(matches, key=lambda item: (item.suffix.casefold() != ".json", item.name), default=None)


def discover_spe(folders, *, recursive, on_error=None, cancelled=None, exclude_directory=None,
                 on_directory=None):
    from application.project_exports import is_analysis_export
    import stat

    seen_files, visited = set(), set()
    pending = list(reversed([external(p) for p in folders]))
    while pending:
        if cancelled is not None and cancelled():
            return
        folder = pending.pop()
        if folder in visited:
            continue
        visited.add(folder)
        try:
            info = file_info(folder)
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(str(folder))
            if any(is_analysis_export(p) for p in (folder, *folder.parents)):
                continue
            entries = sorted(children(folder), key=lambda p: p.name)
        except (OSError, ProjectError, ValueError) as exc:
            if on_error is None:
                raise
            on_error(problem("扫描目录失败", folder, exc))
            continue
        if on_directory:
            on_directory(folder)
        subdirs = []
        for path in entries:
            if cancelled is not None and cancelled():
                return
            try:
                mode = file_info(path).st_mode
            except ProjectError:  # deliberately excluded link / reparse point
                continue
            except OSError as exc:
                if on_error is None:
                    raise
                on_error(problem("检查目录项失败", path, exc))
                continue
            if stat.S_ISDIR(mode):
                if recursive and not path.name.startswith(".") and not (exclude_directory and exclude_directory(path.name)):
                    subdirs.append(path)
            elif stat.S_ISREG(mode) and path.suffix.casefold() == ".spe" and path not in seen_files:
                seen_files.add(path)
                yield path
        pending.extend(reversed(subdirs))


def _normal_directory(path):
    try:
        file_info(path)
        return disk(path).is_dir()
    except (OSError, ProjectError):
        return False


class ProjectSpectra:
    def __init__(self, data, repository):
        self.data = data
        self.root = data.context.root
        self.database = repository
        self.records = SpectrumRepository(repository)

    def experiments(self):
        return [{**item, "folder_available": _normal_directory(
            self.root / item["folder_relpath"]
        )} for item in self.records.experiments()]

    def rows(self):
        rows=self.records.spectra()
        held=pending_publications(self.root)
        return [row for row in rows if row["relative_path"].casefold() not in held] if held else rows

    def project_metadata(self,row):
        from processing.controller_identity import from_task, needs_identity_projection
        data=self.records.metadata(row["spectrum_id"]); meta=dict(data.get("resolved",{}))
        if needs_identity_projection(meta):
            side=data.get("json") or {}
            matched,_ = resolve_metadata(data.get("spe",{}),side,data.get("manifest",{}),data.get("filename",{}),None,current_spe_path=Path(row["original_filename"]))
            from processing.controller_identity import FIELDS
            meta.update({k:v for k,v in matched.items() if k in FIELDS or k=="controller_script_version"})
            if (matched.get("waveplate_controller_source","").startswith("legacy_caipu_")
                    and matched.get("actual_angle_source") == "unavailable"):
                # Preserve the old writer's missing-readback semantics on project reopen as on fresh import.
                meta.update(actual_angle_deg=None, actual_physical_angle_deg=None, actual_angle_source="unavailable")
        return from_task(meta,row["acquisition_mode"])

    def rows_with_details(self, spectrum_id):
        return {"record": self.records.spectrum(spectrum_id),
                "metadata": {**self.records.metadata(spectrum_id),"resolved":self.project_metadata(self.records.spectrum(spectrum_id))},
                "conflicts": self.records.conflicts(spectrum_id)}

    def set_note(self, spectrum_id, text):
        self.records.spectrum(spectrum_id)
        self.records.edit_note(spectrum_id, text)

    @structural
    def add_experiment(self, number, custom_name, *, accept_shared_number=False, register=False):
        if type(number) is not int or number <= 0:
            raise ProjectError("实验类型编号须为正整数。")
        folder, warnings = resolve_experiment_folder(self.root / "Experiments", number, custom_name)
        relative = folder.relative_to(self.root).as_posix()
        folder = managed_path(self.root, relative)
        registered = self.records.experiments()
        if any(row["path_key"] == relative.casefold() for row in registered):
            raise ProjectError("该实验类型文件夹已登记，请选择已有实验类型。")
        if any(row["number"] == number for row in registered) and not accept_shared_number:
            raise ProjectError("该编号已有其他实验类型。请确认需要为此编号新建另一个文件夹。")
        if exists_checked(folder) and not register:
            raise ProjectError("磁盘上已有此文件夹，可通过登记已有目录继续使用。")
        if register and not _normal_directory(folder):
            raise ProjectError("找不到按该编号和名称命名的项目内目录。")
        if not register:
            disk(folder).mkdir()
            sync_directory(folder.parent)
        try:
            experiment = self.records.add_experiment(number, custom_name.strip(), relative)
        except BaseException:
            if not register:
                disk(folder).rmdir()
            raise
        return experiment, warnings

    @structural
    def set_archived(self, experiment_id, archived):
        self.records.experiment(experiment_id)
        self.records.set_archived(experiment_id, archived)

    def _target(self, experiment_id):
        experiment = self.records.experiment(experiment_id)
        folder = managed_path(self.root, experiment["folder_relpath"])
        if experiment["archived_at"]:
            raise ProjectError("请先恢复归档的实验类型。")
        if not _normal_directory(folder):
            raise ProjectError("实验文件夹不可用，请先重新关联。")
        return experiment, folder

    @structural
    def rebind_experiment(self, experiment_id, candidate):
        experiment = self.records.experiment(experiment_id)
        old = self.root / experiment["folder_relpath"]
        if _normal_directory(old):
            raise ProjectError("原实验文件夹仍可用，请先在文件管理器中完成目录移动。")
        path = Path(candidate).expanduser().absolute()
        if path.parent != self.root / "Experiments":
            raise ProjectError("请选择本项目 Experiments 下的直接子目录。")
        relative = path.relative_to(self.root).as_posix()
        path = managed_path(self.root, relative)
        if not _normal_directory(path):
            raise ProjectError("所选实验文件夹不可用。")
        if any(row["path_key"] == relative.casefold() for row in self.records.experiments()):
            raise ProjectError("所选文件夹已经关联到其他实验类型。")
        changes = {}
        evidence = 0
        needs_evidence = False
        for row in self.records.spectra():
            if row["experiment_type_id"] != experiment_id:
                continue
            for asset_id in (row["raw_asset_id"], row["sidecar_asset_id"]):
                if asset_id is None:
                    continue
                asset = self.records.asset(asset_id)
                leaf = Path(asset["relative_path"]).relative_to(experiment["folder_relpath"])
                rebased = (path / leaf).relative_to(self.root).as_posix()
                relocated = managed_path(self.root, rebased)
                if asset["availability_status"] in {"available", "pending_removal", "modified"}:
                    needs_evidence = True
                if asset["availability_status"] != "user_removed" and exists_checked(relocated):
                    self._verify(relocated, asset)
                    evidence += 1
                elif asset["availability_status"] == "available":
                    raise ProjectError(f"在所选目录找不到原始资产：{leaf}")
                changes[asset_id] = rebased
        if needs_evidence and not evidence:
            raise ProjectError("所选目录找不到可验证的原始光谱或配套数据。")
        self.records.rebind(experiment_id, relative, changes.items())
        self.refresh()

    @staticmethod
    def _physical_round(path, number):
        if number is None:
            return None
        match = re.match(rf"^{int(number):02d}-(\d{{2,}})(?:-|$)", path.stem)
        return _number(match.group(1)) if match else None

    def _physical_slots(self, experiment, folder, *, ignoring=None):
        return {round_number for path in children(folder)
                if path.suffix.casefold() == ".spe" and path.name.casefold() != ignoring
                and (round_number := self._physical_round(path, experiment["number"])) is not None}

    def next_round(self, experiment_id, start=1, *, refresh=True):
        if refresh:
            self.refresh()
        experiment, folder = self._target(experiment_id)
        slots = self.records.slots(experiment_id)
        physical = self._physical_slots(experiment, folder)
        highest = max({0, *physical, *(row["round_number"] for row in slots)})
        occupied = highest in physical or any(row["round_number"] == highest and not row["released"] for row in slots)
        return max(1, int(start), highest + int(occupied))

    def acquisition_folder(self, experiment_id):
        return self._target(experiment_id)[1]

    def acquisition_experiment_at(self, folder, *, selectable=True):
        folder = Path(folder)
        relative = folder.relative_to(self.root).as_posix()
        row = next((item for item in self.records.experiments()
                    if item["folder_relpath"] == relative), None)
        if row is not None and selectable:
            self._target(row["experiment_type_id"])
        return row

    def occupied_acquisition_names(self, folder):
        """One read-only snapshot for checking all planned point filenames."""
        relative=Path(folder).relative_to(self.root).as_posix()
        path=managed_path(self.root,relative)
        extensions={".spe",".json",".jso"}
        stems={f.stem.casefold() for f in children(path) if f.suffix.casefold() in extensions} if disk(path).is_dir() else set()
        prefix=relative.casefold()+"/"
        for (key,) in self.records.sql.execute("SELECT path_key FROM data_assets WHERE availability_status<>'user_removed' AND substr(path_key,1,?)=?", (len(prefix),prefix)):
            child=key[len(prefix):]
            if "/" not in child and Path(child).suffix in extensions:stems.add(Path(child).stem)
        return stems

    def acquisition_name_occupied(self, folder, base_name):
        path = Path(folder)
        relative = path.relative_to(self.root).as_posix()
        folder = managed_path(self.root, relative)
        names = {f"{base_name}{ext}".casefold() for ext in (".spe", ".json", ".jso")}
        if disk(folder).is_dir() and any(item.name.casefold() in names for item in children(folder)):
            return True
        return any(self.records.asset_at(f"{relative}/{name}") for name in names)

    def publish_captured(self, task_id, attempt_id, stage_spe, stage_json, final_name, round_number):
        task = self.records.task(task_id)
        if task["status"] != "running":
            raise ProjectError("当前采集任务已结束。")
        experiment, folder = self._target(task["experiment_type_id"])
        identity = managed_path(self.root, (folder / final_name).relative_to(self.root).as_posix())
        if identity.parent != folder or identity.suffix.lower() != ".spe":
            raise ProjectError("采集结果路径不属于当前实验目录。")
        if self.acquisition_name_occupied(folder, identity.stem):
            raise ProjectError("采集期间目标文件已被占用，原文件与暂存光谱均保留。")

        def completed(sql, spectrum_id):
            self.records.finish_attempt_in(sql, attempt_id, "completed", "SPE 校验登记完成", spectrum_id)

        with capture_publication(self.root,identity.relative_to(self.root).as_posix()), SpectrumFileBatch(self.root, self.database) as batch:
            return self._register_one(
                batch, stage_spe, folder, final_name, stage_json, [], SpeReader(),
                experiment, task_id, source_type="acquired", actual_round=round_number,
                identity=identity, retire=True, on_registered=completed,
            )[0]

    @starting_capture
    def begin_acquisition(self, experiment_id, parameters, *, mode):
        if mode not in {"numbered", "waveplate", "waveplate_ell14","esp301"}:
            raise ProjectError("未知的采集模式。")
        self._target(experiment_id)
        with self.database.transaction() as sql:
            snapshot = self.database.save_snapshot_in(sql, "acquisition", parameters, 1)
            return self.records.create_task(sql, experiment_id, snapshot, mode, imported=False)

    def finish_acquisition(self, task_id, *, status, error_summary=None):
        if status not in {"completed", "failed", "aborted"}:
            raise ProjectError("未知的采集结束状态。")
        self.records.finish_task(task_id, status, error_summary)

    def register_acquired(self, task_id, path, *, actual_round=None):
        task = self.records.task(task_id)
        if task["status"] != "running":
            raise ProjectError("采集任务已结束。")
        experiment, folder = self._target(task["experiment_type_id"])
        path = Path(path).absolute()
        if path.parent != folder or path.suffix.casefold() != ".spe":
            raise ProjectError("请登记已落盘到当前实验文件夹中的 SPE。")
        if actual_round is not None and (type(actual_round) is not int or actual_round <= 0):
            raise ProjectError("采集轮号须为正整数。")
        if self.records.asset_at(path.relative_to(self.root).as_posix()):
            raise ProjectError("当前文件路径已经关联已有记录。")
        sidecar = _choose_sidecar(path, _sidecar_index(folder))
        indexed = index_manifest_rows(folder).get(path.name.casefold(), [])
        with SpectrumFileBatch(self.root, self.database) as batch:
            return self._register_one(
                batch, path, folder, path.name, sidecar, indexed, SpeReader(), experiment, task_id,
                source_type="acquired", actual_round=actual_round, adopt=True,
            )

    @structural
    def import_spe(self, experiment_id, paths, *, duplicates="skip", same_name="skip", progress=report_nothing, cancelled=None):
        if duplicates not in {"skip", "copy"} or same_name not in {"skip", "rename", "cancel"}:
            raise ProjectError("未知的重复文件处理方式。")
        experiment, folder = self._target(experiment_id)
        manifests = {}
        manifest_notes = {}
        sidecars = {}
        target_names = {path.name.casefold() for path in children(folder)}
        outcomes, task_id = [], None
        reader = SpeReader()
        for source in dict.fromkeys(external(path) for path in paths):
            if cancelled is not None and cancelled():
                break
            progress(f"导入 {source.name}")
            batch = None
            stage = "检查原始文件"
            try:
                require_file(source)
                if source.suffix.casefold() != ".spe":
                    raise ProjectError("请选择 SPE 文件。")
                stage = "读取及校验源 SPE"
                sha = sha256_file(source)
                duplicate = self.records.duplicate(sha, "spe")
                if duplicate and duplicates == "skip":
                    outcomes.append(ImportOutcome(source, "duplicate", f"已有同内容光谱 {duplicate['relative_path']}"))
                    continue
                stage = "扫描配套 JSON 和采集清单"
                if source.parent not in manifests:
                    warnings = []
                    rows = index_manifest_rows(source.parent, on_error=lambda exc: warnings.append(problem("读取采集清单", source.parent / "acquisition_manifest.csv", exc)))
                    manifest_notes[source.parent] = warnings
                    sidecars[source.parent] = _sidecar_index(source.parent)
                    manifests[source.parent] = rows
                notes = list(manifest_notes[source.parent])
                sidecar = _choose_sidecar(source, sidecars[source.parent])
                adopt = (source.parent == folder
                         and not self.records.asset_at(source.relative_to(self.root).as_posix()))
                stage = "选择目标文件名"
                name = source.name if adopt else self._destination_name(
                    folder, source, sidecar, target_names, same_name,
                )
                if name is None:
                    state = "cancelled" if same_name == "cancel" else "name_conflict"
                    outcomes.append(ImportOutcome(source, state, "目标已有同名文件或历史路径"))
                    if state == "cancelled":
                        break
                    continue
                stage = "暂存、解析与登记"
                with SpectrumFileBatch(self.root, self.database) as batch:
                    spectrum_id, task_id, conflict_count = self._register_one(
                        batch, source, folder, name, sidecar,
                        manifests[source.parent].get(source.name.casefold(), []), reader,
                        experiment, task_id, source_type="legacy_import", expected_sha=sha, adopt=adopt, notes=notes,
                    )
                target_names.add(name.casefold())
                if sidecar:
                    target_names.add(Path(name).with_suffix(sidecar.suffix).name.casefold())
                outcomes.append(ImportOutcome(source, "imported", "已登记" + ("；" + "；".join(notes) if notes else ""), spectrum_id, conflict_count, name if name != source.name else ""))
            except CommittedCleanupPending as exc:
                spectrum_id, task_id, conflict_count = exc.result
                outcomes.append(ImportOutcome(source, "committed_pending", problem("等待恢复", source, exc),
                                              spectrum_id, conflict_count))
                break
            except (OSError, ProjectError, SpeReadError, ValueError) as exc:
                outcomes.append(ImportOutcome(source, "failed", problem(batch.phase if batch is not None else stage, source, exc)))
        if outcomes:
            added = sum(item.status == "imported" for item in outcomes)
            conflicts = sum(item.conflict_count > 0 for item in outcomes)
            failures = sum(item.status == "failed" for item in outcomes)
            pending = sum(item.status == "committed_pending" for item in outcomes)
            with self.database.transaction() as sql:
                log(sql, "import_spe",
                    f"SPE 导入 {added} 条，{conflicts} 条有多个元数据来源差异，{failures} 条失败，{pending} 条已登记待恢复",
                    entity_id=experiment_id, level="WARNING" if failures or pending else "INFO")
        return outcomes

    @structural
    def discard_empty_batch_experiment(self, experiment_id):
        """Remove only a newly created, still empty target from a batch import."""
        _, folder = self._target(experiment_id)
        if any(children(folder)):
            return False
        removed = False
        try:
            with self.database.transaction() as sql:
                if sql.execute("SELECT 1 FROM acquisition_tasks WHERE experiment_type_id=?", (experiment_id,)).fetchone():
                    return False
                disk(folder).rmdir()
                removed = True
                sql.execute("DELETE FROM experiment_types WHERE experiment_type_id=?", (experiment_id,))
                log(sql, "experiment", "取消未导入数据的实验类型", entity_id=experiment_id)
        except Exception:
            if removed:
                disk(folder).mkdir(exist_ok=True)
            raise
        return True

    def _destination_name(self, folder, source, sidecar, names, same_name):
        def occupied(name):
            relatives = [name]
            if sidecar:
                relatives.extend(Path(name).with_suffix(suffix).name for suffix in (".json", ".jso"))
            return any(leaf.casefold() in names or self.records.asset_at(
                (folder / leaf).relative_to(self.root).as_posix()) for leaf in relatives)
        limit = component_limit(folder)
        if utf16_units(source.name) > limit or (sidecar and utf16_units(source.stem + sidecar.suffix) > limit):
            raise ProjectError(f"目标卷的单个名称最多 {limit} 个 UTF-16 单元，不能保留原名：{source.name}")
        if not occupied(source.name):
            return source.name
        if same_name != "rename":
            return None
        suffix_number = 2
        while True:
            ending = f"__导入{suffix_number:02d}{source.suffix}"
            longest = max((source.suffix, sidecar.suffix if sidecar else ""), key=utf16_units)
            head = fit_stem(source.stem, f"__导入{suffix_number:02d}{longest}", limit)
            candidate = head + ending
            if not occupied(candidate):
                return candidate
            suffix_number += 1

    def _register_one(self, batch, source, folder, name, sidecar, manifest, reader, experiment, task_id,
                      *, source_type, actual_round=None, expected_sha=None, adopt=False,
                      identity=None, retire=False, on_registered=None, notes=None):
        identity = source if identity is None else identity
        raw_path = (folder / name).relative_to(self.root).as_posix()
        if adopt:
            readable, raw = source, self._indexed_file(source, raw_path)
        else:
            readable, raw = batch.add(source, raw_path, retire=source.relative_to(self.root).as_posix() if retire else "")
        if expected_sha is not None and raw.sha256 != expected_sha:
            raise ProjectError("导入时源 SPE 已发生变化，请重新选择。")
        batch.phase = "解析 SPE 文件头及数据"
        spe = _json_values(reader.read(readable, source_name=source.name).spe_metadata)
        if adopt and sha256_file(source) != raw.sha256:
            raise ProjectError("登记期间 SPE 已发生变化，请等待文件完整落盘。")
        side_asset, side_json = None, {}
        sidecar_state = "absent"
        if sidecar is not None:
            side_name = Path(name).with_suffix(sidecar.suffix).name
            side_path = (folder / (sidecar.name if adopt else side_name)).relative_to(self.root).as_posix()
            if adopt:
                side_read, indexed_side = sidecar, self._indexed_file(sidecar, side_path)
                if self.records.asset_at(side_path):
                    raise ProjectError("该配套 JSON 路径已由其他记录保留。")
            else:
                side_read, indexed_side = batch.add(
                    sidecar, side_path, retire=sidecar.relative_to(self.root).as_posix() if retire else "",
                )
            side_asset = indexed_side, identity.with_suffix(sidecar.suffix).name if retire else sidecar.name
            batch.phase = "解析配套 JSON"
            side_json = _json_values(load_sidecar_json(identity, sidecar_path=side_read, on_error=(lambda exc: notes.append(problem("读取配套 JSON（按原策略继续）", sidecar, exc))) if notes is not None else None))
            sidecar_state = "available" if side_json else "empty_or_invalid"
        row = _json_values(merge_manifest_rows(manifest))
        batch.phase = "解析来源元数据与身份"
        filename = parse_filename_metadata(identity, explicit_only=True)
        resolved, differences = resolve_metadata(spe, side_json, row, filename, None, current_spe_path=identity)
        display = resolve_import_display_name(
            identity, side_json, manifest, sidecar_identity_mismatch=bool(resolved.get("sidecar_identity_mismatch")),
        )
        if resolved.get("sidecar_identity_mismatch"):
            sidecar_state = "identity_warning"
            if notes is not None:
                notes.append(f"配套 JSON 身份与 {identity.name} 不匹配，已按原规则处理。")
        from application.catalog_order import acquired_time
        timestamp = (acquired_time(side_json.get("timestamp")) if sidecar_state == "available" else None) or (
            acquired_time(row.get("timestamp")) if manifest else None)
        if timestamp:
            resolved["acquired_at"] = timestamp
        metadata = _json_values({"spe": spe, "json": side_json, "manifest": row,
                                 "filename": filename, "resolved": resolved})
        conflicts = _json_values([difference.as_dict() for difference in differences])
        round_number = actual_round if actual_round is not None else _number(resolved.get("round_number"))
        numbered = actual_round if actual_round is not None else self._physical_round(Path(name), experiment["number"])
        if numbered is None and name == identity.name and display != identity.stem:
            numbered = self._physical_round(Path(display + source.suffix), experiment["number"])

        def update(sql):
            current = task_id
            if current is None:
                snapshot = self.database.save_snapshot_in(
                    sql, "legacy_import", {"method": "spe", "experiment_type_id": experiment["experiment_type_id"]}, 1,
                )
                current = self.records.create_task(sql, experiment["experiment_type_id"], snapshot,
                                                   "legacy_import", imported=True)
            spectrum_id = self.records.insert_spectrum(
                sql, task_id=current, raw=raw, sidecar=side_asset, file_name=identity.name,
                display_name=display, source=raw_path if retire else source, metadata=metadata, conflicts=conflicts,
                round_number=round_number, numbered_round=numbered, sidecar_state=sidecar_state,
                source_type=source_type,
            )
            if on_registered is not None:
                on_registered(sql, spectrum_id)
            return spectrum_id, current, len(conflicts)

        return batch.commit(update)

    @staticmethod
    def _indexed_file(path, relative):
        path = require_file(path)
        before = disk(path).stat()
        digest = sha256_file(path)
        after = disk(path).stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ProjectError(f"检查期间文件发生变化：{path.name}")
        return FileEntry("", relative, after.st_size, digest, after.st_mtime_ns)

    @staticmethod
    def _verify(path, asset):
        path = require_file(path)
        if disk(path).stat().st_size != asset["file_size"] or sha256_file(path) != asset["sha256"]:
            raise ProjectError(f"文件内容与原始 SHA-256 不一致：{path.name}")

    def refresh(self, *, full=False, progress=None):
        issues = self.data.inspect(full=full, progress=progress)
        problems = {issue.asset_id: issue.code for issue in issues if issue.asset_id}
        status_changes = []
        for row in self.records.spectra():
            if row["status"] == "user_removed":
                continue
            raw_state = self._state(row["relative_path"], row["raw_status"], problems.get(row["raw_asset_id"]),
                                    pending=True)
            if raw_state != row["raw_status"] or raw_state != row["status"]:
                status_changes.append((row["raw_asset_id"], raw_state, row["spectrum_id"]))
            if row["sidecar_asset_id"]:
                side_state = self._state(row["sidecar_path"], row["sidecar_status"],
                                         problems.get(row["sidecar_asset_id"]), pending=False)
                if side_state != row["sidecar_status"]:
                    status_changes.append((row["sidecar_asset_id"], side_state, None))
        if status_changes:
            with self.database.transaction() as sql:
                for asset_id, status, spectrum_id in status_changes:
                    self.records.change_asset_status(sql, asset_id, status)
                    if spectrum_id is not None:
                        self.records.set_spectrum_status(sql, spectrum_id, status)
        clean = self.data.inspect(full=full) if status_changes else issues
        self.data.open_issues = tuple(clean)
        return self.data.open_issues

    def _state(self, relative, previous, problem, *, pending):
        if problem == "missing_file" or (problem is None and not exists_checked(self.root / relative)):
            if previous in {"pending_removal", "missing"}:
                return previous
            return "pending_removal" if pending else "missing"
        if problem:
            return "modified"
        return "available"

    def _can_release(self, row):
        if row["source_type"] != "acquired":
            return False
        experiment = self.records.experiment(row["experiment_type_id"])
        folder = self.root / experiment["folder_relpath"]
        if not _normal_directory(folder):
            return False
        slots = self.records.slots(row["experiment_type_id"])
        selected = next((item for item in slots if item["spectrum_id"] == row["spectrum_id"]), None)
        if selected is None or selected["released"]:
            return False
        number = selected["round_number"]
        if any(other["round_number"] > number or (other["round_number"] == number
               and other["spectrum_id"] != row["spectrum_id"] and not other["released"]) for other in slots):
            return False
        return not any(value >= number for value in self._physical_slots(
            experiment, folder, ignoring=Path(row["relative_path"]).name.casefold(),
        ))

    @structural
    def mark_missing(self, spectrum_id, reason):
        self.refresh()
        row = self.records.spectrum(spectrum_id)
        if row["status"] != "pending_removal":
            raise ProjectError("当前记录不是待确认的外部移除。")
        if reason == "later":
            return False
        if reason == "accidental":
            with self.database.transaction() as sql:
                self.records.set_spectrum_status(sql, spectrum_id, "missing")
                self.records.change_asset_status(sql, row["raw_asset_id"], "missing")
                log(sql, "missing_spectrum", "确认原始 SPE 意外丢失，保留历史编号",
                    entity_id=spectrum_id, level="WARNING")
            return False
        if reason != "intentional":
            raise ProjectError("未知的移除原因。")
        experiment = self.records.experiment(row["experiment_type_id"])
        if not _normal_directory(managed_path(self.root, experiment["folder_relpath"])):
            raise ProjectError("整个实验文件夹不可用，请先核查目录位置。")
        return self._remove(row, external=True)

    @structural
    def remove_spectrum(self, spectrum_id):
        self.refresh()
        row = self.records.spectrum(spectrum_id)
        if row["status"] != "available":
            raise ProjectError("请先核查该光谱的文件状态。")
        return self._remove(row, external=False)

    def export_selected_spe(self, spectrum_ids, target, *, progress=report_nothing):
        """Package explicitly selected originals and their verified sidecars."""
        target = resolved(Path(target))
        if target.is_relative_to(self.root) or exists_checked(target):
            raise ProjectError("请选择项目文件夹之外且尚不存在的 ZIP 文件。")
        with TemporaryDirectory(prefix=".caipu-spe-", dir=disk(target.parent, force=True)) as temporary:
            staged = logical(temporary) / "光谱.zip"
            hashes = {}
            with ZipFile(disk(staged), "w", compression=ZIP_DEFLATED) as archive:
                for key in dict.fromkeys(spectrum_ids):
                    row = self.records.spectrum(key)
                    if row["status"] != "available":
                        raise ProjectError(f"原始光谱不可用：{row['display_filename']}")
                    for asset_id in (row["raw_asset_id"], row["sidecar_asset_id"]):
                        if not asset_id:
                            continue
                        asset = self.records.asset(asset_id)
                        relative = asset["relative_path"]
                        if relative in hashes:
                            continue
                        source = managed_path(self.root, relative)
                        self._verify(source, asset)
                        progress(f"打包 {relative}")
                        archive.write(disk(source), relative)
                        hashes[relative] = asset["sha256"]
            with ZipFile(disk(staged)) as archive:
                for relative, digest in hashes.items():
                    with archive.open(relative) as stream:
                        checksum = hashlib.sha256()
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            checksum.update(block)
                        if checksum.hexdigest() != digest:
                            raise ProjectError(f"打包时文件发生变化：{relative}")
            rename_without_replacement(staged, target)
            sync_directory(target.parent)
        return target

    def _remove(self, row, *, external):
        release = self._can_release(row)
        sources = [(row["sidecar_asset_id"], row["sidecar_path"])]
        if not external:
            sources.insert(0, (row["raw_asset_id"], row["relative_path"]))
        trash = {}
        with SpectrumFileBatch(self.root, self.database) as batch:
            for asset_id, relative in sources:
                if not asset_id:
                    continue
                path = managed_path(self.root, relative)
                if not exists_checked(path):
                    if not external and asset_id == row["raw_asset_id"]:
                        raise ProjectError("原始 SPE 已不在原位置；请刷新状态后核查。")
                    continue
                asset = self.records.asset(asset_id)
                try:
                    self._verify(path, asset)
                except ProjectError:
                    if external and asset_id == row["sidecar_asset_id"]:
                        # A changed external sidecar is outside this removal.
                        # A file with the old basename cannot retain the SPE number.
                        continue
                    raise
                leaf = "raw.spe" if asset_id == row["raw_asset_id"] else "metadata.json"
                retained = f"{REMOVED_DIR}/{row['spectrum_id']}/{leaf}"
                _, staged = batch.add(path, retained, retire=relative)
                if staged.sha256 != asset["sha256"]:
                    raise ProjectError("文件已变化，移除已中止。")
                trash[asset_id] = retained
            batch.commit(lambda sql: self.records.remove(sql, row, trash, release))
        self.refresh()
        return release

    def recycle_rows(self):
        return [dict(row) for row in self.database.connection.execute(
            """SELECT s.spectrum_id, s.display_filename, a.relative_path, a.source_type,
                      e.name AS experiment_name, e.number AS experiment_number, r.relative_path AS retained_path,
                      r.removed_at
               FROM removed_spectrum_files r JOIN spectra s ON r.asset_id=s.raw_asset_id
               JOIN data_assets a ON a.asset_id=s.raw_asset_id
               JOIN acquisition_tasks t USING(acquisition_task_id)
               JOIN experiment_types e USING(experiment_type_id)
               ORDER BY r.removed_at DESC, s.display_filename"""
        )]

    @structural
    def recycle_to_windows(self, spectrum_id, *, retained=False):
        import shutil
        from application.project_lifecycle import _send_project_to_trash

        self.refresh()
        row = self.records.spectrum(spectrum_id)
        if (retained and not self.has_retained_spe(spectrum_id)) or (not retained and row["status"] != "available"):
            raise ProjectError("此光谱当前不在所选列表中。")
        release = not retained and self._can_release(row)
        with SpectrumFileBatch(self.root, self.database) as batch:
            bundle = batch.work / f"SPE-{spectrum_id[:8]}"
            disk(bundle).mkdir()
            bundle_hashes = {}
            for asset_id in (row["raw_asset_id"], row["sidecar_asset_id"]):
                if not asset_id:
                    continue
                asset = self.records.asset(asset_id)
                relative = self.records.kept_copy(asset_id) if retained else asset["relative_path"]
                if not relative and asset_id != row["raw_asset_id"]:
                    continue
                if not relative:
                    raise ProjectError("回收副本缺少原始光谱。")
                original = managed_path(self.root, relative)
                if not disk(original).is_file() and asset["availability_status"] == "missing" and asset_id != row["raw_asset_id"]:
                    continue
                staged, item = batch.retire_after_recycle(original, relative)
                if item.sha256 != asset["sha256"]:
                    raise ProjectError(f"文件内容已变化：{original.name}")
                copied = bundle / Path(asset["relative_path"]).name
                shutil.copy2(disk(staged), disk(copied))
                if sha256_file(copied) != item.sha256:
                    raise ProjectError(f"回收前校验失败：{original.name}")
                bundle_hashes[copied.name] = item.sha256
            try:
                received = _send_project_to_trash(bundle)
                if received is not None:
                    for leaf, expected in bundle_hashes.items():
                        if sha256_file(require_file(received / leaf)) != expected:
                            raise ProjectError("系统回收包内容未确认，项目原件或回收副本仍保留。")
            except OSError as exc:
                raise OSError(f"Windows 回收未确认：{row['display_filename']}。原文件或项目回收副本保留。{exc}") from exc
            if exists_checked(bundle):
                raise ProjectError("Windows 未完成回收，项目源文件仍保留。")

            def update(sql):
                if retained:
                    sql.execute("DELETE FROM removed_spectrum_files WHERE asset_id IN (?,?)",
                                (row["raw_asset_id"], row["sidecar_asset_id"]))
                else:
                    self.records.remove(sql, row, {}, release)

            batch.commit(update)
        self.refresh()

    def has_retained_spe(self, spectrum_id):
        row = self.records.spectrum(spectrum_id)
        return self.records.kept_copy(row["raw_asset_id"]) is not None

    @structural
    def restore(self, spectrum_id, source=None, *, rename_on_conflict=False):
        self.refresh()
        row = self.records.spectrum(spectrum_id)
        if row["status"] == "available":
            return
        slots = self.records.slots(row["experiment_type_id"])
        selected = next((item for item in slots if item["spectrum_id"] == spectrum_id), None)
        if selected is not None and selected["released"] and any(
            item["round_number"] == selected["round_number"] and item["spectrum_id"] != spectrum_id
            and not item["released"] for item in slots
        ):
            raise ProjectError("原编号已用于新的采集，历史文件保留在回收区。")
        self._target(row["experiment_type_id"])
        renamed = {}
        if rename_on_conflict and self.has_retained_spe(spectrum_id):
            raw = managed_path(self.root, row["relative_path"])
            sidecar = managed_path(self.root, row["sidecar_path"]) if row["sidecar_path"] else None
            if any(exists_checked(path) or self.records.asset_at(path.relative_to(self.root).as_posix())
                   for path in (raw, sidecar) if path is not None):
                names = {path.name.casefold() for path in children(raw.parent)}
                name = self._destination_name(raw.parent, raw, sidecar, names, "rename")
                renamed[row["raw_asset_id"]] = raw.with_name(name).relative_to(self.root).as_posix()
                if sidecar is not None:
                    renamed[row["sidecar_asset_id"]] = sidecar.with_name(
                        Path(name).with_suffix(sidecar.suffix).name).relative_to(self.root).as_posix()
        restored = set()
        with SpectrumFileBatch(self.root, self.database) as batch:
            for asset_id in (row["raw_asset_id"], row["sidecar_asset_id"]):
                if not asset_id:
                    continue
                asset = self.records.asset(asset_id)
                relative = renamed.get(asset_id, asset["relative_path"])
                destination = managed_path(self.root, relative)
                kept = self.records.kept_copy(asset_id)
                is_raw = asset_id == row["raw_asset_id"]
                if kept and self.records.asset_at(relative):
                    raise RestoreConflict("原位置已登记给其他文件，回收副本仍保留。")
                if exists_checked(destination):
                    if kept:
                        raise RestoreConflict(f"原位置已有文件，回收副本仍保留：{destination.name}")
                    if row["status"] == "user_removed" and self.records.asset_at(relative):
                        raise ProjectError("原位置已属于其他记录，无法恢复到该位置。")
                    self._verify(destination, asset)
                else:
                    if kept:
                        selected_path = managed_path(self.root, kept)
                    elif source and is_raw:
                        selected_path = external(source)
                    elif is_raw:
                        raise ProjectError("请选择原始 SPE 文件，恢复前会校验 SHA-256。")
                    else:
                        continue
                    self._verify(selected_path, asset)
                    _, staged = batch.add(selected_path, relative, retire=kept or "")
                    if staged.sha256 != asset["sha256"]:
                        raise ProjectError("文件已变化，恢复已中止。")
                restored.add(asset_id)
            def update(sql):
                sql.executemany("UPDATE data_assets SET relative_path=?,path_key=? WHERE asset_id=?",
                                ((path, path.casefold(), key) for key, path in renamed.items() if key in restored))
                self.records.restore(sql, row, restored)
            batch.commit(update)
        self.refresh()

    def project_experiment(self, row, metadata=None):
        from processing.experiment_type import ProjectExperiment
        metadata=self.project_metadata(row) if metadata is None else metadata
        # A retained origin is descriptive, never an executable file reference.
        directory=str(Path(row["source_path"]).parent).casefold() if row["import_method"]=="legacy_import" and row["source_path"] else ""
        return ProjectExperiment(self.data.context.project_uuid,row["experiment_type_id"],
            row["experiment_number"],row["experiment_name"],metadata.get("experiment_type_number"),
            str(metadata.get("experiment_type_name") or ""),row["original_filename"],directory,row["round_number"])

    def analysis_inputs(self, spectrum_ids, *, refresh=False):
        if refresh:
            self.refresh()
        items = []
        for spectrum_id in dict.fromkeys(spectrum_ids):
            row = self.records.spectrum(spectrum_id)
            if row["status"] != "available" or row["relative_path"].casefold() in pending_publications(self.root):
                raise ProjectError(f"当前原始光谱未完成归档或不可用：{row['display_filename']}")
            source = require_file(managed_path(self.root, row["relative_path"]))
            if sha256_file(source) != row["sha256"]:
                raise ProjectError(f"当前原始谱内容已变化，请检查：{row['display_filename']}")
            metadata = self.project_metadata(row)
            identity=self.project_experiment(row,metadata)
            if row["sidecar_path"] and row["sidecar_status"]=="available":
                side=self.records.asset(row["sidecar_asset_id"])
                if sha256_file(require_file(managed_path(self.root,row["sidecar_path"])))!=side["sha256"]:
                    raise ProjectError(f"配套 JSON 内容已变化，请检查：{row['display_filename']}")
            metadata.update({
                "partial_acquisition_at_selection": row["task_status"] == "running",
                "source_experiment_type_number": metadata.get("experiment_type_number"),
                "source_experiment_type_name": metadata.get("experiment_type_name"),
                "experiment_type_number": row["experiment_number"],
                "experiment_type_name": row["experiment_name"],
                "project_experiment_type_id": row["experiment_type_id"],
                "project_uuid": self.data.context.project_uuid,
                "project_source_sha256": row["sha256"],
                "sidecar_json_path": str(self.root / row["sidecar_path"])
                if row["sidecar_path"] and row["sidecar_status"] == "available" else "",
            })
            items.append(RegisteredSpe(managed_path(self.root, row["relative_path"]), spectrum_id,
                                       row["display_filename"], metadata,
                                       tuple(self.records.conflicts(spectrum_id)),identity))
        return items

    @structural
    def import_workbook(self, source, *, kind="spectra", coordinate_mode=None, default_nir=None,
                        expected_sha256=None, historical=False, checkpoint=None):
        source = require_file(external(source))
        if source.suffix.casefold() not in {".xlsx", ".xlsm", ".xls"}:
            raise ProjectError("请选择受支持的 Excel 文件。")
        digest = sha256_file(source)
        if expected_sha256 is not None and expected_sha256 != digest:
            raise ProjectError("Excel 内容与打开时不一致，请重新读取。")
        previous = self.records.duplicate(digest, "workbook")
        if previous:
            raise ProjectError(f"已导入同内容 Excel；若已逻辑回收请到项目回收站恢复，否则可在原工作簿预览中重新识别：{previous['relative_path']}")
        folder = self.root / WORKBOOK_DIR
        names = {path.name.casefold() for path in children(folder)} if disk(folder).is_dir() else set()
        name = self._destination_name(folder, source, None, names, "rename")
        relative = f"{WORKBOOK_DIR}/{name}"
        from processing.workbook_profile import profile
        parameters = {}
        with SpectrumFileBatch(self.root, self.database) as batch:
            # Physical stage keeps only the format suffix. Logical identity is supplied separately.
            staged, asset = batch.add(source, relative, format_suffix=source.suffix)
            if asset.sha256 != digest:
                raise ProjectError("导入期间源 Excel 已变化。")
            from processing.excel_io import workbook_content_errors
            with workbook_content_errors():
                info = profile(staged)
                if kind == "auto": kind = info["kind"]
                parameters["workbook_profile"] = info
                if kind == "spectra":
                    from processing.excel_io import load_records_from_excel
                    records = load_records_from_excel(staged, logical_source=source, include_workbook_locator=True, strict=True)
                    summary = [{"name": record.display_name,"waveplate_controller_model": record.metadata.get("waveplate_controller_model","unknown"), "points": record.point_count,
                                "sheet": record.metadata["project_excel_sheet"],
                                "x_column": record.metadata["project_excel_x_column"],
                                "y_column": record.metadata["project_excel_y_column"],
                                "processing_stage": record.metadata["processing_stage"],
                                "source_version": record.metadata.get("app_version", "")}
                               for record in records]
                elif kind == "peak":
                    from processing.polarization_analysis import load_peak_results_excel
                    summary = [{"name": record.display_name,"waveplate_controller_model":record.metadata.get("waveplate_controller_model","unknown")} for record in load_peak_results_excel(staged, checkpoint=checkpoint, logical_source=source)]
                elif kind == "chi2":
                    from processing.nonlinear_fit import load_chi2_workbook
                    nir_default = float(default_nir if default_nir is not None else self.data.settings()["nir_wavelength_nm"])
                    parameters.update(coordinate_mode=coordinate_mode, default_nir_wavelength_nm=nir_default)
                    from processing.workbook_controllers import controller_cells
                    summary = [{"name": record.channel, **controller_cells(record.metadata)} for record in load_chi2_workbook(
                        staged, logical_source=source, coordinate_mode=coordinate_mode, default_nir_wavelength_nm=nir_default,
                    )]
                elif kind in {"historical_fit", "historical_polarization"}:
                    if info["kind"] != kind:
                        raise ProjectError("实际数据行与所选历史专业结果类别不符。")
                    from processing.workbook_controllers import workbook_summary
                    summary = workbook_summary(staged, info, checkpoint)
                elif kind == "plot":
                    from processing.workbook_controllers import workbook_summary
                    summary = workbook_summary(staged, info, checkpoint)
                elif kind == "chi2_reference":
                    from processing.nonlinear_fit import read_two_column_numeric_excel
                    coordinates, _, sheet = read_two_column_numeric_excel(staged)
                    summary = [{"name": sheet, "points": len(coordinates)}]
                else:
                    raise ProjectError("未知的 Excel 数据类型。")
            if not summary:
                raise ProjectError("该工作簿没有可用的所选类型数据。")
            if historical:
                parameters["historical"] = True
            # Only a recognized export manifest can supply a workbook creation time.
            # Never use the import or filesystem modification timestamp as generation time.
            from application.catalog_order import acquired_time
            from application.project_exports import EXCHANGE_FILES, PROFESSIONAL_FILES, EXPORT_MANIFEST
            manifest = source.parent / EXPORT_MANIFEST
            if disk(manifest).is_file() and not disk(manifest).is_symlink():
                try:
                    packet = json.loads(disk(manifest).read_text(encoding="utf-8"))
                    export_type = packet.get("export_type")
                    expected = EXCHANGE_FILES.get(export_type)
                    accepted = {expected} if expected else set(PROFESSIONAL_FILES.get(export_type, {}).values())
                    if (packet.get("artifact_type") == "analysis_export" and packet.get("app_version")
                            and source.name in accepted):
                        generated = acquired_time(packet.get("created_at"))
                        if generated:
                            parameters["generated_at"] = generated
                except (OSError, ValueError, TypeError):
                    pass
            return batch.commit(lambda sql: self.records.add_workbook(sql, asset, source, kind, summary, parameters))

    @structural
    def reidentify(self, key, *, commit=False):
        from processing.workbook_profile import profile
        path, old, options=self.workbook_selection(key)
        report=profile(path)
        if commit:
            new=report["kind"]
            if new!=old and old not in {"plot","historical_fit","historical_polarization"}:
                raise ProjectError("此工作簿已按特定专业输入或光谱定位器登记，不能覆盖现有解释。")
            if new!=old and new in {"chi2","spectra","peak"}:
                # Validate with the same reader and preserve backwards decoding of selected sheets.
                if new=="peak":
                    from processing.polarization_analysis import load_peak_results_excel
                    from processing.workbook_controllers import controller_cells
                    summary=[{"name":r.display_name,**controller_cells(r.metadata)} for r in load_peak_results_excel(path)]
                elif new=="spectra":
                    from processing.excel_io import load_records_from_excel
                    from processing.workbook_controllers import controller_cells
                    summary=[{"name":r.display_name,**controller_cells(r.metadata),"points":r.point_count,"sheet":r.metadata["project_excel_sheet"],
                              "x_column":r.metadata["project_excel_x_column"],"y_column":r.metadata["project_excel_y_column"],
                              "processing_stage":r.metadata.get("processing_stage","")} for r in load_records_from_excel(path,include_workbook_locator=True,strict=True)]
                else:
                    from processing.nonlinear_fit import load_chi2_workbook
                    from processing.workbook_controllers import controller_cells
                    summary=[{"name":r.channel,**controller_cells(r.metadata)} for r in load_chi2_workbook(path)]
            elif new in {"plot","historical_fit","historical_polarization"}:
                from processing.workbook_controllers import workbook_summary
                summary = workbook_summary(path, report)
            else:summary=None
            options=dict(options,workbook_profile=report)
            if new.startswith("historical_"): options["historical"]=True
            # Recheck the bytes and registration immediately before publishing the change.
            _path,now,_opts=self.workbook_selection(key)
            if now!=old:raise ProjectError("工作簿登记已变化，请重新识别。")
            with self.database.transaction() as sql:
                sql.execute("UPDATE legacy_workbooks SET import_kind=?,parameters_json=?,summary_json=COALESCE(?,summary_json) WHERE workbook_id=?",
                            (new,json.dumps(options,ensure_ascii=False),json.dumps(summary,ensure_ascii=False) if summary else None,key))
        return report

    def workbooks(self):
        return self.records.workbooks()

    def selectable_workbooks(self,kind):
        hidden={r[0] for r in self.database.connection.execute("SELECT object_id FROM catalog_recycle")}
        return [r for r in self.workbooks() if r["import_kind"]==kind and r["workbook_id"] not in hidden]

    def workbook_selection(self, workbook_id):
        row = next((item for item in self.workbooks() if item["workbook_id"] == workbook_id), None)
        if row is None:
            raise ProjectError("找不到选中的工作簿。")
        path = managed_path(self.root, row["relative_path"])
        self._verify(path, row)
        params=json.loads(row["parameters_json"]);params.pop("workbook_profile",None)
        return path, row["import_kind"], params

    def workbook_path(self, workbook_id):
        path, kind, _ = self.workbook_selection(workbook_id)
        return path, kind
