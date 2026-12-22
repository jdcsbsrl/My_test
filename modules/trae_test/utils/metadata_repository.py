"""知识库数据访问层 - 元数据仓储"""

import json
import os
from typing import Any

from .path_utils import PathManager


def validate_registry_data(data):
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("files"), dict)
        or not all(isinstance(x, dict) for x in data["files"].values())
        or not isinstance(data.get("tags", {}), dict)
    ):
        raise ValueError("知识库注册表结构无效")

    def names(items):
        return isinstance(items, list) and all(isinstance(x, str) and x.strip() for x in items)

    for key, record in data["files"].items():
        if not isinstance(key, str) or not key.strip() or not names(record.get("tags", [])):
            raise ValueError("注册表文件编号或标签结构无效")
        for field in ("title", "file_id", "original_path", "chunks_path"):
            if field in record and not isinstance(record[field], str):
                raise ValueError("注册表文件字段类型无效")
        for field in ("chunk_count", "total_size"):
            if field in record and (type(record[field]) is not int or record[field] < 0):
                raise ValueError("注册表计数字段无效")
    for tag, refs in data.get("tags", {}).items():
        if not tag.strip() or not names(refs) or any(ref not in data["files"] for ref in refs):
            raise ValueError("注册表反向标签引用无效")


class MetadataRepository:
    """元数据仓储 - 提供文件注册表管理和标签搜索功能"""

    def __init__(self, kb_base_dir: str = None):
        self.kb_base_dir = kb_base_dir or PathManager.get_kb_base_dir()
        self.metadata_dir = os.path.join(self.kb_base_dir, "metadata")
        self.registry_path = os.path.join(self.metadata_dir, "file_registry.json")

        self._registry = None
        self._rule_file_index = []
        self._rules_loaded = False

    def load_registry(self, *, strict=True):
        """默认严格读取。诊断模式的空结果不进入可复用缓存。"""
        self._registry = None
        try:
            with open(self.registry_path, encoding="utf-8-sig") as stream:
                data = json.load(stream)
            validate_registry_data(data)
        except (ValueError, OSError):
            if strict:
                raise
            return {"files": {}, "tags": {}}
        if not strict:
            return data
        self._registry = data

    def get_registry(self) -> dict[str, Any] | None:
        """获取注册表数据"""
        if self._registry is None:
            self.load_registry()
        return self._registry

    def get_file_by_id(self, file_id: str) -> dict[str, Any] | None:
        """根据文件ID获取文件信息"""
        if not self.get_registry():
            return None
        return self._registry.get("files", {}).get(file_id)

    def get_files_by_tag(self, tag: str) -> list[dict[str, Any]]:
        """根据标签获取文件列表"""
        if not self.get_registry():
            return []

        if tag is None:
            return []

        tag = tag.strip()
        files_list = []

        if tag in self._registry.get("tags", {}):
            file_ids = self._registry["tags"].get(tag, [])
            for file_id in file_ids:
                file_info = self.get_file_by_id(file_id)
                if file_info:
                    files_list.append(file_info)

        if not files_list:
            for existing_tag, file_ids in self._registry.get("tags", {}).items():
                if tag in existing_tag or existing_tag in tag:
                    for file_id in file_ids:
                        file_info = self.get_file_by_id(file_id)
                        if file_info and file_info not in files_list:
                            files_list.append(file_info)

        return files_list

    def search_by_tags(self, *tags: str) -> list[dict[str, Any]]:
        """按多个标签检索文件"""
        if not tags:
            return []

        results = []
        for tag in tags:
            files = self.get_files_by_tag(tag)
            for file_info in files:
                if file_info not in results:
                    results.append(file_info)

        return results

    def ensure_rules_loaded(self):
        """建立规则文件索引（仅扫描元数据，不加载文件内容）"""
        if self._rules_loaded:
            return
        self._rules_loaded = True

        if not self.get_registry():
            return

        rule_tags = [
            "业务规则",
            "销售模块",
            "采购模块",
            "产品模块",
            "财务模块",
            "物流模块",
            "系统模块",
            "WMS仓储",
            "Dashboard",
        ]

        seen_file_ids = set()

        for tag in rule_tags:
            if tag not in self._registry.get("tags", {}):
                continue
            for file_id in self._registry["tags"].get(tag, []):
                if file_id in seen_file_ids:
                    continue
                seen_file_ids.add(file_id)

                file_info = self.get_file_by_id(file_id)
                if not file_info:
                    continue

                original_path = file_info.get("original_path", "")
                if not original_path or not original_path.lower().endswith(".json"):
                    continue

                self._rule_file_index.append(
                    {
                        "file_id": file_id,
                        "title": file_info.get("title", ""),
                        "classification": file_info.get("classification", ""),
                        "original_path": original_path,
                    }
                )

        # Include newly imported structured knowledge files even when their
        # classification/tag is not one of the historical module tags.  The
        # extractor still decides whether a file actually contains rules, so
        # this keeps registration extensible without treating arbitrary text
        # as a business rule.
        for file_id, file_info in self._registry.get("files", {}).items():
            if file_id in seen_file_ids:
                continue
            original_path = file_info.get("original_path", "")
            if not original_path.lower().endswith(".json"):
                continue
            seen_file_ids.add(file_id)
            self._rule_file_index.append(
                {
                    "file_id": file_id,
                    "title": file_info.get("title", ""),
                    "classification": file_info.get("classification", ""),
                    "original_path": original_path,
                }
            )

    def get_rule_file_index(self) -> list[dict[str, Any]]:
        """获取规则文件索引"""
        self.ensure_rules_loaded()
        return self._rule_file_index

    def list_available_files(self) -> list[str]:
        """列出所有可用的文件"""
        if not self.get_registry():
            return []
        return list(self._registry.get("files", {}).keys())

    def get_registry_stats(self) -> dict[str, int]:
        """获取注册表统计信息"""
        files_count = len(self._registry.get("files", {})) if self._registry else 0
        tags_count = len(self._registry.get("tags", {})) if self._registry else 0

        return {"total_files": files_count, "total_tags": tags_count}

    def clear_rule_index(self):
        """清除规则文件索引"""
        self._rule_file_index.clear()
        self._rules_loaded = False
