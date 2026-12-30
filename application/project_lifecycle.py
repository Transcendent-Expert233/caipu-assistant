"""Local project management and verified transfer operations."""

from utils.windows_paths import utf16_units
from utils.windows_paths import disk, exists_checked, logical
import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from infrastructure.project.files import (
    DESCRIPTOR_NAME, ProjectError, managed_path, sync_directory,
)
from infrastructure.project.lease import ProjectLease, companion, project_path, recover_swap, rename_without_replacement
from infrastructure.project.preferences import MachineSettings
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_files import WORK_DIR
from infrastructure.project.transfers import (
    LOCATION_WORKSPACE, copy_tree, replace_with_rollback, report_nothing,
    same_files, unzip_project, zip_project,
)
from utils.runtime_diagnostics import write_unhandled_exception
from .project_service import ProjectService


@dataclass(frozen=True)
class ProjectEntry:
    path: Path
    name: str
    project_uuid: str


@dataclass(frozen=True)
class UpdateOutcome:
    status: str
    project: ProjectEntry
    local_revision: str
    incoming_revision: str


def _entry(data):
    ctx = data.context
    return ProjectEntry(ctx.root, ctx.name, ctx.project_uuid)


class ProjectCatalog:
    """Recents are shortcuts. Known locations still prevent duplicate imports."""

    def __init__(self, machine=None):
        self.machine = machine if machine is not None else MachineSettings()

    def _lock(self):
        disk(self.machine.path.parent).mkdir(parents=True, exist_ok=True)
        return ProjectLease(project_path(self.machine.path), timeout=15)

    def initialize(self):
        with self._lock():
            return self.machine.initialize()

    def recents(self):
        return self.machine.load()["recent_projects"]

    def update_machine_devices(self, changes):
        with self._lock():
            values = self.machine.load()
            values.update(changes)
            self.machine.save(values)

    def remember(self, entry):
        with self._lock():
            self._remember_locked(entry)

    def _remember_locked(self, entry):
        prefs = self.machine.load()
        key = str(entry.path)
        record = {"path": key, "name": entry.name, "project_uuid": entry.project_uuid,
                  "last_opened": utc_now()}
        prefs["project_locations"] = sorted(set(prefs["project_locations"]) | {key})
        recents = [row for row in prefs["recent_projects"] if row["path"] != key]
        prefs["recent_projects"] = [record, *recents][:30]
        self.machine.save(prefs)

    def forget(self, path, *, removed=False):
        with self._lock():
            prefs = self.machine.load()
            prefs["recent_projects"] = [row for row in prefs["recent_projects"] if row["path"] != str(path)]
            if removed:
                prefs["project_locations"] = [item for item in prefs["project_locations"] if item != str(path)]
            self.machine.save(prefs)

    def find_project(self, project_uuid):
        prefs = self.machine.load()
        candidates = {Path(path) for path in prefs["project_locations"]}
        for candidate in sorted(candidates):
            try:
                descriptor = ProjectService._read_descriptor(candidate)
            except (OSError, ValueError, ProjectError):
                continue
            if descriptor["project_uuid"] == project_uuid:
                return candidate
        return None


class ProjectLifecycle:
    def __init__(self, catalog=None):
        self.catalog = catalog

    @staticmethod
    def _target(path):
        target = project_path(path)
        if any((disk(parent / DESCRIPTOR_NAME)).is_file() for parent in target.parents):
            raise ProjectError("请选择现有项目文件夹之外的位置。")
        return target

    @staticmethod
    def _unused(path):
        if exists_checked(path) or disk(path).is_symlink():
            raise ProjectError(f"目标位置已存在，请选择新的名称或位置：{path}")

    def create(self, destination, *, name=None, description="", template_id="public"):
        root = self._target(destination)
        with ProjectService.create(root, name=name, description=description, template_id=template_id) as data:
            data.checkpoint()
            entry = _entry(data)
        self._remember(entry)
        return entry

    def _remember(self, entry):
        if self.catalog is not None:
            try:
                self.catalog.remember(entry)
            except (OSError,ValueError,ProjectError) as exc:
                self.catalog.machine.warning=f"项目操作已完成，但最近项目未保存：{exc}"

    @staticmethod
    def _recover_source(root):
        recover_swap(root)
        work = root / WORK_DIR
        if exists_checked(work) or disk(work).is_symlink():
            # Recover while the original same-file links are still available.
            with ProjectService._open_locked(root):
                pass

    @staticmethod
    def _capture(source, target, progress):
        source = project_path(source)
        if target.is_relative_to(source):
            raise ProjectError("请选择源项目文件夹之外的位置。")
        if disk(source).is_file():
            unzip_project(source, target, progress)
            return True
        with ProjectLease(source):
            ProjectLifecycle._recover_source(source)
            copy_tree(source, target, progress)
        return False

    @staticmethod
    def _prepare(target, *, archive=False, expected_uuid=None, progress=report_nothing, approved_missing=None):
        if exists_checked(target / WORK_DIR):
            raise ProjectError("副本中有未完成的原始文件操作。请在源电脑打开项目完成恢复后重新导出。")
        with ProjectService._open_locked(target) as data:
            if expected_uuid is not None and data.context.project_uuid != expected_uuid:
                raise ProjectError("当前路径的项目身份已变化，请重新选择。")
            if approved_missing is not None and not set(ProjectLifecycle._missing_files(data)) <= set(approved_missing):
                raise ProjectError("检查后又发现缺失的光谱文件。请重新检查并确认导出。")
            issue = next(iter(data.inspect(full=True)), None)
            if issue is not None:
                raise ProjectError(f"项目完整性校验未通过：{issue.relative_path}（{issue.code}）")
            revision = data.checkpoint(require_existing_match=archive, progress=progress)
            data.refresh_verified_mtimes()
            history = data.revision_ids()
            return _entry(data), revision, history

    @staticmethod
    def _publish(stage, target, entry):
        ProjectLifecycle._unused(target)
        rename_without_replacement(stage, target)
        sync_directory(target.parent)
        return ProjectEntry(target, entry.name, entry.project_uuid)

    def import_project(self, source, destination, *, progress=report_nothing):
        target = self._target(destination)
        with ProjectLease(target), TemporaryDirectory(dir=disk(target.parent, force=True), prefix=".caipu-stage-") as directory:
            self._unused(target)
            staged = logical(directory) / "project"
            archive = self._capture(source, staged, progress)
            entry, revision, _ = self._prepare(staged, archive=archive, progress=progress)
            with ProjectService._open_locked(staged) as data:
                data.mark_synced(revision)
            from infrastructure.project.preview_cache import trim_previews
            trim_previews(staged)
            if self.catalog is None:
                return self._publish(staged, target, entry)
            with self.catalog._lock():
                match = self.catalog.find_project(entry.project_uuid)
                if match is not None:
                    raise ProjectError(f"本机已有此项目，请使用「更新项目」：{match}")
                entry = self._publish(staged, target, entry)
                self.catalog._remember_locked(entry)
                return entry

    @staticmethod
    def _export_lease(target):
        cache = (MachineSettings.default_path().parent / "Cache" if os.name == "nt"
                 else Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "CaipuAssistant-Public")
        directory = cache / "ExportLocks"
        disk(directory).mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(os.fsencode(os.path.normcase(target))).hexdigest()
        return ProjectLease(directory / key)

    @staticmethod
    def _publish_export(stage, target, entry):
        rename_without_replacement(stage, target)
        sync_directory(target.parent)
        return ProjectEntry(target, entry.name, entry.project_uuid)

    @staticmethod
    def _missing_files(data):
        root = data.context.root
        return tuple(sorted({
            relative for row in data.spectra.records.spectra()
            for relative in (row["relative_path"], row["sidecar_path"])
            if relative and not exists_checked(managed_path(root, relative))
            and (row["status"] != "user_removed" or relative == row["relative_path"])
        }))

    def export_missing_files(self, source, *, expected_uuid=None):
        root = project_path(source)
        with ProjectLease(root), ProjectService._open_locked(
            root, recover_files=False, refresh_spectra=False
        ) as data:
            if expected_uuid is not None and data.context.project_uuid != expected_uuid:
                raise ProjectError("当前路径的项目身份已变化，请重新选择。")
            return self._missing_files(data)

    def export_project(self, source, destination, *, as_zip=False, expected_uuid=None, progress=report_nothing,
                       approved_missing=None):
        target = self._target(destination)
        with self._export_lease(target), TemporaryDirectory(dir=disk(target.parent, force=True), prefix=".caipu-stage-") as directory:
            self._unused(target)
            stage = logical(directory) / "project"
            archive = self._capture(source, stage, progress)
            entry, revision, _ = self._prepare(stage, archive=archive, expected_uuid=expected_uuid,
                                                progress=progress, approved_missing=approved_missing)
            if not as_zip:
                return self._publish_export(stage, target, entry)
            packaged = logical(directory) / "project.zip"
            zip_project(stage, packaged, progress)
            with disk(packaged).open("r+b") as handle:
                os.fsync(handle.fileno())
            replay = logical(directory) / "verified"
            unzip_project(packaged, replay, progress)
            verified, verified_revision, _ = self._prepare(replay, archive=True, progress=progress)
            if (verified.project_uuid, verified_revision) != (entry.project_uuid, revision):
                raise ProjectError("导出 ZIP 重新打开时发现不一致。")
            return self._publish_export(packaged, target, entry)

    def copy_project(self, source, destination, *, config_only=False, name=None,
                     expected_uuid=None, progress=report_nothing):
        target = self._target(destination)
        with ProjectLease(target), TemporaryDirectory(dir=disk(target.parent, force=True), prefix=".caipu-stage-") as directory:
            self._unused(target)
            stage = logical(directory) / "project"
            if config_only:
                with ProjectService.open(source) as base:
                    info = base.project_info()
                    if expected_uuid is not None and info["project_uuid"] != expected_uuid:
                        raise ProjectError("当前路径的项目身份已变化，请重新选择。")
                    settings = base.settings()
                with ProjectService._create_locked(
                    stage, name=name or target.name, description=info["description"],
                    template_id=info["template_id"],
                ) as data:
                    data.save_settings(settings)
                    data._reset_for_copy(name or target.name, info["project_uuid"])
                    data.checkpoint()
                    entry = _entry(data)
            else:
                archive = self._capture(source, stage, progress)
                self._prepare(stage, archive=archive, expected_uuid=expected_uuid, progress=progress)
                with ProjectService._open_locked(stage) as data:
                    data._reset_for_copy(name or target.name, data.context.project_uuid)
                with ProjectService._open_locked(stage) as data:
                    data.checkpoint(progress=progress)
                    entry = _entry(data)
            from infrastructure.project.preview_cache import trim_previews
            trim_previews(stage)
            result = self._publish(stage, target, entry)
        self._remember(result)
        return result

    def update_project(self, local, source, *, expected_uuid, progress=report_nothing):
        root = project_path(local)
        if root == project_path(source):
            raise ProjectError("请选择来自其他位置的项目副本。")
        with TemporaryDirectory(dir=disk(root.parent, force=True), prefix=".caipu-stage-") as directory:
            stage = logical(directory) / "incoming"
            archive = self._capture(source, stage, progress)
            incoming, remote_head, ancestors = self._prepare(stage, archive=archive, progress=progress)
            with ProjectLease(root):
                self._recover_source(root)
                local_copy = logical(directory) / "local"
                local_files = copy_tree(root, local_copy, progress)
                entry, local_head, local_ancestors = self._prepare(local_copy, progress=progress)
                entry = ProjectEntry(root, entry.name, entry.project_uuid)
                if entry.project_uuid != expected_uuid:
                    raise ProjectError("当前路径的项目身份已变化，请重新选择。")
                if incoming.project_uuid != entry.project_uuid:
                    status = "different_project"
                elif remote_head == local_head:
                    status = "same"
                elif remote_head in local_ancestors:
                    status = "older"
                elif local_head not in ancestors:
                    status = "diverged"
                else:
                    with (ProjectService._open_locked(local_copy) as here,
                          ProjectService._open_locked(stage) as there):
                        nav = here.load_draft(LOCATION_WORKSPACE, "last")
                        if nav is not None:
                            there.save_draft(LOCATION_WORKSPACE, "last", nav)
                        there.mark_synced(remote_head)
                    if not same_files(root, local_files):
                        raise ProjectError("更新检查期间本机文件发生变化，请重新检查。")
                    from infrastructure.project.preview_cache import merge_previews
                    merge_previews(local_copy, stage)
                    replace_with_rollback(
                        root, stage, entry.project_uuid,
                        lambda path: self._verify_installed(path, entry.project_uuid, remote_head),
                    )
                    entry = ProjectEntry(root, incoming.name, incoming.project_uuid)
                    status = "updated"
        if status == "updated":
            self._remember(entry)
        return UpdateOutcome(status, entry, local_head, remote_head)

    @staticmethod
    def _verify_installed(path, expected_uuid, expected_revision):
        with ProjectService._open_locked(path) as data:
            if (data.open_issues or data.context.project_uuid != expected_uuid
                    or data.revision_ids()[0] != expected_revision):
                raise ProjectError("更新后的项目无法按预期打开。")

    def delete_project(self, path, *, expected_uuid):
        root = project_path(path)
        warning = None
        with ProjectLease(root) as lease:
            recover_swap(root)
            with ProjectService._open_locked(root, recover_files=False, refresh_spectra=False) as data:
                if data.context.project_uuid != expected_uuid:
                    raise ProjectError("当前路径的项目身份已变化，请重新选择。")
            try:
                _send_project_to_trash(root)
                if exists_checked(root) or disk(root).is_symlink():
                    raise OSError("项目文件夹仍在原位置。")
            except Exception as exc:
                raise ProjectError(f"无法移入 Windows 回收站：{exc}") from exc
            try:
                lease.recycle_companion(_send_project_to_trash)
            except Exception as exc:
                lock_path = companion(root, "lock")
                write_unhandled_exception(type(exc), exc, exc.__traceback__,
                                          context=f"项目已回收，未能回收项目锁：{lock_path}")
                warning = f"项目已移入回收站，但项目锁文件未能一并移入回收站。\n{lock_path}"
        if self.catalog is not None:
            self.catalog.forget(root, removed=True)
        return warning


def _send_project_to_trash(root):
    import sys

    if sys.platform != "win32":
        raise OSError("此操作需要 Windows 回收站。")
    try:
        # Require the recycle-only IFileOperation backend on Windows 10/11.
        from send2trash.win.modern import send2trash
    except ImportError as exc:
        raise OSError("缺少 Send2Trash 或 pywin32，请安装程序依赖。") from exc
    # IFileOperation parses Shell names, not filesystem transport prefixes.
    candidate = logical(root)
    if utf16_units(candidate) >= 240:
        try:
            import win32api
            short = logical(win32api.GetShortPathName(str(disk(candidate))))
            if utf16_units(short) < utf16_units(candidate) and disk(short).samefile(disk(candidate)):
                candidate = short
        except (OSError, ValueError):
            pass  # No 8.3 alias: try the ordinary Shell name, never permanent deletion.
    try:
        # The modern backend discards its per-item result. For a verified SPE
        # bundle, obtain its own Shell receipt before retiring either original.
        # Whole-project and lock recycling retain their existing backend.
        if root.parent.parent.name == WORK_DIR and root.name.startswith("SPE-"):
            from utils.windows_recycle import recycle_verified
            return recycle_verified(candidate)
        send2trash(str(candidate))
    except OSError as exc:
        raise OSError(f"Windows 回收站未确认完成（{exc}）。请检查原位置及回收站。") from exc
