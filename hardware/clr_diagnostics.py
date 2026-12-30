"""Explain Python.NET bootstrap failures without contacting instruments or altering Windows trust."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
import sys


def framework_release():
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full",
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                return int(winreg.QueryValueEx(key, "Release")[0])
        except (OSError, ValueError):
            pass
    return None


def file_status(path, expected=None):
    # Read only the ZoneId number; never persist referrer or download URLs.
    p = Path(path)
    info = {"path": str(p), "expected_sha256": expected}
    try:
        digest = hashlib.sha256()
        with p.open("rb") as stream:
            for chunk in iter(lambda: stream.read(128 * 1024), b""):
                digest.update(chunk)
        info.update(status="ok", sha256=digest.hexdigest())
        if expected and expected != info["sha256"]:
            info["status"] = "mismatch"
    except FileNotFoundError:
        info["status"] = "missing"
    except OSError as exc:
        info.update(status="unreadable", error=str(exc))
    if os.name == "nt" and info["status"] in {"ok", "mismatch"}:
        try:
            with open(str(p) + ":Zone.Identifier", "rb") as ads:
                buf = ads.read(16384)
            match = re.search(rb"(?im)^\s*ZoneId\s*=\s*(\d+)\s*$",
                              buf.replace(b"\x00", b""))
            if match:
                info["zone_id"] = int(match.group(1))
        except OSError:
            pass
    return info


def snapshot():
    frozen = bool(getattr(sys, "frozen", False))
    info = {"frozen": frozen, "bits": struct.calcsize("P") * 8,
            "framework_release": framework_release(), "files": {}}
    bridges = ("pythonnet/runtime/Python.Runtime.dll", "clr_loader/ffi/dlls/amd64/ClrLoader.dll")
    if frozen:
        root = Path(sys._MEIPASS)
        try:
            manifest = json.loads((root / "bridge-info" / "hashes.json").read_text("utf-8"))
        except (OSError, ValueError):
            manifest = None
        for rel in bridges:
            digest = manifest.get(rel) if isinstance(manifest, dict) else None
            valid = isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            item = file_status(root / rel, digest.lower() if valid else None)
            if not valid and item["status"] == "ok":
                item["status"] = "unverified"
            info["files"][rel] = item
    elif os.name == "nt":
        # Source mode has no release manifest. Inspect installed packages without importing them;
        # packages not installed are reported by the real import with its original cause.
        for rel in bridges:
            package, tail = rel.split("/", 1)
            spec = importlib.util.find_spec(package)
            if spec and spec.origin:
                info["files"][rel] = file_status(Path(spec.origin).parent / tail)
    return info


def diagnosis(info, exc):
    prefix = "Python.NET/.NET 运行时初始化失败。"
    if not info.get("frozen") and isinstance(exc, ModuleNotFoundError) and exc.name in ("clr", "pythonnet"):
        return "当前源码运行环境没有安装 Python.NET。请在启动本程序的 Python 环境安装 requirements-hardware.txt 中列出的依赖。"
    files = info.get("files", {})
    broken = [(Path(k).name, v["status"]) for k, v in files.items() if v.get("status") != "ok"]
    if broken:
        details = "、".join(k + "（" + {"missing": "未找到", "mismatch": "校验不符",
                                     "unreadable": "无法读取", "unverified": "缺少有效的打包校验记录"}.get(s, s) + "）" for k, s in broken)
        if info.get("frozen"):
            return prefix + details + "。请先核对正式 Windows ZIP 的 SHA256，再完整解压到新的本机目录，不要覆盖混装或单独复制 DLL。"
        return prefix + details + "。请核对当前 Python 环境中对应桥接包的安装是否完整。"
    zones = [Path(k).name + "（ZoneId=" + str(v["zone_id"]) + "）"
             for k, v in files.items() if v.get("zone_id") in (3, 4)]
    if zones and not info.get("frozen"):
        return prefix + "检测到源环境桥接 DLL 的 Windows 下载来源标记：" + "、".join(zones) + "。请核对环境及依赖来源；不会自动解除锁定。"
    if zones:
        return (prefix + "检测到 Windows 下载来源标记：" + "、".join(zones)
                + "。.NET 可能因此拒绝加载。请先核对正式 ZIP 的 SHA256；仅在来源可信且实验室策略允许时，"
                "在原 ZIP 属性中确认「解除锁定」，再完整解压到新目录并重启程序。否则联系管理员。程序不会自动解除锁定。")
    release = info.get("framework_release")
    detail = "未检出 .NET Framework 4.x Full 的 Release 值" if release is None else ".NET Framework Release=" + str(release)
    if info.get("frozen"):
        return (prefix + "打包版无需 pip install；" + detail
                + "。请用同目录「CLR自检.cmd」生成报告，核对 x64 .NET Framework 环境、文件权限及安全策略。")
    return prefix + detail + "。请核对当前环境的 Python.NET、.NET Framework 与平台位数。"


def explain(exc):
    try:
        summary = diagnosis(snapshot(), exc)
    except Exception:
        summary = "无法初始化 Python.NET/.NET。请核对运行时和本机 .NET Framework。"
    return summary + "\n原始错误：" + type(exc).__name__ + ": " + str(exc)


def checked_import():
    import clr
    return clr


def load_bridge():
    # Normal source calls keep the original loader error; release builds verify before loading.
    if getattr(sys, "frozen", False):
        info = snapshot()
        if any(f.get("status") != "ok" or f.get("zone_id") in (3, 4) for f in info["files"].values()):
            raise RuntimeError("装载前检查未通过，未加载 Python.NET。")
    return checked_import()


def write_self_test(path):
    # No vendor SDK import, device discovery, Automation, acquisition, registry write or trust edits.
    if Path(path).exists():
        raise FileExistsError(path)
    info = {"frozen": bool(getattr(sys, "frozen", False)), "hardware_access": False}
    try:
        info.update(snapshot())
        if any(f.get("status") != "ok" or f.get("zone_id") in (3, 4)
               for f in info.get("files", {}).values()):
            raise RuntimeError("自检在装载前停止：发现缺件、文件不一致或 Windows 来源标记。")
        checked_import()
        from System import Environment
        info.update(result="pass", clr_version=str(Environment.Version))
    except Exception as exc:
        info.update(result="fail", error_type=type(exc).__name__, error=str(exc),
                    advice=diagnosis(info, exc))
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(info, stream, indent=2, ensure_ascii=False)
    return 0 if info["result"] == "pass" else 1
