"""Application-owned hardware services and current acquisition setup."""

from infrastructure.project.files import ProjectError
from infrastructure.project.preferences import template_settings
from utils.tag_manager import TagManager

MACHINE_KEYS = {"lightfield_root", "kinesis_root", "kinesis_serial_number"}


class ProjectAcquisitionConfig:
    """Adapt the existing device and acquisition forms to project settings."""

    def __init__(self, data, catalog, *, form=None):
        self.data = data
        self.catalog = catalog
        self.template = template_settings(data.project_info()["template_id"])
        self.form_defaults = (data.load_draft("acquisition", form) or {}) if form else {}

    def get(self, key, default=None):
        if key in MACHINE_KEYS:
            return self.catalog.machine.load().get(key, "")
        if key == "default_data_root":
            return str(self.data.context.root / "Experiments")
        value = self.form_defaults.get(key, self.data.settings().get(key, self.template.get(key, default)))
        return value

    def log_device(self, action, summary, *, ok=True):
        self.data.record_hardware_operation(action, summary, ok=ok)

    def set(self, key, value):
        self.update_many({key: value})

    def update_many(self, values):
        project = {key: value for key, value in values.items() if key in self.template}
        machine = {key: value for key, value in values.items() if key in MACHINE_KEYS}
        if project:
            self.data.save_settings(project)
        if machine:
            self.catalog.update_machine_devices(machine)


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


class DeviceRuntime:
    """Keep connected services alive across project switches."""

    def __init__(self, machine):
        from hardware.kinesis_controller import KinesisController
        from hardware.kinesis_service import KinesisService
        from hardware.lightfield_controller import LightFieldController
        from hardware.lightfield_service import LightFieldService

        self.lightfield = LightFieldService(LightFieldController())
        self.kinesis = KinesisService(KinesisController(serial_number=machine["kinesis_serial_number"]))
        self.last_experiment = None

    @property
    def active(self):
        return self._device_active("lightfield") or self._device_active("kinesis")

    def _device_active(self, name):
        controller = self.lightfield if name == "lightfield" else self.kinesis
        handle = "auto" if name == "lightfield" else "device"
        return controller.is_connected or getattr(getattr(controller, "raw_controller", None), handle, None) is not None

    @property
    def busy(self):
        return self.lightfield.is_acquiring or self.kinesis.is_moving

    def disconnect_device(self, name):
        controller = self.lightfield if name == "lightfield" else self.kinesis
        success, message = controller.disconnect()
        if name == "lightfield" and (success or not controller.is_connected):
            self.last_experiment = None
        return success, message

    def release(self):
        failures = []
        messages = []
        for device in ("kinesis", "lightfield"):
            if not self._device_active(device):
                continue
            try:
                ok, message = self.disconnect_device(device)
            except Exception as exc:
                ok, message = False, f"{device} 释放失败：{exc}"
            if ok and self._device_active(device):
                ok, message = False, f"{device} 仍持有设备资源。{message}"
            messages.append(f"{device}: {message}")
            if not ok:
                failures.append(f"{device}: {message}")
        if failures:
            raise ProjectError("\n".join(messages))
        return messages

    def shutdown(self):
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
        step = self.configuration_step()
        if step:
            return f"请先{step}，然后点击「确认硬件设置」。"
        if not self.confirmed:
            return "请点击「确认硬件设置」，确认当前采谱使用的配置。"
        if mode == "waveplate":
            kinesis = self.runtime.kinesis
            if not kinesis.is_connected:
                return "请连接波片旋转架，然后点击「确认硬件设置」。"
            if self.confirmed_waveplate != kinesis.serial_number:
                return "波片旋转架已连接，请再次点击「确认硬件设置」。"
        return ""

    def confirm(self):
        step = self.configuration_step()
        if step:
            raise ProjectError(f"请先{step}。")
        self.confirmed = True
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
            "waveplate_serial_number": self.runtime.kinesis.serial_number if mode == "waveplate" else "",
        }
