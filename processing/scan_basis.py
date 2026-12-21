"""Provenance of a peak's intensity scale; never converts or rescales measurements."""
import hashlib
import json
from math import isfinite

import numpy as np

KEY = "peak_intensity_basis"
TIME = {"cosmic_time_normalized", "time_normalized", "direct_spe_auto_processed"}
RAW = {"raw", "imported", "cosmic_cleaned"}
def seconds_label(target):
    # Shortest round-trip representation: distinct nearby target values must
    # not become the same label merely because :g rounded to six digits.
    return repr(float(target)).removesuffix(".0")


def seconds(value):
    try:
        v = float(value)
        return v if not isinstance(value, bool) and isfinite(v) and v > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def validate(v):
    if not isinstance(v, (list, tuple)) or not v:
        return None
    if len(v) == 1 and v[0] == "signal":
        return ("signal",)
    if len(v) == 2 and v[0] == "time" and seconds(v[1]) is not None:
        return ("time", seconds(v[1]))
    if len(v) == 3 and v[0] == "ratio" and isinstance(v[2], str) and v[2]:
        numerator = validate(v[1])
        if numerator and numerator[0] in {"time", "signal"}:
            return ("ratio", numerator, v[2])
    return None


def encode(basis):
    return json.dumps(basis, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def infer(meta):
    """Only an actual target, not physical exposure or a default, can certify time basis."""
    stage = str(meta.get("processing_stage") or "").lower()
    supplied = meta.get("target_normalization_seconds")
    target = seconds(supplied)
    if supplied not in (None, "") and target is None:
        return None
    if KEY in meta:
        try:
            raw = meta[KEY]
            basis = validate(json.loads(raw) if isinstance(raw, str) else raw)
        except (TypeError, ValueError, RecursionError):
            return None
        if not basis:
            return None  # explicit unknown, e.g. incompatible backgrounds
        if stage in TIME and basis != ("time", target):
            return None
        if stage == "reference_normalized" and basis[0] != "ratio":
            return None
        if stage in RAW and basis[0] != "signal":
            return None
        numerator = basis[1] if basis[0] == "ratio" else basis
        if target is not None and numerator != ("time", target):
            return None
        return basis
    if stage in TIME and target:
        return ("time", target)
    if stage in RAW and target is None:
        return ("signal",)
    return None


def reference_id(record):
    meta = record.metadata
    for key, prefix in (("project_result_id","version:"), ("project_spectrum_id","spectrum:")):
        if meta.get(key):
            return prefix + str(meta[key])
    # Standalone work has no project identity. Fingerprint the actual axes and
    # denominator values already in memory, not a display name or a guessed path.
    digest = hashlib.sha256()
    for vector in (record.ir_wavenumber_cm, record.spectrum_for_stage()):
        arr = np.asarray(vector, dtype="<f8")
        digest.update(str(arr.shape).encode() + b":" + arr.tobytes())
    return "content:" + digest.hexdigest()


def ratio(numerator, denominator, identifier):
    if not numerator or not denominator or not identifier:
        return None
    if numerator[0] not in {"time", "signal"} or denominator[0] not in {"time", "signal"}:
        return None
    return ("ratio", numerator, identifier)


def background(primary, others):
    return primary if primary and all(b == primary for b in others) else None
