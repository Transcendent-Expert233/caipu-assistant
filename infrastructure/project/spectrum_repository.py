"""SQLite operations for project experiments, immutable SPE and imported workbooks."""

import json
from uuid import uuid4

from .files import ProjectError, canonical_json
from .repository import utc_now

SPECTRUM_QUERY = """
    SELECT s.*, t.mode AS acquisition_mode, t.experiment_type_id, e.name AS experiment_name, e.number AS experiment_number,
           t.status AS task_status, a.relative_path, a.sha256, a.file_size, a.modified_ns,
           a.availability_status AS raw_status,
           side.relative_path AS sidecar_path, side.availability_status AS sidecar_status,
           d.source_path, d.import_method, d.imported_at, d.sidecar_state,
           (SELECT count(*) FROM metadata_conflicts c WHERE c.spectrum_id=s.spectrum_id) AS conflict_count
    FROM spectra s
    JOIN acquisition_tasks t ON t.acquisition_task_id=s.acquisition_task_id
    JOIN experiment_types e ON e.experiment_type_id=t.experiment_type_id
    JOIN data_assets a ON a.asset_id=s.raw_asset_id
    LEFT JOIN data_assets side ON side.asset_id=s.sidecar_asset_id
    LEFT JOIN spectrum_import_details d ON d.spectrum_id=s.spectrum_id
"""


def registered_preview_rows(sql, identifiers):
    """Authoritative modes for available, successfully registered capture IDs.

    The attempt is authoritative even while a multi-point task is running or
    later stops. An older acquisition task with no attempt records can only
    qualify if it actually completed and registered an acquired raw spectrum.
    Imports, unfinished attempts and logically unavailable spectra do not qualify.
    """
    ids=tuple(dict.fromkeys(identifiers))
    rows=[]
    for start in range(0,len(ids),400):
        batch=ids[start:start+400]
        slots=",".join("?" for _ in batch)
        rows.extend(dict(row) for row in sql.execute(
            f"""SELECT s.spectrum_id,t.mode,d.file_size,d.relative_path AS spectrum_path
                FROM spectra s JOIN acquisition_tasks t ON t.acquisition_task_id=s.acquisition_task_id
                JOIN data_assets d ON d.asset_id=s.raw_asset_id
                WHERE s.status='available' AND d.availability_status='available'
                  AND s.source_type='acquired' AND d.source_type='acquired'
                  AND t.mode IN ('numbered','waveplate','waveplate_ell14','esp301')
                  AND s.spectrum_id IN ({slots})
                  AND (EXISTS(SELECT 1 FROM acquisition_attempts a
                              WHERE a.spectrum_id=s.spectrum_id AND a.task_id=t.acquisition_task_id
                                AND a.status='completed')
                       OR (t.status='completed' AND NOT EXISTS(SELECT 1 FROM acquisition_attempts a
                              WHERE a.task_id=t.acquisition_task_id)))""",batch))
    return rows


def entity(sql, kind):
    identifier = str(uuid4())
    sql.execute("INSERT INTO entities VALUES (?,?)", (identifier, kind))
    return identifier


def log(sql, action, summary, *, entity_id=None, level="INFO", category="project_data", details=None):
    sql.execute(
        """INSERT INTO operation_logs(created_at, level, category, action, entity_id, summary, details_json)
           VALUES (?,?,?,?,?,?,?)""",
        (utc_now(), level, category, action, entity_id, summary,
         canonical_json(details) if details is not None else None),
    )


def metadata_status(resolved, conflicts):
    if conflicts:
        return "conflicts"
    required = ("nir_wavelength_nm", "exposure_seconds", "frame_combination", "exposures_per_frame")
    return "incomplete" if any(resolved.get(key) in (None, "") for key in required) else "available"


class SpectrumRepository:
    def __init__(self, repository):
        self.database = repository

    @property
    def sql(self):
        return self.database.connection

    def experiments(self):
        return [dict(row) for row in self.sql.execute(
            "SELECT * FROM experiment_types ORDER BY number,name,experiment_type_id"
        )]

    def experiment(self, experiment_id):
        row = self.sql.execute("SELECT * FROM experiment_types WHERE experiment_type_id=?",
                               (experiment_id,)).fetchone()
        if row is None:
            raise ProjectError("找不到选中的实验类型。")
        return dict(row)

    def add_experiment(self, number, name, relative):
        with self.database.transaction() as sql:
            experiment_id = entity(sql, "experiment_type")
            sql.execute(
                """INSERT INTO experiment_types
                   (experiment_type_id,number,name,folder_relpath,path_key,created_at)
                   VALUES (?,?,?,?,?,?)""", (experiment_id, number, name, relative,
                                            relative.casefold(), utc_now()),
            )
            log(sql, "experiment", f"登记实验文件夹 {relative}", entity_id=experiment_id)
        return experiment_id

    def set_archived(self, experiment_id, enabled):
        with self.database.transaction() as sql:
            sql.execute("UPDATE experiment_types SET archived_at=? WHERE experiment_type_id=?",
                        (utc_now() if enabled else None, experiment_id))
            log(sql, "experiment", "归档实验类型" if enabled else "恢复实验类型", entity_id=experiment_id)

    def spectra(self):
        return [dict(row) for row in self.sql.execute(
            SPECTRUM_QUERY + " ORDER BY e.number,e.name,s.display_filename,s.spectrum_id"
        )]

    def spectrum(self, spectrum_id):
        row = self.sql.execute(SPECTRUM_QUERY + " WHERE s.spectrum_id=?", (spectrum_id,)).fetchone()
        if row is None:
            raise ProjectError("找不到选中的光谱记录。")
        return dict(row)

    def asset(self, asset_id):
        row = self.sql.execute("SELECT * FROM data_assets WHERE asset_id=?", (asset_id,)).fetchone()
        return dict(row) if row is not None else None

    def kept_copy(self, asset_id):
        row = self.sql.execute("SELECT relative_path FROM removed_spectrum_files WHERE asset_id=?",
                               (asset_id,)).fetchone()
        return row[0] if row is not None else None

    def duplicate(self, sha256, asset_type):
        row = self.sql.execute(
            """SELECT asset_id, relative_path FROM data_assets WHERE sha256=? AND asset_type=?
               AND availability_status='available' ORDER BY created_at,asset_id LIMIT 1""",
            (sha256, asset_type),
        ).fetchone()
        return None if row is None else dict(row)

    def asset_at(self, relative):
        return self.sql.execute(
            """SELECT 1 FROM data_assets WHERE path_key=? AND availability_status<>'user_removed'""",
            (relative.casefold(),),
        ).fetchone() is not None

    def metadata(self, spectrum_id):
        return {row[0]: json.loads(row[1]) for row in self.sql.execute(
            "SELECT source,payload_json FROM spectrum_metadata WHERE spectrum_id=?", (spectrum_id,)
        )}

    def conflicts(self, spectrum_id):
        return [json.loads(row[0]) for row in self.sql.execute(
            "SELECT details_json FROM metadata_conflicts WHERE spectrum_id=? ORDER BY position",
            (spectrum_id,),
        )]

    def edit_note(self, spectrum_id, text):
        with self.database.transaction() as sql:
            sql.execute(
                """INSERT INTO spectrum_metadata VALUES (?, 'user', ?)
                   ON CONFLICT(spectrum_id,source) DO UPDATE SET payload_json=excluded.payload_json""",
                (spectrum_id, canonical_json({"note": text})),
            )
            log(sql, "metadata", "更新光谱补充说明", entity_id=spectrum_id)

    def create_task(self, sql, experiment_id, snapshot, mode, *, imported):
        task_id = entity(sql, "acquisition_task")
        now = utc_now()
        sql.execute(
            """INSERT INTO acquisition_tasks
               (acquisition_task_id,experiment_type_id,snapshot_id,mode,status,started_at,finished_at)
               VALUES (?,?,?,?,?,?,?)""",
            (task_id, experiment_id, snapshot, mode, "imported" if imported else "running",
             now, now if imported else None),
        )
        return task_id

    def start_attempt(self, task_id, attempt_id, round_number, angle_deg, base_name, stage, *, position=None):
        with self.database.transaction() as sql:
            sql.execute(
                """INSERT INTO acquisition_attempts
                   (attempt_id,task_id,round_number,target_angle_deg,requested_name,staging_path,status,started_at)
                   VALUES (?,?,?,?,?,?,'running',?)""",
                (attempt_id, task_id, round_number, angle_deg, base_name, stage, utc_now()),
            )
            if position is not None:
                import json
                from processing.position_identity import FIELDS
                sql.execute("CREATE TABLE IF NOT EXISTS esp301_attempt_positions(attempt_id TEXT PRIMARY KEY REFERENCES acquisition_attempts(attempt_id) ON DELETE CASCADE, metadata_json TEXT NOT NULL)")
                sql.execute("INSERT INTO esp301_attempt_positions VALUES(?,?)",(attempt_id,json.dumps({k:position[k] for k in FIELDS if k in position},allow_nan=False)))

    @staticmethod
    def finish_attempt_in(sql, attempt_id, status, detail, spectrum_id=None):
        rows = sql.execute(
            """UPDATE acquisition_attempts SET status=?,finished_at=?,detail=?,spectrum_id=?
               WHERE attempt_id=? AND status='running'""",
            (status, utc_now(), detail, spectrum_id, attempt_id),
        )
        if not rows.rowcount:
            raise ProjectError("采集文件记录已结束或不存在。")

    def finish_attempt(self, attempt_id, status, detail):
        with self.database.transaction() as sql:
            self.finish_attempt_in(sql, attempt_id, status, detail)

    def attempts(self, *, mode=None, limit=100):
        rows= [dict(row) for row in self.sql.execute(
            """SELECT a.*, s.display_filename, a_data.relative_path AS spectrum_path
               FROM acquisition_attempts a JOIN acquisition_tasks t ON t.acquisition_task_id=a.task_id
               LEFT JOIN spectra s ON s.spectrum_id=a.spectrum_id
               LEFT JOIN data_assets a_data ON a_data.asset_id=s.raw_asset_id
               WHERE (? IS NULL OR t.mode=?)
               ORDER BY a.started_at DESC,a.attempt_id DESC LIMIT ?""",
            (mode, mode, limit),
        )]

        if mode=="esp301" and self.sql.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='esp301_attempt_positions'").fetchone():
            import json
            for r in rows:
                p=self.sql.execute("SELECT metadata_json FROM esp301_attempt_positions WHERE attempt_id=?",(r["attempt_id"],)).fetchone()
                if p:r.update(json.loads(p[0]))
        return rows

    def preview_candidates(self, mode, identifiers):
        """Only verify active, completed registrations of existing cache IDs."""
        return [row for row in registered_preview_rows(self.sql,identifiers) if row["mode"]==mode]

    def task(self, task_id):
        row = self.sql.execute("SELECT * FROM acquisition_tasks WHERE acquisition_task_id=?",
                               (task_id,)).fetchone()
        if row is None:
            raise ProjectError("找不到采集任务。")
        return dict(row)

    def finish_task(self, task_id, status, error_summary):
        with self.database.transaction() as sql:
            cursor = sql.execute(
                """UPDATE acquisition_tasks SET status=?,finished_at=?,error_summary=?
                   WHERE acquisition_task_id=? AND status='running'""",
                (status, utc_now(), error_summary, task_id),
            )
            if cursor.rowcount != 1:
                raise ProjectError("采集任务已结束或不存在。")
            level = "INFO" if status == "completed" else "WARNING"
            description = {"completed": "已完成", "aborted": "已停止", "failed": "失败"}[status]
            log(sql, "acquisition", f"采集任务{description}" + (f" · {error_summary}" if error_summary else ""),
                entity_id=task_id, level=level, category="acquisition")

    def interrupted_tasks(self):
        with self.database.transaction() as sql:
            sql.execute(
                """UPDATE acquisition_attempts SET status='needs_review',finished_at=?,detail=?
                   WHERE status='running'""",
                (utc_now(), "上次采集在文件登记前中断，待核查暂存文件"),
            )
            cursor = sql.execute(
                """UPDATE acquisition_tasks SET status='aborted',finished_at=?,error_summary=?
                   WHERE status='running' AND mode IN ('numbered','waveplate','waveplate_ell14','esp301')""",
                (utc_now(), "上次会话结束时采集尚未完成"),
            )
            if cursor.rowcount:
                log(sql, "acquisition", f"恢复了 {cursor.rowcount} 条中断的采集记录", level="WARNING")

    def insert_asset(self, sql, asset, *, asset_type, original_name, source_type):
        asset_id = str(uuid4())
        suffix = original_name.rsplit(".", 1)[-1].lower()
        sql.execute(
            """INSERT INTO data_assets(asset_id,asset_type,relative_path,path_key,original_filename,
               format,file_size,modified_ns,sha256,source_type,created_at,last_verified_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (asset_id, asset_type, asset.relative, asset.relative.casefold(), original_name, suffix,
             asset.size, asset.modified_ns, asset.sha256, source_type, utc_now(), utc_now()),
        )
        return asset_id

    def insert_spectrum(self, sql, *, task_id, raw, sidecar, file_name, display_name, source,
                        metadata, conflicts, round_number, numbered_round, sidecar_state, source_type):
        spectrum_id = entity(sql, "spectrum")
        raw_id = self.insert_asset(sql, raw, asset_type="spe", original_name=file_name,
                                   source_type=source_type)
        sidecar_id = None
        if sidecar is not None:
            side_asset, side_name = sidecar
            sidecar_id = self.insert_asset(sql, side_asset, asset_type="sidecar",
                                           original_name=side_name, source_type=source_type)
        status = metadata_status(metadata["resolved"], conflicts)
        order = sql.execute(
            "SELECT coalesce(max(acquisition_order),0)+1 FROM spectra WHERE acquisition_task_id=?",
            (task_id,),
        ).fetchone()[0]
        sql.execute(
            """INSERT INTO spectra(spectrum_id,acquisition_task_id,raw_asset_id,sidecar_asset_id,
               snapshot_id,original_filename,display_filename,round_number,acquisition_order,source_type,
               metadata_status) VALUES (?,?,?,?,(SELECT snapshot_id FROM acquisition_tasks WHERE
               acquisition_task_id=?),?,?,?,?,?,?)""",
            (spectrum_id, task_id, raw_id, sidecar_id, task_id, file_name, display_name, round_number,
             order, source_type, status),
        )
        sql.execute("INSERT INTO spectrum_import_details VALUES (?,?,?,?,?)",
                    (spectrum_id, str(source), source_type, utc_now(), sidecar_state))
        sql.executemany(
            "INSERT INTO spectrum_metadata VALUES (?,?,?)",
            ((spectrum_id, kind, canonical_json(payload)) for kind,payload in metadata.items()),
        )
        sql.executemany(
            "INSERT INTO metadata_conflicts VALUES (?,?,?,?)",
            ((spectrum_id, position, issue["field"], canonical_json(issue))
             for position,issue in enumerate(conflicts)),
        )
        if numbered_round is not None:
            sql.execute(
                """INSERT INTO acquisition_number_slots(spectrum_id,experiment_type_id,round_number)
                   VALUES (?,(SELECT experiment_type_id FROM acquisition_tasks WHERE acquisition_task_id=?),?)""",
                (spectrum_id, task_id, numbered_round),
            )
        return spectrum_id

    def slots(self, experiment_id):
        return [dict(row) for row in self.sql.execute(
            """SELECT n.*,s.source_type,s.status FROM acquisition_number_slots n
               JOIN spectra s ON s.spectrum_id=n.spectrum_id WHERE n.experiment_type_id=?""",
            (experiment_id,),
        )]

    def change_asset_status(self, sql, asset_id, status):
        sql.execute("UPDATE data_assets SET availability_status=? WHERE asset_id=?", (status, asset_id))

    def set_spectrum_status(self, sql, spectrum_id, status):
        sql.execute("UPDATE spectra SET status=? WHERE spectrum_id=?", (status, spectrum_id))

    def remove(self, sql, spectrum, trash, release):
        spectrum_id = spectrum["spectrum_id"]
        self.set_spectrum_status(sql, spectrum_id, "user_removed")
        for asset_id in (spectrum["raw_asset_id"], spectrum["sidecar_asset_id"]):
            if asset_id:
                self.change_asset_status(sql, asset_id, "user_removed")
                if asset_id in trash:
                    sql.execute("INSERT INTO removed_spectrum_files VALUES (?,?,?)",
                                (asset_id, trash[asset_id], utc_now()))
        if release:
            sql.execute("UPDATE acquisition_number_slots SET released=1 WHERE spectrum_id=?", (spectrum_id,))
        log(sql, "remove_spectrum", "主动移除原始 SPE" + ("，释放最新采集编号" if release else ""),
            entity_id=spectrum_id)

    def restore(self, sql, spectrum, restored_ids):
        self.set_spectrum_status(sql, spectrum["spectrum_id"], "available")
        for asset_id in (spectrum["raw_asset_id"], spectrum["sidecar_asset_id"]):
            if not asset_id:
                continue
            self.change_asset_status(sql, asset_id, "available" if asset_id in restored_ids else "missing")
            sql.execute("DELETE FROM removed_spectrum_files WHERE asset_id=?", (asset_id,))
        sql.execute("UPDATE acquisition_number_slots SET released=0 WHERE spectrum_id=?",
                    (spectrum["spectrum_id"],))
        log(sql, "restore_spectrum", "按原始 SHA-256 恢复 SPE", entity_id=spectrum["spectrum_id"])

    def rebind(self, experiment_id, new, paths):
        with self.database.transaction() as sql:
            sql.execute("UPDATE experiment_types SET folder_relpath=?,path_key=? WHERE experiment_type_id=?",
                        (new, new.casefold(), experiment_id))
            sql.executemany(
                "UPDATE data_assets SET relative_path=?,path_key=? WHERE asset_id=?",
                ((path,path.casefold(),asset_id) for asset_id,path in paths),
            )
            log(sql, "rebind", f"重新关联实验文件夹 {new}", entity_id=experiment_id)

    def add_workbook(self, sql, asset, source, kind, summary, parameters):
        workbook_id = str(uuid4())
        asset_id = self.insert_asset(sql, asset, asset_type="workbook", original_name=source.name,
                                     source_type="legacy_excel")
        sql.execute("INSERT INTO legacy_workbooks VALUES (?,?,?,?,?,?,?)",
                    (workbook_id, asset_id, str(source), kind, canonical_json(summary),
                     canonical_json(parameters), utc_now()))
        log(sql, "import_workbook", f"导入 Excel {source.name}（{len(summary)} 条）")
        return workbook_id

    def workbooks(self):
        return [dict(row) for row in self.sql.execute(
            """SELECT w.*,a.relative_path,a.original_filename,a.availability_status,a.sha256,
                      a.file_size,a.modified_ns FROM legacy_workbooks w
               JOIN data_assets a ON a.asset_id=w.asset_id ORDER BY w.imported_at,w.workbook_id"""
        )]
