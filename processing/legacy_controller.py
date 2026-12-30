"""Recognise *bound* older Caipu waveplate acquisition records, not loose angle labels."""
import math
import re
from pathlib import PureWindowsPath

_APPS = {"采谱小助手", "caipuassistant", "caipu assistant"}
_VER = re.compile(r"(?:(采谱小助手|caipuassistant|caipu assistant)\s*[-:]?\s*)?v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:[_-](?:alpha|beta|gamma|rc)\d*)?", re.I)
_VERSION_KEYS = ("app_version", "software_version", "program_version", "application_version", "version")
_PRODUCER_KEYS = ("app_name", "application_name", "software_name", "program_name", "producer", "generator")
_LINKED = {"waveplate", "prm1z8", "waveplate_scan"}
_ORDINARY = {"numbered", "normal", "ordinary", "none"}

def _leaf(v):
    return PureWindowsPath(str(v or "")).name.casefold()

def _finite(x):
    try:
        return not isinstance(x, bool) and math.isfinite(float(x))
    except (TypeError, ValueError, OverflowError):
        return False

def _explicitly_unavailable(s):
    # Historical Kinesis writer: movement checked, but the final readback failed.
    # A null is evidence only WITH the writer's marker, never a measured zero/target.
    return ("actual_angle_deg" in s and s["actual_angle_deg"] is None
            and s.get("actual_angle_source") == "unavailable"
            and s.get("actual_physical_angle_deg") is None)


def _scan(s):
    angles=s.get("angle_sequence_deg")
    if not isinstance(angles,list) or not (_finite(s.get("actual_angle_deg")) or _explicitly_unavailable(s)) or not _finite(s.get("target_angle_deg")):
        return False
    try:
        index=int(str(s["sequence_index"]))
        total=int(str(s["sequence_total"]))
        return (0 < index <= total == len(angles) and _finite(angles[index-1])
                and math.isclose(float(angles[index-1]),float(s["target_angle_deg"]),abs_tol=1e-7,rel_tol=0.0))
    except (KeyError,TypeError,ValueError,OverflowError):
        return False

def legacy_source(s, m):
    """Called only after pairing the SPE and its sidecar. Return a reason, never a version guess."""
    versions=set()
    branded=False
    modes=set()
    for doc in (s,m):
        for key in _PRODUCER_KEYS:
            if doc.get(key):
                if str(doc[key]).strip().casefold() not in _APPS: return None
                branded=True
        for key in _VERSION_KEYS:
            if not doc.get(key): continue
            match=_VER.fullmatch(str(doc[key]).strip())
            if not match: return None
            version=tuple(int(v) for v in match.groups()[1:])
            if version[0]!=0 and version[:2] not in {(1,0),(1,1)}: return None
            versions.add(version)
            branded |= bool(match[1])
        for key in ("acquisition_mode","capture_mode","mode"):
            if doc.get(key): modes.add(str(doc[key]).strip().casefold())
        # These fields belong to new controller-aware writers or to the separate Win7 producer.
        if any(key in doc for key in ("waveplate_controller_model","waveplate_controller_backend",
                                      "waveplate_controller","waveplate_controller_source","source_compatibility",
                                      "controller_script_version","actual_raw_angle_deg")): return None
    if len(versions)>1 or modes-_LINKED-_ORDINARY: return None
    # When a manifest accompanies the SPE, do not infer from contradictory identity/sequence rows.
    for key in ("spe_file","metadata_file","waveplate_serial_number","experiment_type_number","round_number",
                "sequence_index","sequence_total","target_angle_deg","actual_angle_deg"):
        left,right=s.get(key),m.get(key)
        if left in (None,"") or right in (None,""): continue
        if key in ("spe_file","metadata_file"):
            if _leaf(left)!=_leaf(right):return None
        elif key=="waveplate_serial_number":
            if str(left).strip()!=str(right).strip():return None
        elif not (_finite(left) and _finite(right) and math.isclose(float(left),float(right),rel_tol=0,abs_tol=1e-7)):
            return None
    if s.get("actual_angle_source") == "unavailable":
        if (not _explicitly_unavailable(s)
                or any(m.get(k) not in (None,"") for k in ("actual_angle_deg","actual_physical_angle_deg"))
                or m.get("actual_angle_source") not in (None,"","unavailable")):
            return None
    scan=_scan(s)
    if (not scan and (any(k in s for k in ("angle_sequence_deg","sequence_index","sequence_total"))
            or s.get("actual_angle_source") == "unavailable"
            or "actual_angle_deg" in s and not _finite(s["actual_angle_deg"]))):
        return None
    if modes & _ORDINARY:
        return None
    if branded and versions and (scan or modes & _LINKED):
        return "legacy_caipu_version_inferred"
    # Early writers often did not serialize APP_VERSION. Recognise their acquisition packet,
    # not a Kinesis serial prefix, guessed version, experiment folder or sample name.
    keys=("requested_base_name","requested_output_directory","output_directory","experiment_folder_name",
          "experiment_type_number","experiment_type_name","round_number","base_name","metadata_file","spe_file",
          "naming_mode","acquisition_summary","lightfield_experiment","exposure_time_meaning")
    if (not scan or not all(str(s.get(k) or "").strip() for k in keys)
            or not isinstance(s.get("waveplate_homed_before_run"),bool)
            or not _finite(s.get("settling_time_seconds"))
            or _leaf(s["metadata_file"]).rsplit(".",1)[0] != _leaf(s["spe_file"]).rsplit(".",1)[0]):
        return None
    return "legacy_caipu_version_inferred" if versions else "legacy_caipu_scan_format_inferred"
