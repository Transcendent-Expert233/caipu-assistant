# -*- coding: utf-8 -*-

from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QThread, Signal

from utils.output_paths import unique_output_file

from processing.spe_reader import read_spe_laser_line_nm

from utils.acquisition_metadata import (
    append_manifest,
    discard_backups,
    move_aborted_file,
    restore_backups,
    utc_local_timestamp,
    write_json_atomic,
    reconcile_acquisition_nir_metadata,
)


class NumberedAcquisitionThread(QThread):
    log_message = Signal(str)
    result_ready = Signal(dict)
    project_record = Signal(dict)

    def __init__(self, lightfield_controller, request, parent=None, *, project_plan=None):
        super().__init__(parent)
        self.lightfield_controller = lightfield_controller
        self.request = dict(request)
        self.project_plan = project_plan
        self.project_stop = Event()

    def request_project_stop(self):
        self.project_stop.set()

    def _log(self, message):
        self.log_message.emit(str(message))

    def run(self):
        if self.project_plan is not None:
            plan = self.project_plan
            if plan.gate:
                try:
                    with plan.gate.authorize(plan.token):
                        self._run_project()
                finally:
                    plan.gate.release(plan.token)
            else:
                self._run_project()
            return
        output_folder = Path(self.request["output_directory"])
        base_name = str(self.request["base_name"])
        backup_map = dict(self.request.get("backup_map", {}))
        metadata = dict(self.request.get("metadata", {}))

        try:
            result = self.lightfield_controller.acquire_numbered_spectrum(
                self.request,
                log_callback=self._log,
            )
        except Exception as exc:
            result = {
                "status": "error",
                "message": (
                    "采谱线程发生未处理异常："
                    f"{type(exc).__name__}: {exc}"
                ),
                "actual_file": "",
            }

        status = str(result.get("status", "error"))
        message = str(result.get("message", ""))
        actual_file_text = str(result.get("actual_file", "") or "")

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
                    raise RuntimeError(
                        "LightField 返回采谱成功，但没有提供实际 SPE 文件路径"
                    )

                actual_file = Path(actual_file_text)
                if not actual_file.exists():
                    raise FileNotFoundError(
                        f"LightField 返回的 SPE 文件不存在：{actual_file}"
                    )

                expected_file = output_folder / f"{base_name}.spe"
                # 从 LightField 实际生成的 SPE XML 读取 Laser Line，写入 sidecar。
                # 读取失败不影响已经完成的原始采集，但会明确记录警告。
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

                manifest = append_manifest(output_folder, metadata)
                self._log(f"已更新采谱清单：{manifest.name}")

                # 覆盖事务在实际文件名命中预期名称后提交备份清理；
                # 其他保存名称进入回滚路径，恢复采集前文件集合。
                if backup_map and actual_file.resolve() != expected_file.resolve():
                    self._log(
                        "LightField 实际保存名称与预期名称不同，"
                        "为保护旧数据，将恢复覆盖前的原文件。"
                    )
                    for restore_message in restore_backups(
                        backup_map,
                        remove_new_files=False,
                    ):
                        self._log(restore_message)
                else:
                    for backup_message in discard_backups(backup_map):
                        self._log(backup_message)

            elif status == "aborted":
                moved_file = None
                if actual_file_text:
                    moved_file = move_aborted_file(
                        actual_file_text,
                        output_folder,
                    )
                    if moved_file is not None:
                        metadata["spe_file"] = str(moved_file)
                        self._log(
                            "中止采谱留下的文件已移动到 aborted："
                            f"{moved_file.name}"
                        )

                for restore_message in restore_backups(backup_map):
                    self._log(restore_message)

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
                    moved_file = move_aborted_file(expected_file, output_folder)
                    if moved_file is not None:
                        metadata["spe_file"] = str(moved_file)
                        self._log(
                            "失败采谱留下的文件已移动到 aborted："
                            f"{moved_file.name}"
                        )

                for restore_message in restore_backups(backup_map):
                    self._log(restore_message)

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
                for restore_message in restore_backups(backup_map):
                    self._log(restore_message)
            except Exception:
                pass

        result["metadata"] = metadata
        self.result_ready.emit(result)

    def _run_project(self):
        from application.project_capture import ProjectCaptureRun

        try:
            with ProjectCaptureRun(self.project_plan, log=self._log, report_record=self.project_record.emit) as capture:
                capture.begin_output(self.lightfield_controller)
                result = capture.acquire(self.lightfield_controller, self.request, stop_event=self.project_stop)
                capture.finish(result)
        except Exception as exc:
            result = {"status": "error", "message": f"项目采集失败：{exc}", "actual_file": ""}
        self.result_ready.emit(result)


class StopAcquisitionThread(QThread):
    result_ready = Signal(bool, str)

    def __init__(self, lightfield_controller, parent=None):
        super().__init__(parent)
        self.lightfield_controller = lightfield_controller

    def run(self):
        try:
            ok, message = self.lightfield_controller.stop_acquisition()
            self.result_ready.emit(bool(ok), str(message))
        except Exception as exc:
            self.result_ready.emit(
                False,
                f"发送 STOP 时发生异常：{type(exc).__name__}: {exc}",
            )
