# -*- coding: utf-8 -*-

"""可独立运行的 Princeton Instruments SPE 一维光谱读取器。

支持：
- SPE 3.x：读取 4100 字节头、XML footer、DataFormat 和 WavelengthMapping；
- SPE 2.x：读取 WinSpec/WinView 4100 字节固定头、逐帧数据和多项式波长校准。

当前分析模块只接受每个 frame 为一维的文件；若单个 frame 同时具有两个
大于 1 的空间维度，会明确报错，不自动做 ROI 裁剪或垂直合并。
"""

from __future__ import annotations

from utils.windows_paths import children, disk, exists_checked
import json
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


HEADER_SIZE = 4100
XML_FOOTER_OFFSET_POS = 678
SPE_VERSION_POS = 1992
LEGACY_DTYPE_POS = 108
LEGACY_XDIM_POS = 42
LEGACY_YDIM_POS = 656
LEGACY_FRAME_COUNT_POS = 1446
LEGACY_EXPOSURE_POS = 10
LEGACY_GEOMETRIC_POS = 600
LEGACY_ADC_RATE_POS = 190
LEGACY_LAVGEXP_POS = 668
LEGACY_NUM_ACCUMS_POS = 1422
LEGACY_SOFTWARE_VERSION_POS = 688
LEGACY_XCALIBRATION_POS = 3000
LEGACY_YCALIBRATION_POS = 3489


class SpeReadError(RuntimeError):
    pass


@dataclass
class SpeReadResult:
    path: Path
    frames: np.ndarray
    wavelength_nm: np.ndarray
    spe_metadata: dict[str, Any]
    xml_text: str


def _local_name(tag: str) -> str:
    return str(tag).split("}")[-1].split(":")[-1]


def _read_struct(handle, offset: int, fmt: str):
    handle.seek(offset)
    size = struct.calcsize(fmt)
    data = handle.read(size)
    if len(data) != size:
        raise SpeReadError(f"SPE 头长度不足，无法读取偏移 {offset}")
    return struct.unpack(fmt, data)[0]


def _children_by_name(element, name: str):
    name = name.lower()
    return [child for child in list(element) if _local_name(child.tag).lower() == name]


def _first_descendant(root, name: str):
    name = name.lower()
    for element in root.iter():
        if _local_name(element.tag).lower() == name:
            return element
    return None


def _all_descendants(root, name: str):
    name = name.lower()
    return [
        element
        for element in root.iter()
        if _local_name(element.tag).lower() == name
    ]


def _parse_float_list(text: str) -> np.ndarray:
    cleaned = str(text or "").replace("\n", " ").replace("\r", " ")
    tokens = re.split(r"[,\s]+", cleaned.strip())
    values = []
    for token in tokens:
        if not token:
            continue
        try:
            values.append(float(token))
        except ValueError:
            continue
    return np.asarray(values, dtype=float)


PIXEL_FORMAT_TO_DTYPE = {
    "monochromeunsigned8": np.dtype("<u1"),
    "monochromeunsigned16": np.dtype("<u2"),
    "monochromeunsigned32": np.dtype("<u4"),
    "monochromesigned16": np.dtype("<i2"),
    "monochromesigned32": np.dtype("<i4"),
    "monochromefloating32": np.dtype("<f4"),
    "monochromefloating64": np.dtype("<f8"),
    "unsigned8": np.dtype("<u1"),
    "unsigned16": np.dtype("<u2"),
    "unsigned32": np.dtype("<u4"),
    "int16": np.dtype("<i2"),
    "int32": np.dtype("<i4"),
    "float32": np.dtype("<f4"),
    "float64": np.dtype("<f8"),
}

LEGACY_DTYPE_MAP = {
    0: np.dtype("<f4"),
    1: np.dtype("<i4"),
    2: np.dtype("<i2"),
    3: np.dtype("<u2"),
    8: np.dtype("<u4"),
}


def _normalize_pixel_format(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _parse_numeric_text(element) -> float | None:
    candidates = []
    if element.text:
        candidates.append(element.text)
    for key in ("value", "Value", "current", "Current"):
        if key in element.attrib:
            candidates.append(element.attrib[key])
    for candidate in candidates:
        match = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", str(candidate))
        if match:
            try:
                return float(match.group(0))
            except ValueError:
                pass
    return None


def _element_units(element) -> str:
    for key, value in element.attrib.items():
        if _local_name(key).lower() in {"unit", "units"}:
            return str(value).strip().lower()
    return ""



def _extract_wavelength_mapping_laser_line_nm(root) -> float | None:
    """Read the calibrated laser line stored on Calibrations/WavelengthMapping.

    Do not substitute OnlineExport/CsvFormatOptions/Units/WavelengthLaserLine:
    that separate export-format preference is not the per-file calibration
    laser line used by the application's NIR-to-wavenumber conversion.
    """
    mapping = _first_descendant(root, "WavelengthMapping")
    if mapping is None:
        return None
    try:
        value = float(mapping.attrib.get("laserLine", ""))
    except (TypeError, ValueError):
        return None
    return value if np.isfinite(value) and value > 0 else None


def _extract_csv_export_wavelength_laser_line_nm(root) -> float | None:
    """Read the similarly named CSV export preference for diagnostics only."""
    element = _first_descendant(root, "WavelengthLaserLine")
    if element is None:
        return None
    value = _parse_numeric_text(element)
    if value is None or not np.isfinite(value) or value <= 0:
        return None
    return float(value)


def _extract_exposure_seconds(root) -> tuple[float | None, str]:
    candidates = []
    for element in root.iter():
        name = _local_name(element.tag).lower()
        if "exposure" not in name or "time" not in name:
            continue
        value = _parse_numeric_text(element)
        if value is None or value <= 0:
            continue
        units = _element_units(element)
        candidates.append((name, value, units))

    if not candidates:
        return None, ""

    # 优先名字最明确的设置。
    candidates.sort(
        key=lambda item: (
            0 if item[0] in {"exposuretime", "shuttertimingexposuretime"} else 1,
            len(item[0]),
        )
    )
    name, value, units = candidates[0]
    if units in {"s", "sec", "second", "seconds"}:
        return float(value), f"SPE XML:{name} ({units})"
    if units in {"ms", "msec", "millisecond", "milliseconds"}:
        return float(value) / 1000.0, f"SPE XML:{name} ({units})"
    if units in {"us", "µs", "μs", "microsecond", "microseconds"}:
        return float(value) / 1.0e6, f"SPE XML:{name} ({units})"

    # LightField Experiment XML 的曝光设置通常以毫秒存储；无单位字段按毫秒解析，
    # 并在来源文字中标记该单位推断。
    return float(value) / 1000.0, f"SPE XML:{name}（无单位，按 ms 推断）"


def _extract_frame_combination(root) -> tuple[str | None, int | None, str, bool | str | None]:
    """Read LightField frame-combination settings from SPE XML.

    LightField SPE files commonly serialize ``FramesCombined`` and ``Method``
    as child elements of ``FrameCombination``. Older or alternate exporters may
    place equivalent values in attributes, so both representations are kept
    for backward compatibility.
    """
    elements = _all_descendants(root, "FrameCombination")
    if not elements:
        return None, None, "", None

    element = elements[-1]

    def attribute_value(source, name):
        wanted = str(name).casefold()
        for key, value in source.attrib.items():
            if _local_name(key).casefold() == wanted:
                return value
        return None

    def child_value(source, name):
        matches = _children_by_name(source, name)
        if not matches:
            return None
        child = matches[-1]
        text = str(child.text or "").strip()
        if text:
            return text
        for key in ("value", "current", "Value", "Current"):
            value = attribute_value(child, key)
            if value not in (None, ""):
                return value
        return None

    method_value = attribute_value(element, "method")
    if method_value in (None, ""):
        method_value = child_value(element, "Method")
    method_text = str(method_value or "").strip().casefold()
    method_aliases = {
        "avg": "average",
        "average": "average",
        "mean": "average",
        "sum": "sum",
    }
    method = method_aliases.get(method_text)

    frames_combined_value = attribute_value(element, "framesCombined")
    if frames_combined_value in (None, ""):
        frames_combined_value = child_value(element, "FramesCombined")
    try:
        numeric_frames = float(frames_combined_value)
        frames_combined = (
            int(numeric_frames)
            if np.isfinite(numeric_frames) and numeric_frames >= 1
            and numeric_frames.is_integer()
            else None
        )
    except (TypeError, ValueError):
        frames_combined = None

    method_nodes = _children_by_name(element, "Method")
    relevance = attribute_value(method_nodes[-1], "relevance") if method_nodes else None
    if relevance is not None:
        relevance = {"true": True, "false": False, "1": True, "0": False}.get(relevance.strip().casefold(), relevance)
    return method, frames_combined, "SPE XML:FrameCombination", relevance


def find_sidecar_json_path(spe_path: Path) -> Path | None:
    """Find a matching JSON sidecar, including DOS 8.3 ``.JSO`` names.

    Some archives created through legacy Windows/DOS naming paths preserve the
    three-character extension ``.JSO`` instead of the original ``.JSON``.
    Matching remains restricted to the same filename stem.
    """
    spe_path = Path(spe_path)
    # Fast exact checks cover normal files and the common all-uppercase DOS
    # short extension without scanning the directory for every imported SPE.
    for suffix in (".json", ".JSON", ".jso", ".JSO"):
        candidate = spe_path.with_suffix(suffix)
        if disk(candidate).is_file():
            return candidate

    # Retain case-insensitive support for mixed-case extensions on platforms
    # whose filesystems are case-sensitive.
    try:
        candidates = [
            candidate
            for candidate in children(spe_path.parent)
            if disk(candidate).is_file()
            and candidate.stem.casefold() == spe_path.stem.casefold()
            and candidate.suffix.casefold() in {".json", ".jso"}
        ]
    except OSError:
        return None

    if not candidates:
        return None
    candidates.sort(
        key=lambda candidate: (
            0 if candidate.suffix.casefold() == ".json" else 1,
            candidate.name.casefold(),
        )
    )
    return candidates[0]


def _extract_background_type_from_name(name: str) -> str:
    text = str(name)
    if re.search(r"(?:^|[-_\s])NIR\s*BG(?:$|[-_\s.])", text, flags=re.I):
        return "NIR BG"
    if re.search(r"(?:^|[-_\s])IR\s*BG(?:$|[-_\s.])", text, flags=re.I):
        return "IR BG"
    return ""


def _extract_round_number_from_name(name: str) -> int | None:
    match = re.match(r"^\s*\d{2,3}-(\d{2,3})(?:-|$)", Path(name).stem)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _decode_legacy_text(raw: bytes) -> str:
    return bytes(raw).split(b"\x00", 1)[0].decode("latin1", errors="replace").strip()


def _legacy_wavelength_axis(
    header: bytes,
    calibration_offset: int,
    point_count: int,
) -> tuple[np.ndarray, str, str]:
    """读取 SPE 2.x AxisCalibration 并生成波长轴。"""

    if calibration_offset < 0 or calibration_offset + 489 > len(header):
        raise SpeReadError("SPE 2.x 波长校准结构超出文件头范围")

    label = _decode_legacy_text(
        header[calibration_offset + 18 : calibration_offset + 58]
    )
    lower_label = label.lower()
    if "wavenumber" in lower_label or "cm-1" in lower_label or "cm⁻" in lower_label:
        raise SpeReadError(
            "SPE 2.x 横坐标校准不是波长单位，无法可靠转换为 SFG 波长："
            f"{label or '未标注单位'}"
        )

    calib_valid = int(header[calibration_offset + 98])
    order = int(header[calibration_offset + 101])
    calib_count = int(header[calibration_offset + 102])
    pixels = np.arange(1, int(point_count) + 1, dtype=float)

    def accept(axis, source):
        axis = np.asarray(axis, dtype=float)
        if axis.size != point_count:
            return None
        if not np.all(np.isfinite(axis)):
            return None
        if np.any(axis <= 0) or float(np.ptp(axis)) <= 1.0e-12:
            return None
        return axis, source, label

    if calib_valid and 0 <= order <= 5:
        coefficients = np.asarray(
            struct.unpack_from("<6d", header, calibration_offset + 263),
            dtype=float,
        )
        if np.all(np.isfinite(coefficients[: order + 1])):
            result = accept(
                np.polynomial.polynomial.polyval(
                    pixels,
                    coefficients[: order + 1],
                ),
                f"SPE 2.x 多项式波长校准（{order} 阶）",
            )
            if result is not None:
                return result

    if 2 <= calib_count <= 10:
        pixel_position = np.asarray(
            struct.unpack_from("<10d", header, calibration_offset + 103),
            dtype=float,
        )[:calib_count]
        calibration_value = np.asarray(
            struct.unpack_from("<10d", header, calibration_offset + 183),
            dtype=float,
        )[:calib_count]
        valid = np.isfinite(pixel_position) & np.isfinite(calibration_value)
        pixel_position = pixel_position[valid]
        calibration_value = calibration_value[valid]
        if pixel_position.size >= 2 and np.unique(pixel_position).size >= 2:
            degree = min(3, int(pixel_position.size) - 1)
            try:
                coefficients = np.polyfit(
                    pixel_position,
                    calibration_value,
                    degree,
                )
                result = accept(
                    np.polyval(coefficients, pixels),
                    f"SPE 2.x 校准点拟合（{degree} 阶）",
                )
                if result is not None:
                    return result
            except Exception:
                pass

    offset = float(struct.unpack_from("<d", header, calibration_offset)[0])
    factor = float(struct.unpack_from("<d", header, calibration_offset + 8)[0])
    if np.isfinite(offset) and np.isfinite(factor) and abs(factor) > 0:
        result = accept(
            offset + factor * pixels,
            "SPE 2.x 线性 offset/factor 波长校准",
        )
        if result is not None:
            return result

    raise SpeReadError(
        "SPE 2.x 文件中没有可用的波长校准。"
        "该分析流程需要波长横坐标，无法用像素编号代替。"
    )


class SpeReader:
    def _read_legacy(
        self,
        path: Path,
        handle,
        version: float,
        source_name: str,
    ) -> SpeReadResult:
        handle.seek(0)
        header = handle.read(HEADER_SIZE)
        if len(header) != HEADER_SIZE:
            raise SpeReadError("SPE 2.x 文件头不足 4100 字节，文件可能损坏")

        width = int(struct.unpack_from("<H", header, LEGACY_XDIM_POS)[0])
        height = int(struct.unpack_from("<H", header, LEGACY_YDIM_POS)[0])
        if width <= 0 or height <= 0:
            raise SpeReadError(f"SPE 2.x 数据尺寸无效：{width} × {height}")
        if width > 1 and height > 1:
            raise SpeReadError(
                "文件数据维度错误：单个 frame 为 "
                f"{height} × {width} 的二维数据。本模块只接受一维光谱，"
                "不会自动进行 ROI 裁剪或垂直合并。"
            )

        dtype_code = int(struct.unpack_from("<h", header, LEGACY_DTYPE_POS)[0])
        dtype = LEGACY_DTYPE_MAP.get(dtype_code)
        if dtype is None:
            raise SpeReadError(f"无法识别 SPE 2.x 像素类型代码：{dtype_code}")

        pixels_per_frame = int(width * height)
        bytes_per_frame = int(pixels_per_frame * dtype.itemsize)
        file_size = disk(path).stat().st_size
        data_bytes = file_size - HEADER_SIZE
        if data_bytes < bytes_per_frame:
            raise SpeReadError("SPE 2.x 数据区小于一个 frame，文件可能不完整")

        header_frame_count = int(
            struct.unpack_from("<i", header, LEGACY_FRAME_COUNT_POS)[0]
        )
        size_frame_count, remainder = divmod(data_bytes, bytes_per_frame)
        if remainder == 0 and size_frame_count > 0:
            frame_count = int(size_frame_count)
            frame_count_source = "SPE 2.x 文件大小"
        elif header_frame_count > 0 and HEADER_SIZE + header_frame_count * bytes_per_frame <= file_size:
            frame_count = int(header_frame_count)
            frame_count_source = "SPE 2.x 头 NumFrames"
        else:
            raise SpeReadError(
                "SPE 2.x frame 数无法确定：文件大小与头信息不一致"
            )

        handle.seek(HEADER_SIZE)
        raw = handle.read(frame_count * bytes_per_frame)
        if len(raw) != frame_count * bytes_per_frame:
            raise SpeReadError("SPE 2.x 数据区读取不足，文件可能不完整")
        data = np.frombuffer(
            raw,
            dtype=dtype,
            count=frame_count * pixels_per_frame,
        ).reshape((frame_count, height, width))

        if height == 1:
            frames = data[:, 0, :]
            calibration_offset = LEGACY_XCALIBRATION_POS
        else:
            frames = data[:, :, 0]
            calibration_offset = LEGACY_YCALIBRATION_POS

        # WinSpec 某些 ADC/Reverse 组合会反转数据顺序；沿用 WinSpec 2.6
        # 按 SPE 元数据提供的映射读取横坐标，随后由 importer 统一排序。
        geometric = int(
            struct.unpack_from("<H", header, LEGACY_GEOMETRIC_POS)[0]
        )
        adc_rate = int(struct.unpack_from("<H", header, LEGACY_ADC_RATE_POS)[0])
        reverse_flag = bool(geometric & 0x02)
        adc_100khz = adc_rate == 6
        data_reversed = bool(reverse_flag) ^ bool(adc_100khz)
        if data_reversed:
            frames = frames[:, ::-1]

        wavelength_nm, calibration_source, calibration_label = (
            _legacy_wavelength_axis(
                header,
                calibration_offset,
                max(width, height),
            )
        )

        exposure_seconds = float(
            struct.unpack_from("<f", header, LEGACY_EXPOSURE_POS)[0]
        )
        if not np.isfinite(exposure_seconds) or exposure_seconds <= 0:
            exposure_seconds = None

        num_accums = int(
            struct.unpack_from("<I", header, LEGACY_NUM_ACCUMS_POS)[0]
        )
        lavgexp = int(
            struct.unpack_from("<i", header, LEGACY_LAVGEXP_POS)[0]
        )
        exposures_per_frame = None
        accumulation_source = ""
        if 1 <= num_accums <= 1_000_000:
            exposures_per_frame = num_accums
            accumulation_source = "SPE 2.x 头 NumExpAccums"
        elif 1 <= lavgexp <= 1_000_000:
            exposures_per_frame = lavgexp
            accumulation_source = "SPE 2.x 头 lavgexp"

        software_version = _decode_legacy_text(
            header[
                LEGACY_SOFTWARE_VERSION_POS : LEGACY_SOFTWARE_VERSION_POS + 16
            ]
        )

        spe_metadata = {
            "spe_version": float(version) if np.isfinite(version) else 2.0,
            "spe_format": "SPE 2.x legacy header",
            "software_version": software_version,
            "frame_count": frame_count,
            "frame_count_source": frame_count_source,
            "point_count": int(max(width, height)),
            "roi_width": width,
            "roi_height": height,
            "pixel_format": str(dtype),
            "exposure_seconds": exposure_seconds,
            "exposure_source": (
                "SPE 2.x header: exp_sec" if exposure_seconds is not None else ""
            ),
            "exposures_per_frame": exposures_per_frame,
            "exposures_per_frame_source": accumulation_source,
            # SPE 2.x 头提供积累次数；Sum/Average 组合方式由可用外部元数据继续解析。
            "frame_combination": None,
            "frame_combination_source": "",
            "wavelength_calibration_source": calibration_source,
            "wavelength_calibration_label": calibration_label,
            "legacy_data_reversed": data_reversed,
            "background_type": _extract_background_type_from_name(source_name),
            "round_number": _extract_round_number_from_name(source_name),
        }

        return SpeReadResult(
            path=path,
            frames=np.asarray(frames, dtype=float),
            wavelength_nm=np.asarray(wavelength_nm, dtype=float),
            spe_metadata=spe_metadata,
            xml_text="",
        )

    def read(self, path, *, source_name=None) -> SpeReadResult:
        path = Path(path)
        source_name = source_name or path.name
        if not exists_checked(path):
            raise SpeReadError(f"SPE 文件不存在：{path}")

        with disk(path).open("rb") as handle:
            version = float(_read_struct(handle, SPE_VERSION_POS, "<f"))
            if not np.isfinite(version) or version < 3.0:
                return self._read_legacy(path, handle, version, source_name)

            footer_offset = int(_read_struct(handle, XML_FOOTER_OFFSET_POS, "<Q"))
            file_size = disk(path).stat().st_size
            if footer_offset < HEADER_SIZE or footer_offset >= file_size:
                raise SpeReadError(
                    f"XML footer 偏移无效（{footer_offset}），文件可能损坏：{path.name}"
                )

            handle.seek(footer_offset)
            xml_bytes = handle.read()
            xml_text = xml_bytes.decode("utf-8-sig", errors="replace").rstrip("\x00")
            try:
                root = ET.fromstring(xml_text)
            except ET.ParseError as exc:
                raise SpeReadError(f"SPE XML footer 解析失败：{exc}") from exc

            data_format = _first_descendant(root, "DataFormat")
            if data_format is None:
                raise SpeReadError("SPE XML 中缺少 DataFormat")

            frame_block = None
            for element in data_format.iter():
                if _local_name(element.tag).lower() != "datablock":
                    continue
                if str(element.attrib.get("type", "")).lower() == "frame":
                    frame_block = element
                    break
            if frame_block is None:
                raise SpeReadError("SPE XML 中缺少 Frame DataBlock")

            region_blocks = [
                child
                for child in list(frame_block)
                if _local_name(child.tag).lower() == "datablock"
                and str(child.attrib.get("type", "")).lower() == "region"
            ]
            if not region_blocks:
                # 精简 SPE 文件从固定头字段读取帧尺寸。
                width = int(_read_struct(handle, LEGACY_XDIM_POS, "<H"))
                height = int(_read_struct(handle, LEGACY_YDIM_POS, "<H"))
                region_blocks = [
                    ET.Element(
                        "DataBlock",
                        {
                            "type": "Region",
                            "width": str(width),
                            "height": str(height),
                        },
                    )
                ]

            if len(region_blocks) != 1:
                raise SpeReadError(
                    f"检测到 {len(region_blocks)} 个 ROI。本模块只接受单 ROI 的一维光谱。"
                )

            region = region_blocks[0]
            try:
                width = int(region.attrib.get("width", 0))
                height = int(region.attrib.get("height", 0))
            except ValueError as exc:
                raise SpeReadError("ROI 尺寸无法解析") from exc
            if width <= 0 or height <= 0:
                raise SpeReadError(f"ROI 尺寸无效：{width} × {height}")
            if width > 1 and height > 1:
                raise SpeReadError(
                    "文件数据维度错误：单个 frame 为 "
                    f"{height} × {width} 的二维数据。本模块只接受一维光谱，"
                    "不会自动进行 ROI 裁剪或垂直合并。请在 LightField 中检查 ROI/Binning。"
                )
            point_count = max(width, height)

            try:
                frame_count = int(frame_block.attrib.get("count", 0))
            except ValueError:
                frame_count = 0
            if frame_count <= 0:
                frame_count = int(_read_struct(handle, LEGACY_FRAME_COUNT_POS, "<i"))
            if frame_count <= 0:
                raise SpeReadError("SPE frame 数无效")

            pixel_format = frame_block.attrib.get("pixelFormat", "")
            dtype = PIXEL_FORMAT_TO_DTYPE.get(_normalize_pixel_format(pixel_format))
            if dtype is None:
                legacy_code = int(_read_struct(handle, LEGACY_DTYPE_POS, "<H"))
                dtype = LEGACY_DTYPE_MAP.get(legacy_code)
            if dtype is None:
                raise SpeReadError(f"无法识别 SPE 像素格式：{pixel_format!r}")

            frame_size = int(frame_block.attrib.get("size", point_count * dtype.itemsize))
            frame_stride = int(frame_block.attrib.get("stride", frame_size))
            minimum_frame_bytes = point_count * dtype.itemsize
            if frame_size < minimum_frame_bytes or frame_stride < minimum_frame_bytes:
                raise SpeReadError("SPE Frame size/stride 小于像素数据长度")

            frames = np.empty((frame_count, point_count), dtype=float)
            for frame_index in range(frame_count):
                position = HEADER_SIZE + frame_index * frame_stride
                handle.seek(position)
                raw = handle.read(minimum_frame_bytes)
                if len(raw) != minimum_frame_bytes:
                    raise SpeReadError(
                        f"读取 Frame {frame_index + 1} 时数据不足，文件可能不完整"
                    )
                array = np.frombuffer(raw, dtype=dtype, count=point_count)
                frames[frame_index] = array.astype(float, copy=False)

            wavelength_mapping = _first_descendant(root, "WavelengthMapping")
            wavelength_element = (
                None
                if wavelength_mapping is None
                else _first_descendant(wavelength_mapping, "Wavelength")
            )
            if wavelength_element is None:
                raise SpeReadError("SPE XML 中缺少 WavelengthMapping，无法获得横坐标")
            wavelength_nm = _parse_float_list(wavelength_element.text or "")
            if wavelength_nm.size == 0:
                raise SpeReadError("SPE WavelengthMapping 为空")

            if wavelength_nm.size != point_count:
                # 尝试根据 SensorMapping 选取当前 ROI 对应的横向像素。
                sensor_mapping = _first_descendant(root, "SensorMapping")
                selected = None
                if sensor_mapping is not None:
                    try:
                        x = int(sensor_mapping.attrib.get("x", 0))
                        physical_width = int(sensor_mapping.attrib.get("width", point_count))
                        x_binning = max(1, int(sensor_mapping.attrib.get("xBinning", 1)))
                        indices = np.arange(x, x + physical_width, x_binning, dtype=int)
                        if indices.size == point_count and indices.max(initial=-1) < wavelength_nm.size:
                            selected = wavelength_nm[indices]
                    except (TypeError, ValueError):
                        selected = None
                if selected is not None:
                    wavelength_nm = selected
                elif wavelength_nm.size >= 2:
                    # footer 只提供全传感器映射时，以数据宽度提取对应的一维映射。
                    wavelength_nm = np.interp(
                        np.linspace(0, wavelength_nm.size - 1, point_count),
                        np.arange(wavelength_nm.size),
                        wavelength_nm,
                    )
                else:
                    raise SpeReadError(
                        f"波长点数 {wavelength_nm.size} 与光谱点数 {point_count} 不一致"
                    )

            exposure_seconds, exposure_source = _extract_exposure_seconds(root)
            combination_mode, exposures_per_frame, combination_source, combination_relevance = (
                _extract_frame_combination(root)
            )

            laser_line_nm = _extract_wavelength_mapping_laser_line_nm(root)
            csv_export_laser_line_nm = (
                _extract_csv_export_wavelength_laser_line_nm(root)
            )

            spe_metadata = {
                "spe_version": version,
                "nir_wavelength_nm": laser_line_nm,
                "nir_wavelength_source": (
                    "SPE XML:WavelengthMapping@laserLine"
                    if laser_line_nm is not None else ""
                ),
                "csv_export_wavelength_laser_line_nm": csv_export_laser_line_nm,
                "frame_count": frame_count,
                "point_count": point_count,
                "roi_width": width,
                "roi_height": height,
                "pixel_format": pixel_format or str(dtype),
                "exposure_seconds": exposure_seconds,
                "exposure_source": exposure_source,
                "exposures_per_frame": exposures_per_frame,
                "frame_combination": combination_mode,
                "frame_combination_relevance": combination_relevance,
                "frame_combination_source": combination_source,
                "background_type": _extract_background_type_from_name(source_name),
                "round_number": _extract_round_number_from_name(source_name),
            }

            return SpeReadResult(
                path=path,
                frames=frames,
                wavelength_nm=np.asarray(wavelength_nm, dtype=float),
                spe_metadata=spe_metadata,
                xml_text=xml_text,
            )


def load_sidecar_json(
    spe_path: Path,
    sidecar_path: Path | None = None,
    *, on_error=None,
) -> dict[str, Any]:
    path = Path(sidecar_path) if sidecar_path is not None else find_sidecar_json_path(spe_path)
    if path is None:
        return {}
    try:
        with disk(path).open("r", encoding="utf-8-sig") as handle:
            value = json.load(handle)
        if not isinstance(value, dict):
            raise ValueError("逐谱 JSON 顶层应为对象。")
        return value
    except Exception as exc:
        if on_error:
            on_error(exc)
        return {}


def read_spe_laser_line_nm(path) -> float | None:
    """仅读取 SPE v3 XML 中的 WavelengthMapping@laserLine，不加载光谱帧。

    采集结束后写入 sidecar 时使用，避免为了提取一个属性而再次把整份 SPE
    的所有 frame 载入内存。SPE 2.x 没有该 XML 属性时返回 None。
    """
    path = Path(path)
    if not disk(path).is_file():
        raise SpeReadError(f"SPE 文件不存在：{path}")
    with disk(path).open("rb") as handle:
        version = float(_read_struct(handle, SPE_VERSION_POS, "<f"))
        if not np.isfinite(version) or version < 3.0:
            return None
        footer_offset = int(_read_struct(handle, XML_FOOTER_OFFSET_POS, "<Q"))
        file_size = disk(path).stat().st_size
        if footer_offset < HEADER_SIZE or footer_offset >= file_size:
            raise SpeReadError(f"XML footer 偏移无效：{path.name}")
        handle.seek(footer_offset)
        xml_text = handle.read().decode("utf-8-sig", errors="replace").rstrip("\x00")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise SpeReadError(f"SPE XML footer 解析失败：{exc}") from exc
    return _extract_wavelength_mapping_laser_line_nm(root)
