"""Journaled publication and reversible retirement of immutable project files."""

from utils.windows_paths import children, disk, exists_checked
import json
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID, uuid4

from .files import ProjectError, file_info, managed_path, require_file, sha256_file, sync_directory, write_json

WORK_DIR = ".caipu-file-work"
REMOVED_DIR = ".caipu-removed"
WORKBOOK_DIR = "交换数据"


@dataclass(frozen=True)
class FileEntry:
    staged: str
    relative: str
    size: int
    sha256: str
    modified_ns: int
    retire: str = ""


def _same_file(left, right):
    try:
        return disk(left).samefile(disk(right))
    except FileNotFoundError:
        return False


def _remove_alias(stage, target, digest):
    if _same_file(stage, target):
        if sha256_file(target) != digest:
            raise ProjectError(f"暂存操作中的文件已变化，请核查：{target}")
        disk(target).unlink()
        sync_directory(target.parent)


def _tidy(work):
    journal = work / "operation.json"
    # Remove the journal last. A commit receipt survives a process interruption
    # until all files in this operation have been finalized.
    for item in children(work):
        if item != journal:
            file_info(item)  # Do not follow an unexpected reparse point during recovery.
            if disk(item).is_dir() and not disk(item).is_symlink():
                shutil.rmtree(disk(item, force=True))
            else:
                disk(item).unlink()
    disk(journal).unlink(missing_ok=True)
    disk(work).rmdir()
    sync_directory(work.parent)


def _finish(root, repository, work, entries):
    receipt = repository.connection.execute(
        "SELECT 1 FROM spectrum_file_receipts WHERE operation_id=?", (work.name,)
    ).fetchone()
    for entry in entries:
        stage = managed_path(work, entry.staged)
        if not entry.relative:
            if receipt is not None:
                _remove_alias(stage, managed_path(root, entry.retire), entry.sha256)
            continue
        if receipt is not None:
            destination = managed_path(root, entry.relative)
            # After commit, the published alias is the durable witness even if
            # cleanup already removed individual staged links.
            require_file(destination)
            if exists_checked(stage):
                if not _same_file(stage, destination):
                    raise ProjectError(f"发布文件身份已变化，保留暂存及事务日志，请核查：{entry.relative}")
            elif sha256_file(destination) != entry.sha256:
                raise ProjectError(f"恢复时目标内容已变化，请核查：{entry.relative}")
            if entry.retire:
                _remove_alias(destination, managed_path(root, entry.retire), entry.sha256)
        else:
            _remove_alias(stage, managed_path(root, entry.relative), entry.sha256)
    _tidy(work)
    if receipt is not None:
        with repository.transaction() as sql:
            sql.execute("DELETE FROM spectrum_file_receipts WHERE operation_id=?", (work.name,))


from threading import RLock
from collections import Counter

# Parent directory lifetime and startup recovery are synchronized, not the copies
# or long computations. The on-disk project lease excludes other processes.
_WORK_LOCK = RLock()
_LIVE = Counter()
_FINALIZING = {}

def pending_publications(root):
    with _WORK_LOCK: return frozenset(_FINALIZING.get(Path(root),()))

from contextlib import contextmanager
@contextmanager
def capture_publication(root, relative):
    key=Path(root);name=relative.casefold()
    with _WORK_LOCK: _FINALIZING.setdefault(key,set()).add(name)
    keep=False
    try:
        yield
    except CommittedCleanupPending:
        # Receipt and journal remain authoritative until genuine startup recovery.
        keep=True
        raise
    finally:
        if not keep:
            with _WORK_LOCK:
                names=_FINALIZING.get(key,set());names.discard(name)
                if not names:_FINALIZING.pop(key,None)


def recover_spectrum_files(root, repository):
    with _WORK_LOCK:
        if _LIVE.get(Path(root).resolve()):
            raise ProjectError("项目有活动文件事务，不能执行恢复。")
        _recover_abandoned(root, repository)
        _FINALIZING.pop(Path(root),None)

def _recover_abandoned(root, repository):
    directory = managed_path(root, WORK_DIR)
    if not exists_checked(directory):
        # A failure between retiring the last UUID directory and receipt cleanup.
        if repository.connection.execute("SELECT 1 FROM spectrum_file_receipts LIMIT 1").fetchone():
            with repository.transaction() as sql:sql.execute("DELETE FROM spectrum_file_receipts")
        return
    for work in children(directory):
        file_info(work)
        if not disk(work).is_dir():
            raise ProjectError(f"待恢复文件目录含有未知项目：{work}")
        try:
            if str(UUID(work.name)) != work.name:
                raise ValueError
        except ValueError as exc:
            raise ProjectError(f"待恢复文件目录含有未知项目：{work}") from exc
        journal = managed_path(work, "operation.json")
        if exists_checked(journal):
            payload = json.loads(disk(require_file(journal)).read_text(encoding="utf-8"))
            _finish(root, repository, work, [FileEntry(**entry) for entry in payload])
        else:
            # Without a durable journal, publication has not started or cleanup
            # has already finished. The UUID directory is reserved for this store.
            _tidy(work)
    with repository.transaction() as sql:
        sql.execute("DELETE FROM spectrum_file_receipts")
    disk(directory).rmdir()
    sync_directory(root)


class CommittedCleanupPending(ProjectError):
    """Database commit succeeded. Keep the receipt/journal and stop, do not retry as a fresh import."""
    def __init__(self, result, error):
        super().__init__(f"数据库已提交，文件收尾尚未确认。请关闭并重新打开项目以恢复，再核查状态：{error}")
        self.result = result


class SpectrumFileBatch:
    def __init__(self, root, repository):
        self.root = root
        self.repository = repository
        self.entries = []
        self._committed = False
        self._result = None
        self.phase = "创建同卷暂存区"

    def __enter__(self):
        with _WORK_LOCK:
            self._key=Path(self.root).resolve()
            result=self._create()
            _LIVE[self._key]+=1
            return result

    def _create(self):
        directory = managed_path(self.root, WORK_DIR)
        disk(directory).mkdir(exist_ok=True)
        self.work = directory / str(uuid4())
        disk(self.work).mkdir()
        sync_directory(self.root)
        sync_directory(directory)
        return self

    def __exit__(self, exc_type, exc, traceback):
        with _WORK_LOCK:
            try:
                self._close_work()
            except Exception as close_error:
                # __exit__ runs after commit() returns and can itself fail on the
                # final rmdir/fsync. Never reclassify a durable attempt as failed.
                if self._committed:
                    detail = f"{exc}；清理暂存目录：{close_error}" if exc is not None else close_error
                    raise CommittedCleanupPending(self._result, detail) from close_error
                raise
            finally:
                _LIVE[self._key]-=1
                if not _LIVE[self._key]: del _LIVE[self._key]

    def _close_work(self):
        if disk(self.work).is_dir() and not exists_checked(self.work / "operation.json"):
            _tidy(self.work)
        if disk(self.work.parent).is_dir() and not any(children(self.work.parent)):
            disk(self.work.parent).rmdir()
            sync_directory(self.root)

    def add(self, source, relative, *, retire="", format_suffix=""):
        self.phase = "检查源及目标"
        source = require_file(Path(source))
        target = managed_path(self.root, relative)
        if exists_checked(target):
            raise ProjectError(f"目标文件已经存在：{relative}")
        # The journal keeps the real destination and recovery identity. Using
        # the original basename here can exceed Windows' path limit even when
        # the source and the final project path are both usable.
        stage = self.work / str(len(self.entries))
        if format_suffix:
            if format_suffix.casefold() not in {".xls", ".xlsx", ".xlsm"}:
                raise ProjectError("不支持的暂存格式。")
            stage = stage.with_suffix(format_suffix)
        self.phase = "暂存文件（复制或保留硬链接）"
        before = disk(source).stat()
        if retire:
            os.link(disk(source), disk(stage))
        else:
            with disk(source).open("rb") as original, disk(stage).open("xb") as copied:
                shutil.copyfileobj(original, copied, 1024 * 1024)
                copied.flush()
                os.fsync(copied.fileno())
            os.utime(disk(stage), ns=(before.st_atime_ns, before.st_mtime_ns))
        self.phase = "校验暂存文件"
        digest = sha256_file(stage)
        after = disk(source).stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ProjectError(f"复制期间源文件发生改变：{source.name}")
        sync_directory(stage.parent)
        entry = FileEntry(stage.relative_to(self.work).as_posix(), relative, after.st_size,
                          digest, disk(stage).stat().st_mtime_ns, retire)
        self.entries.append(entry)
        return stage, entry

    def retire_after_recycle(self, source, relative):
        """Hold the original inode until the system recycle and database commit succeed."""
        stage = self.work / str(len(self.entries))
        os.link(disk(require_file(source)), disk(stage))
        sync_directory(self.work)
        info = disk(stage).stat()
        entry = FileEntry(stage.name, "", info.st_size, sha256_file(stage), info.st_mtime_ns, relative)
        self.entries.append(entry)
        return stage, entry

    def add_generated(self, relative, write):
        target = managed_path(self.root, relative)
        if exists_checked(target):
            raise ProjectError(f"目标文件已经存在：{relative}")
        stage = self.work / str(len(self.entries))
        with disk(stage).open("xb") as handle:
            write(handle)
            handle.flush()
            os.fsync(handle.fileno())
        info = disk(stage).stat()
        entry = FileEntry(stage.name, relative, info.st_size,
                          sha256_file(stage), info.st_mtime_ns)
        self.entries.append(entry)
        return stage, entry

    def commit(self, update):
        if not self.entries:
            with self.repository.transaction() as sql:
                self._result = update(sql)
            self._committed = True
            return self._result
        self.phase = "写入事务日志"
        write_json(self.work / "operation.json", [asdict(entry) for entry in self.entries])
        self.phase = "原子发布目标文件"
        try:
            for entry in self.entries:
                if not entry.relative:
                    continue
                target = managed_path(self.root, entry.relative)
                disk(target.parent).mkdir(parents=True, exist_ok=True)
                # The hard link is an atomic no-overwrite publication. It also
                # lets recovery identify our own files without guessing by name.
                os.link(disk(managed_path(self.work, entry.staged)), disk(target))
                sync_directory(target.parent)
                sync_directory(target.parent.parent)
            self.phase = "提交数据库登记"
            with self.repository.transaction() as sql:
                result = update(sql)
                sql.execute("INSERT INTO spectrum_file_receipts VALUES (?)", (self.work.name,))
            self._result = result
            self._committed = True
            return result
        finally:
            try:
                _finish(self.root, self.repository, self.work, self.entries)
            except Exception as exc:
                # Filesystem, SQLite writer timeout, or another finalization
                # exception after COMMIT all require identical recovery semantics.
                if self._committed:
                    raise CommittedCleanupPending(self._result, exc) from exc
                raise
