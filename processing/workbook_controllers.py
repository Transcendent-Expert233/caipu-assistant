"""Controller provenance in workbook cells, never inferred from a filename."""
import json
import numbers
from processing.position_identity import FIELDS as PF,excel_fields,geometry,linked_summary
from processing.controller_identity import MODEL, SERIAL, BACKEND, SOURCE, DRIVERS, grouped_label
from processing.workbook_profile import key, numeric, opened, metadata_sheet

COLUMNS = (MODEL, SERIAL, BACKEND, SOURCE)
PLOT_HEADER = ("工作表", "图层", "源类别", "对象/版本 ID", "系列", "X 字段", "X 单位", "Y 字段", "Y 单位", "显示")


def controller_cells(record, *, origin="", aggregate=False):
    raw = record.get(MODEL)
    kind = raw.strip() if isinstance(raw, str) else ""
    backend = record.get(BACKEND)
    known = (kind in DRIVERS and (backend in (None, "") or backend == DRIVERS[kind])
             and record.get(SOURCE) != "conflict")
    if not known and not (aggregate and kind == "mixed" and backend in (None, "")):
        kind = "unknown"
    serial = record.get(SERIAL)
    if isinstance(serial, numbers.Real) and not isinstance(serial, bool):
        serial = str(int(serial)) if numeric(serial) and float(serial).is_integer() else ""
    if not isinstance(serial, str) or kind not in {"PRM1Z8", "ELL14K", "mixed"}:
        serial = ""
    if aggregate and " / " in serial:
        serial = ""  # a prior summary joined real serials; it is not a device serial
    return {**(excel_fields(record) if geometry(record) else {"linked_device_model":"unknown","linked_device_source":"conflict"} if record.get("linked_device_model")=="ESP301" else {}), MODEL: kind, SERIAL: serial.strip(), BACKEND: DRIVERS.get(kind, ""),
            SOURCE: (origin or record.get(SOURCE) or "workbook") if kind != "unknown" else "unknown"}


def header_map(headers):
    """An ambiguous duplicate is never a declaration."""
    names = [key(h) for h in headers]
    return {name: names.index(name) for name in (*COLUMNS,*PF) if names.count(name) == 1}


def row_controller(row, positions):
    return controller_cells({k: row[i] for k, i in positions.items() if i < len(row)}, origin="workbook_row")


def value_row(row, identity=()):
    return sum(numeric(v) for i, v in enumerate(row) if i not in identity) >= 2


def sheet_controllers(book, report):
    """Read declared provenance bound to an actual data sheet, not a global default."""
    candidates = {}
    allowed = set(report.get("sheets", book.sheetnames))

    def add(title, record):
        if isinstance(title, str) and title in allowed and not metadata_sheet(title):
            candidates.setdefault(title, []).append(controller_cells(record, origin="workbook_sheet", aggregate=True))

    if report.get("facets") == ["freeplot"] and "说明" in book.sheetnames:
        values = iter(book["说明"].values)
        first, header = next(values, ()), tuple(next(values, ()))
        if first and first[0] == "图层数据" and header[:len(PLOT_HEADER)] == PLOT_HEADER and header_map(header).get(MODEL) is not None:
            for row in values:
                if not row or not isinstance(row[0], str) or not row[0].startswith("图层_"):
                    break  # end of the ordered layer table; the generated guide follows
                # Only the exact first table writes the view flag and declared series.
                if len(row) > 9 and isinstance(row[9], bool) and row[4] not in (None, ""):
                    add(row[0], dict(zip(header, row)))

    if "Summary" in book.sheetnames and report["kind"] in {"spectra", "chi2", "historical_fit", "historical_polarization"}:
        values = iter(book["Summary"].values)
        header = [key(h) for h in next(values, ())]
        if header.count("sheet_name") == 1:
            for row in values:
                rec = {k: v for k, v in zip(header, row) if header.count(k) == 1}
                # Earlier native chi2 exports used metadata_json only. The
                # caller has already validated the actual chi2 sheet profile.
                if report["kind"] == "chi2" and rec.get(MODEL) in (None, "") and MODEL not in header and header.count("metadata_json") == 1:
                    raw = rec.get("metadata_json")
                    try:
                        meta = json.loads(raw) if isinstance(raw, str) else {}
                    except (ValueError, RecursionError):
                        meta = {}
                    if isinstance(meta, dict) and rec.get("channel") and rec.get("processing_stage") == "effective_chi2":
                        rec.update({k: meta[k] for k in COLUMNS if k in meta})
                if MODEL in rec:
                    add(rec.get("sheet_name"), rec)
    return {name: rows[0] if all(row == rows[0] for row in rows) else controller_cells({})
            for name, rows in candidates.items()}


def workbook_summary(path, report, checkpoint=None):
    """Compact sheet-level projection over actual data rows, preserving unknowns."""
    from processing.workbook_point_sources import read_points, aggregate
    with opened(path) as book:
        declared = sheet_controllers(book, report)
        result = []
        for sheet in book:
            if checkpoint:
                checkpoint()
            title = sheet.title
            if title == "说明" or (report.get("facets") == ["freeplot"] and not title.startswith("图层_")):
                continue
            trace = read_points(book, title)
            if trace is not None:
                result.append({"name":title, **aggregate(trace.points)})
                continue
            rows = iter(sheet.values)
            headers = tuple(next(rows, ()))
            has_model = MODEL in map(key, headers)
            if metadata_sheet(title) and not has_model:
                continue
            pos = header_map(headers)
            models = set(); linked=set()
            serials = set()
            identities = set(pos.values())
            for i, row in enumerate(rows):
                if checkpoint and i % 128 == 0:
                    checkpoint()
                if not value_row(row, identities):
                    continue
                if not has_model:
                    entry = declared.get(title, controller_cells({}))
                else:
                    entry = row_controller(row, pos)
                models.add(entry[MODEL]);linked.add("ESP301" if geometry(entry) else entry[MODEL])
                if entry[SERIAL]:
                    serials.add(entry[SERIAL])
                if not has_model:  # one whole-sheet declaration, no per-row column
                    break
            if not models:
                if metadata_sheet(title):
                    continue
                models.add("unknown")
            model = "mixed" if "mixed" in models else grouped_label(models)
            result.append({"name": title, "linked_device_model":next(iter(linked)) if len(linked)==1 else "mixed" if linked else model, MODEL: model, SERIAL: next(iter(serials)) if len(serials)==1 and model not in {"mixed","unknown"} else "",
                           "waveplate_serial_numbers": sorted(serials),
                           SOURCE: "workbook_row" if has_model and model != "unknown" else
                                   "workbook_sheet" if model != "unknown" else "unknown"})
    return result


def literal_columns(sheet, fields=COLUMNS):
    """Keep source strings as data, never new executable cells in Excel."""
    for col in sheet.iter_cols():
        if col and col[0].value in fields:
            for cell in col[1:]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
