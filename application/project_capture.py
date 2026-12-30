"""Publish completed LightField SPE files into the leased project's catalog."""

import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from infrastructure.project.files import ProjectError, managed_path, require_file, sync_directory, write_json
from infrastructure.project.preview_cache import save_preview
from infrastructure.project.spectrum_files import CommittedCleanupPending
from processing.spe_reader import SpeReadError, SpeReader, read_spe_laser_line_nm
from utils.acquisition_metadata import append_manifest, reconcile_acquisition_nir_metadata, utc_local_timestamp
from utils.acquisition_naming import validate_output_path

CAPTURE_DIR = ".caipu-capture"
STAGED_BASE_NAME = "capture"


@dataclass(frozen=True)
class CapturePlan:
    root: Path
    project_uuid: str
    experiment_id: str
    task_id: str
    folder: Path
    hardware: dict
    gate: object = None
    token: object = None


def prepare_capture(data, setup, folder, request, mode):
    gate = getattr(getattr(setup, "runtime", None), "gate", None)
    token = gate.reserve(mode) if gate else None
    try:
        return _prepare_capture(data,setup,folder,request,mode,gate,token)
    except BaseException:
        if gate:
            gate.release(token)
        raise


def _prepare_capture(data, setup, folder, request, mode, gate, token):
    hardware = setup.snapshot(mode)
    folder = Path(folder)
    experiment = data.spectra.acquisition_experiment_at(folder)
    if experiment is None:
        raise ProjectError("采集目标尚未登记为项目实验类型。")
    experiment_id = experiment["experiment_type_id"]
    first_path = data.spectra.acquisition_folder(experiment_id)
    if folder != first_path:
        raise ProjectError("采集目录已移动，请重新选择。")
    parameters = {
        key: value for key, value in request.items()
        if key not in {"backup_map", "output_directory", "metadata", "metadata_base"}
    }
    naming = request.get("metadata_base", request.get("metadata", {}))
    parameters["naming"] = {key: value for key, value in naming.items() if key != "output_directory"}
    parameters["experiment_folder"] = folder.relative_to(data.context.root).as_posix()
    parameters["hardware_setup"] = hardware
    project_uuid = data.context.project_uuid
    task_id = data.spectra.begin_acquisition(experiment_id, parameters, mode=mode)
    return CapturePlan(data.context.root, project_uuid, experiment_id, task_id, folder, hardware, gate, token)


def readable_spe(path, expected_frames, *, timeout=5.0, quiet_interval=0.12):
    """Wait for a readable file while observing size and mtime, within a bounded window."""
    deadline = time.monotonic() + timeout
    previous = None
    reason = "尚未看到稳定的 SPE 文件"
    reader = SpeReader()
    while True:
        try:
            path = require_file(path)
            before = path.stat()
            attributes = (before.st_size, before.st_mtime_ns)
            if attributes == previous and before.st_size > 0:
                result = reader.read(path)
                after = path.stat()
                if attributes == (after.st_size, after.st_mtime_ns):
                    if result.frames.shape[0] == expected_frames:
                        return result
                    reason = f"文件帧数为 {result.frames.shape[0]}，预期 {expected_frames}"
            previous = attributes
        except (OSError, ValueError, ProjectError, SpeReadError) as exc:
            reason = str(exc)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProjectError(f"SPE 完整性检查未通过：{reason}")
        time.sleep(min(quiet_interval, remaining))


class ProjectCaptureRun:
    def __init__(self, plan, *, log, report_record):
        self.plan = plan
        self.log = log
        self.report_record = report_record
        self.finished = False
        self.output_controller = None
        self.data = None

    def __enter__(self):
        # The active project window holds a process lease. The acquisition
        # worker opens its own SQLite connection without transferring ownership.
        from .project_service import ProjectService
        data = ProjectService.open_active(self.plan.root, expected_uuid=self.plan.project_uuid)
        if data.context.project_uuid != self.plan.project_uuid:
            data.close()
            raise ProjectError("当前项目身份已变化，不能登记采谱。")
        self.data = data
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            if not self.finished:
                self.finish({"status": "error", "message": str(exc or "采集线程异常结束")})
        finally:
            self.data.close()

    @property
    def records(self):
        return self.data.spectra.records

    def occupied(self, name):
        return self.data.spectra.acquisition_name_occupied(self.plan.folder, name)

    def next_round(self, start=1):
        return self.data.spectra.next_round(self.plan.experiment_id, start=start, refresh=False)

    def begin_output(self, controller):
        notice = controller.begin_output_session(self.plan.task_id)
        self.output_controller = controller
        if notice: self.log(notice)

    def finish(self, result):
        if self.output_controller is not None:
            try:
                notice=self.output_controller.finish_output_session(self.plan.task_id)
                result["output_restored"]=True
            except Exception as exc:
                result["output_restored"]=False
                notice=("LightField 手动保存设置尚未恢复。已登记的光谱不会撤销；暂存目录保留。"
                        "请等待 LightField 空闲，核对保存设置后再重试断开或开始任务。详情："+str(exc))
            self.output_controller=None
            result["message"]=str(result.get("message",""))+"\n"+notice
            self.log(notice)
        status = {"success": "completed", "aborted": "aborted"}.get(result.get("status"), "failed")
        self.data.spectra.finish_acquisition(self.plan.task_id, status=status,
                                            error_summary=str(result.get("message") or "") if status != "completed" else None)
        self.finished = True

    def acquire(self, controller, request, *, stop_event=None, exposure_guard=None):
        metadata = dict(request.get("metadata", {}))
        metadata.update({k:v for k,v in self.plan.hardware.items() if k.startswith("waveplate_")})
        round_number = int(metadata["round_number"])
        base_name = str(request["base_name"])
        folder = self.data.spectra.acquisition_folder(self.plan.experiment_id)
        if folder != self.plan.folder:
            raise ProjectError("采集实验目录已变化。")
        available_round = self.next_round()
        if round_number < available_round:
            raise ProjectError(f"轮号 {round_number:02d} 已被历史记录占用。当前可用起始轮号为 {available_round:02d}。")
        if self.occupied(base_name):
            raise ProjectError(f"采集文件名已被占用：{base_name}")
        if stop_event is not None and stop_event.is_set():
            return {"status": "aborted", "message": "采集在发出请求前已停止", "actual_file": ""}

        attempt_id = str(uuid4())
        stage_relative = f"{CAPTURE_DIR}/{attempt_id[:12]}"
        stage = managed_path(self.plan.root, stage_relative)
        if problems := validate_output_path(stage, STAGED_BASE_NAME):
            raise ProjectError("\n".join(problems))
        created_parent=not stage.parent.exists()
        stage.parent.mkdir(exist_ok=True)
        stage.mkdir()
        controller.remember_output_stage(self.plan.task_id,stage,created_parent)
        sync_directory(stage.parent)
        sync_directory(self.plan.root)
        angle = metadata.get("target_angle_deg")
        try:
            self.records.start_attempt(self.plan.task_id, attempt_id, round_number, angle, base_name, stage_relative, **({"position":metadata} if metadata.get("linked_device_model")=="ESP301" else {}))
        except BaseException:
            stage.rmdir()
            raise

        result = {"status": "error", "message": "", "actual_file": ""}
        final = folder / f"{base_name}.spe"
        try:
            if stop_event is not None and stop_event.is_set():
                result.update(status="aborted", message="采集在发出请求前已停止")
            else:
                sdk_request = {**request,"project_output_task":self.plan.task_id, "output_directory": str(stage), "base_name": STAGED_BASE_NAME}
                if stop_event is not None:
                    sdk_request["project_stop_event"] = stop_event
                from contextlib import nullcontext
                with exposure_guard(metadata,attempt_id) if exposure_guard else nullcontext():
                    result = dict(controller.acquire_numbered_spectrum(sdk_request, log_callback=self.log))
                if exposure_guard and stop_event is not None and stop_event.is_set() and result.get("status")=="success":
                    raise ProjectError("STOP 或定位核查失败，暂存文件未登记")
            if result.get("status") == "success":
                actual = Path(result.get("actual_file") or "")
                if actual.parent != stage or actual.suffix.casefold() != ".spe":
                    raise ProjectError("LightField 返回的文件不在本次采集暂存位置。")
                preview = readable_spe(actual, int(request["frames_to_store"]))
                metadata.update({
                    "timestamp": utc_local_timestamp(), "status": "success",
                    "message": f"采集完成：{final.name}", "base_name": base_name,
                    "requested_base_name": base_name, "requested_output_directory": str(folder),
                    "spe_file": str(final), "metadata_file": str(final.with_suffix(".json")),
                    "lightfield_output_name": result.get("lightfield_output_name",actual.name),
                    "project_uuid": self.plan.project_uuid, "acquisition_task_id": self.plan.task_id,
                    "lightfield_experiment": self.plan.hardware["lightfield_experiment"],
                    "applied_grating": self.plan.hardware["lightfield_grating"],
                    "applied_center": self.plan.hardware["lightfield_center"],
                    "nir_wavelength_nm": self.plan.hardware["lightfield_center"]["nir_nm"],
                    "nir_wavelength_source": "acquisition_setting",
                })
                try:
                    laser_line = read_spe_laser_line_nm(actual)
                except (OSError, ValueError, SpeReadError) as exc:
                    laser_line = None
                    self.log(f"SPE Laser Line 读取提示：{exc}")
                if notice := reconcile_acquisition_nir_metadata(metadata, laser_line):
                    self.log(notice)
                sidecar = stage / f"project-{attempt_id}.json"
                write_json(sidecar, metadata)
                spectrum_id = self.data.spectra.publish_captured(
                    self.plan.task_id, attempt_id, actual, sidecar, final.name, round_number,
                )
                result.update(status="success", message=f"采集及项目登记完成：{final.name}",
                              actual_file=str(final), spectrum_id=spectrum_id, metadata=metadata)
                try:
                    append_manifest(folder, metadata)
                except (OSError, RuntimeError, ValueError) as exc:
                    self.log(f"SPE 已登记，旧版兼容清单写入失败：{exc}")
                try:
                    packet = {**{k:v for k,v in metadata.items() if k.startswith(("waveplate_","position_","linked_device_")) or k in {"target_logical_angle_deg","target_physical_angle_deg","actual_physical_angle_deg","actual_raw_angle_deg"}}, "round_number": round_number, "target_angle_deg": angle,
                                        "actual_file": final.name, "status": "completed",
                                        "spectrum_id": spectrum_id, "wavelength_nm": preview.wavelength_nm,
                                        "nir_wavelength_nm": (metadata["nir_wavelength_spe_nm"]
                                                              or metadata["nir_wavelength_nm"]),
                                        "intensity": preview.frames.mean(axis=0), "experiment_id": self.plan.experiment_id}
                    mode = self.data.spectra.records.task(self.plan.task_id)["mode"]
                    save_preview(self.plan.root, mode, packet)
                    summary={key:value for key,value in packet.items() if key not in {"intensity","wavelength_nm"}}
                except Exception as exc:
                    self.log(f"SPE 已登记，预览不可用：{exc}")
                    summary={"status":"completed","spectrum_id":spectrum_id,"actual_file":final.name,"preview_error":str(exc)}
                try:
                    self.report_record(summary)
                except Exception as exc:
                    self.log(f"SPE 已登记，界面预览通知未送达：{exc}")
                return result
        except CommittedCleanupPending as exc:
            # The attempt and spectrum were atomically committed together. Do not
            # overwrite the finished attempt or publish a synthetic success/preview.
            result.update(status="error", actual_file="", message=str(exc))
            self.report_record({"round_number":round_number,"target_angle_deg":angle,
                                "actual_file":stage_relative,"status":"needs_review"})
            return result
        except Exception as exc:
            result.update(status="error", message=str(exc))

        retained = any(stage.iterdir())
        status = "needs_review" if retained else ("aborted" if result.get("status") == "aborted" else "failed")
        self.records.finish_attempt(attempt_id, status, str(result.get("message", "")))
        result["actual_file"] = ""
        if retained:
            result["message"] = f"{result.get('message', '')}。暂存文件待核查：{stage_relative}"
        self.report_record({**{k:v for k,v in metadata.items() if k.startswith(("waveplate_","position_","linked_device_"))}, "round_number": round_number, "target_angle_deg": angle,
                            "actual_file": stage_relative if retained else base_name,
                            "status": status})
        return result

