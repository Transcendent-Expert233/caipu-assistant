# -*- coding: utf-8 -*-

"""为数值计算第三方库提供统一调用接口。

业务代码使用稳定入口，适配层根据当前 NumPy 能力选择对应实现。
"""

from __future__ import annotations

import numpy as np


def trapezoid_integral(y, x=None, dx: float = 1.0, axis: int = -1):
    """通过当前 NumPy 可用 API 执行梯形积分。

    调用顺序为 ``numpy.trapezoid``、``numpy.trapz``、基础数组实现，
    对外保持统一的参数与返回语义。
    """

    modern = getattr(np, "trapezoid", None)
    if callable(modern):
        return modern(y, x=x, dx=dx, axis=axis)

    legacy = getattr(np, "trapz", None)
    if callable(legacy):
        return legacy(y, x=x, dx=dx, axis=axis)

    values = np.asarray(y)
    if values.ndim == 0:
        return np.asarray(0.0, dtype=np.result_type(values, float))

    axis = int(axis)
    if axis < 0:
        axis += values.ndim
    if axis < 0 or axis >= values.ndim:
        raise ValueError(f"积分 axis={axis} 超出数组维度 {values.ndim}")
    if values.shape[axis] < 2:
        shape = list(values.shape)
        del shape[axis]
        return np.zeros(shape, dtype=np.result_type(values, float))

    left_slice = [slice(None)] * values.ndim
    right_slice = [slice(None)] * values.ndim
    left_slice[axis] = slice(None, -1)
    right_slice[axis] = slice(1, None)
    pair_sum = values[tuple(left_slice)] + values[tuple(right_slice)]

    if x is None:
        widths = float(dx)
    else:
        coordinates = np.asarray(x)
        if coordinates.ndim == 1:
            if coordinates.size != values.shape[axis]:
                raise ValueError("x 与 y 在积分轴上的长度不一致")
            widths = np.diff(coordinates)
            reshape = [1] * values.ndim
            reshape[axis] = widths.size
            widths = widths.reshape(reshape)
        else:
            if coordinates.shape != values.shape:
                raise ValueError("多维 x 与 y 的形状必须一致")
            widths = np.diff(coordinates, axis=axis)

    return np.sum(pair_sum * widths * 0.5, axis=axis)
