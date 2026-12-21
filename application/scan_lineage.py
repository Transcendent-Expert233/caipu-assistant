"""Read-only recovery of legacy peak intensity scales from fixed result identities."""
from application.project_processing import loads
from processing.scan_basis import KEY, TIME, background, infer, ratio, seconds


def stored_basis(data, version, details):
    memo = {}

    def resolve(ref, stack):
        if not ref or not ref.get("sha256"):
            return None
        if ref.get("spectrum"):
            row = data.spectra.records.spectrum(ref["spectrum"])
            return ("signal",) if row and row["sha256"] == ref["sha256"] else None
        key = ref.get("version")
        if not key or key in stack:
            return None
        if key not in memo:
            row = data.processing._result_row(key)
            memo[key] = (row["sha256"], walk(key, loads(row["record_json"]), stack | {key}))
        digest, basis = memo[key]
        return basis if digest == ref["sha256"] else None

    def walk(key, record, stack):
        meta = record.get("metadata", {})
        direct = infer(meta)
        if direct is not None or KEY in meta:
            return direct
        item = data.processing.sql.execute(
            """SELECT s.stage,i.input_json,i.parameters_json FROM processing_items i
               JOIN processing_steps s USING(step_id) WHERE i.result_version_id=?""", (key,)).fetchone()
        if not item:
            return None
        stage, refs, params = item[0], loads(item[1]), loads(item[2])
        if stage == "time_normalized":
            t = seconds(params.get("target_seconds"))
            return ("time", t) if t and meta.get("processing_stage") in TIME else None
        if stage == "workbook":
            return None
        primary = resolve(refs.get("primary"), stack)
        if stage == "peak":
            # An unrecorded derivation from a raw SPE is not a known raw scale.
            if refs.get("primary", {}).get("spectrum") and meta.get("processing_stage") not in {"raw","imported","cosmic_cleaned"}:
                return None
            return primary
        if stage == "smoothed":
            return primary
        if stage == "background_corrected":
            return background(primary, [resolve(v, stack) for role,v in refs.items() if role != "primary"])
        if stage == "reference_normalized":
            r = refs.get("reference", {})
            identifier = ("version:" + r["version"] if r.get("version") else
                          "spectrum:" + r["spectrum"] if r.get("spectrum") else None)
            return ratio(primary, resolve(r, stack), identifier)
        return None

    return walk(version, details, {version})
