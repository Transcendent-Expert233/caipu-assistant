"""Project creation, reopening, and the public data service for a project."""

from utils.windows_paths import disk, exists_checked
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from infrastructure.project.assets import ArrayStore, AssetRef, IntegrityIssue
from infrastructure.project.files import (
    DATABASE_NAME, DESCRIPTOR_NAME, PROJECT_DIRS, ProjectError, file_info,
    managed_path, require_file, sync_directory, write_json,
)
from infrastructure.project.lease import ProjectLease, project_path, recover_swap
from infrastructure.project.preferences import template_settings, validate_settings
from infrastructure.project.repository import DataRepository
from infrastructure.project.spectrum_files import recover_spectrum_files
from infrastructure.project.spectrum_repository import log
from .project_spectra import ProjectSpectra
from .project_processing import ProjectProcessing
from .project_analysis import ProjectAnalysis
from .project_catalog import ProjectCatalog
from .project_plots import ProjectPlots
from infrastructure.project.transfers import RevisionStore, report_nothing, _file_manifest

DESCRIPTOR_VERSION = 1


@dataclass(frozen=True)
class ProjectContext:
    root: Path
    project_uuid: str
    name: str
    session_id: str


from threading import RLock
_ACTIVE_LOCK = RLock()
# One window owns the OS project lease. Worker handles reference that exact identity.
_ACTIVE_PROJECTS = {}

class DataService:
    def __init__(self, context, repository):
        self.context = context
        self._repository = repository
        self._arrays = ArrayStore(context.root, context.project_uuid, repository)
        self._revisions = RevisionStore(context.root, context.project_uuid, repository)
        self.spectra = ProjectSpectra(self, repository)
        self.processing = ProjectProcessing(self, repository)
        self.analysis = ProjectAnalysis(self, repository)
        self.catalog = ProjectCatalog(self, repository)
        self.plots = ProjectPlots(self, repository)
        self.open_issues = ()
        self._lease = None

    def settings(self):
        stored = self._repository.settings()
        # 历史模板的缺项只在读取时补全；不回写原始设置或模板身份。
        if not hasattr(self, "_template_defaults"):
            self._template_defaults = template_settings(self.project_info()["template_id"])
        return {**self._template_defaults, **stored}

    def save_settings(self, changes):
        validate_settings(changes)
        self._repository.save_settings(changes)

    def save_draft(self, workspace, subject_id, draft):
        self._repository.save_draft(workspace, subject_id, draft)

    def load_draft(self, workspace, subject_id):
        return self._repository.load_draft(workspace, subject_id)

    def save_parameter_snapshot(self, category, parameters, *, schema_version=1):
        return self._repository.save_snapshot(category, parameters, schema_version)

    def load_parameter_snapshot(self, snapshot_id):
        return self._repository.load_parameter_snapshot(snapshot_id)

    def write_arrays(self, arrays, *, file_format="npz"):
        return self._arrays.write(arrays, file_format=file_format)

    def read_arrays(self, ref: AssetRef, *, verify_hash=False):
        return self._arrays.read(ref, verify_hash=verify_hash)

    def recover_array_write(self, asset_id):
        return self._arrays.recover(asset_id)

    def inspect(self, *, full=False, progress=None):
        return self._arrays.inspect(full=full, progress=progress)

    def check_files(self, progress):
        issues = list(self.spectra.refresh(full=True, progress=progress))
        manifest = _file_manifest(self.context.root, progress)
        sql = self._repository.connection
        history = self._revisions.history()
        previous = json.loads(history[0]["assets_manifest_json"]) if history else {}
        by_path = {path.casefold(): entry for path, entry in manifest.items()}
        managed = set()
        issue_paths = {issue.relative_path.casefold() for issue in issues}
        for row in sql.execute("SELECT asset_id,relative_path,file_size,sha256,availability_status FROM data_assets"):
            key = row["relative_path"].casefold()
            managed.add(key)
            if row["availability_status"] == "user_removed" or key in issue_paths:
                continue
            if by_path.get(key) != [row["file_size"], row["sha256"]]:
                issues.append(IntegrityIssue("资产内容与登记值不一致", row["relative_path"], row["asset_id"]))
                issue_paths.add(key)
        for row in sql.execute("SELECT r.relative_path, a.file_size, a.sha256 FROM removed_spectrum_files r JOIN data_assets a ON a.asset_id=r.asset_id"):
            key = row[0].casefold()
            managed.add(key)
            if by_path.get(key) != [row[1], row[2]]:
                issues.append(IntegrityIssue("回收文件内容不一致", row[0]))
        if history:
            for path in sorted(previous.keys() | manifest.keys()):
                if path.casefold() not in managed and previous.get(path) != manifest.get(path):
                    code = "普通项目文件新增" if path not in previous else "普通项目文件缺失" if path not in manifest else "普通项目文件与快照不同"
                    issues.append(IntegrityIssue(code, path))
                elif path.casefold() not in managed and (path in previous) != (path in manifest):
                    issues.append(IntegrityIssue("目录与快照不同", path))
        self.open_issues = tuple(issues)
        with self._repository.transaction() as sql:
            log(sql, "check_files", f"完整文件校验完成 · {len(issues)} 项需核查",
                level="WARNING" if issues else "INFO", category="integrity",
                details={"issue_count": len(issues), "scope": "manifest"})
        return issues

    def last_complete_check(self):
        row = self._repository.connection.execute(
            "SELECT created_at,summary FROM operation_logs WHERE action='check_files' "
            "AND json_extract(details_json,'$.scope')='manifest' ORDER BY log_id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def record_hardware_operation(self, action, summary, *, ok=True):
        with self._repository.transaction() as sql:
            log(sql, action, summary, category="hardware", level="INFO" if ok else "WARNING")

    def release_boundary(self):
        """Read-only admission check on the GUI-owned project connection."""
        from application.project_activity import _running, _structural, _lock
        from infrastructure.project.spectrum_files import pending_publications, WORK_DIR
        with _ACTIVE_LOCK, _lock:
            root = self.context.root
            if _ACTIVE_PROJECTS.get(root, (None, 0))[1] or _structural.get(root):
                raise ProjectError("项目工作线程或结构写入尚未结束。")
            db = self._repository.connection
            if db.in_transaction or _running(self) or pending_publications(root):
                raise ProjectError("采集任务、归档或项目写入尚未结束。")
            from infrastructure.project.files import managed_path
            from utils.windows_paths import exists_checked
            if (db.execute("SELECT 1 FROM spectrum_file_receipts LIMIT 1").fetchone() or
                    db.execute("SELECT 1 FROM pending_asset_writes LIMIT 1").fetchone() or
                    exists_checked(managed_path(root, WORK_DIR))):
                raise ProjectError("采集文件事务尚待收尾，请先核查项目。")

    def record_operation_error(self, action, summary, details):
        with self._repository.transaction() as sql:
            log(sql, action, summary, category="error", level="ERROR", details={"diagnostic": details})

    def project_info(self):
        return self._repository.project_info()

    def update_description(self, description):
        """Update project metadata and its audit entry in the same transaction."""
        with self._repository.transaction() as sql:
            existing = sql.execute("SELECT description FROM project_info WHERE singleton = 1").fetchone()
            if existing[0] == description:
                return False
            sql.execute("UPDATE project_info SET description = ? WHERE singleton = 1", (description,))
            log(sql, "edit_description", "更新项目简介", category="project")
        return True

    def overview(self):
        return self._repository.overview()

    def checkpoint(self, *, require_existing_match=False, incremental=False, progress=report_nothing):
        return self._revisions.seal(require_existing_match=require_existing_match, incremental=incremental, progress=progress)

    def revision_ids(self):
        return tuple(row["revision_id"] for row in self._revisions.history())

    def refresh_verified_mtimes(self):
        self._revisions.refresh_verified_mtimes()

    def mark_synced(self, revision_id):
        self._revisions.mark_synced(revision_id)

    def _reset_for_copy(self, name, source_uuid):
        new_uuid = str(uuid4())
        self._repository.set_copy_identity(new_uuid, name, source_uuid)
        write_json(self.context.root / DESCRIPTOR_NAME, {
            "format_version": DESCRIPTOR_VERSION, "database": DATABASE_NAME, "project_uuid": new_uuid,
        })
        self.context = ProjectContext(self.context.root, new_uuid, name, self.context.session_id)
        self._arrays = ArrayStore(self.context.root, new_uuid, self._repository)
        self._revisions = RevisionStore(self.context.root, new_uuid, self._repository)

    def recent_logs(self, *, limit):
        return self._repository.recent_logs(limit=limit)

    def log_categories(self):
        return self._repository.log_categories()

    def query_logs(self, **filters):
        return self._repository.query_logs(**filters)

    def unavailable_raw_count(self):
        return self._repository.count_unavailable_raw(
            issue.asset_id for issue in self.open_issues if issue.asset_id
        )

    def close(self):
        with _ACTIVE_LOCK:
            if self._lease is not None and _ACTIVE_PROJECTS.get(self.context.root,[None,0])[1]:
                raise ProjectError("待活动项目工作线程关闭连接后再关闭项目。")
            if self._lease is not None: _ACTIVE_PROJECTS.pop(self.context.root,None)
            elif getattr(self,"_active_worker",False):
                _ACTIVE_PROJECTS[self.context.root][1]-=1
                self._active_worker=False
        try:
            self._repository.close()
        finally:
            if self._lease is not None:
                self._lease.__exit__()
                self._lease = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


class ProjectService:
    @classmethod
    def create(cls, path, *, name=None, description="", template_id="public"):
        if template_id != "public":
            raise ProjectError("新建项目请使用通用模板。")
        root = project_path(path)
        lease = ProjectLease(root)
        lease.__enter__()
        try:
            recover_swap(root)
            data = cls._create_locked(root, name=name, description=description, template_id=template_id)
        except BaseException:
            lease.__exit__()
            raise
        with _ACTIVE_LOCK:
            data._lease = lease
            _ACTIVE_PROJECTS[data.context.root]=[data.context.project_uuid,0]
        return data

    @classmethod
    def _create_locked(cls, root, *, name, description, template_id):
        display_name = root.name if name is None else name.strip()
        if not display_name:
            raise ProjectError("请输入项目名称。")
        settings = template_settings(template_id)
        disk(root).mkdir()
        descriptor = {
            "format_version": DESCRIPTOR_VERSION,
            "database": DATABASE_NAME,
            "project_uuid": str(uuid4()),
        }
        created_dirs = []
        repository = None
        try:
            for directory in PROJECT_DIRS:
                target = root / directory
                disk(target).mkdir()
                created_dirs.append(target)
            repository = DataRepository(root / DATABASE_NAME, create=True)
            repository.initialize(descriptor, display_name, description, template_id, settings)
            write_json(root / DESCRIPTOR_NAME, descriptor)
            sync_directory(root.parent)
            return cls._data_service(root, repository)
        except BaseException:
            if repository is not None:
                repository.close()
            # The new directory was reserved exclusively. Only remove our own
            # known files and empty directories, leaving other content intact.
            for name in (DESCRIPTOR_NAME, DATABASE_NAME, DATABASE_NAME + "-wal",
                         DATABASE_NAME + "-shm", DATABASE_NAME + "-journal"):
                try:
                    (disk(root / name)).unlink(missing_ok=True)
                except OSError:
                    pass
            for directory in (*reversed(created_dirs), root):
                try:
                    disk(directory).rmdir()
                except OSError:
                    pass
            raise

    @classmethod
    def open(cls, path, *, lease_timeout=15, transferable=False):
        root = project_path(path)
        lease = ProjectLease(root, timeout=lease_timeout)
        lease.__enter__()
        try:
            recover_swap(root)
            data = cls._open_locked(root, transferable=transferable, recover_tasks=True)
        except BaseException:
            lease.__exit__()
            raise
        with _ACTIVE_LOCK:
            data._lease = lease
            _ACTIVE_PROJECTS[data.context.root]=[data.context.project_uuid,0]
        return data

    @classmethod
    def open_active(cls, root, *, expected_uuid=None):
        """Worker connection under the window's lease; never recover/upgrade a live project."""
        root=project_path(root)
        with _ACTIVE_LOCK:
            owner=_ACTIVE_PROJECTS.get(root)
            if not owner or (expected_uuid is not None and owner[0]!=expected_uuid):
                raise ProjectError("活动项目已关闭或切换，请从当前项目重新选择输入。")
            handle=cls._open_locked(root, active=True, expected_uuid=owner[0],
                                    recover_files=False,refresh_spectra=False)
            handle._active_worker=True
            owner[1]+=1
            return handle

    @classmethod
    def _open_locked(cls, root, *, transferable=False, recover_tasks=False, recover_files=True, refresh_spectra=True, active=False, expected_uuid=None):
        if not stat.S_ISDIR(file_info(root).st_mode):
            raise ProjectError(f"请选择项目文件夹：{root}")
        descriptor = cls._read_descriptor(root)
        for directory in PROJECT_DIRS:
            path = managed_path(root, directory)
            if not stat.S_ISDIR(file_info(path).st_mode):
                raise ProjectError(f"项目缺少必要的目录：{directory}")
        database = require_file(managed_path(root, DATABASE_NAME))
        # SQLite will open these itself. Reject redirected sidecars.
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = managed_path(root, DATABASE_NAME + suffix)
            if exists_checked(sidecar):
                require_file(sidecar)
        repository = DataRepository(database, transferable=transferable)
        try:
            if active:
                from infrastructure.project.schema import SCHEMA_VERSION, read_version
                if (read_version(repository.connection) != SCHEMA_VERSION or
                    repository.project_info()["project_uuid"] != descriptor["project_uuid"] or
                    (expected_uuid is not None and expected_uuid != descriptor["project_uuid"]) or
                    repository.connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal"):
                    raise ProjectError("活动项目的版本、身份或数据库模式已变化，请关闭后重新打开。")
            else:
                repository.check_and_upgrade(descriptor["project_uuid"])
            data = cls._data_service(root, repository)
            if recover_files:
                recover_spectrum_files(root, repository)
            if recover_tasks:
                from .project_metadata_upgrade import recheck_frame_combination

                recheck_frame_combination(data.spectra.records)
                data.spectra.records.interrupted_tasks()
                data.processing.recover_interrupted()
            if refresh_spectra:
                data.spectra.refresh()
            return data
        except BaseException:
            repository.close()
            raise

    @staticmethod
    def _read_descriptor(root):
        path = require_file(managed_path(root, DESCRIPTOR_NAME))
        payload = json.loads(disk(path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or type(payload.get("format_version")) is not int:
            raise ProjectError("项目描述文件格式无效。")
        if payload["format_version"] != DESCRIPTOR_VERSION or payload.get("database") != DATABASE_NAME:
            raise ProjectError("项目描述文件的版本或数据库位置不受支持。")
        value = payload.get("project_uuid")
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        except ValueError as exc:
            raise ProjectError("项目描述文件的 UUID 无效。") from exc
        return payload

    @staticmethod
    def _data_service(root, repository):
        info = repository.project_info()
        context = ProjectContext(root, info["project_uuid"], info["name"], str(uuid4()))
        return DataService(context, repository)
