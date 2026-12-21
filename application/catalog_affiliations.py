"""Project experiment memberships derived from persisted input identities."""

from collections import defaultdict, deque

from application.project_processing import loads


def experiment_affiliations(sql):
    source_sets = defaultdict(set)
    direct = {}
    step_outputs = defaultdict(list)
    fallback = {}
    for identifier, experiment in sql.execute(
        "SELECT spectrum_id,experiment_type_id FROM spectra JOIN acquisition_tasks USING(acquisition_task_id)"
    ):
        direct[identifier] = experiment
    for identifier, experiment in sql.execute("SELECT acquisition_task_id,experiment_type_id FROM acquisition_tasks"):
        direct[identifier] = experiment
    for identifier, in sql.execute("SELECT experiment_type_id FROM experiment_types"):
        direct[identifier] = identifier
    for workbook, experiment in sql.execute(
            "SELECT workbook_id,experiment_type_id FROM workbook_experiments UNION ALL "
            "SELECT workbook_id,experiment_type_id FROM workbook_additional_experiments"):
        source_sets[workbook].add(experiment)
    for identifier, step, raw in sql.execute("SELECT result_version_id,step_id,spectrum_id FROM result_versions"):
        step_outputs[step].append(identifier)
        fallback[identifier] = raw
    for identifier, step, packet in sql.execute(
        "SELECT result_version_id,step_id,input_json FROM processing_items WHERE result_version_id IS NOT NULL"
    ):
        references = loads(packet)
        primary = references.get("primary")
        for ref in primary if isinstance(primary, list) else [primary]:
            if isinstance(ref, dict):
                source = ref.get("version") or ref.get("spectrum")
                if source:
                    source_sets[identifier].add(source)
    for source, destination, role in sql.execute(
        """SELECT source_id,target_id,role FROM project_relations
           WHERE source_id IS NOT NULL AND target_id IS NOT NULL
             AND role IN ('primary','branch_raw','origin','plot_layer')"""
    ):
        # Per-result primary references are already loaded above. Never add a
        # whole step's batch to each result independently.
        source_sets[destination].add(source)
    for identifier, p, v, w in sql.execute(
        "SELECT version_id,processing_version_id,professional_version_id,workbook_id FROM professional_inputs"
    ):
        source = p or v or w
        if source:
            source_sets[identifier].add(source)
    workbook_steps = dict(sql.execute(
        """SELECT p.step_id,json_extract(s.canonical_json,'$.workbook_id')
           FROM processing_steps p JOIN parameter_snapshots s USING(snapshot_id)
           WHERE p.stage='workbook'"""
    ))
    recorded_step_inputs = {step for step in step_outputs if source_sets[step]}
    for step, branch, count in sql.execute(
        """SELECT p.step_id,p.branch_id,(SELECT count(*) FROM processing_steps q WHERE q.branch_id=p.branch_id)
           FROM processing_steps p"""
    ):
        if not source_sets[step] and count == 1:
            source_sets[step].update(source_sets[branch])

    for step, outputs in step_outputs.items():
        for identifier in outputs:
            if source_sets[identifier]:
                continue
            if workbook_steps.get(step):
                source_sets[identifier].add(workbook_steps[step])
            elif len(outputs) == 1 and step in recorded_step_inputs:
                source_sets[identifier].update(source_sets[step])
            elif fallback[identifier]:
                source_sets[identifier].add(fallback[identifier])
            elif len(outputs) == 1:
                source_sets[identifier].update(source_sets[step])
        source_sets[step].update(outputs)
    downstream = defaultdict(set)
    for target, sources in source_sets.items():
        for source in sources:
            downstream[source].add(target)
    memberships = {key: {experiment} for key, experiment in direct.items()}
    pending = deque(direct)
    while pending:
        source = pending.popleft()
        for target in downstream[source]:
            members = memberships.setdefault(target, set())
            addition = memberships[source] - members
            if addition:
                members.update(addition)
                pending.append(target)
    return {key: frozenset(members) for key, members in memberships.items()}
