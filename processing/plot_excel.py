"""Readable numeric fields in an external Excel workbook."""

from utils.windows_paths import disk
import math

import numpy as np
import pandas as pd


def _numeric_header(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def read_plot_sheets(path, *, with_generated_names=False, only_sheet=None, exclude=None):
    result, generated_names = {}, {}
    with disk(path).open("rb") as input_stream, pd.ExcelFile(input_stream) as workbook:
        for sheet in workbook.sheet_names:
            if sheet == "说明" or (only_sheet is not None and sheet != only_sheet) or (exclude and exclude(sheet)):
                continue
            frame = workbook.parse(sheet_name=sheet, header=None)
            if len(frame.index) < 1 or len(frame.columns) < 2:
                continue
            head = frame.iloc[0].tolist()
            no_header = all(_numeric_header(value) or pd.isna(value) for value in head)
            values = frame if no_header else frame.iloc[1:]
            useful, generated = {}, {}
            for index, label in enumerate(head, 1):
                synthetic = no_header or pd.isna(label)
                name = f"列 {index}" if synthetic else str(label).strip()
                original = name
                if name in useful:
                    name = f"{original}（列 {index}）"
                    while name in useful:name += f"（列 {index}）"
                if synthetic or name != original:
                    generated[name] = (original, index, synthetic)
                array = pd.to_numeric(values[index-1], errors="coerce").to_numpy(float)
                if np.any(np.isfinite(array)):
                    useful[name] = array
            if len(useful) >= 2:
                result[sheet] = useful
                generated_names[sheet] = generated
    if not result:
        raise ValueError("未找到包含至少两列有效数值的工作表。")
    return (result, generated_names) if with_generated_names else result
