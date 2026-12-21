# -*- coding: utf-8 -*-

"""程序运行目录、配置文件与只读资源路径。"""

from __future__ import annotations

from utils.windows_paths import resolved
from pathlib import Path
import sys


def application_base_dir() -> Path:
    """返回用户可编辑文件所在的程序目录。"""

    if bool(getattr(sys, "frozen", False)):
        return resolved(sys.executable).parent
    return resolved(__file__).parents[1]


def packaged_resource_root() -> Path:
    """返回程序内置只读资源目录。"""

    if bool(getattr(sys, "frozen", False)):
        bundle_root = Path(getattr(sys, "_MEIPASS", resolved(sys.executable).parent))
        return bundle_root / "resources"
    return resolved(__file__).parents[1] / "resources"


def resource_path(*parts: str) -> Path:
    """返回 resources 目录中的指定资源。"""

    return packaged_resource_root().joinpath(*(str(part) for part in parts))


def app_config_path(filename: str) -> Path:
    """返回程序目录中可编辑配置文件的路径。"""

    return application_base_dir() / "config" / str(filename)
