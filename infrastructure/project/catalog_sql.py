"""SQLite views for browsing existing research records and their stored references."""

CATALOG_VIEW = """
CREATE VIEW IF NOT EXISTS project_catalog
(id, kind, title, original, experiment, task, branch, stage, status, created_at, path, metadata, summary)
AS
SELECT s.spectrum_id, 'spectrum', s.display_filename, s.original_filename,
       e.name, '', '', 'raw', s.status, t.started_at, a.relative_path,
       coalesce(m.payload_json,'{}'), '{}'
FROM spectra s JOIN acquisition_tasks t ON t.acquisition_task_id=s.acquisition_task_id
JOIN experiment_types e ON e.experiment_type_id=t.experiment_type_id
JOIN data_assets a ON a.asset_id=s.raw_asset_id
LEFT JOIN spectrum_metadata m ON m.spectrum_id=s.spectrum_id AND m.source='resolved'
UNION ALL
SELECT v.result_version_id, CASE WHEN r.stage='peak' THEN 'peak' ELSE 'processing' END,
       coalesce(json_extract(d.record_json,'$.display_name'), s.display_filename, r.stage),
       coalesce(s.original_filename,''), coalesce(e.name,''), t.name, b.name, r.stage,
       CASE WHEN v.status='succeeded' THEN coalesce(a.availability_status,v.status) ELSE v.status END,
       v.created_at, coalesce(a.relative_path,''), coalesce(json_extract(d.record_json,'$.metadata'),'{}'),
       coalesce(json_extract(d.record_json,'$.extra.rows'),'[]')
FROM result_versions v JOIN processing_steps r ON r.step_id=v.step_id
JOIN processing_branches b ON b.branch_id=r.branch_id
JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id
LEFT JOIN processing_result_details d ON d.result_version_id=v.result_version_id
LEFT JOIN result_assets ra ON ra.result_version_id=v.result_version_id AND ra.role='spectrum' AND ra.position=0
LEFT JOIN data_assets a ON a.asset_id=ra.asset_id
LEFT JOIN spectra s ON s.spectrum_id=v.spectrum_id
LEFT JOIN acquisition_tasks q ON q.acquisition_task_id=s.acquisition_task_id
LEFT JOIN experiment_types e ON e.experiment_type_id=q.experiment_type_id
UNION ALL
SELECT p.version_id, p.kind,
       CASE p.kind WHEN 'ellipse' THEN '椭圆偏振分析' WHEN 'qwp' THEN 'QWP 旋性判断'
                   WHEN 'chi2' THEN '有效 χ² 计算' ELSE '多通道非线性拟合' END,
       '', '', '', '', p.kind, p.status, p.created_at, coalesce(a.relative_path,''),
       s.canonical_json,
       CASE p.kind WHEN 'fit' THEN json_object(
           'global_r2',json_extract(p.payload_json,'$.result.fields.global_r2'),
           'global_rmse',json_extract(p.payload_json,'$.result.fields.global_rmse'),
           'oscillators',json_extract(p.payload_json,'$.result.fields.oscillator_results'),
           'channels',json_extract(p.payload_json,'$.result.fields.channels'),
           'channel_results',json_extract(p.payload_json,'$.result.fields.channel_results'),
           'termination_reason',json_extract(p.payload_json,'$.result.fields.termination_reason'))
       ELSE coalesce(json_extract(p.payload_json,'$.results'),'[]') END
FROM professional_results p JOIN parameter_snapshots s ON s.snapshot_id=p.snapshot_id
LEFT JOIN data_assets a ON a.asset_id=p.asset_id
UNION ALL
SELECT w.workbook_id, 'workbook', a.original_filename, a.original_filename,
       '', '', '', w.import_kind, a.availability_status, w.imported_at,
       a.relative_path, w.parameters_json, w.summary_json
FROM legacy_workbooks w JOIN data_assets a ON a.asset_id=w.asset_id
UNION ALL
SELECT plot_id, 'plot', name, '', '', '', '', '', '', updated_at, '', '{}', '{}'
FROM plot_specs
UNION ALL
SELECT r.step_id, 'step', r.stage, '', '', t.name, b.name, r.stage, r.status, coalesce(r.started_at,''),
       '', s.canonical_json, json_object('message',r.error_summary,'run_sequence',r.run_sequence)
FROM processing_steps r JOIN processing_branches b ON b.branch_id=r.branch_id
JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id
JOIN parameter_snapshots s ON s.snapshot_id=r.snapshot_id
UNION ALL
SELECT b.branch_id,'branch',b.name,'','',t.name,b.name,'',b.status,b.created_at,'','{}','{}'
FROM processing_branches b JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id
UNION ALL
SELECT processing_task_id,'task',name,'','',name,'','',status,created_at,'','{}','{}' FROM processing_tasks
UNION ALL
SELECT a.acquisition_task_id,'acquisition',a.mode,'',e.name,'','',a.mode,a.status,a.started_at,'',
       s.canonical_json,json_object('message',a.error_summary)
FROM acquisition_tasks a JOIN experiment_types e ON e.experiment_type_id=a.experiment_type_id
JOIN parameter_snapshots s ON s.snapshot_id=a.snapshot_id
UNION ALL
SELECT experiment_type_id,'experiment',name,'',name,'','','',
       CASE WHEN archived_at IS NULL THEN 'available' ELSE 'archived' END,created_at,folder_relpath,
       json_object('experiment_type_number',number),'{}'
FROM experiment_types
"""

RELATION_VIEW = """
CREATE VIEW IF NOT EXISTS project_relations(source_id, target_id, role) AS
SELECT experiment_type_id, acquisition_task_id, 'experiment' FROM acquisition_tasks
UNION ALL SELECT acquisition_task_id,spectrum_id,'acquisition' FROM spectra
UNION ALL SELECT processing_task_id,branch_id,'task' FROM processing_branches
UNION ALL SELECT branch_id,step_id,'branch' FROM processing_steps
UNION ALL SELECT step_id,result_version_id,'output' FROM result_versions
UNION ALL SELECT spectrum_id,result_version_id,'raw' FROM result_versions WHERE spectrum_id IS NOT NULL
UNION ALL SELECT coalesce(spectrum_id,input_result_id),step_id,role FROM processing_step_inputs
UNION ALL
SELECT coalesce(json_extract(ref.value,'$.spectrum'),json_extract(ref.value,'$.version')), i.result_version_id, ref.key
FROM processing_items i, json_each(i.input_json) ref
WHERE i.result_version_id IS NOT NULL
UNION ALL
SELECT origin_result_id,branch_id,'origin' FROM processing_branches WHERE origin_result_id IS NOT NULL
UNION ALL
SELECT origin_step_id,branch_id,'origin_step' FROM processing_branch_sources WHERE origin_step_id IS NOT NULL
UNION ALL
SELECT ids.value,b.branch_id,'branch_raw' FROM processing_branch_sources b, json_each(b.raw_selection_json) ids
UNION ALL
SELECT retry_of,step_id,'retry' FROM processing_run_sources WHERE retry_of IS NOT NULL
UNION ALL
SELECT coalesce(processing_version_id,professional_version_id,workbook_id),version_id,role FROM professional_inputs
UNION ALL
SELECT json_extract(ref.value,'$.source.id'), p.plot_id,'plot_layer'
FROM plot_specs p,json_each(p.spec_json,'$.layers') ref
WHERE json_type(ref.value,'$.source.scan') IS NULL
UNION ALL
SELECT DISTINCT coalesce(json_extract(src.value,'$.processing'),json_extract(src.value,'$.workbook')),p.plot_id,'plot_layer'
FROM plot_specs p,json_each(p.spec_json,'$.layers') ref,json_each(ref.value,'$.source.scan.sources') src
"""
