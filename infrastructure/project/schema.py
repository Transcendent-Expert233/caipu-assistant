"""Ordered SQLite migrations. Project identity is checked before migration."""

from .catalog_sql import CATALOG_VIEW, RELATION_VIEW
from .files import ProjectError

APPLICATION_ID = 0x43414950  # CAIP
SCHEMA_VERSION = 11

# V1 establishes identity and configuration. V2 introduces the file and workflow
# relations without rebuilding V1 tables or rewriting project defaults.
MIGRATIONS = {
    1: (
        """CREATE TABLE project_info (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            project_uuid TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            description TEXT NOT NULL DEFAULT '',
            template_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            source_project_uuid TEXT
        )""",
        """CREATE TABLE project_settings (
            setting_key TEXT PRIMARY KEY NOT NULL,
            value_json TEXT NOT NULL, value_type TEXT NOT NULL
                CHECK (value_type IN ('null','boolean','integer','number','string','array','object')),
            schema_version INTEGER NOT NULL CHECK (schema_version > 0),
            updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE workspace_drafts (
            workspace TEXT NOT NULL, subject_id TEXT NOT NULL,
            draft_json TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY (workspace, subject_id)
        )""",
        """CREATE TABLE parameter_snapshots (
            snapshot_id TEXT PRIMARY KEY NOT NULL,
            category TEXT NOT NULL, schema_version INTEGER NOT NULL CHECK (schema_version > 0),
            canonical_json TEXT NOT NULL, sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
            created_at TEXT NOT NULL
        )""",
        """CREATE TRIGGER snapshot_no_update BEFORE UPDATE ON parameter_snapshots
            BEGIN SELECT RAISE(ABORT, 'parameter snapshots are immutable'); END""",
        """CREATE TRIGGER snapshot_no_delete BEFORE DELETE ON parameter_snapshots
            BEGIN SELECT RAISE(ABORT, 'parameter snapshots are immutable'); END""",
    ),
    2: (
        """CREATE TABLE data_assets (
            asset_id TEXT PRIMARY KEY NOT NULL, asset_type TEXT NOT NULL,
            relative_path TEXT NOT NULL, path_key TEXT NOT NULL,
            original_filename TEXT NOT NULL, format TEXT NOT NULL,
            file_size INTEGER NOT NULL CHECK (file_size > 0), modified_ns INTEGER NOT NULL,
            sha256 TEXT NOT NULL CHECK(length(sha256) = 64), arrays_json TEXT,
            source_type TEXT NOT NULL, created_at TEXT NOT NULL, last_verified_at TEXT,
            schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version > 0),
            availability_status TEXT NOT NULL DEFAULT 'available'
                CHECK(availability_status IN ('available','pending_removal','user_removed','missing','modified'))
        )""",
        """CREATE UNIQUE INDEX occupied_asset_path ON data_assets(path_key)
            WHERE availability_status <> 'user_removed'""",
        "CREATE INDEX assets_by_hash ON data_assets(sha256)",
        """CREATE TABLE pending_asset_writes (
            asset_id TEXT PRIMARY KEY NOT NULL, temporary_path TEXT NOT NULL UNIQUE,
            relative_path TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
            file_size INTEGER NOT NULL CHECK(file_size > 0), modified_ns INTEGER NOT NULL,
            arrays_json TEXT NOT NULL,
            format TEXT NOT NULL CHECK(format IN ('npz','npy')),
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL
                CHECK(kind IN ('experiment_type','acquisition_task','spectrum','processing_task',
                               'processing_branch','processing_step','result_version'))
        )""",
        """CREATE TABLE experiment_types (
            experiment_type_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            number INTEGER, name TEXT NOT NULL, folder_relpath TEXT NOT NULL,
            path_key TEXT NOT NULL UNIQUE, archived_at TEXT, created_at TEXT NOT NULL
        )""",
        """CREATE TABLE acquisition_tasks (
            acquisition_task_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            experiment_type_id TEXT NOT NULL REFERENCES experiment_types(experiment_type_id),
            snapshot_id TEXT NOT NULL REFERENCES parameter_snapshots(snapshot_id),
            mode TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('running','completed','aborted','failed','imported')),
            started_at TEXT NOT NULL, finished_at TEXT, error_summary TEXT
        )""",
        "CREATE INDEX acquisition_by_experiment ON acquisition_tasks(experiment_type_id, started_at)",
        """CREATE TABLE spectra (
            spectrum_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            acquisition_task_id TEXT NOT NULL REFERENCES acquisition_tasks(acquisition_task_id),
            raw_asset_id TEXT NOT NULL REFERENCES data_assets(asset_id),
            sidecar_asset_id TEXT REFERENCES data_assets(asset_id),
            snapshot_id TEXT REFERENCES parameter_snapshots(snapshot_id),
            original_filename TEXT NOT NULL, display_filename TEXT NOT NULL,
            round_number INTEGER, sequence_label TEXT, acquisition_order INTEGER,
            source_type TEXT NOT NULL, metadata_status TEXT NOT NULL DEFAULT 'unresolved',
            status TEXT NOT NULL DEFAULT 'available'
                CHECK(status IN ('available','pending_removal','user_removed','missing','modified')),
            CHECK(sidecar_asset_id IS NULL OR sidecar_asset_id <> raw_asset_id)
        )""",
        "CREATE INDEX spectra_by_acquisition ON spectra(acquisition_task_id, acquisition_order)",
        "CREATE INDEX spectra_by_asset ON spectra(raw_asset_id)",
        """CREATE TABLE processing_tasks (
            processing_task_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            name TEXT NOT NULL, status TEXT NOT NULL
                CHECK(status IN ('new','running','completed','partial','failed','archived')),
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE processing_branches (
            branch_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            processing_task_id TEXT NOT NULL REFERENCES processing_tasks(processing_task_id),
            name TEXT NOT NULL, origin_result_id TEXT REFERENCES result_versions(result_version_id),
            status TEXT NOT NULL CHECK(status IN ('new','running','completed','partial','failed','archived')),
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX branches_by_task ON processing_branches(processing_task_id)",
        """CREATE TABLE processing_steps (
            step_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            branch_id TEXT NOT NULL REFERENCES processing_branches(branch_id),
            stage TEXT NOT NULL, run_sequence INTEGER NOT NULL CHECK(run_sequence > 0),
            snapshot_id TEXT NOT NULL REFERENCES parameter_snapshots(snapshot_id),
            app_version TEXT NOT NULL, algorithm_version TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('queued','running','succeeded','partial','failed','aborted','skipped')),
            started_at TEXT, finished_at TEXT, error_summary TEXT,
            UNIQUE(branch_id, stage, run_sequence)
        )""",
        """CREATE TABLE result_versions (
            result_version_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id),
            step_id TEXT NOT NULL REFERENCES processing_steps(step_id),
            spectrum_id TEXT REFERENCES spectra(spectrum_id),
            snapshot_id TEXT NOT NULL REFERENCES parameter_snapshots(snapshot_id),
            status TEXT NOT NULL CHECK(status IN ('succeeded','failed','aborted')),
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX versions_by_step ON result_versions(step_id, spectrum_id)",
        """CREATE TABLE result_assets (
            result_version_id TEXT NOT NULL REFERENCES result_versions(result_version_id),
            asset_id TEXT NOT NULL REFERENCES data_assets(asset_id),
            role TEXT NOT NULL, position INTEGER NOT NULL CHECK(position >= 0),
            PRIMARY KEY(result_version_id, role, position)
        )""",
        "CREATE INDEX result_assets_by_asset ON result_assets(asset_id)",
        """CREATE TABLE processing_step_inputs (
            step_id TEXT NOT NULL REFERENCES processing_steps(step_id),
            position INTEGER NOT NULL CHECK(position >= 0),
            role TEXT NOT NULL CHECK(role IN ('primary','background','reference','auxiliary')),
            spectrum_id TEXT REFERENCES spectra(spectrum_id),
            input_result_id TEXT REFERENCES result_versions(result_version_id),
            input_sha256 TEXT CHECK(input_sha256 IS NULL OR length(input_sha256) = 64),
            PRIMARY KEY(step_id, position),
            CHECK((spectrum_id IS NULL) <> (input_result_id IS NULL))
        )""",
        "CREATE INDEX inputs_by_spectrum ON processing_step_inputs(spectrum_id)",
        "CREATE INDEX inputs_by_version ON processing_step_inputs(input_result_id)",
        """CREATE TABLE tags (
            tag_id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
        )""",
        """CREATE TABLE entity_tags (
            entity_id TEXT NOT NULL REFERENCES entities(entity_id),
            tag_id TEXT NOT NULL REFERENCES tags(tag_id),
            PRIMARY KEY(entity_id, tag_id)
        )""",
        """CREATE TABLE notes (
            note_id TEXT PRIMARY KEY NOT NULL, entity_id TEXT NOT NULL REFERENCES entities(entity_id),
            body TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        "CREATE INDEX notes_by_entity ON notes(entity_id, created_at)",
        """CREATE TABLE operation_logs (
            log_id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
            level TEXT NOT NULL CHECK(level IN ('INFO','WARNING','ERROR')),
            category TEXT NOT NULL, action TEXT NOT NULL, entity_id TEXT REFERENCES entities(entity_id),
            summary TEXT NOT NULL, details_json TEXT
        )""",
        "CREATE INDEX logs_by_category ON operation_logs(category, created_at)",
    ),

    3: (
        """CREATE TABLE project_revisions (
            revision_id TEXT PRIMARY KEY NOT NULL CHECK(length(revision_id) = 64),
            parent_id TEXT REFERENCES project_revisions(revision_id),
            ordinal INTEGER NOT NULL CHECK(ordinal > 0),
            state_hash TEXT NOT NULL CHECK(length(state_hash) = 64),
            assets_manifest_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE project_head (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            revision_id TEXT NOT NULL REFERENCES project_revisions(revision_id),
            last_sync_revision_id TEXT REFERENCES project_revisions(revision_id)
        )""",
        """CREATE INDEX revisions_by_parent ON project_revisions(parent_id)""",
    ),
    4: (
        """CREATE TABLE spectrum_import_details (
            spectrum_id TEXT PRIMARY KEY NOT NULL REFERENCES spectra(spectrum_id),
            source_path TEXT NOT NULL, import_method TEXT NOT NULL,
            imported_at TEXT NOT NULL, sidecar_state TEXT NOT NULL
        )""",
        """CREATE TABLE spectrum_metadata (
            spectrum_id TEXT NOT NULL REFERENCES spectra(spectrum_id),
            source TEXT NOT NULL CHECK(source IN ('spe','json','manifest','filename','resolved','user')),
            payload_json TEXT NOT NULL,
            PRIMARY KEY(spectrum_id,source)
        )""",
        """CREATE TABLE metadata_conflicts (
            spectrum_id TEXT NOT NULL REFERENCES spectra(spectrum_id),
            position INTEGER NOT NULL, field TEXT NOT NULL, details_json TEXT NOT NULL,
            PRIMARY KEY(spectrum_id,position)
        )""",
        """CREATE TABLE acquisition_number_slots (
            spectrum_id TEXT PRIMARY KEY NOT NULL REFERENCES spectra(spectrum_id),
            experiment_type_id TEXT NOT NULL REFERENCES experiment_types(experiment_type_id),
            round_number INTEGER NOT NULL CHECK(round_number > 0),
            released INTEGER NOT NULL DEFAULT 0 CHECK(released IN (0,1))
        )""",
        """CREATE INDEX slots_by_type_round ON acquisition_number_slots(experiment_type_id,round_number)""",
        """CREATE TABLE removed_spectrum_files (
            asset_id TEXT PRIMARY KEY NOT NULL REFERENCES data_assets(asset_id),
            relative_path TEXT NOT NULL UNIQUE, removed_at TEXT NOT NULL
        )""",
        """CREATE TABLE legacy_workbooks (
            workbook_id TEXT PRIMARY KEY NOT NULL,
            asset_id TEXT NOT NULL REFERENCES data_assets(asset_id),
            source_path TEXT NOT NULL, import_kind TEXT NOT NULL,
            summary_json TEXT NOT NULL, parameters_json TEXT NOT NULL, imported_at TEXT NOT NULL
        )""",
        """CREATE TABLE spectrum_file_receipts (operation_id TEXT PRIMARY KEY NOT NULL)""",
    ),
    5: (
        """CREATE TABLE acquisition_attempts (
            attempt_id TEXT PRIMARY KEY NOT NULL,
            task_id TEXT NOT NULL REFERENCES acquisition_tasks(acquisition_task_id),
            round_number INTEGER NOT NULL CHECK(round_number>0),
            target_angle_deg REAL, requested_name TEXT NOT NULL, staging_path TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL CHECK(status IN ('running','completed','aborted','failed','needs_review')),
            started_at TEXT NOT NULL, finished_at TEXT, detail TEXT,
            spectrum_id TEXT REFERENCES spectra(spectrum_id)
        )""",
        """CREATE INDEX attempts_by_task ON acquisition_attempts(task_id, started_at)""",
    ),
    6: (
        """CREATE TABLE processing_branch_sources (
            branch_id TEXT PRIMARY KEY REFERENCES processing_branches(branch_id),
            origin_step_id TEXT REFERENCES processing_steps(step_id),
            head_step_id TEXT REFERENCES processing_steps(step_id),
            raw_selection_json TEXT NOT NULL,
            confirmed_nir REAL
        )""",
        """CREATE TABLE processing_run_sources (
            step_id TEXT PRIMARY KEY REFERENCES processing_steps(step_id),
            input_stage TEXT NOT NULL,
            retry_of TEXT REFERENCES processing_steps(step_id)
        )""",
        """CREATE TABLE processing_items (
            step_id TEXT NOT NULL REFERENCES processing_steps(step_id),
            position INTEGER NOT NULL CHECK(position >= 0),
            input_json TEXT NOT NULL,
            parameters_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('queued','succeeded','failed','aborted','excluded','skipped')),
            result_version_id TEXT UNIQUE REFERENCES result_versions(result_version_id),
            error_summary TEXT,
            error_detail TEXT,
            PRIMARY KEY(step_id, position)
        )""",
        """CREATE TABLE processing_result_details (
            result_version_id TEXT PRIMARY KEY REFERENCES result_versions(result_version_id),
            record_json TEXT NOT NULL
        )""",
    ),
    7: (
        """CREATE TABLE professional_results (
            version_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK
                (kind IN ('ellipse','qwp','chi2','fit')),
            snapshot_id TEXT NOT NULL REFERENCES parameter_snapshots(snapshot_id),
            asset_id TEXT REFERENCES data_assets(asset_id), payload_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('completed','partial','nonconverged')),
            app_version TEXT NOT NULL, algorithm_version TEXT NOT NULL, created_at TEXT NOT NULL
        )""",
        """CREATE INDEX professional_by_kind ON professional_results(kind,created_at)""",
        """CREATE TABLE professional_inputs (
            version_id TEXT NOT NULL REFERENCES professional_results(version_id),
            position INTEGER NOT NULL CHECK(position>=0), role TEXT NOT NULL,
            processing_version_id TEXT REFERENCES result_versions(result_version_id),
            professional_version_id TEXT REFERENCES professional_results(version_id),
            workbook_id TEXT REFERENCES legacy_workbooks(workbook_id),
            locator_json TEXT NOT NULL,
            CHECK((processing_version_id IS NOT NULL) + (professional_version_id IS NOT NULL)
                + (workbook_id IS NOT NULL) = 1),
            PRIMARY KEY(version_id,position)
        )""",
        """CREATE TRIGGER professional_no_update BEFORE UPDATE ON professional_results
            BEGIN SELECT RAISE(ABORT, 'professional results are immutable'); END""",
        """CREATE TRIGGER professional_no_delete BEFORE DELETE ON professional_results
            BEGIN SELECT RAISE(ABORT, 'professional results are immutable'); END""",
        """CREATE TRIGGER professional_inputs_no_update BEFORE UPDATE ON professional_inputs
            BEGIN SELECT RAISE(ABORT, 'professional inputs are immutable'); END""",
        """CREATE TRIGGER professional_inputs_no_delete BEFORE DELETE ON professional_inputs
            BEGIN SELECT RAISE(ABORT, 'professional inputs are immutable'); END""",
    ),
    8: (
        """CREATE TABLE plot_specs (
            plot_id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            spec_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE plot_templates (
            template_id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            spec_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE browser_filters (
            filter_id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            filters_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE INDEX IF NOT EXISTS processing_versions_by_source ON result_versions(spectrum_id)""",
        """CREATE INDEX IF NOT EXISTS professional_by_processing_input ON professional_inputs(processing_version_id)""",
        """CREATE INDEX IF NOT EXISTS professional_by_professional_input ON professional_inputs(professional_version_id)""",
        """CREATE INDEX IF NOT EXISTS professional_by_workbook_input ON professional_inputs(workbook_id)""",
        """CREATE INDEX IF NOT EXISTS result_items_by_version ON processing_items(result_version_id)""",
        CATALOG_VIEW,
        RELATION_VIEW,
    ),
    9: (
        """CREATE TABLE workbook_experiments (
            workbook_id TEXT PRIMARY KEY REFERENCES legacy_workbooks(workbook_id) ON DELETE CASCADE,
            experiment_type_id TEXT NOT NULL REFERENCES experiment_types(experiment_type_id)
        )""",
    ),
    11: ("CREATE TABLE IF NOT EXISTS catalog_recycle(object_id TEXT PRIMARY KEY NOT NULL,kind TEXT NOT NULL,removed_at TEXT NOT NULL)",),
    10: (
        """CREATE TABLE IF NOT EXISTS workbook_additional_experiments (
            workbook_id TEXT NOT NULL REFERENCES legacy_workbooks(workbook_id) ON DELETE CASCADE,
            experiment_type_id TEXT NOT NULL REFERENCES experiment_types(experiment_type_id),
            PRIMARY KEY (workbook_id, experiment_type_id)
        )""",
    ),
}


def read_version(connection):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    identity = connection.execute("PRAGMA application_id").fetchone()[0]
    if identity != APPLICATION_ID or version < 1:
        raise ProjectError("数据库格式与采谱小助手项目不匹配。")
    if version > SCHEMA_VERSION:
        raise ProjectError(f"项目数据库版本 {version} 高于当前支持的 {SCHEMA_VERSION}。")
    return version


def migrate(connection, version):
    """Execute migrations inside the caller's single write transaction."""
    for target in range(version + 1, SCHEMA_VERSION + 1):
        for statement in MIGRATIONS[target]:
            connection.execute(statement)
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ProjectError(f"数据库升级至版本 {target} 时发现无效的引用。")
        connection.execute(f"PRAGMA user_version = {target}")

    # The schema version and all tables remain unchanged. Refresh the derived
    # relationship view for projects created before multi-source plot references.
    stored_view = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='view' AND name='project_relations'"
    ).fetchone()
    if stored_view and "$.source.scan.sources" not in stored_view[0]:
        connection.execute("DROP VIEW project_relations")
        connection.execute(RELATION_VIEW)
