"""Application-owned hardware services and current acquisition setup."""

from infrastructure.project.files import ProjectError
from infrastructure.project.preferences import template_settings
from utils.tag_manager import TagManager
from hardware.lightfield_service import pending_release_details

MACHINE_KEYS = {"lightfield_root", "kinesis_root", "kinesis_serial_number", "elliptec_port", "elliptec_address", "elliptec_serial_number", "esp301_resource", "esp301_axis"}


class ProjectAcquisitionConfig:
    """Adapt the existing device and acquisition forms to project settings."""

    def __init__(self, data, catalog, *, form=None):
        self.data = data
        self.catalog = catalog
        self.template = template_settings(data.project_info()["template_id"])
        self.form = form
        self.form_defaults = (data.load_draft("acquisition", form) or {}) if form else {}

    def get(self, key, default=None):
        if key in MACHINE_KEYS:
            settings=self.catalog.machine.load()
            val=settings.get(key,"")
            return val
        if key == "default_data_root":
            return str(self.data.context.root / "Experiments")
        if self.form == "esp301_form" and key in self.form_defaults:
            return self.form_defaults[key]
        if self.form == "ell14_form" and key.startswith("waveplate_"):
            return self.form_defaults.get(key, default)
        value = self.form_defaults.get(key, self.data.settings().get(key, self.template.get(key, default)))
        return value

    def log_device(self, action, summary, *, ok=True):
        self.data.record_hardware_operation(action, summary, ok=ok)

    def set(self, key, value):
        self.update_many({key: value})

    def update_many(self, values):
        project = {key: value for key, value in values.items() if key in self.template}
        machine = {key: value for key, value in values.items() if key in MACHINE_KEYS}
        if self.form == "ell14_form":
            self.form_defaults.update({k:v for k,v in values.items() if k.startswith("waveplate_")})
            project = {k:v for k,v in project.items() if not k.startswith("waveplate_")}
            self.data.save_draft("acquisition", self.form, {**(self.data.load_draft("acquisition",self.form) or {}), **values})
        if self.form == "esp301_form":
            self.form_defaults.update({k:v for k,v in values.items() if k not in MACHINE_KEYS})
            self.data.save_draft("acquisition", self.form, self.form_defaults)
            project={}
        if project:
            self.data.save_settings(project)
        if machine:
            try:
                self.catalog.update_machine_devices(machine)
            except (OSError, ValueError, ProjectError) as exc:
                message=f"本次设备状态未改变，但本机设置未保存：{exc}"
                self.catalog.machine.warning=message
                if callable(getattr(self.data,"machine_notice",None)): self.data.machine_notice(message)
                else: raise ProjectError(message) from exc


class ProjectNamingTags(TagManager):
    """Use the original tag operations with a project settings backend."""

    def __init__(self, config):
        self.config = config
        self.last_warning = ""
        self.load()

    def load(self):
        self.tags = self._clean_list(self.config.get("custom_naming_tags", []))
        self.hidden_preset_tags = self._clean_list(self.config.get("hidden_preset_naming_tags", []))

    def save(self):
        self.config.update_many({
            "custom_naming_tags": self.tags,
            "hidden_preset_naming_tags": self.hidden_preset_tags,
        })


DEVICE_NAMES = {"esp301":"ESP301", "elliptec": "ELL14K", "kinesis": "Kinesis", "lightfield": "LightField"}


class ReleaseIncomplete(ProjectError):
    def __init__(self, outcomes, record):
        self.outcomes, self.record = outcomes, record
        super().__init__("\n".join(f"{DEVICE_NAMES[k]}：{str(msg).splitlines()[0][:240]}" for k, (_, msg) in outcomes.items()))

    @property
    def only_lightfield_failed(self):
        return {k for k, (ok, _) in self.outcomes.items() if not ok} == {"lightfield"}


def release_journal(entry, outcomes, record, decision, boundary):
    """A local audit record. A failed durable write never grants exit permission."""
    import json, os
    from datetime import datetime
    from app_info import APP_VERSION
    from utils.runtime_diagnostics import _log_directory
    row = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "version": APP_VERSION,
           "entry": entry, "boundary": boundary, "devices": outcomes, "decision": decision,
           "lightfield": record if "lightfield" in outcomes else {}}
    text = json.dumps(row, ensure_ascii=False)
    try:
        with (_log_directory() / "device_release.jsonl").open("a", encoding="utf8") as stream:
            stream.write(text + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return True, text
    except Exception as exc:
        return False, f"{text}\n未保存设备释放诊断：{type(exc).__name__}: {exc}"


class DeviceRuntime:
    """Keep connected services alive across project switches."""

    def __init__(self, machine):
        from hardware.kinesis_controller import KinesisController
        from hardware.kinesis_service import KinesisService
        from hardware.lightfield_controller import LightFieldController
        from hardware.lightfield_service import LightFieldService

        self.lightfield = LightFieldService(LightFieldController())
        self.kinesis = KinesisService(KinesisController(serial_number=machine["kinesis_serial_number"]))
        from hardware.elliptec_service import ElliptecService
        from .device_interlock import GuardedDevice, Interlock
        ell = ElliptecService()
        self._release_projects = {}
        from hardware.esp301_service import Esp301Service
        stage=Esp301Service()
        self.gate = Interlock(lambda: ell.fault, lambda: stage.uncertain)
        self.esp301=GuardedDevice(stage,self.gate,"esp301")
        self.elliptec = GuardedDevice(ell, self.gate, "elliptec")
        self.lightfield = GuardedDevice(self.lightfield, self.gate, "lightfield")
        self.kinesis = GuardedDevice(self.kinesis, self.gate, "kinesis")
        self.last_experiment = None

    @property
    def active(self):
        return any(self._device_active(n) for n in ("lightfield","kinesis","elliptec","esp301"))

    def _device_active(self, name):
        if name in {"elliptec","esp301"}:
            return bool(getattr(getattr(self, name, None), "holds_port", False))
        controller = getattr(self, name)
        handle = "auto" if name == "lightfield" else "device"
        return controller.is_connected or getattr(getattr(controller, "raw_controller", None), handle, None) is not None

    @property
    def busy(self):
        return (self.lightfield.is_acquiring or self.kinesis.is_moving or
                bool(getattr(getattr(self, "gate", None), "busy", False)))

    def remember_release_boundary(self, data):
        """Keep the identity of an unfinished owning project, not a live DB handle.

        Called before surrendering the lease and on re-opening. Opening via the
        original ProjectService is still what performs journal recovery.
        """
        key = (data.context.root, data.context.project_uuid)
        if key not in self._release_projects:
            try:
                if not self.active:
                    return
            except Exception:
                pass  # Cannot prove no device session was involved.
        try:
            data.release_boundary()
        except Exception as exc:
            self._release_projects[key] = f"{data.context.name}：{exc}"
        else:
            self._release_projects.pop(key, None)

    @property
    def pending_project_message(self):
        waiting = getattr(self, "_release_projects", {})
        return ("有设备会话关联的项目尚未确认收尾；请重新打开原项目，待其恢复后再断开或退出。\n"
                + "\n".join(waiting.values())) if waiting else ""

    def check_handoff(self):
        if self.pending_project_message:
            raise ProjectError(self.pending_project_message)

    def disconnect_device(self, name):
        self.check_handoff()
        controller = getattr(self,name)
        success, message = controller.disconnect()
        if name == "lightfield" and (success or not controller.is_connected):
            self.last_experiment = None
        return success, message

    def release_info(self):
        return getattr(getattr(self.lightfield, "raw_controller", None), "release_record", {}) or {}

    def release(self):
        self.check_handoff()
        outcomes = {}
        for name in ("esp301", "elliptec", "kinesis", "lightfield"):
            try:
                if not self._device_active(name):
                    continue
                ok, msg = self.disconnect_device(name)
                if ok and self._device_active(name):
                    ok, msg = False, f"仍持有设备资源。{msg}"
            except Exception as exc:
                ok, msg = False, f"释放失败：{type(exc).__name__}: {exc}"
            outcomes[name] = (ok, msg)
        if any(not ok for ok, _ in outcomes.values()):
            raise ReleaseIncomplete(outcomes, self.release_info())
        return [f"{DEVICE_NAMES[k]}：{v[1]}" for k, v in outcomes.items()]

    def exit_only_available(self, record):
        return bool(not self.pending_project_message and record is self.release_info() and record.get("state") == "exited_unconfirmed"
                    and record.get("idle_before_dispose") is True and record.get("host") in ("clean", "abnormal")
                    and not self.lightfield.is_connected and not self.busy
                    and not self._device_active("esp301") and not self._device_active("kinesis") and not self._device_active("elliptec")
                    and not getattr(getattr(self, "elliptec", None), "fault", ""))

    def shutdown(self):
        if getattr(self,"esp301",None):self.esp301.shutdown(wait=True)
        if getattr(self, "elliptec", None):
            self.elliptec.shutdown(wait=True)
        self.kinesis.shutdown(wait=True)
        self.lightfield.shutdown(wait=True)


class ManualDeviceSetup:
    def __init__(self, runtime):
        self.runtime = runtime
        self.reset()

    def reset(self):
        self.list_refreshed = False
        self.clear_experiment()

    def clear_experiment(self):
        self.experiment = ""
        self.experiment_pending = False
        self.clear_grating()

    def clear_grating(self):
        self.grating_list_refreshed = False
        self.grating = ""
        self.grating_pending = False
        self.clear_center()

    def clear_center(self):
        self.center = None
        self.invalidate_confirmation()

    def invalidate_confirmation(self):
        self.confirmed_elliptec = None
        self.confirmed = False
        self.clear_waveplate_confirmation()

    def clear_waveplate_confirmation(self):
        self.confirmed_waveplate = None

    def select_experiment(self, name):
        self.experiment_pending = bool(self.experiment and name.strip() != self.experiment)
        if self.experiment_pending:
            self.invalidate_confirmation()

    def select_grating(self, name):
        self.grating_pending = bool(self.grating and name.strip() != self.grating)
        if self.grating_pending:
            self.invalidate_confirmation()

    def loaded(self, name):
        self.clear_experiment()
        self.experiment = name
        self.runtime.last_experiment = name

    def applied_grating(self, name):
        self.grating = name
        self.grating_pending = False
        self.clear_center()

    def applied_center(self, mode, value, nir):
        self.center = {"mode": mode, "value": value, "nir_nm": nir}
        self.invalidate_confirmation()

    def configuration_step(self):
        pending = getattr(self.runtime, "pending_project_message", "")
        if isinstance(pending, str) and pending:
            return pending
        if pending_release_details(self.runtime.lightfield):
            return "重试断开 LightField，确认释放成功后再重新连接"
        if not self.runtime.lightfield.is_connected:
            return "连接 LightField"
        if not self.list_refreshed:
            return "刷新实验列表"
        if not self.experiment or self.experiment_pending:
            return "加载所选 Experiment"
        if not self.grating_list_refreshed:
            return "刷新 Grating 列表"
        if not self.grating or self.grating_pending:
            return "设置所选 Grating"
        if self.center is None:
            return "设置光谱中心位置"
        return ""

    @property
    def can_confirm(self):
        return not self.configuration_step()

    @property
    def ready(self):
        return self.can_confirm and self.confirmed

    def capture_blocker(self, mode):
        """Describe all missing connections without changing the readiness contract."""
        step = self.configuration_step()
        pending = getattr(self.runtime, "pending_project_message", "")
        # A failed release or unresolved project transaction is not a normal setup step.
        if isinstance(pending, str) and pending:
            return pending
        if pending_release_details(self.runtime.lightfield):
            return step
        peer_key, peer_name = {
            "waveplate": ("kinesis", "Kinesis 波片旋转架"),
            "waveplate_ell14": ("elliptec", "ELL14K 波片旋转架"),
            "esp301": ("esp301", "ESP301 电动位移台"),
        }.get(mode, (None, ""))
        peer = getattr(self.runtime, peer_key, None) if peer_key else None
        connected = bool(peer and peer.is_connected)
        if mode in {"waveplate_ell14", "esp301"} and peer:
            reason = (getattr(peer, "uncertain", "") if mode == "esp301" else "") or peer.fault
            if reason:
                return f"{peer_name} 状态待核查：{reason}"
        missing = []
        if not self.runtime.lightfield.is_connected:
            missing.append("LightField")
        if peer_key and not connected:
            missing.append(peer_name)
        if missing:
            message = "请先连接 " + " 和 ".join(missing)
            if step and step != "连接 LightField":
                message += f"，并{step}"
            if step or not self.confirmed or mode in {"waveplate", "waveplate_ell14"}:
                message += "，然后点击「确认硬件设置」"
            return message + "。"
        if step:
            return f"请先{step}，然后点击「确认硬件设置」。"
        if not self.confirmed:
            return "请点击「确认硬件设置」，确认当前采谱使用的配置。"
        if mode == "waveplate_ell14" and self.confirmed_elliptec != (peer.generation, peer.serial_number):
            return "ELL14K 已连接，请再次点击「确认硬件设置」。"
        if mode == "waveplate" and self.confirmed_waveplate != peer.serial_number:
            return "波片旋转架已连接，请再次点击「确认硬件设置」。"
        return ""

    def confirm(self):
        step = self.configuration_step()
        if step:
            raise ProjectError(f"请先{step}。")
        self.confirmed = True
        ell = getattr(self.runtime,"elliptec",None)
        self.confirmed_elliptec = (ell.generation,ell.serial_number) if ell and ell.is_connected and not ell.fault else None
        kinesis = self.runtime.kinesis
        self.confirmed_waveplate = kinesis.serial_number if kinesis.is_connected else None

    def snapshot(self, mode):
        blocker = self.capture_blocker(mode)
        if blocker:
            raise ProjectError(blocker)
        return {
            "lightfield_experiment": self.experiment,
            "lightfield_grating": self.grating,
            "lightfield_center": dict(self.center),
            "manual_confirmed": True,
            "waveplate_controller_model": {"waveplate":"PRM1Z8","waveplate_ell14":"ELL14K","numbered":"none","esp301":"none"}[mode],
            "waveplate_controller_backend": {"waveplate":"kinesis","waveplate_ell14":"elliptec"}.get(mode,""),
            "waveplate_controller_source": "acquisition_task",
            "waveplate_serial_number": (self.runtime.kinesis.serial_number if mode == "waveplate" else
                                        self.runtime.elliptec.serial_number if mode == "waveplate_ell14" else ""),
        }
