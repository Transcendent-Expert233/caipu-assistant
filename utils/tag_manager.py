# -*- coding: utf-8 -*-

import json
from pathlib import Path

from utils.app_paths import app_config_path
from utils.json_storage import atomic_write_json, backup_corrupt_file


class TagManager:
    def __init__(self, path=None):
        self.path = (
            app_config_path("naming_tags.json")
            if path is None
            else Path(path)
        )
        self.tags = []
        self.hidden_preset_tags = []
        self.last_warning = ""
        self.load()

    @staticmethod
    def _clean_list(items):
        result = []
        for item in items or []:
            text = str(item).strip()
            if text and text not in result:
                result.append(text)
        return result

    def load(self):
        self.last_warning = ""
        if not self.path.exists():
            self.save()
            return

        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.tags = self._clean_list(data)
                self.hidden_preset_tags = []
            elif isinstance(data, dict):
                self.tags = self._clean_list(data.get("custom_tags", []))
                self.hidden_preset_tags = self._clean_list(
                    data.get("hidden_preset_tags", [])
                )
            else:
                raise ValueError("命名标签配置必须是 JSON list/object")
        except Exception as exc:
            backup = None
            try:
                backup = backup_corrupt_file(self.path)
            except Exception:
                backup = None
            self.tags = []
            self.hidden_preset_tags = []
            self.save()
            backup_text = f"；原文件已备份到 {backup}" if backup is not None else ""
            self.last_warning = (
                "命名标签配置无法读取，已恢复为空配置"
                f"（{type(exc).__name__}: {exc}）{backup_text}"
            )

    def save(self):
        atomic_write_json(
            self.path,
            {
                "custom_tags": self.tags,
                "hidden_preset_tags": self.hidden_preset_tags,
            },
        )

    def add(self, tag):
        tag = str(tag or "").strip()
        if not tag:
            return False

        changed = False
        if tag in self.hidden_preset_tags:
            self.hidden_preset_tags.remove(tag)
            changed = True
        if tag not in self.tags:
            self.tags.append(tag)
            changed = True
        if changed:
            self.save()
        return True

    def remove(self, tag):
        tag = str(tag or "").strip()
        if tag in self.tags:
            self.tags.remove(tag)
            self.save()
            return True
        return False

    def hide_preset(self, tag):
        tag = str(tag or "").strip()
        if not tag:
            return False
        if tag not in self.hidden_preset_tags:
            self.hidden_preset_tags.append(tag)
            self.save()
            return True
        return False

    def restore_all_presets(self):
        if not self.hidden_preset_tags:
            return False
        self.hidden_preset_tags = []
        self.save()
        return True
