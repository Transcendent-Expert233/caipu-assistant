"""Preview parent-directory imports and resolve each experiment explicitly."""

from utils.windows_paths import problem
from utils.windows_paths import children, disk, external, logical, resolved
from dataclasses import dataclass,field
import re
from pathlib import Path

from PySide6.QtWidgets import (QComboBox, QDialog, QLabel, QMessageBox, QVBoxLayout)
from gui.widgets.dialog_buttons import ChineseDialogButtonBox as QDialogButtonBox

from application.project_spectra import _choose_sidecar, _normal_directory, _sidecar_index, discover_spe
from processing.metadata_resolver import index_manifest_rows, inspect_sidecar_identity
from processing.spe_reader import load_sidecar_json
from infrastructure.project.files import ProjectError
from infrastructure.project.spectrum_files import CommittedCleanupPending


@dataclass
class Candidate:
    folder: Path
    number: str
    name: str
    paths: tuple
    warnings: list
    sidecars: tuple = ()
    auxiliary: tuple = ()
    manifests: tuple = ()
    history: tuple = ()
    workbook_profiles: dict = field(default_factory=dict)

    def __iter__(self):
        # Keep the existing plan tuple interface.
        return iter((self.folder, self.number, self.name, self.paths, self.warnings))


def folder_identity(value):
    leaf = str(value or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    match = re.fullmatch(r"(?:实验类型\s*)?(\d+)[-－_ ]+(.+)", leaf)
    return (str(int(match[1])) if match else "", match[2].strip() if match else leaf)


def metadata_identity(packet):
    parsed = folder_identity(packet.get("experiment_folder_name"))
    number = str(packet.get("experiment_type_number") or parsed[0]).strip()
    return (str(int(number)) if number.isdecimal() and int(number) > 0 else "",
            str(packet.get("experiment_type_name") or parsed[1]).strip())


_HISTORY_FOLDERS = ("cosmic_time_processed_", "background_corrected_", "smoothed_",
                    "reference_normalized_", "nonlinear_fit_", "peak_", "polarization_")


def ignored(name):
    value = name.casefold().strip()
    return (value.startswith(".") or value in {"aborted", "export", "exports", "导出", "回收站", "cache", "缓存","项目数据资产","交换数据","分析结果","backups"}
            or value.startswith(_HISTORY_FOLDERS))


def discover_history(folder, *, cancelled=None, on_error=None, include_plain=False, profiles=None):
    from openpyxl import load_workbook
    from processing.excel_io import WorkbookFormatError, workbook_content_errors
    from application.project_exports import EXCHANGE_FILES, PROFESSIONAL_FILES, is_analysis_export

    def recognized(directory):
        return directory.name.casefold().startswith(_HISTORY_FOLDERS) or is_analysis_export(directory)

    filenames = {"processing_results.xlsx", "fitting_results.xlsx", "peak_results.xlsx", "peak_search_results.xlsx",
                 "polarization_results.xlsx", "polarization_analysis_results.xlsx", "sample_effective_chi2.xlsx",
                 *EXCHANGE_FILES.values(), *(name for category in PROFESSIONAL_FILES.values() for name in category.values())}
    def listing(directory):
        try:
            return list(children(directory))
        except (OSError, ValueError) as exc:
            if on_error is None:
                raise
            on_error(problem("扫描目录失败", directory, exc))
            return []

    entries = listing(folder)
    candidates = [item for item in entries if not item.name.startswith(("~$",".")) and item.suffix.casefold() in {".xlsx",".xlsm"} and disk(item).is_file()]
    # General recursive scanning already visits ordinary directories. Only take ownership
    # of known export subtrees here, never descend into link targets or project storage.
    pending = [p for p in entries if _normal_directory(p) and (recognized(p) or p.name.casefold() in {"export","exports","导出"})]
    while pending:
        if cancelled and cancelled(): return
        node=pending.pop()
        for child in listing(node):
            if child.name.startswith((".", "~$")) or child.name.casefold() in {"aborted","cache","缓存","回收站","assets","项目数据资产","交换数据","分析结果","backups"}: continue
            if _normal_directory(child): pending.append(child)
            elif child.suffix.casefold() in {".xlsx",".xlsm"} and disk(child).is_file(): candidates.append(child)
    for path in sorted(set(candidates)):
        if cancelled and cancelled():
            return
        if disk(path).is_symlink():
            continue
        try:
            with disk(path).open("rb") as stream, workbook_content_errors():
                book = load_workbook(stream, read_only=True, data_only=True)
                try:
                    kind = _historical_workbook_kind(book)
                    if profiles is not None and hasattr(book,"_caipu_profile"):profiles[path]=book._caipu_profile
                finally:
                    book.close()
        except (OSError, WorkbookFormatError) as exc:
            if on_error is None:
                raise
            on_error(problem("检查历史 Excel 失败", path, exc))
            continue
        if kind or include_plain:
            yield path, kind or "plot"


def _historical_workbook_kind(book):
    from processing.excel_io import WorkbookFormatError

    from processing.workbook_profile import inspect_book
    info = inspect_book(book);book._caipu_profile=info
    return info["kind"] if info["kind"] != "plot" else None


def recommend_numbers(candidates, experiments):
    occupied = {int(row["number"]) for row in experiments}
    reserved = set(occupied)
    targets = []
    for group in candidates:
        number = int(group.number) if group.number else None
        if number and number not in reserved:
            reserved.add(number)
            targets.append(number)
        else:
            targets.append(None)
    next_free = 1
    for index, number in enumerate(targets):
        if number is None and (candidates[index].paths or candidates[index].history):
            while next_free in reserved:
                next_free += 1
            targets[index] = next_free
            reserved.add(next_free)
    return targets


def scan(parent, recursive, *, cancel=None, progress=None, include_plain=False):
    roots = [parent] if isinstance(parent, (str, Path)) else parent
    folders = {}
    found = []
    seen = set()
    roots = {external(p) for p in roots}
    for root in sorted(roots):
        def issue(message):
            found.append(Candidate(root, "", root.name, (), [message]))
        try:
            from infrastructure.project.files import file_info
            file_info(root)
            locations = [root] if recursive else [root, *(item for item in children(root)
                                               if _normal_directory(item) and not ignored(item.name))]
        except (ValueError, OSError, ProjectError) as exc:
            issue(problem("扫描目录失败", root, exc))
            continue
        paths = discover_spe(locations, recursive=recursive, on_error=issue,
            on_directory=lambda path: folders.setdefault(path, []),
            cancelled=cancel.is_set if cancel is not None else None, exclude_directory=ignored)
        for path in paths:
            if cancel is not None and cancel.is_set():
                return []
            if path not in seen:
                seen.add(path)
                folders.setdefault(path.parent, []).append(path)
    totals = [0, 0, 0, 0]
    for folder, paths in sorted(folders.items()):
        if cancel is not None and cancel.is_set():
            return []
        try:
            discovery_issues = []
            local = folder_identity(folder.name)
            sidecars = _sidecar_index(folder)
            manifest = index_manifest_rows(folder, on_error=lambda exc: discovery_issues.append(problem("读取采集清单", folder / "acquisition_manifest.csv", exc)))
            groups = {}
            paired = set()
            for path in paths:
                if cancel is not None and cancel.is_set():
                    return []
                warnings = []
                side = _choose_sidecar(path, sidecars)
                sources, matching, packet = [], None, {}
                verified_packet = {}
                if side is not None:
                    try:
                        packet = load_sidecar_json(path, sidecar_path=side, on_error=lambda exc: warnings.append(problem("读取配套 JSON", side, exc)))
                        if packet:
                            matching = side
                            paired.add(side)
                        if packet and not inspect_sidecar_identity(packet, path)[0]:
                            sources.append(("逐谱 JSON", metadata_identity(packet)))
                            verified_packet = packet
                        else:
                            warnings.append(f"{path.name}：JSON 无法验证或身份不符")
                    except (OSError, ValueError, TypeError) as exc:
                        warnings.append(f"{path.name}：{exc}")
                records = manifest.get(path.name.casefold(), ())
                if any(str(packet.get("status", "")).strip().casefold() in
                       {"aborted", "cancelled", "canceled", "interrupted", "failed", "running"}
                       for packet in [*records, verified_packet] if isinstance(packet, dict)):
                    continue
                for record in records:
                    sources.append(("采集清单", metadata_identity(record)))
                if local[0]:
                    sources.append(("目录", local))
                number = next((value[0] for _, value in sources if value[0]), "")
                name = next((value[1] for _, value in sources if value[1]), local[1])
                for i, caption, chosen in ((0, "原编号", number), (1, "名称", name)):
                    values = {value[i] for _, value in sources if value[i]}
                    if len(values) > 1:
                        evidence = "、".join(f"{kind}={value[i]}" for kind, value in sources if value[i])
                        warnings.append(f"{path.name}：{caption}有差异（{evidence}），建议 {chosen}")
                group = groups.setdefault((number, name), [[], [], []])
                group[0].append(path)
                group[1].extend(warnings)
                if matching:
                    group[2].append(matching)
            verified = [key for key in groups if key[0]]
            if len(verified) == 1:
                confirmed = groups[verified[0]]
                for key in [key for key in groups if not key[0]]:
                    items, notes, matched = groups.pop(key)
                    confirmed[0].extend(items)
                    confirmed[1].extend(notes)
                    confirmed[1].append(f"有 {len(items)} 条缺少可靠实验编号，建议随同目录唯一已识别实验导入，请核对。")
                    confirmed[2].extend(matched)
            if not groups:
                groups[local] = [[], ["未发现可导入的原始 SPE"], []]
            manifests = tuple(path for path in children(folder) if path.name.casefold() == "acquisition_manifest.csv")
            auxiliary = tuple(path for path in children(folder)
                              if disk(path).is_file() and path not in paired and path not in manifests
                              and path.suffix.casefold() != ".spe")
            totals[0] += len(paths)
            totals[1] += len(paired)
            totals[2] += len(manifests)
            totals[3] += len(auxiliary)
            if progress:
                progress(len(found)+1, len(folders), f"已发现 {totals[0]} 条 SPE · {totals[1]} 份逐谱 JSON · {totals[2]} 份清单 · {totals[3]} 份辅助文件")
            profiles={}
            history = tuple(discover_history(folder, profiles=profiles,include_plain=include_plain, on_error=discovery_issues.append, cancelled=cancel.is_set if cancel is not None else None))
            if discovery_issues:
                found.append(Candidate(folder, "", folder.name, (), discovery_issues))
            if not paths and not history and not local[0] and (folder in roots or folder.parent not in roots):
                continue
            for i, ((number, name), (items, notes, matched)) in enumerate(groups.items()):
                if i == 0 and (disk(folder / "aborted")).is_dir():
                    notes.append(f"排除 aborted 内 {sum(1 for p in children(folder / 'aborted') if p.suffix.casefold() == '.spe')} 条中断谱")
                shown = f"{int(number):02d}" if number else ""
                found.append(Candidate(folder, shown, name, tuple(items), notes, tuple(matched),
                                       auxiliary if i == 0 else (), manifests if i == 0 else (), history if i == 0 else (),profiles if i==0 else {}))
        except (ValueError, OSError, ProjectError) as exc:
            found.append(Candidate(folder, "", folder.name, (), [problem("扫描目录失败", folder, exc)]))
    return found


class BatchImportDialog(QDialog):
    def __init__(self, parent, candidates, experiments):
        from .data_workspace import set_row, table

        super().__init__(parent)
        self.setWindowTitle("导入实验类型文件夹")
        self.resize(960, 430)
        self.candidates = candidates
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("核对编号、名称与目标。保留已有数据，只有明确选择已有实验类型才会合并导入。"))
        self.grid = table(("源文件夹", "目标编号", "目标名称", "SPE 数", "目标实验类型", "识别状态 / 建议", "匹配 JSON", "清单", "辅助文件", "原编号"))
        self.grid.setRowCount(len(candidates))
        self.grid.setEditTriggers(self.grid.EditTrigger.DoubleClicked | self.grid.EditTrigger.EditKeyPressed)
        self.targets = []
        recommended = recommend_numbers(candidates, experiments)
        for i, (folder, number, name, paths, errors) in enumerate(candidates):
            warning = errors[0] if errors else ("无 SPE，跳过" if not paths else
                        "请填写正整数编号" if not number else
                        "编号已存在，请确认目标或允许共享编号" if any(str(e["number"]) == number.lstrip("0") for e in experiments) else "")
            set_row(self.grid, i, (str(folder), str(recommended[i] or ""), name, len(paths), "", warning, len(candidates[i].sidecars),
                                  len(candidates[i].manifests), len(candidates[i].auxiliary), number or "未知"))
            for column in (0, 3, 4, 5, 6, 7, 8, 9):
                item = self.grid.item(i, column)
                item.setFlags(item.flags() & ~item.flags().ItemIsEditable)
            target = QComboBox()
            target.addItem("跳过", "")
            target.addItem("新建实验类型", None)
            for row in experiments:
                if row["folder_available"] and not row["archived_at"]:
                    target.addItem(Path(row["folder_relpath"]).name, row["experiment_type_id"])
            available = bool(paths or candidates[i].history)
            target.setCurrentIndex(1 if available else 0)
            if not available:
                target.setEnabled(False)
            self.grid.setCellWidget(i, 4, target)
            self.targets.append(target)
        layout.addWidget(self.grid)
        from PySide6.QtWidgets import QPushButton
        details = QPushButton("查看所选分组文件与识别依据")
        details.clicked.connect(self.show_group)
        layout.addWidget(details)
        layout.addWidget(QLabel(f"{sum(bool(group.paths) for group in candidates)} 组候选 · "
                                f"{sum(len(group.paths) for group in candidates)} 条 SPE · "
                                f"{sum(len(group.sidecars) for group in candidates)} 份匹配 JSON"))
        self.same = QComboBox()
        for label, key in (("跳过同名文件", "skip"), ("自动重命名后导入", "rename"),
                           ("遇到同名文件时停止导入", "cancel")):
            self.same.addItem(label, key)
        layout.addWidget(self.same)
        from PySide6.QtWidgets import QCheckBox, QTableWidgetItem
        from PySide6.QtCore import Qt
        self.history = table(("导入的历史结果", "识别类别", "实验归属"))
        self.history.setMaximumHeight(142)
        self.resize(1070, 560)
        self.history_choices = []
        folder_groups = {}
        for group in candidates:
            if group.paths:
                folder_groups[group.folder] = folder_groups.get(group.folder, 0) + 1
        labels = {"plot":"普通 Excel（可选）","chi2_reference":"参考样品 χ²（手动）","spectra": "光谱处理", "peak": "区间寻峰", "chi2": "有效 χ²",
                  "historical_fit": "非线性拟合", "historical_polarization": "偏振分析"}
        for group_index, group in enumerate(candidates):
            for path, kind in group.history:
                index = self.history.rowCount()
                self.history.insertRow(index)
                item = QTableWidgetItem(f"{path.parent.name} / {path.name}")
                item.setToolTip(str(path))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked if kind=="plot" else Qt.CheckState.Checked)
                self.history.setItem(index, 0, item)
                self.history.setItem(index, 1, QTableWidgetItem(labels[kind]))
                chooser=QComboBox()
                info=group.workbook_profiles.get(path,{})
                for choice,label in labels.items():chooser.addItem(info.get("label",label) if choice==kind else label,choice)
                chooser.setCurrentIndex(chooser.findData(kind));chooser.setToolTip("；".join(info.get("evidence") or [])+"。可手动指定，登记前仍校验。")
                self.history.setCellWidget(index,1,chooser)
                affiliation = QComboBox()
                affiliation.addItem("按本组目标实验类型", "group")
                affiliation.addItem("未归属", "")
                if folder_groups.get(group.folder, 0) > 1:
                    affiliation.setCurrentIndex(1)
                for row in experiments:
                    affiliation.addItem(f"{row['number']:02d} · {row['name']}", row["experiment_type_id"])
                self.history.setCellWidget(index, 2, affiliation)
                self.history_choices.append((group_index, path, kind, affiliation))
        if self.history.rowCount():
            self.history.setColumnWidth(0, 460)
            self.history.setColumnWidth(1, 125)
            self.history.setColumnWidth(2, 225)
            layout.addWidget(self.history)
        self.shared = QCheckBox("允许相同编号对应不同名称的实验类型")
        self.duplicates = QCheckBox("即使内容相同，也作为新的独立光谱导入")
        layout.addWidget(self.shared)
        layout.addWidget(self.duplicates)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def show_group(self):
        from PySide6.QtWidgets import QPlainTextEdit
        i = self.grid.currentRow()
        if not 0 <= i < len(self.candidates):
            return
        group = self.candidates[i]
        dialog = QDialog(self)
        dialog.setWindowTitle("分组文件与识别依据")
        dialog.resize(780, 490)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        lines = [f"建议源实验类型：{group.number} · {group.name}"]
        for label, items in (("光谱", group.paths), ("逐谱 JSON", group.sidecars),
                             ("采集清单", group.manifests), ("辅助或未匹配文件", group.auxiliary)):
            lines += ["", label, *(path.name for path in items)]
        lines += ["", "识别提示", *group.warnings]
        text.setPlainText("\n".join(lines))
        layout.addWidget(text)
        dialog.exec()

    def history_request(self):
        from PySide6.QtCore import Qt
        selected = {}
        for index, (group, path, kind, affiliation) in enumerate(self.history_choices):
            if self.history.item(index, 0).checkState() == Qt.CheckState.Checked:
                selected.setdefault(group, []).append((path,self.history.cellWidget(index,1).currentData(),affiliation.currentData()))
        return selected

    def request(self):
        return [(folder, paths, errors, target.currentData(), self.grid.item(i, 1).text().strip(),
                 self.grid.item(i, 2).text().strip())
                for i, ((folder, _, _, paths, errors), target) in enumerate(zip(self.candidates, self.targets))]

    def accept(self):
        plan = self.request()
        for folder, _, _, key, number, name in plan:
            if key is None and (not number.isdecimal() or not 0 < int(number) <= 999999 or not name):
                QMessageBox.warning(self, "实验类型编号与名称", f"请填写有效编号与名称：{folder.name}")
                return
        selected = [(candidate, request) for candidate, request in zip(self.candidates, plan) if request[3] != ""]
        inputs = sum(len(item.paths) for item, _ in selected)
        matching = sum(len(item.sidecars) for item, _ in selected)
        skipped = sum(len(item.paths) for item, request in zip(self.candidates, plan) if request[3] == "")
        warning_groups = sum(bool(item.warnings) for item, _ in selected)
        if QMessageBox.question(self, "确认批量导入",
                                f"预定导入 {len(selected)} 组 / {inputs} 条 SPE，匹配 JSON {matching} 份。"
                                f"跳过 {skipped} 条，有提示的导入分组 {warning_groups} 个。") == QMessageBox.StandardButton.Yes:
            super().accept()


class BatchIssues(list):
    """Keep the compatible result tuple and give the dialog exact disjoint counts."""
    def __init__(self):
        super().__init__()
        from collections import Counter
        self.counts = Counter()

    def summary(self, succeeded, failed):
        c = self.counts
        parts = [f"成功导入 {succeeded} 条", f"重复跳过 {c['duplicate']} 条", f"失败 {failed} 条"]
        for key, label, unit in (("renamed", "其中重名后导入", "条"), ("name_conflict", "同名跳过", "条"),
                  ("cancelled", "遇重名取消", "条"), ("not_selected", "未选择", "条"), ("not_run", "停止后未处理", "条"),
                  ("committed_pending", "数据库已登记、文件待恢复", "条"), ("scan_failed", "目录/目录项扫描失败", "处"),
                  ("history_scan_failed", "历史 Excel 检查失败", "份"),
                  ("history_committed_pending", "历史 Excel 已登记待恢复", "份"),
                  ("history_not_run", "停止后未处理历史 Excel", "份"),
                  ("history_failed", "历史 Excel 导入失败", "份")):
            if c[key]:
                parts.append(f"{label} {c[key]} {unit}")
        return "；".join(parts) + "。"


def run_batch(service, plan, shared, duplicates, same, progress, *, cancel=None, history=None):
    files_ok = files_skipped = files_failed = stopped = 0
    targets = set()
    errors = BatchIssues()
    counts = errors.counts
    history = dict(history or {})
    for group_index, (folder, paths, issues, target, number, name) in enumerate(plan):
        errors.extend(issues)
        counts["scan_failed"] += sum(message.startswith(("扫描目录失败", "检查目录项失败")) for message in issues)
        counts["history_scan_failed"] += sum(message.startswith("检查历史 Excel 失败") for message in issues)
        results = history.pop(group_index, ()) if group_index in history else history.pop(folder, ())
        if target == "" or stopped or (cancel is not None and cancel.is_set()):
            if target != "":
                counts["history_not_run"] += len(results)
            files_skipped += len(paths)
            counts["not_selected" if target == "" else "not_run"] += len(paths)
            continue
        created = target is None
        outcomes = []
        has_history = False
        try:
            if created:
                target, warnings = service.add_experiment(int(number), name, accept_shared_number=shared)
                errors.extend(warnings)
            outcomes = service.import_spe(target, paths, same_name=same, duplicates=duplicates, progress=progress,
                                          cancelled=cancel.is_set if cancel is not None else None)
            if any(item.status in {"cancelled", "committed_pending"} for item in outcomes):
                counts["history_not_run"] += len(results)
                results = ()
            for index, (path, kind, *choice) in enumerate(results):
                if cancel is not None and cancel.is_set():
                    counts["history_not_run"] += len(results) - index
                    break
                try:
                    key = service.import_workbook(path, kind=kind, historical=kind not in ("plot","chi2_reference"))
                    affiliation = choice[0] if choice else "group"
                    if affiliation:
                        service.data.catalog.assign_workbook(key, target if affiliation == "group" else affiliation)
                        if affiliation == "group":
                            has_history = True
                    if has_history:
                        targets.add(target)
                except CommittedCleanupPending as exc:
                    counts["history_committed_pending"] += 1
                    counts["history_not_run"] += len(results) - index - 1
                    errors.append(problem("历史 Excel 已登记待恢复", path, exc))
                    if not choice or choice[0] == "group":
                        errors.append("重新打开项目后，请检查该工作簿的实验归属。")
                    stopped = True
                    break
                except (OSError, ProjectError, ValueError) as exc:
                    errors.append(problem("导入历史结果", path, exc))
                    counts["history_failed"] += 1
        except (OSError, ProjectError, ValueError) as exc:
            files_failed += len(paths)
            errors.append(problem("导入分组", folder, exc))
            continue
        finally:
            if (created and target is not None and not has_history and not stopped
                    and not any(item.status in {"imported", "committed_pending"} for item in outcomes)):
                service.discard_empty_batch_experiment(target)
        if cancel is not None and cancel.is_set():
            files_skipped += len(paths) - len(outcomes)
            counts["not_run"] += len(paths) - len(outcomes)
        for item in outcomes:
            counts[item.status] += 1
            if getattr(item, "renamed_to", ""):
                counts["renamed"] += 1
                errors.append(f"经选定策略重命名：{item.source} → {item.renamed_to}")
            if item.status == "imported":
                files_ok += 1
                targets.add(target)
                if item.message != "已登记":
                    errors.append(f"{item.source}：{item.message}")
            elif item.status == "committed_pending":
                stopped = True
                counts["not_run"] += len(paths) - len(outcomes)
                files_skipped += len(paths) - len(outcomes)
                errors.append(item.message)
            elif item.status == "failed":
                files_failed += 1
                errors.append(item.message)
            else:
                files_skipped += 1
                if item.status == "cancelled":
                    stopped = True
                    if not (cancel is not None and cancel.is_set()):
                        files_skipped += len(paths) - len(outcomes)
                        counts["not_run"] += len(paths) - len(outcomes)
                    errors.append(f"{folder.name}/{item.source.name}：遇到同名文件，已停止后续导入。")
    return len(targets), files_ok, files_skipped, files_failed, errors
