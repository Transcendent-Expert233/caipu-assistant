"""Offline entry point for testing the Stage 1 project foundation."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict

from infrastructure.project.assets import AssetRef
from infrastructure.project.files import ProjectError
from infrastructure.project.preferences import MachineSettings, TEMPLATE_IDS
from .project_service import ProjectService


def _command_parser():
    parser = argparse.ArgumentParser(prog="main.py --project", description="项目存储工具")
    subcommands = parser.add_subparsers(dest="command", required=True)
    initialize = subcommands.add_parser("init", help="新建空白项目")
    initialize.add_argument("path")
    initialize.add_argument("--name")
    initialize.add_argument("--template", choices=TEMPLATE_IDS, default="public")
    check = subcommands.add_parser("check", help="打开项目并检查文件")
    check.add_argument("path")
    check.add_argument("--full", action="store_true", help="对所有已登记文件核验 SHA-256")
    get = subcommands.add_parser("settings", help="读取项目默认参数")
    get.add_argument("path")
    update = subcommands.add_parser("set", help="更新项目默认参数")
    update.add_argument("path")
    update.add_argument("key")
    update.add_argument("value", help="使用 JSON 表示值")
    put = subcommands.add_parser("write-array", help="用 JSON 数组验证项目数组写入")
    put.add_argument("path")
    put.add_argument("arrays", help="数组名到数值列表的 JSON 对象")
    put.add_argument("--format", choices=("npz", "npy"), default="npz")
    read = subcommands.add_parser("array-info", help="读取并显示已登记数组的形状和类型")
    read.add_argument("path")
    read.add_argument("asset_id")
    read.add_argument("--verify", action="store_true")
    recover = subcommands.add_parser("recover-array", help="校验后完成中断的数组登记")
    recover.add_argument("path")
    recover.add_argument("asset_id")
    machine = subcommands.add_parser("init-machine", help="初始化独立的本机配置")
    machine.add_argument("--path")
    machine.add_argument("--template", choices=TEMPLATE_IDS, default="public")
    return parser


def _context(data):
    return {"name": data.context.name, "project_uuid": data.context.project_uuid,
            "path": str(data.context.root)}


def _execute(args):
    if args.command == "init":
        with ProjectService.create(args.path, name=args.name, template_id=args.template) as data:
            return _context(data), 0
    if args.command == "init-machine":
        machine = MachineSettings(args.path)
        machine.initialize(args.template)
        return {"path": str(machine.path)}, 0
    with ProjectService.open(args.path) as data:
        if args.command == "check":
            issues = data.inspect(full=True) if args.full else data.open_issues
            return {**_context(data), "issues": [asdict(item) for item in issues]}, 1 if issues else 0
        if args.command == "settings":
            return data.settings(), 0
        if args.command == "set":
            data.save_settings({args.key: json.loads(args.value)})
            return {args.key: data.settings()[args.key]}, 0
        if args.command == "write-array":
            arrays = json.loads(args.arrays)
            if not isinstance(arrays, dict):
                raise ProjectError("数组须以 JSON 对象表示。")
            return asdict(data.write_arrays(arrays, file_format=args.format)), 0
        if args.command == "recover-array":
            return asdict(data.recover_array_write(args.asset_id)), 0
        reference = AssetRef(data.context.project_uuid, args.asset_id)
        arrays = data.read_arrays(reference, verify_hash=args.verify)
        return {key: {"shape": value.shape, "dtype": str(value.dtype)}
                for key, value in arrays.items()}, 0


def run(argv):
    args = _command_parser().parse_args(argv)
    try:
        result, status = _execute(args)
    except (ProjectError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"项目操作失败：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return status
