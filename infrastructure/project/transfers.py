"""Verified portable project trees and deterministic fast-forward history."""

from utils.windows_paths import children, disk, resolved
import hashlib
import json
import os
import shutil
import stat
import time
from collections import OrderedDict
from threading import RLock
from collections.abc import Callable
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .files import (
    DATABASE_NAME, DESCRIPTOR_NAME, ProjectError, canonical_json, file_info,
    managed_path, require_file, sha256_file, sha256_stream, sync_directory,
)
from .repository import utc_now

SQLITE_EPHEMERAL = {DATABASE_NAME + "-shm"}
SQLITE_FILES = SQLITE_EPHEMERAL | {DATABASE_NAME, DATABASE_NAME + "-wal", DATABASE_NAME + "-journal"}
STAGE7_TABLES = {"plot_specs", "plot_templates", "browser_filters"}
STAGE6_TABLES = {"professional_results", "professional_inputs"}
HISTORY_TABLES = {"project_revisions", "project_head", "spectrum_file_receipts"}
STAGE3_TABLES = {"spectrum_import_details", "spectrum_metadata", "metadata_conflicts",
                 "acquisition_number_slots", "removed_spectrum_files", "legacy_workbooks"}
LOCATION_WORKSPACE = "project_navigation"


STAGE4_TABLES = {"acquisition_attempts"}
STAGE5_TABLES = {"processing_branch_sources", "processing_run_sources", "processing_items",
                 "processing_result_details"}


def report_nothing(message):
    pass


def project_entries(root, *, skip):
    """List directories and regular files, rejecting Windows path aliases and links."""
    seen = set()
    stack = [root]
    while stack:
        directory = stack.pop()
        for item in sorted(children(directory), key=lambda p: p.name):
            relative = item.relative_to(root).as_posix()
            if relative in skip:
                continue
            info = file_info(item)
            managed_path(root, relative)
            key = relative.casefold()
            if key in seen:
                raise ProjectError(f"项目含有大小写冲突路径：{relative}")
            seen.add(key)
            is_dir = stat.S_ISDIR(info.st_mode)
            if not (is_dir or stat.S_ISREG(info.st_mode)):
                raise ProjectError(f"项目含有不支持的文件类型：{relative}")
            yield relative, item, is_dir
            if is_dir:
                stack.append(item)


def _flush_directories(root, directories):
    for directory in reversed(directories):
        sync_directory(directory)
    sync_directory(root)
    sync_directory(root.parent)


def copy_tree(source, target, progress=report_nothing):
    fingerprints = {}
    directories = []
    if not stat.S_ISDIR(file_info(source).st_mode):
        raise ProjectError(f"请选择项目文件夹：{source}")
    disk(target).mkdir()
    for relative, item, is_dir in project_entries(source, skip=SQLITE_EPHEMERAL):
        destination = target / relative
        if is_dir:
            disk(destination).mkdir()
            directories.append(destination)
            fingerprints[relative] = None
        else:
            progress(f"复制 {relative}")
            before = disk(item).stat()
            with disk(item).open("rb") as source_file, disk(destination).open("xb") as target_file:
                shutil.copyfileobj(source_file, target_file, 1024 * 1024)
                target_file.flush()
                os.fsync(target_file.fileno())
            os.utime(disk(destination), ns=(before.st_atime_ns, before.st_mtime_ns))
            after = disk(item).stat()
            fingerprints[relative] = (after.st_size, after.st_mtime_ns)
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ProjectError(f"复制时文件被其他程序修改：{relative}")
    _flush_directories(target, directories)
    return fingerprints


def same_files(root, expected):
    current = {}
    for relative, item, is_dir in project_entries(root, skip=SQLITE_EPHEMERAL):
        info = disk(item).stat()
        current[relative] = None if is_dir else (info.st_size, info.st_mtime_ns)
    return current == expected


def unzip_project(archive, target, progress=report_nothing):
    """Extract a direct or single-root portable project without following ZIP links."""
    disk(target).mkdir()
    with ZipFile(disk(require_file(archive))) as package:
        members = package.infolist()
        if not members:
            raise ProjectError("项目 ZIP 为空。")
        checked = []
        seen = set()
        parents = {}
        for item in members:
            relative = item.filename.removesuffix("/")
            managed_path(target, relative)
            if relative.casefold() in seen:
                raise ProjectError(f"项目 ZIP 含有重复路径：{relative}")
            seen.add(relative.casefold())
            path = Path(relative)
            for prefix in (path, *path.parents):
                key = prefix.as_posix().casefold()
                if parents.setdefault(key, prefix) != prefix or parents[key].as_posix() != prefix.as_posix():
                    raise ProjectError(f"项目 ZIP 含有大小写冲突路径：{relative}")
            mode = stat.S_IFMT(item.external_attr >> 16)
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ProjectError(f"项目 ZIP 含有不支持的文件类型：{relative}")
            checked.append((item, relative))
        if DESCRIPTOR_NAME in {name for _, name in checked}:
            prefix = ""
        else:
            roots = {name.split("/", 1)[0] for _, name in checked}
            if len(roots) != 1:
                raise ProjectError("项目 ZIP 需要包含一个完整的项目。")
            prefix = roots.pop() + "/"
        for item, relative in checked:
            if prefix and relative + "/" == prefix and item.is_dir():
                continue
            if prefix and not relative.startswith(prefix):
                raise ProjectError("项目 ZIP 顶层目录有冲突。")
            path = managed_path(target, relative.removeprefix(prefix))
            if item.is_dir():
                disk(path).mkdir(parents=True, exist_ok=True)
            else:
                progress(f"解压 {relative}")
                disk(path.parent).mkdir(parents=True, exist_ok=True)
                with package.open(item) as handle, disk(path).open("xb") as dest:
                    shutil.copyfileobj(handle, dest, 1024 * 1024)
                    dest.flush()
                    os.fsync(dest.fileno())
    directories = [path for _, path, is_dir in project_entries(target, skip=set()) if is_dir]
    _flush_directories(target, directories)


def zip_project(root, destination, progress=report_nothing):
    with ZipFile(disk(destination), "x", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for relative, item, is_dir in project_entries(root, skip=SQLITE_FILES - {DATABASE_NAME}):
            if not is_dir:
                progress(f"压缩 {relative}")
            archive.write(disk(item), relative)


def _sha_json(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _identifier(project_uuid, parent, state_hash):
    return _sha_json([project_uuid, parent, state_hash])


def _sql_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def _logical_database_hash(sql):
    digest = hashlib.sha256()
    rows = sql.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    for (table,) in rows:
        if table in HISTORY_TABLES:
            continue
        escaped = _sql_identifier(table)
        # Preserve Stage 2 revision hashes on migration until Stage 3 data exists.
        if table in STAGE3_TABLES | STAGE4_TABLES | STAGE5_TABLES | STAGE6_TABLES | STAGE7_TABLES | {"workbook_experiments", "workbook_additional_experiments","catalog_recycle"} and not sql.execute(f"SELECT 1 FROM {escaped} LIMIT 1").fetchone():
            continue
        columns = sql.execute(f"PRAGMA table_info({escaped})").fetchall()
        keys = [_sql_identifier(row["name"]) for row in
                sorted((row for row in columns if row["pk"]), key=lambda row: row["pk"])]
        # Every project table has a stable primary key.
        fields = [row["name"] for row in columns
                  if table != "data_assets" or row["name"] not in {"modified_ns", "last_verified_at"}]
        digest.update((canonical_json([table, fields]) + "\n").encode("utf-8"))
        projection = ", ".join(map(_sql_identifier, fields))
        query = f"SELECT {projection} FROM {escaped}"
        params = ()
        if table == "workspace_drafts":
            query += " WHERE workspace <> ?"
            params = (LOCATION_WORKSPACE,)
        query += " ORDER BY " + ", ".join(keys)
        for row in sql.execute(query, params):
            digest.update((canonical_json(list(row)) + "\n").encode("utf-8"))
    return digest.hexdigest()


# Content verified in this process only. No portable or persisted cache is trusted.
_MANIFEST_CACHE = OrderedDict()
_CACHE_LOCK = RLock()
_MANIFEST_SKIP = SQLITE_FILES | {DESCRIPTOR_NAME, ".caipu_internal"}


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_ctime_ns)


def _cache_supported(root):
    if os.name != "nt":
        return False  # No platform-specific reliability audit outside Windows.
    import ctypes
    kernel = ctypes.windll.kernel32
    mount = ctypes.create_unicode_buffer(261)
    filesystem = ctypes.create_unicode_buffer(32)
    if not kernel.GetVolumePathNameW(str(root), mount, len(mount)):
        return False
    if kernel.GetDriveTypeW(mount.value) != 3:
        return False
    if not kernel.GetVolumeInformationW(mount.value, None, 0, None, None, None, filesystem, len(filesystem)):
        return False
    return filesystem.value.upper() in {"NTFS", "REFS"}


def _file_stamp(handle):
    """Use file identity and Windows change time, not just content mtime."""
    info = os.fstat(handle.fileno())
    change = info.st_ctime_ns
    reliable = bool(info.st_ino)
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        class BasicInfo(ctypes.Structure):
            _fields_ = [("creation", ctypes.c_int64), ("access", ctypes.c_int64),
                        ("write", ctypes.c_int64), ("change", ctypes.c_int64),
                        ("attributes", wintypes.DWORD)]

        data = BasicInfo()
        api = ctypes.windll.kernel32.GetFileInformationByHandleEx
        api.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        api.restype = wintypes.BOOL
        if api(msvcrt.get_osfhandle(handle.fileno()), 0, ctypes.byref(data), ctypes.sizeof(data)):
            change = data.change
            reliable = reliable and bool(change)
        else:
            reliable = False
    return (_identity(info), info.st_size, info.st_mtime_ns, change), reliable


class ManifestScan:
    """Read a stable project manifest with optional process-local verified digests."""

    def __init__(self, root, progress, previous=None):
        self.root = root
        self.progress = progress
        self.previous = previous or {}
        self.incremental = previous is not None
        self.verified = {}
        self.stamps = {}
        self.manifest = {}
        self.stats = {"hashed_files": 0, "hashed_bytes": 0, "cache_hits": 0, "scan_seconds": 0.0}
        started = time.perf_counter()
        for relative, path, is_dir in project_entries(root, skip=_MANIFEST_SKIP):
            if is_dir:
                self.manifest[relative] = None
                self.stamps[relative] = ("directory", _identity(file_info(path)))
                continue
            with disk(path).open("rb") as handle:
                stamp, reliable = _file_stamp(handle)
                path_info = file_info(path)
                if _identity(path_info) != stamp[0] or path_info.st_size != stamp[1] or path_info.st_mtime_ns != stamp[2]:
                    raise ProjectError(f"校验时文件被替换：{relative}")
                cached = self.previous.get(relative)
                valid_cache = (isinstance(cached, tuple) and len(cached) == 2 and cached[0] == stamp
                               and isinstance(cached[1], str) and len(cached[1]) == 64
                               and all(char in "0123456789abcdef" for char in cached[1]))
                if reliable and valid_cache:
                    digest = cached[1]
                    self.stats["cache_hits"] += 1
                else:
                    if self.stats["hashed_files"] % 32 == 0:
                        action = "校验新增与变更文件" if self.incremental else "完整内容校验"
                        progress(f"{action} · {relative}")
                    digest = sha256_stream(handle)
                    self.stats["hashed_files"] += 1
                    self.stats["hashed_bytes"] += stamp[1]
                after, _ = _file_stamp(handle)
                if after != stamp:
                    raise ProjectError(f"校验时文件被其他程序修改：{relative}")
                self.stamps[relative] = ("file", stamp)
                self.manifest[relative] = [stamp[1], digest]
                if reliable:
                    self.verified[relative] = (stamp, digest)
        self.stats["scan_seconds"] = time.perf_counter() - started

    def confirm_stable(self):
        started = time.perf_counter()
        observed = {}
        for relative, path, is_dir in project_entries(self.root, skip=_MANIFEST_SKIP):
            if is_dir:
                observed[relative] = ("directory", _identity(file_info(path)))
            else:
                with disk(path).open("rb") as handle:
                    stamp, _ = _file_stamp(handle)
                    observed[relative] = ("file", stamp)
                info = file_info(path)
                if _identity(info) != stamp[0] or info.st_size != stamp[1] or info.st_mtime_ns != stamp[2]:
                    raise ProjectError(f"封存前文件被替换：{relative}")
        if observed != self.stamps:
            raise ProjectError("校验期间项目文件或目录发生变化，请停止外部写入后重试。")
        self.stats["scan_seconds"] += time.perf_counter() - started


def _file_manifest(root, progress):
    scan = ManifestScan(root, progress)
    scan.confirm_stable()
    return scan.manifest


class RevisionStore:
    def __init__(self, root, project_uuid, repository):
        self.root = root
        self.project_uuid = project_uuid
        self.repository = repository
        self.last_manifest_stats = None
        self._verified_for_mtimes = {}

    def history(self):
        sql = self.repository.connection
        head = sql.execute("SELECT * FROM project_head WHERE singleton = 1").fetchone()
        if head is None:
            if sql.execute("SELECT 1 FROM project_revisions LIMIT 1").fetchone():
                raise ProjectError("项目修订缺少当前版本。")
            return []
        result = []
        current = head["revision_id"]
        while current is not None:
            row = sql.execute("SELECT * FROM project_revisions WHERE revision_id = ?", (current,)).fetchone()
            if (
                row is None
                or _identifier(self.project_uuid, row["parent_id"], row["state_hash"]) != current
                or (result and row["ordinal"] != result[-1]["ordinal"] - 1)
                or row["ordinal"] == 1 and row["parent_id"] is not None
                or row["ordinal"] != 1 and row["parent_id"] is None
            ):
                raise ProjectError("项目修订历史不完整或父版本校验失败。")
            result.append(row)
            current = row["parent_id"]
        if head["last_sync_revision_id"] and head["last_sync_revision_id"] not in {r["revision_id"] for r in result}:
            raise ProjectError("项目上次同步版本与当前修订历史不一致。")
        return result

    def seal(self, *, require_existing_match=False, incremental=False, progress=report_nothing):
        started = time.perf_counter()
        self.last_manifest_stats = None
        self._verified_for_mtimes = {}
        cache_key = (self.project_uuid, os.path.normcase(str(resolved(self.root))), _identity(file_info(self.root)))
        incremental = incremental and not require_existing_match and _cache_supported(self.root)
        with _CACHE_LOCK:
            entry = _MANIFEST_CACHE.get(cache_key)
            previous_cache = dict(entry) if incremental and isinstance(entry, dict) else {}
            # A failed seal must not leave stale trusted entries.
            _MANIFEST_CACHE.pop(cache_key, None)
        scan = ManifestScan(self.root, progress, previous_cache if incremental else None)
        manifest = scan.manifest
        # Managed paths are case-insensitive on Windows. project_entries already
        # rejects case collisions. Preserve actual spelling in the signed manifest.
        assets_by_path = {path.casefold(): details for path, details in manifest.items()}
        with self.repository.transaction() as sql:
            for row in sql.execute(
                "SELECT relative_path, file_size, sha256, availability_status FROM data_assets "
                "WHERE availability_status <> 'user_removed'"
            ):
                key = row["relative_path"].casefold()
                if row["availability_status"] in {"missing", "pending_removal"} and key not in assets_by_path:
                    continue
                if assets_by_path.get(key) != [row["file_size"], row["sha256"]]:
                    raise ProjectError(f"项目文件与资产索引不一致：{row['relative_path']}")
            for row in sql.execute(
                """SELECT r.relative_path, a.file_size, a.sha256
                   FROM removed_spectrum_files r JOIN data_assets a ON a.asset_id=r.asset_id"""
            ):
                if assets_by_path.get(row["relative_path"].casefold()) != [row["file_size"], row["sha256"]]:
                    raise ProjectError(f"项目回收文件与资产索引不一致：{row['relative_path']}")
            history = self.history()
            state_hash = _sha_json([_logical_database_hash(sql), manifest])
            previous = history[0] if history else None
            scan.confirm_stable()
            if previous and previous["state_hash"] == state_hash:
                if json.loads(previous["assets_manifest_json"]) != manifest:
                    raise ProjectError("项目文件清单与快照不一致。")
                revision = previous["revision_id"]
            elif previous and require_existing_match:
                raise ProjectError("ZIP 内的项目内容与保存快照不同。请从原项目重新导出。")
            else:
                parent = previous["revision_id"] if previous else None
                revision = _identifier(self.project_uuid, parent, state_hash)
                ordinal = previous["ordinal"] + 1 if previous else 1
                sql.execute("INSERT INTO project_revisions VALUES (?, ?, ?, ?, ?, ?)",
                            (revision, parent, ordinal, state_hash, canonical_json(manifest), utc_now()))
                sql.execute(
                    """INSERT INTO project_head(singleton, revision_id) VALUES (1, ?)
                       ON CONFLICT(singleton) DO UPDATE SET revision_id = excluded.revision_id""",
                    (revision,),
                )
        with _CACHE_LOCK:
            _MANIFEST_CACHE[cache_key] = scan.verified
            _MANIFEST_CACHE.move_to_end(cache_key)
            while len(_MANIFEST_CACHE) > 8:
                _MANIFEST_CACHE.popitem(last=False)
        self.last_manifest_stats = {**scan.stats, "cache_eligible": bool(incremental),
                                    "cache_candidates": len(previous_cache), "cache_published": len(scan.verified),
                                    "cache_context": _sha_json(cache_key)[:16],
                                    "total_seconds": time.perf_counter() - started}
        if not incremental:
            self._verified_for_mtimes = {path.casefold(): value for path, value in scan.verified.items()}
        return revision

    def refresh_verified_mtimes(self):
        with self.repository.transaction() as sql:
            rows = sql.execute(
                 "SELECT asset_id, relative_path, modified_ns, file_size, sha256 FROM data_assets "
                "WHERE availability_status NOT IN ('user_removed','missing','pending_removal')"
            ).fetchall()
            for row in rows:
                path = require_file(managed_path(self.root, row["relative_path"]))
                with disk(path).open("rb") as handle:
                    stamp, reliable = _file_stamp(handle)
                    verified = self._verified_for_mtimes.get(row["relative_path"].casefold())
                    digest = verified[1] if reliable and verified and verified[0] == stamp else sha256_stream(handle)
                    after, _ = _file_stamp(handle)
                    if stamp != after or stamp[1] != row["file_size"] or digest != row["sha256"]:
                        raise ProjectError(f"刷新校验时间时项目文件不一致：{row['relative_path']}")
                info = file_info(path)
                if _identity(info) != stamp[0] or info.st_size != stamp[1] or info.st_mtime_ns != stamp[2]:
                    raise ProjectError(f"刷新校验时间时文件被替换：{row['relative_path']}")
                modified = stamp[2]
                if modified != row["modified_ns"]:
                    sql.execute("UPDATE data_assets SET modified_ns = ?, last_verified_at = ? WHERE asset_id = ?",
                                (modified, utc_now(), row["asset_id"]))

    def mark_synced(self, revision_id):
        with self.repository.transaction() as sql:
            sql.execute("UPDATE project_head SET last_sync_revision_id = ? WHERE singleton = 1",
                        (revision_id,))



def replace_with_rollback(root, incoming, project_uuid, validate: Callable):
    """Install a verified tree. Until the commit marker, restart restores the old tree."""
    from .files import write_json
    from .lease import companion, recover_swap

    work = companion(root, "update")
    disk(work).mkdir()
    journal = work / "journal.json"
    old, new = work / "previous", work / "incoming"
    state = {"target": root.name, "project_uuid": project_uuid, "committed": False,
             "staging": incoming.parent.name}
    try:
        write_json(journal, state)
        os.rename(disk(incoming), disk(new))
        sync_directory(incoming.parent)
        sync_directory(work)
        os.rename(disk(root), disk(old))
        sync_directory(root.parent)
        sync_directory(work)
        os.rename(disk(new), disk(root))
        sync_directory(root.parent)
        sync_directory(work)
        validate(root)
        write_json(journal, {**state, "committed": True})
    finally:
        if disk(journal).is_file():
            recover_swap(root)
        elif disk(work).is_dir() and not any(children(work)):
            disk(work).rmdir()
