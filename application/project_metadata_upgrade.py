"""Recheck legacy frame-combination metadata from stored source snapshots."""

from infrastructure.project.files import canonical_json
from infrastructure.project.spectrum_repository import log, metadata_status
from processing.metadata_resolver import FRAME_COMBINATION_REVISION, resolve_metadata


def recheck_frame_combination(records):
    query = """
        SELECT m.spectrum_id, s.original_filename, s.metadata_status
        FROM spectrum_metadata m JOIN spectra s USING (spectrum_id)
        WHERE m.source='resolved'
          AND coalesce(json_extract(m.payload_json, '$.frame_combination_revision'), 0) < ?
    """
    params = (FRAME_COMBINATION_REVISION,)
    if records.sql.execute(query + " LIMIT 1", params).fetchone() is None:
        return

    fields = {"frame_combination", "frame_combination_relevance"}
    sources = ("spe", "json", "manifest", "filename")
    with records.database.transaction() as sql:
        changed = 0
        for key, name, old_status in sql.execute(query, params).fetchall():
            stored = records.metadata(key)
            saved = stored["resolved"]
            old_conflicts = records.conflicts(key)
            resolved, conflicts = resolve_metadata(
                *(stored.get(source, {}) for source in sources), None, current_spe_path=name,
            )
            updates = [issue.as_dict() for issue in conflicts if issue.field in fields]
            old_mode_issues = [issue for issue in old_conflicts if issue["field"] in fields]
            if updates == old_mode_issues:
                current_conflicts = old_conflicts
            else:
                current_conflicts = [issue for issue in old_conflicts if issue["field"] not in fields]
                current_conflicts.extend(updates)
                sql.execute("DELETE FROM metadata_conflicts WHERE spectrum_id=?", (key,))
                sql.executemany(
                    "INSERT INTO metadata_conflicts VALUES (?,?,?,?)",
                    ((key, index, issue["field"], canonical_json(issue))
                     for index, issue in enumerate(current_conflicts)),
                )

            mode = resolved["frame_combination"]
            if mode != saved.get("frame_combination") or updates != old_mode_issues:
                changed += 1
                saved["frame_combination"] = mode
                status = metadata_status(saved, current_conflicts)
                if old_status == "incomplete" and status == "available":
                    status = old_status
                if status != old_status:
                    sql.execute("UPDATE spectra SET metadata_status=? WHERE spectrum_id=?", (status, key))
            saved["frame_combination_revision"] = FRAME_COMBINATION_REVISION
            sql.execute(
                "UPDATE spectrum_metadata SET payload_json=? WHERE spectrum_id=? AND source='resolved'",
                (canonical_json(saved), key),
            )
        if changed:
            log(sql, "frame_combination_recheck", f"重新校验每帧曝光组合方式，修正 {changed} 条光谱元数据。")
