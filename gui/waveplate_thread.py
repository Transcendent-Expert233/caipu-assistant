# -*- coding: utf-8 -*-

"""电动波片架联动采谱后台线程。"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from utils.output_paths import unique_output_file
from processing.spe_reader import read_spe_laser_line_nm

from utils.acquisition_metadata import (
    append_manifest,
    create_safe_backups,
    discard_backups,
    move_aborted_file,
    restore_backups,
    utc_local_timestamp,
    write_json_atomic,
    reconcile_acquisition_nir_metadata,
)
from utils.acquisition_naming import (
    build_numbered_base_name,
    build_structured_tokens,
    format_angle_token,
    format_waveplate_angle_token,
    normalize_free_suffix,
    scan_next_round_number,
    validate_output_path,
)


class KinesisActionThread(QThread):
    result_ready = Signal(bool, str, object)

    def __init__(self, kinesis_controller, action, parent=None, **kwargs):
        super().__init__(parent)
        self.kinesis_controller = kinesis_controller
        self.action = str(action)
        self.kwargs = dict(kwargs)
        self.stop_event = threading.Event()

    def run(self):
        try:
            if self.action == "home":
                ok, message = self.kinesis_controller.home(
                    timeout_seconds=self.kwargs.get("timeout_seconds", 120.0),
                    **({"stop":self.stop_event} if getattr(self.kinesis_controller,"is_elliptec", False) is True else {})
                )
                position = None
                if ok:
                    try:
                        position = self.kinesis_controller.get_position()
                    except Exception:
                        pass
                self.result_ready.emit(bool(ok), str(message), position)
                return

            if self.action == "move":
                ok, message = self.kinesis_controller.move_to(
                    self.kwargs["angle_deg"],
                    timeout_seconds=self.kwargs.get("timeout_seconds", 120.0),
                    **({"stop":self.stop_event} if getattr(self.kinesis_controller,"is_elliptec", False) is True else {})
                )
                position = None
                if ok:
                    try:
                        position = self.kinesis_controller.get_position()
                    except Exception:
                        pass
                self.result_ready.emit(bool(ok), str(message), position)
                return

            self.result_ready.emit(False, f"未知 Kinesis 动作：{self.action}", None)
        except Exception as exc:
            self.result_ready.emit(
                False,
                f"Kinesis 动作发生异常：{type(exc).__name__}: {exc}",
                None,
            )


class StopLinkedAcquisitionThread(QThread):
    result_ready = Signal(bool, str)

    def __init__(self, lightfield_controller, kinesis_controller, parent=None):
        super().__init__(parent)
        self.lightfield_controller = lightfield_controller
        self.kinesis_controller = kinesis_controller

    def run(self):
        messages = []
        success = True

        # 机械 STOP 优先：Kinesis 的停止请求不进入普通运动任务队列，
        # 从而可以立即打断正在等待的异步 Home/MoveTo。即使内部状态尚未来得及
        # 标记为 moving，也让控制器自己检查真实运动状态，避免漏掉 STOP。
        try:
            if self.kinesis_controller.is_connected:
                ok, message = self.kinesis_controller.stop_motion(
                    timeout_seconds=8.0
                )
                messages.append(str(message))
                success = success and bool(ok)
            else:
                messages.append("所选波片架未连接，无需发送运动 STOP")
        except Exception as exc:
            success = False
            messages.append(
                f"停止所选波片架时发生异常：{type(exc).__name__}: {exc}"
            )

        try:
            if self.lightfield_controller.is_acquiring:
                ok, message = self.lightfield_controller.stop_acquisition()
                messages.append(str(message))
                success = success and bool(ok)
            else:
                messages.append("LightField 当前未在采谱，无需发送采谱 STOP")
        except Exception as exc:
            success = False
            messages.append(
                f"停止 LightField 时发生异常：{type(exc).__name__}: {exc}"
            )

        self.result_ready.emit(success, "；".join(messages))


class WaveplateScanThread(QThread):
    log_message = Signal(str)
    phase_changed = Signal(str)
    progress_changed = Signal(int, int, float, int)
    position_changed = Signal(float)
    duplicate_requested = Signal(dict)
    project_record = Signal(dict)
    result_ready = Signal(dict)

    def __init__(
        self,
        lightfield_controller,
        kinesis_controller,
        request,
        parent=None,
        *,
        project_plan=None,
    ):
        super().__init__(parent)
        self.lightfield_controller = lightfield_controller
        self.kinesis_controller = kinesis_controller
        self.request = dict(request)
        self.project_plan = project_plan

        self._stop_event = threading.Event()
        self._duplicate_event = threading.Event()
        self._duplicate_lock = threading.Lock()
        self._duplicate_response = None

    def _log(self, message):
        self.log_message.emit(str(message))

    def request_stop(self):
        self._stop_event.set()
        with self._duplicate_lock:
            if self._duplicate_response is None:
                self._duplicate_response = {"action": "cancel"}
        self._duplicate_event.set()

    def provide_duplicate_resolution(self, response):
        with self._duplicate_lock:
            self._duplicate_response = dict(response or {"action": "cancel"})
        self._duplicate_event.set()

    def _wait_duplicate_resolution(self, payload):
        with self._duplicate_lock:
            self._duplicate_response = None
        self._duplicate_event.clear()
        self.duplicate_requested.emit(dict(payload))

        while not self._duplicate_event.wait(0.2):
            if self._stop_event.is_set():
                return {"action": "cancel"}

        with self._duplicate_lock:
            return dict(self._duplicate_response or {"action": "cancel"})

    def _interruptible_sleep(self, seconds):
        deadline = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < deadline:
            if self._stop_event.wait(min(0.1, max(0.0, deadline - time.monotonic()))):
                return False
        return not self._stop_event.is_set()

    def _suffix_for_angle(self, angle_deg):
        naming_mode = str(self.request.get("naming_mode", "structured"))
        angle_token = format_waveplate_angle_token(
            angle_deg,
            self.request.get("waveplate_type_token", ""),
        )

        if naming_mode == "structured":
            tokens = build_structured_tokens(
                dict(self.request.get("structured_values", {}))
            )
            if bool(self.request.get("include_dynamic_angle", True)):
                tokens.append(angle_token)
            return "-".join(token for token in tokens if token)

        suffix = normalize_free_suffix(self.request.get("free_suffix", ""))
        if bool(self.request.get("auto_append_angle_free", True)):
            suffix = f"{suffix}-{angle_token}" if suffix else angle_token
        return normalize_free_suffix(suffix)

    def _resolve_duplicate(self, folder, base_name, angle_deg, index, total, capture=None):
        folder = Path(folder)

        while True:
            target_spe = folder / f"{base_name}.spe"
            target_json = folder / f"{base_name}.json"
            occupied = capture.occupied(base_name) if capture is not None else (
                target_spe.exists() or target_json.exists()
            )
            if not occupied:
                return base_name, {}

            response = self._wait_duplicate_resolution(
                {
                    "folder": str(folder),
                    "base_name": base_name,
                    "angle_deg": float(angle_deg),
                    "index": int(index),
                    "total": int(total),
                    "existing_files": [
                        str(path)
                        for path in (target_spe, target_json)
                        if path.exists()
                    ],
                }
            )
            action = str(response.get("action", "cancel"))

            if action == "cancel":
                return None, {}

            if action == "overwrite":
                if capture is not None:
                    return None, {}
                backup_map = create_safe_backups([target_spe, target_json])
                for original_text, backup_text in backup_map.items():
                    self._log(
                        "安全覆盖：已临时移走旧文件 "
                        f"{Path(original_text).name} → {Path(backup_text)}"
                    )
                return base_name, backup_map

            if action == "rename":
                candidate = str(response.get("base_name", "")).strip()
                if not candidate:
                    continue
                candidate_spe = folder / f"{candidate}.spe"
                candidate_json = folder / f"{candidate}.json"
                occupied = capture.occupied(candidate) if capture is not None else (
                    candidate_spe.exists() or candidate_json.exists()
                )
                if occupied:
                    base_name = candidate
                    continue
                return candidate, {}

    def _finalize_one(self, result, acquisition_request, metadata):
        output_folder = Path(acquisition_request["output_directory"])
        base_name = str(acquisition_request["base_name"])
        backup_map = dict(acquisition_request.get("backup_map", {}))
        status = str(result.get("status", "error"))
        message = str(result.get("message", ""))
        actual_file_text = str(result.get("actual_file", "") or "")

        metadata = dict(metadata)
        metadata.update(
            {
                "timestamp": utc_local_timestamp(),
                "status": status,
                "message": message,
                "requested_base_name": base_name,
                "requested_output_directory": str(output_folder),
                "spe_file": actual_file_text,
                "metadata_file": "",
            }
        )

        try:
            if status == "success":
                if not actual_file_text:
                    raise RuntimeError("LightField 返回成功但没有实际 SPE 文件路径")

                actual_file = Path(actual_file_text)
                if not actual_file.exists():
                    raise FileNotFoundError(f"实际 SPE 文件不存在：{actual_file}")

                expected_file = output_folder / f"{base_name}.spe"
                try:
                    laser_line = read_spe_laser_line_nm(actual_file)
                    nir_message = reconcile_acquisition_nir_metadata(
                        metadata,
                        laser_line,
                    )
                    if nir_message:
                        self._log(nir_message)
                except Exception as laser_exc:
                    nir_message = reconcile_acquisition_nir_metadata(
                        metadata,
                        None,
                    )
                    self._log(
                        "警告：无法从 SPE 读取 Laser Line："
                        f"{type(laser_exc).__name__}: {laser_exc}"
                    )
                    if nir_message:
                        self._log(nir_message)
                metadata_path = actual_file.with_suffix(".json")
                metadata["metadata_file"] = str(metadata_path)
                write_json_atomic(metadata_path, metadata)
                self._log(f"已保存采谱元数据：{metadata_path.name}")
                append_manifest(output_folder, metadata)

                if backup_map and actual_file.resolve() != expected_file.resolve():
                    self._log(
                        "实际保存名称与预期名称不同，将恢复覆盖前原文件以保护旧数据。"
                    )
                    for item in restore_backups(backup_map, remove_new_files=False):
                        self._log(item)
                else:
                    for item in discard_backups(backup_map):
                        self._log(item)

            elif status == "aborted":
                if actual_file_text:
                    moved = move_aborted_file(actual_file_text, output_folder)
                    if moved is not None:
                        metadata["spe_file"] = str(moved)
                        self._log(f"中止文件已移动到 aborted：{moved.name}")

                for item in restore_backups(backup_map):
                    self._log(item)

                aborted_folder = output_folder / "aborted"
                aborted_folder.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                metadata_path = unique_output_file(
                    aborted_folder,
                    f"{base_name}-aborted-{stamp}",
                    ".json",
                )
                metadata["metadata_file"] = str(metadata_path)
                write_json_atomic(metadata_path, metadata)
                append_manifest(output_folder, metadata)

            else:
                expected_file = output_folder / f"{base_name}.spe"
                if expected_file.exists() and not backup_map:
                    moved = move_aborted_file(expected_file, output_folder)
                    if moved is not None:
                        metadata["spe_file"] = str(moved)
                        self._log(f"失败文件已移动到 aborted：{moved.name}")

                for item in restore_backups(backup_map):
                    self._log(item)
                append_manifest(output_folder, metadata)

        except Exception as exc:
            cleanup_message = (
                "采谱结束后的文件/元数据处理失败："
                f"{type(exc).__name__}: {exc}"
            )
            self._log(cleanup_message)
            result["status"] = "error"
            result["message"] = f"{message}；{cleanup_message}"
            metadata["status"] = "error"
            metadata["message"] = result["message"]
            try:
                for item in restore_backups(backup_map):
                    self._log(item)
            except Exception:
                pass

        result["metadata"] = metadata
        return result

    def run(self):
        plan = self.project_plan
        if plan and plan.gate:
            try:
                with plan.gate.authorize(plan.token):
                    self._run_owned()
            finally:
                plan.gate.release(plan.token)
        else:
            self._run_owned()

    def _run_owned(self):
        if self.project_plan is None:
            self._run_scan()
            return

        from application.project_capture import ProjectCaptureRun

        try:
            with ProjectCaptureRun(self.project_plan, log=self._log, report_record=self.project_record.emit) as capture:
                self._run_scan(capture)
        except Exception as exc:
            self.result_ready.emit({"status": "error", "message": f"项目联动采谱失败：{exc}", "records": []})

    def _run_scan(self, capture=None):
        angles = [float(value) for value in self.request.get("angles", [])]
        ell = getattr(self.kinesis_controller, "is_elliptec", False) is True
        identity = {"waveplate_controller_model":"ELL14K" if ell else "PRM1Z8",
                    "waveplate_controller_backend":"elliptec" if ell else "kinesis",
                    "waveplate_controller_source":"acquisition_task"}
        total = len(angles)
        folder = Path(self.request["output_directory"])
        experiment_type = int(self.request["experiment_type_number"])
        round_mode = str(self.request.get("round_mode", "auto"))
        settle_seconds = float(self.request.get("settle_seconds", 0.5))

        records = []
        completed = 0
        failed = 0
        aborted = False
        final_message = ""
        active_backup_map = {}
        legacy_output_task = None

        if not angles:
            self.result_ready.emit(
                {
                    "status": "error",
                    "message": "角度序列为空",
                    "records": [],
                }
            )
            return

        try:
            if self._stop_event.is_set():
                aborted = True
                final_message = "用户在 Homing 开始前终止了联动采谱"
                raise RuntimeError(final_message)

            if capture is not None:
                capture.begin_output(self.lightfield_controller)
            else:
                from uuid import uuid4
                task=str(uuid4())
                note=self.lightfield_controller.begin_output_session(task)
                legacy_output_task=task
                if note:self._log(note)
            self.phase_changed.emit("正在执行联动采谱前 Homing...")
            self._log("开始联动采谱前 Homing...")
            if self._stop_event.is_set():
                aborted = True
                final_message = "用户在 Homing 开始前终止了联动采谱"
                raise RuntimeError(final_message)
            ok, message = self.kinesis_controller.home(
                timeout_seconds=self.request.get("home_timeout_seconds", 120.0), **({"stop":self._stop_event} if ell else {})
            )
            self._log(message)
            if not ok or self._stop_event.is_set():
                aborted = self._stop_event.is_set()
                final_message = message
                raise RuntimeError(message)

            try:
                home_position = self.kinesis_controller.get_position()
                self.position_changed.emit(float(home_position))
            except Exception:
                if ell:
                    raise

            if round_mode == "manual":
                next_round = int(self.request.get("manual_round_start", 1))
            else:
                start = int(self.request.get("auto_round_start", 1))
                next_round = capture.next_round(start) if capture is not None else scan_next_round_number(
                    folder, experiment_type, start_number=start,
                )

            for sequence_index, angle_deg in enumerate(angles, start=1):
                if self._stop_event.is_set():
                    aborted = True
                    final_message = "用户终止了联动采谱"
                    break

                self.progress_changed.emit(
                    sequence_index,
                    total,
                    float(angle_deg),
                    int(next_round),
                )

                suffix = self._suffix_for_angle(angle_deg)
                base_name = build_numbered_base_name(
                    experiment_type,
                    next_round,
                    suffix,
                )

                path_problems = validate_output_path(folder, base_name)
                if path_problems:
                    failed += 1
                    final_message = "；".join(path_problems)
                    records.append(
                        {
                            "angle_deg": angle_deg,
                            "round_number": next_round,
                            "status": "error",
                            "message": final_message,
                        }
                    )
                    break

                self.phase_changed.emit(
                    f"第 {sequence_index}/{total} 个角度：准备文件名"
                )
                resolved_name, backup_map = self._resolve_duplicate(
                    folder,
                    base_name,
                    angle_deg,
                    sequence_index,
                    total,
                    capture,
                )
                if resolved_name is None:
                    aborted = True
                    final_message = "用户取消了重名处理，联动采谱已终止"
                    break
                base_name = resolved_name
                active_backup_map = dict(backup_map)

                if self._stop_event.is_set():
                    for item in restore_backups(backup_map):
                        self._log(item)
                    active_backup_map = {}
                    aborted = True
                    final_message = "用户终止了联动采谱"
                    break

                self.phase_changed.emit(
                    f"第 {sequence_index}/{total} 个角度：移动到 {angle_deg:.3f}°"
                )
                self._log(
                    f"正在移动到 {angle_deg:.3f}°（第 {sequence_index}/{total} 个角度）..."
                )
                if self._stop_event.is_set():
                    for item in restore_backups(backup_map):
                        self._log(item)
                    active_backup_map = {}
                    aborted = True
                    final_message = "用户在波片架移动开始前终止了联动采谱"
                    break
                if capture is not None:
                    self.lightfield_controller.check_output_idle()
                ok, move_message = self.kinesis_controller.move_to(
                    angle_deg,
                    timeout_seconds=self.request.get("move_timeout_seconds", 120.0),
                    **({"stop":self._stop_event} if ell else {"preserve_logical_path":True}),
                )
                self._log(move_message)
                if not ok or self._stop_event.is_set():
                    for item in restore_backups(backup_map):
                        self._log(item)
                    active_backup_map = {}
                    aborted = self._stop_event.is_set()
                    failed += 0 if aborted else 1
                    final_message = move_message
                    records.append(
                        {
                            "angle_deg": angle_deg,
                            "round_number": next_round,
                            "status": "aborted" if aborted else "error",
                            "message": move_message,
                        }
                    )
                    break

                actual_angle_source = "device_readback"
                try:
                    raw_angle = (self.kinesis_controller.read_at(angle_deg) if ell else self.kinesis_controller.get_position())
                    actual_angle = float(raw_angle) % 360 if ell else float(raw_angle)
                    self.position_changed.emit(actual_angle)
                except Exception as exc:
                    if ell:
                        raise
                    raw_angle = actual_angle = None
                    actual_angle_source = "unavailable"
                    self._log(
                        f"警告：目标角度 {angle_deg:.3f}° 已通过运动到位检查，"
                        f"但采集前实际角度读回失败；元数据将记录为空。{type(exc).__name__}: {exc}"
                    )

                self.phase_changed.emit(
                    f"已到达 {angle_deg:.3f}°，等待稳定 {settle_seconds:.3f} s"
                )
                if not self._interruptible_sleep(settle_seconds):
                    for item in restore_backups(backup_map):
                        self._log(item)
                    active_backup_map = {}
                    aborted = True
                    final_message = "稳定等待阶段被用户终止"
                    break

                metadata = dict(self.request.get("metadata_base", {}))
                metadata.update(
                    {
                        "round_number": int(next_round),
                        "base_name": base_name,
                        "naming_suffix": (
                            str(base_name).split("-", 2)[2]
                            if len(str(base_name).split("-", 2)) >= 3
                            else ""
                        ),
                        "output_directory": str(folder),
                        "waveplate_serial_number": str(
                            self.kinesis_controller.serial_number
                        ),
                        "waveplate_type": str(
                            self.request.get("waveplate_type_token", "")
                        ),
                        "waveplate_homed_before_run": True,
                        "angle_selection_mode": self.request.get(
                            "angle_selection_mode", "range"
                        ),
                        "angle_sequence_deg": angles,
                        "sequence_index": sequence_index,
                        "sequence_total": total,
                        # target_angle_deg 保持用户输入的连续逻辑角，兼容旧分析流程。
                        # Kinesis RotationalRange 的实际位置则记录为 0~360° 物理角。
                        "target_angle_deg": float(angle_deg),
                        "target_logical_angle_deg": float(angle_deg),
                        "target_physical_angle_deg": float(angle_deg) % 360.0,
                        "actual_angle_deg": actual_angle,
                        **identity, "actual_raw_angle_deg": raw_angle,
                        "actual_angle_source": actual_angle_source,
                        "actual_physical_angle_deg": actual_angle,
                        "settling_time_seconds": settle_seconds,
                    }
                )

                acquisition_request = {
                    "output_directory": str(folder),
                    "base_name": base_name,
                    "shutter_mode": self.request["shutter_mode"],
                    "exposure_seconds": self.request["exposure_seconds"],
                    "exposures_per_frame": self.request["exposures_per_frame"],
                    "combination_mode": self.request["combination_mode"],
                    "frames_to_store": self.request["frames_to_store"],
                    "backup_map": backup_map,
                    "metadata": metadata,
                }

                self.phase_changed.emit(
                    f"第 {sequence_index}/{total} 个角度：正在采谱"
                )
                self._log(
                    f"开始采集 {angle_deg:.3f}°：{base_name}.spe"
                )
                if capture is not None:
                    result = capture.acquire(self.lightfield_controller, acquisition_request,
                                             stop_event=self._stop_event)
                else:
                    result = self.lightfield_controller.acquire_numbered_spectrum(
                        acquisition_request,
                        log_callback=self._log,
                    )
                    result = self._finalize_one(result, acquisition_request, metadata)
                active_backup_map = {}

                status = str(result.get("status", "error"))
                records.append(
                    {
                        "angle_deg": angle_deg,
                        **identity, "waveplate_serial_number":str(self.kinesis_controller.serial_number),
                        "actual_raw_angle_deg":raw_angle, "actual_physical_angle_deg":actual_angle,
                        "target_logical_angle_deg":float(angle_deg), "target_physical_angle_deg":angle_deg % 360,
                        "actual_angle_deg": actual_angle,
                        "round_number": next_round,
                        "base_name": base_name,
                        "status": status,
                        "message": str(result.get("message", "")),
                        "spe_file": str(result.get("actual_file", "") or ""),
                    }
                )

                if status == "success":
                    completed += 1
                    if round_mode == "manual":
                        next_round += 1
                    else:
                        next_round = capture.next_round(next_round + 1) if capture is not None else (
                            scan_next_round_number(folder, experiment_type, start_number=next_round + 1)
                        )
                    continue

                if status == "aborted":
                    aborted = True
                else:
                    failed += 1
                final_message = str(result.get("message", ""))
                break

            if completed == total:
                status = "success"
                final_message = f"联动采谱完成：{completed}/{total} 个角度全部成功"
            elif aborted:
                status = "aborted"
                final_message = final_message or (
                    f"联动采谱已终止，成功完成 {completed}/{total} 个角度"
                )
            else:
                status = "error"
                final_message = final_message or (
                    f"联动采谱未完成，成功 {completed}/{total}，失败 {failed}"
                )

        except Exception as exc:
            if active_backup_map:
                try:
                    for item in restore_backups(active_backup_map):
                        self._log(item)
                except Exception:
                    pass
                active_backup_map = {}

            if self._stop_event.is_set():
                status = "aborted"
                aborted = True
                final_message = final_message or "联动采谱已由用户终止"
            else:
                status = "error"
                final_message = final_message or (
                    f"联动采谱发生异常：{type(exc).__name__}: {exc}"
                )
                self._log(final_message)

        summary = {**identity,
            "timestamp": utc_local_timestamp(),
            "status": status,
            "message": final_message,
            "waveplate_serial_number": str(self.kinesis_controller.serial_number),
            "angle_sequence_deg": angles,
            "planned_count": total,
            "completed_count": completed,
            "failed_count": failed,
            "aborted": aborted,
            "output_directory": str(folder),
            "records": records,
        }

        if capture is not None:
            capture.finish(summary)
        elif legacy_output_task is not None:
            try:
                notice=self.lightfield_controller.finish_output_session(legacy_output_task)
            except Exception as exc:
                notice="手动保存设置尚未恢复，请核对并重试断开："+str(exc)
            summary["message"]+="；"+notice
            self._log(notice)
        try:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            summary_path = unique_output_file(
                folder,
                f"waveplate_scan_summary_{stamp}",
                ".json",
            )
            write_json_atomic(summary_path, summary)
            summary["summary_file"] = str(summary_path)
            self._log(f"已保存联动任务汇总：{summary_path.name}")
        except Exception as exc:
            self._log(
                f"保存联动任务汇总失败：{type(exc).__name__}: {exc}"
            )

        self.phase_changed.emit(summary["message"])
        self.result_ready.emit(summary)
