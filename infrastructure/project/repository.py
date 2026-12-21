"""SQLite connection, transactions, and persisted configuration records."""

from utils.windows_paths import sqlite_uri, utf16_units
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from .files import ProjectError, canonical_json
from .schema import APPLICATION_ID, SCHEMA_VERSION, migrate, read_version


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class DataRepository:
    def __init__(self, path, *, create=False, transferable=False):
        mode = "rwc" if create else "rw"
        try:
            connection = sqlite3.connect(f"{sqlite_uri(path)}mode={mode}", uri=True,
                                         timeout=15, isolation_level=None,
                                         check_same_thread=not transferable)
        except sqlite3.OperationalError as exc:
            if utf16_units(path) >= 224:
                raise ProjectError(f"SQLite 无法打开此项目数据库（{exc}）。请检查权限、卷及路径；"
                                   "如当前 SQLite 不支持深目录，请将整个关闭的项目复制到较浅目录后重试。") from exc
            raise
        self.connection = connection
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
        except BaseException:
            connection.close()
            raise

    def enable_wal(self):
        mode = self.connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if mode != "wal":
            raise ProjectError("当前存储位置无法启用 SQLite WAL。")

    @contextmanager
    def transaction(self, *, write=True):
        self.connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield self.connection
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def initialize(self, descriptor, name, description, template_id, settings):
        self.enable_wal()
        with self.transaction() as sql:
            sql.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            migrate(sql, 0)
            sql.execute(
                """INSERT INTO project_info
                   (singleton, project_uuid, name, description, template_id, created_at)
                   VALUES (1, ?, ?, ?, ?, ?)""",
                (descriptor["project_uuid"], name, description, template_id, utc_now()),
            )
            self._write_settings(sql, settings)
            sql.execute(
                """INSERT INTO operation_logs(created_at, level, category, action, summary)
                   VALUES (?, 'INFO', 'project', 'create', ?)""", (utc_now(), "创建项目"),
            )

    def check_and_upgrade(self, expected_uuid):
        self.check_identity(expected_uuid)
        self.enable_wal()
        if read_version(self.connection) < SCHEMA_VERSION:
            with self.transaction() as sql:
                migrate(sql, read_version(sql))

    def check_identity(self, expected_uuid):
        read_version(self.connection)
        if [row[0] for row in self.connection.execute("PRAGMA quick_check")] != ["ok"]:
            raise ProjectError("SQLite 快速检查失败。")
        if self.connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ProjectError("数据库含有无效引用。")
        if self.project_info()["project_uuid"] != expected_uuid:
            raise ProjectError("project.json 与 project.db 的项目 UUID 不一致。")

    def project_info(self):
        row = self.connection.execute("SELECT * FROM project_info WHERE singleton = 1").fetchone()
        if row is None:
            raise ProjectError("数据库缺少项目身份记录。")
        return dict(row)

    def settings(self):
        return {row[0]: json.loads(row[1]) for row in self.connection.execute(
            "SELECT setting_key, value_json FROM project_settings ORDER BY setting_key"
        )}

    @staticmethod
    def _write_settings(sql, settings):
        types = {
            type(None): "null", bool: "boolean", int: "integer", float: "number",
            str: "string", list: "array", dict: "object",
        }
        now = utc_now()
        sql.executemany(
            """INSERT INTO project_settings(setting_key, value_json, value_type, schema_version, updated_at)
               VALUES (?, ?, ?, 1, ?) ON CONFLICT(setting_key) DO UPDATE SET
               value_json = excluded.value_json, value_type = excluded.value_type,
               schema_version = excluded.schema_version, updated_at = excluded.updated_at
               WHERE project_settings.value_json <> excluded.value_json
                  OR project_settings.value_type <> excluded.value_type
                  OR project_settings.schema_version <> excluded.schema_version""",
            ((key, canonical_json(value), types[type(value)], now)
             for key, value in settings.items()),
        )

    def save_settings(self, values):
        with self.transaction() as sql:
            self._write_settings(sql, values)

    def save_draft(self, workspace, subject_id, draft):
        with self.transaction() as sql:
            sql.execute(
                """INSERT INTO workspace_drafts VALUES (?, ?, ?, ?)
                   ON CONFLICT(workspace, subject_id) DO UPDATE SET
                   draft_json = excluded.draft_json, updated_at = excluded.updated_at
                   WHERE workspace_drafts.draft_json <> excluded.draft_json""",
                (workspace, subject_id, canonical_json(draft), utc_now()),
            )

    def load_draft(self, workspace, subject_id):
        row = self.connection.execute(
            "SELECT draft_json FROM workspace_drafts WHERE workspace = ? AND subject_id = ?",
            (workspace, subject_id),
        ).fetchone()
        return json.loads(row[0]) if row is not None else None

    def save_snapshot(self, category, parameters, schema_version):
        with self.transaction() as sql:
            return self.save_snapshot_in(sql, category, parameters, schema_version)

    @staticmethod
    def save_snapshot_in(sql, category, parameters, schema_version):
        snapshot_id = str(uuid4())
        payload = canonical_json(parameters)
        digest = sha256(payload.encode("utf-8")).hexdigest()
        sql.execute("INSERT INTO parameter_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                    (snapshot_id, category, schema_version, payload, digest, utc_now()))
        return snapshot_id

    def load_parameter_snapshot(self, snapshot_id):
        row = self.connection.execute(
            "SELECT * FROM parameter_snapshots WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        if row is None:
            raise ProjectError(f"未找到参数快照：{snapshot_id}")
        result = dict(row)
        payload = result.pop("canonical_json")
        if sha256(payload.encode("utf-8")).hexdigest() != result["sha256"]:
            raise ProjectError(f"参数快照 SHA-256 不符：{snapshot_id}")
        result["parameters"] = json.loads(payload)
        return result

    def set_copy_identity(self, new_uuid, name, source_uuid):
        with self.transaction() as sql:
            sql.execute("DELETE FROM project_head")
            sql.execute("DELETE FROM project_revisions")
            sql.execute(
                """UPDATE project_info SET project_uuid=?, name=?, source_project_uuid=?, created_at=?
                   WHERE singleton=1""", (new_uuid, name, source_uuid, utc_now()),
            )

    def overview(self):
        sql = self.connection
        counts = sql.execute(
            """SELECT (SELECT count(*) FROM experiment_types WHERE archived_at IS NULL) AS experiment_types,
                      (SELECT count(*) FROM spectra AS s JOIN data_assets AS a
                       ON a.asset_id = s.raw_asset_id WHERE s.status = 'available'
                       AND a.availability_status = 'available') AS spectra,
                      (SELECT count(*) FROM processing_tasks WHERE status <> 'archived') AS tasks,
                      (SELECT count(*) FROM processing_tasks WHERE status IN ('new','running','partial','failed'))
                          AS unfinished,
                      (SELECT count(*) FROM spectra WHERE status IN ('pending_removal','missing','modified'))
                          AS spectra_to_check,
                      (SELECT count(*) FROM acquisition_attempts WHERE status='needs_review') AS captures_to_check"""
        ).fetchone()
        recent = self.recent_logs(limit=10)
        saved = sql.execute(
            """SELECT created_at, ordinal FROM project_revisions AS r
               JOIN project_head AS h ON h.revision_id = r.revision_id"""
        ).fetchone()
        return {"counts": dict(counts), "recent": recent,
                "saved": dict(saved) if saved is not None else None}

    def recent_logs(self, *, limit):
        return [dict(row) for row in self.connection.execute(
            """SELECT created_at, summary FROM (
                   SELECT created_at, summary FROM operation_logs
                   UNION ALL
                   SELECT created_at, '保存项目 · 修订 ' || ordinal FROM project_revisions
               ) ORDER BY created_at DESC LIMIT ?""", (limit,)
        )]

    def log_categories(self):
        return [row[0] for row in self.connection.execute(
            "SELECT category FROM operation_logs UNION SELECT 'project' ORDER BY category"
        )]

    def query_logs(self, *, page, size, level="", category="", since="", until="",
                   experiment="", acquisition="", processing="", subject="", experiment_id="", text=""):
        conditions, args = [], []
        for field, op, value in (("l.level", "=", level), ("l.category", "=", category),
                                 ("l.created_at", ">=", since), ("l.created_at", "<", until)):
            if value:
                conditions.append(f"{field} {op} ?")
                args.append(value)
        for fields, value in (
            (("experiment.name", "experiment.experiment_type_id"), experiment),
            (("capture.acquisition_task_id",), acquisition),
            (("task.name", "task.processing_task_id"), processing),
            (("l.entity_id", "l.summary", "json_extract(l.details_json,'$.object_id')"), subject),
        ):
            if value:
                conditions.append("(" + " OR ".join(f"instr(lower({field}),lower(?))>0" for field in fields) + ")")
                args.extend([value] * len(fields))
        if experiment_id:
            conditions.append("experiment.experiment_type_id=?")
            args.append(experiment_id)
        if text:
            self.connection.create_function("casefold", 1, lambda value: str(value or "").casefold(), deterministic=True)
            fields = ("l.summary", "l.action", "l.entity_id", "l.details_json", "experiment.name",
                      "experiment.experiment_type_id", "capture.acquisition_task_id",
                      "task.name", "task.processing_task_id", "b.name", "s.original_filename",
                      "s.display_filename")
            conditions.append("instr(casefold(" + "||' '||".join(f"coalesce({field},'')" for field in fields)
                              + "),?)>0")
            args.append(text.casefold())
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        rows = [dict(row) for row in self.connection.execute(
            f"""WITH entries AS (
                SELECT log_id, created_at, level, category, action, entity_id, summary, details_json
                FROM operation_logs
                UNION ALL
                SELECT -ordinal, created_at, 'INFO', 'project', 'checkpoint', NULL,
                       '保存项目 · 修订 ' || ordinal, NULL FROM project_revisions
            )
            SELECT l.*, coalesce(e.kind,json_extract(l.details_json,'$.object_kind'),'') AS entity_kind,
                   coalesce(experiment.name,'') AS experiment, coalesce(task.name,'') AS task,
                   coalesce(capture.acquisition_task_id,'') AS acquisition
            FROM entries l LEFT JOIN entities e ON e.entity_id=l.entity_id
            LEFT JOIN result_versions v ON v.result_version_id=l.entity_id
            LEFT JOIN spectra s ON s.spectrum_id=coalesce(v.spectrum_id,l.entity_id)
            LEFT JOIN acquisition_tasks capture
                ON capture.acquisition_task_id=coalesce(s.acquisition_task_id,l.entity_id)
            LEFT JOIN experiment_types experiment
                ON experiment.experiment_type_id=coalesce(capture.experiment_type_id,l.entity_id)
            LEFT JOIN processing_steps step ON step.step_id=coalesce(v.step_id,l.entity_id)
            LEFT JOIN processing_branches b ON b.branch_id=coalesce(step.branch_id,l.entity_id)
            LEFT JOIN processing_tasks task ON task.processing_task_id=coalesce(b.processing_task_id,l.entity_id)
            {where} ORDER BY l.created_at DESC, l.log_id DESC LIMIT ? OFFSET ?""",
            (*args, size + 1, page * size),
        )]
        return rows[:size], len(rows) > size

    def count_unavailable_raw(self, asset_ids):
        unavailable = set(asset_ids)
        if not unavailable:
            return 0
        return sum(row[0] in unavailable for row in self.connection.execute(
            """SELECT s.raw_asset_id FROM spectra AS s JOIN data_assets AS a
               ON a.asset_id = s.raw_asset_id WHERE s.status='available'
               AND a.availability_status='available'"""
        ))

    def close(self):
        self.connection.close()
