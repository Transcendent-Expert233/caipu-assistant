# -*- coding: utf-8 -*-

"""SFG 波长与红外波数之间的换算。"""

from __future__ import annotations

import numpy as np


def sfg_wavelength_to_ir_wavenumber(
    wavelength_nm,
    nir_wavelength_nm: float,
):
    wavelength_nm = np.asarray(wavelength_nm, dtype=float)
    nir_wavelength_nm = float(nir_wavelength_nm)
    if nir_wavelength_nm <= 0:
        raise ValueError("近红外波长必须大于 0 nm")
    if np.any(wavelength_nm <= 0):
        raise ValueError("SFG 波长中存在非正数，无法换算为波数")
    return 1.0e7 / wavelength_nm - 1.0e7 / nir_wavelength_nm


def ir_wavenumber_to_sfg_wavelength(
    ir_wavenumber_cm,
    nir_wavelength_nm: float,
):
    ir_wavenumber_cm = np.asarray(ir_wavenumber_cm, dtype=float)
    nir_wavelength_nm = float(nir_wavelength_nm)
    if nir_wavelength_nm <= 0:
        raise ValueError("近红外波长必须大于 0 nm")
    total_wavenumber = ir_wavenumber_cm + 1.0e7 / nir_wavelength_nm
    if np.any(total_wavenumber <= 0):
        raise ValueError("换算后的总波数非正，无法得到 SFG 波长")
    return 1.0e7 / total_wavenumber


def sort_spectrum_by_ir_axis(ir_axis, wavelength_axis, frames):
    ir_axis = np.asarray(ir_axis, dtype=float)
    wavelength_axis = np.asarray(wavelength_axis, dtype=float)
    frames = np.asarray(frames, dtype=float)
    order = np.argsort(ir_axis)
    return ir_axis[order], wavelength_axis[order], frames[..., order]


def display_range_to_ir_range(
    lower: float,
    upper: float,
    unit: str,
    nir_wavelength_nm: float,
) -> tuple[float, float]:
    lower = float(lower)
    upper = float(upper)
    if unit == "wavelength_nm":
        converted = sfg_wavelength_to_ir_wavenumber(
            np.asarray([lower, upper], dtype=float),
            nir_wavelength_nm,
        )
        lower, upper = float(np.min(converted)), float(np.max(converted))
    else:
        lower, upper = min(lower, upper), max(lower, upper)
    return lower, upper


def spectrum_display_axis(record, unit: str = "ir_wavenumber_cm", default_nir_wavelength_nm: float = 800.0):
    """Return the requested display x-axis for a SpectrumRecord-like object.

    ``unit`` accepts ``ir_wavenumber_cm`` (default) or ``wavelength_nm``.
    The stored calibrated wavelength axis is preferred when available; otherwise
    it is reconstructed from the IR axis and the record's NIR wavelength.
    """

    ir_axis = np.asarray(record.ir_wavenumber_cm, dtype=float)
    if unit != "wavelength_nm":
        return ir_axis

    wavelength_axis = np.asarray(getattr(record, "wavelength_nm", []), dtype=float)
    if wavelength_axis.shape == ir_axis.shape and np.any(np.isfinite(wavelength_axis)):
        return wavelength_axis

    metadata = getattr(record, "metadata", {}) or {}
    nir = float(metadata.get("nir_wavelength_nm") or default_nir_wavelength_nm)
    return ir_wavenumber_to_sfg_wavelength(ir_axis, nir)


def ir_limits_to_display_limits(
    record,
    ir_limits,
    unit: str = "ir_wavenumber_cm",
    default_nir_wavelength_nm: float = 800.0,
):
    """Convert an IR-wavenumber display range to the selected record x-axis."""

    if ir_limits is None or unit != "wavelength_nm":
        return ir_limits
    ir_axis = np.asarray(record.ir_wavenumber_cm, dtype=float)
    display_axis = spectrum_display_axis(record, unit, default_nir_wavelength_nm)
    finite = np.isfinite(ir_axis) & np.isfinite(display_axis)
    if np.count_nonzero(finite) < 2:
        return None
    ir_valid = ir_axis[finite]
    display_valid = display_axis[finite]
    order = np.argsort(ir_valid)
    converted = np.interp(
        np.asarray([float(ir_limits[0]), float(ir_limits[1])], dtype=float),
        ir_valid[order],
        display_valid[order],
    )
    return float(converted[0]), float(converted[1])
