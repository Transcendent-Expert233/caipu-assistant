# -*- coding: utf-8 -*-

from utils.windows_paths import children, disk, exists_checked
import hashlib
import re
from pathlib import Path


WINDOWS_INVALID_CHARS = '<>:"/\\|?*'
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def compact_number(value, decimals=3):
    """按固定最大精度显示，但去掉无意义的末尾 0。"""

    text = f"{float(value):.{int(decimals)}f}"
    text = text.rstrip("0").rstrip(".")
    return text if text else "0"


def sanitize_filename_component(text, default="untitled", max_length=180):
    """清除 Windows 文件名非法字符，同时保留中文、空格和 ×。"""

    text = str(text or "").strip()
    translation = str.maketrans({char: "_" for char in WINDOWS_INVALID_CHARS})
    text = text.translate(translation)
    text = "".join(char if ord(char) >= 32 else "_" for char in text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = re.sub(r"-+", "-", text)

    if not text:
        text = default

    if text.upper() in WINDOWS_RESERVED_NAMES:
        text = f"_{text}"

    if len(text) > max_length:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
        keep = max(1, max_length - len(digest) - 1)
        text = f"{text[:keep].rstrip(' .-')}-{digest}"

    return text


def normalize_free_suffix(text):
    tokens = [token.strip() for token in str(text or "").split("-")]
    tokens = [token for token in tokens if token]
    if not tokens:
        return ""
    return sanitize_filename_component("-".join(tokens), default="")


def simplify_grating_name(display_text):
    text = str(display_text or "").strip()
    if not text:
        return ""

    if text.lower().startswith("mirror"):
        return "Mirror"

    density_match = re.search(
        r"Density\s*:\s*([0-9]+(?:\.[0-9]+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if density_match:
        density = compact_number(float(density_match.group(1)), decimals=3)
        return f"{density}grating"

    raw_match = re.match(
        r"^\[\s*([^,\]]+)\s*,\s*([0-9]+(?:\.[0-9]+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if raw_match:
        if raw_match.group(1).strip().lower() == "mirror":
            return "Mirror"
        return f"{compact_number(float(raw_match.group(2)), 3)}grating"

    return sanitize_filename_component(text, default="")


def build_acquisition_summary(
    exposure_seconds,
    exposures_per_frame,
    combination_mode,
    frames_to_store,
):
    """
    最前面的时间始终表示 LightField 中设置的单次曝光时间。
    """

    exposure_text = compact_number(exposure_seconds, decimals=3)
    exposures_per_frame = int(exposures_per_frame)
    frames_to_store = int(frames_to_store)

    if exposures_per_frame <= 1:
        return f"{exposure_text}s×{frames_to_store}"

    combination_mode = str(combination_mode).strip().lower()
    if combination_mode not in {"sum", "average"}:
        combination_mode = "average"

    combination_abbreviation = (
        "avg" if combination_mode == "average" else "sum"
    )

    return (
        f"{exposure_text}s("
        f"{exposures_per_frame} exp per frame, "
        f"{combination_abbreviation})×{frames_to_store}"
    )


def build_structured_tokens(values):
    """根据结构化命名字段生成编号后面的词组。"""

    tokens = []

    background = str(values.get("background", "")).strip()
    if (
        values.get("include_background", bool(background))
        and background in {"NIR BG", "IR BG"}
    ):
        tokens.append(background)

    if values.get("include_polarization", True):
        polarization = str(values.get("polarization", "")).strip()
        if polarization:
            tokens.append(polarization)

    if values.get("include_sample", True):
        sample = str(values.get("sample", "")).strip()
        if sample:
            tokens.append(sample)

    if values.get("include_grating", True):
        grating = str(values.get("grating", "")).strip()
        if grating:
            tokens.append(grating)

    if values.get("include_ir_power", True):
        ir_power = values.get("ir_power_mw")
        ir_location = str(values.get("ir_power_location", "")).strip()
        if ir_power is not None:
            token = f"IR {compact_number(ir_power, 1)}mW"
            if ir_location:
                token += f"({ir_location})"
            tokens.append(token)

    if values.get("include_ir_wavenumber", True):
        ir_wavenumber = values.get("ir_wavenumber_cm")
        if ir_wavenumber is not None:
            tokens.append(f"{int(ir_wavenumber)}cm-1")

    if values.get("include_nir_power", True):
        nir_power = values.get("nir_power_mw")
        nir_location = str(values.get("nir_power_location", "")).strip()
        if nir_power is not None:
            token = f"NIR {compact_number(nir_power, 1)}mW"
            if nir_location:
                token += f"({nir_location})"
            tokens.append(token)

    if values.get("include_od", False):
        od_value = str(values.get("od_value", "") or "").strip()
        if od_value:
            tokens.append(f"od {od_value}")

    if values.get("include_filter", False):
        filter_value = str(values.get("filter_value", "") or "").strip()
        if filter_value:
            tokens.append(f"filter {filter_value}")

    if values.get("include_delay", True):
        delay = values.get("delay")
        if delay is not None:
            tokens.append(f"delay {compact_number(delay, 3)}")

    if values.get("include_acquisition_summary", True):
        summary = str(values.get("acquisition_summary", "")).strip()
        if summary:
            tokens.append(summary)

    return [sanitize_filename_component(token, default="") for token in tokens if token]




def _unique_regex_value(pattern, text, flags=re.IGNORECASE, transform=None):
    """Return one unambiguous regex value, otherwise an empty string."""

    matches = []
    for match in re.finditer(pattern, str(text or ""), flags=flags):
        value = match.group(1)
        if transform is not None:
            try:
                value = transform(value)
            except Exception:
                continue
        if value not in matches:
            matches.append(value)
    return matches[0] if len(matches) == 1 else ""


def extract_free_naming_metadata(suffix, structured_values=None):
    """从当前自由命名文本中解析可明确识别的采集元数据。

    自由命名以实际文件名后缀作为唯一解析来源。``structured_values`` 仅提供样品名和
    光栅名等自定义词汇；对应词元实际出现在自由命名后缀中时才写入 metadata。
    """

    text = normalize_free_suffix(suffix)
    values = dict(structured_values or {})
    result = {
        "background_type": "",
        "polarization": "",
        "sample": "",
        "grating": "",
        "ir_power_mw": "",
        "ir_power_location": "",
        "ir_center_wavenumber_cm": "",
        "nir_power_mw": "",
        "nir_power_location": "",
        "od_value": "",
        "filter_value": "",
        "delay": "",
        "acquisition_summary": "",
    }
    if not text:
        return result

    # Background and standard S/P polarization tags have unambiguous syntax.
    backgrounds = []
    for token in ("NIR BG", "IR BG"):
        if re.search(rf"(?:^|-){re.escape(token)}(?=$|-)", text, re.IGNORECASE):
            backgrounds.append(token)
    if len(backgrounds) == 1:
        result["background_type"] = backgrounds[0]

    polarizations = {
        match.group(1).upper()
        for match in re.finditer(
            r"(?:^|-)([SP]{3}|LCP|RCP)(?=$|-)", text, re.IGNORECASE
        )
    }
    polarization_is_ambiguous = len(polarizations) > 1
    if len(polarizations) == 1:
        result["polarization"] = next(iter(polarizations))

    # Standard power / wavenumber / delay tokens produced by the preset page.
    power_number = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)"
    ir_power = re.search(
        rf"(?:^|-)IR\s+{power_number}mW(?:\(([^)]*)\))?(?=$|-)",
        text,
        re.IGNORECASE,
    )
    if ir_power:
        result["ir_power_mw"] = float(ir_power.group(1))
        result["ir_power_location"] = str(ir_power.group(2) or "").strip()

    nir_power = re.search(
        rf"(?:^|-)NIR\s+{power_number}mW(?:\(([^)]*)\))?(?=$|-)",
        text,
        re.IGNORECASE,
    )
    if nir_power:
        result["nir_power_mw"] = float(nir_power.group(1))
        result["nir_power_location"] = str(nir_power.group(2) or "").strip()

    wavenumber = re.search(
        r"(?:^|-)(\d+(?:\.\d+)?)cm-1(?=$|-)", text, re.IGNORECASE
    )
    if wavenumber:
        raw = float(wavenumber.group(1))
        result["ir_center_wavenumber_cm"] = int(raw) if raw.is_integer() else raw

    od_value = _unique_regex_value(
        r"(?:^|-)od\s+([A-Za-z0-9_.]+)(?=$|-)",
        text,
    )
    if od_value:
        result["od_value"] = od_value

    filter_value = _unique_regex_value(
        r"(?:^|-)filter\s+([A-Za-z0-9_.]+(?:-\d+(?:\.\d+)?)?)(?=$|-)",
        text,
    )
    if filter_value:
        result["filter_value"] = filter_value

    delay = re.search(
        r"(?:^|-)delay\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)(?=$|-)",
        text,
        re.IGNORECASE,
    )
    if delay:
        result["delay"] = float(delay.group(1))

    summary = re.search(
        r"(?:^|-)(\d+(?:\.\d+)?s(?:\(\d+\s*exp per frame,\s*(?:avg|average|sum)\))?[×x]\d+)(?=$|-)",
        text,
        re.IGNORECASE,
    )
    if summary:
        result["acquisition_summary"] = summary.group(1)

    # Grating has a recognizable preset syntax.  Custom grating/sample values are
    # accepted only if the exact currently edited token is present in the free name.
    grating = _unique_regex_value(
        r"(?:^|-)(Mirror|\d+(?:\.\d+)?grating)(?=$|-)",
        text,
        transform=lambda value: "Mirror" if str(value).lower() == "mirror" else str(value),
    )
    if grating:
        result["grating"] = grating

    def exact_token_present(value):
        token = sanitize_filename_component(value, default="")
        return bool(token) and re.search(
            rf"(?:^|-){re.escape(token)}(?=$|-)", text, re.IGNORECASE
        )

    polarization_hint = str(values.get("polarization", "") or "").strip()
    if (
        not result["polarization"]
        and not polarization_is_ambiguous
        and polarization_hint
        and exact_token_present(polarization_hint)
    ):
        result["polarization"] = polarization_hint

    sample_hint = str(values.get("sample", "") or "").strip()
    if sample_hint and exact_token_present(sample_hint):
        result["sample"] = sample_hint

    grating_hint = str(values.get("grating", "") or "").strip()
    if not result["grating"] and grating_hint and exact_token_present(grating_hint):
        result["grating"] = grating_hint

    return result


def structured_naming_metadata(values):
    """Return metadata represented by the currently enabled structured-name fields."""

    values = dict(values or {})
    return {
        "background_type": (
            str(values.get("background", "") or "").strip()
            if values.get("include_background", False)
            else ""
        ),
        "polarization": (
            str(values.get("polarization", "") or "").strip()
            if values.get("include_polarization", False)
            else ""
        ),
        "sample": (
            str(values.get("sample", "") or "").strip()
            if values.get("include_sample", False)
            else ""
        ),
        "grating": (
            str(values.get("grating", "") or "").strip()
            if values.get("include_grating", False)
            else ""
        ),
        "ir_power_mw": values.get("ir_power_mw", "") if values.get("include_ir_power", False) else "",
        "ir_power_location": (
            str(values.get("ir_power_location", "") or "").strip()
            if values.get("include_ir_power", False)
            else ""
        ),
        "ir_center_wavenumber_cm": (
            values.get("ir_wavenumber_cm", "") if values.get("include_ir_wavenumber", False) else ""
        ),
        "nir_power_mw": values.get("nir_power_mw", "") if values.get("include_nir_power", False) else "",
        "nir_power_location": (
            str(values.get("nir_power_location", "") or "").strip()
            if values.get("include_nir_power", False)
            else ""
        ),
        "od_value": (
            str(values.get("od_value", "") or "").strip()
            if values.get("include_od", False)
            else ""
        ),
        "filter_value": (
            str(values.get("filter_value", "") or "").strip()
            if values.get("include_filter", False)
            else ""
        ),
        "delay": values.get("delay", "") if values.get("include_delay", False) else "",
        "acquisition_summary": (
            str(values.get("acquisition_summary", "") or "").strip()
            if values.get("include_acquisition_summary", False)
            else ""
        ),
    }


def build_numbered_base_name(experiment_type_number, round_number, suffix):
    suffix = normalize_free_suffix(suffix)
    prefix = f"{int(experiment_type_number):02d}-{int(round_number):02d}"
    raw_name = f"{prefix}-{suffix}" if suffix else prefix
    return sanitize_filename_component(
        raw_name,
        default="01-01",
        max_length=210,
    )


def list_experiment_folders(root_directory, experiment_type_number):
    """列出根目录下同一实验类型编号对应的全部文件夹。"""

    root = Path(root_directory)
    if not exists_checked(root):
        return []

    bare_name = f"实验类型{int(experiment_type_number):02d}"
    prefix = bare_name + "-"
    return sorted(
        path for path in children(root)
        if disk(path).is_dir()
        and (path.name == bare_name or path.name.startswith(prefix))
    )


def extract_experiment_folder_custom_name(folder_name, experiment_type_number):
    """从“实验类型01-自定义名称”中提取自定义名称。"""

    folder_name = str(folder_name or "").strip()
    bare_name = f"实验类型{int(experiment_type_number):02d}"
    if folder_name == bare_name:
        return ""
    prefix = bare_name + "-"
    if folder_name.startswith(prefix):
        return folder_name[len(prefix):]
    return folder_name


def build_experiment_folder_name(
    experiment_type_number,
    custom_name,
    max_length=130,
):
    """生成“实验类型01-自定义名称”形式的文件夹名称。"""

    custom_name = sanitize_filename_component(
        custom_name,
        default="",
        max_length=10000,
    )
    bare_name = f"实验类型{int(experiment_type_number):02d}"
    raw_name = f"{bare_name}-{custom_name}" if custom_name else bare_name
    return sanitize_filename_component(
        raw_name,
        default=bare_name,
        max_length=max(24, int(max_length)),
    )


def resolve_experiment_folder(
    root_directory,
    experiment_type_number,
    custom_name,
    create=False,
):
    """
    根据实验类型编号和用户自定义名称解析目标文件夹。

    同一编号对应多个名称文件夹时返回冲突警告，由 GUI 在正式采谱前
    让用户确认目标文件夹。
    """

    root = Path(root_directory)
    warnings = []

    custom_name = sanitize_filename_component(
        custom_name,
        default="",
        max_length=10000,
    )

    # 文件夹名称只由根目录、实验类型编号和自定义名称决定。
    # 长度限制在文件夹层统一处理，使同一实验类型始终采用稳定的目录命名规则；
    # 完整输出路径由采谱前的路径检查单独验证。
    available_folder_length = 150 - len(str(root)) - 1
    folder_name_limit = max(24, min(130, available_folder_length))

    folder_name = build_experiment_folder_name(
        experiment_type_number,
        custom_name,
        max_length=folder_name_limit,
    )
    full_folder_name = build_experiment_folder_name(
        experiment_type_number,
        custom_name,
        max_length=10000,
    )
    if folder_name != full_folder_name:
        warnings.append(
            "实验类型文件夹名称已按路径长度限制截断并附加校验码；"
            "完整自定义名称仍保存在配置和 JSON 元数据中。"
        )

    folder = root / folder_name
    same_number_folders = list_experiment_folders(
        root,
        experiment_type_number,
    )
    conflicting = [path for path in same_number_folders if path != folder]
    if not exists_checked(folder) and conflicting:
        names = "、".join(path.name for path in conflicting[:4])
        if len(conflicting) > 4:
            names += f" 等共 {len(conflicting)} 个"
        warnings.append(
            f"实验类型编号 {int(experiment_type_number):02d} 已存在其他名称文件夹："
            f"{names}。正式采谱前程序会询问使用已有文件夹还是仍要新建。"
        )

    if create:
        disk(folder).mkdir(parents=True, exist_ok=True)
    return folder, warnings

def scan_next_round_number(folder, experiment_type_number, start_number=1):
    folder = Path(folder)
    start_number = max(1, int(start_number))
    if not exists_checked(folder):
        return start_number

    pattern = re.compile(
        rf"^{int(experiment_type_number):02d}-(\d{{2,}})(?:-|$)",
        flags=re.IGNORECASE,
    )
    used = set()

    for path in folder.glob("*.spe"):
        match = pattern.match(path.stem)
        if match:
            used.add(int(match.group(1)))

    upper_bound = max(1000, max(used, default=0) + 2)

    for candidate in range(start_number, upper_bound):
        if candidate not in used:
            return candidate

    return max(max(used, default=0) + 1, start_number)



def format_angle_token(angle_deg):
    """将目标角度格式化为适合 Windows 文件名的动态词组。"""

    value = float(angle_deg)
    magnitude = compact_number(abs(value), decimals=3)
    # 使用 m 前缀编码负角度，避免连字符分隔清理时丢失负号。
    return f"{'m' if value < 0 else ''}{magnitude}deg"


def format_waveplate_angle_token(angle_deg, waveplate_type=""):
    """生成带可选波片类型的动态角度词组。

    示例：
        15deg
        polarizer 15deg
        hwp 15deg
        qwp 15deg
    """

    angle_token = format_angle_token(angle_deg)
    type_token = sanitize_filename_component(
        waveplate_type,
        default="",
        max_length=50,
    )
    if type_token:
        return f"{type_token} {angle_token}"
    return angle_token

def suggest_repeat_base_name(base_name, folder):
    folder = Path(folder)
    for index in range(1, 1000):
        candidate = sanitize_filename_component(
            f"{base_name}-repeat{index:02d}",
            max_length=210,
        )
        if (
            not (folder / f"{candidate}.spe").exists()
            and not (folder / f"{candidate}.json").exists()
        ):
            return candidate
    raise RuntimeError("无法生成可用的 repeat 文件名")


ACQUISITION_PATH_LIMIT = 235


def validate_output_path(folder, base_name, conservative_limit=ACQUISITION_PATH_LIMIT):
    target = Path(folder) / f"{base_name}.spe"
    problems = []

    if len(str(target)) > int(conservative_limit):
        problems.append(
            f"完整保存路径长度为 {len(str(target))} 个字符，"
            f"超过采谱上限 {conservative_limit}。请缩短文件名或选择更短的保存位置。"
        )

    if target.name.rstrip(" .") != target.name:
        problems.append("文件名不能以空格或句点结尾")

    return problems
