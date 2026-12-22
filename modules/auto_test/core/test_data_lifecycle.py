"""测试数据生命周期管理器 - 测试数据准备与清理工具

核心功能：
- 支持测试前数据自动准备和环境初始化
- 实现测试后数据自动清理和环境恢复
- 提供数据准备/清理失败的重试机制和异常处理
- 支持多环境（开发、测试、预生产）的数据管理策略
- 级联删除策略（基于Kahn拓扑排序，含环检测）
- 兜底清理机制（API失败→DB直连）
"""

import logging
import json
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from modules.auto_test.core.db_helper import DBHelper
from modules.auto_test.core.execution_auth import check_authorization
from modules.trae_test.utils.runtime_paths import runtime_dir

logger = logging.getLogger(__name__)


class CleanupFailureError(RuntimeError):
    """Raised when one or more cleanup operations are not confirmed successful."""


class CleanupOwnershipError(ValueError):
    """Raised when a cleanup target is not owned by the current test run."""


@dataclass(frozen=True)
class DataOperationGrant:
    """限定环境、运行归属和操作种类的授权记录。"""

    environment: str
    run_id: str
    worker_id: str
    tenant_id: str
    operations: frozenset[str]
    authorized_by: str
    simulation_only: bool = True


def _safe_runtime_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return cleaned or "unknown"


def _cleanup_failure_path(
    run_id: str | None = None,
    worker_id: str | None = None,
    tenant_id: str | None = None,
) -> Path:
    run_id = _safe_runtime_component(run_id or os.getenv("TEST_RUN_ID", "local"))
    worker_id = _safe_runtime_component(worker_id or os.getenv("PYTEST_XDIST_WORKER", "master"))
    tenant_id = _safe_runtime_component(
        tenant_id
        or os.getenv("TEST_TENANT_ID")
        or os.getenv("AUTO_TEST_TENANT_ID")
        or os.getenv("TENANT_ID")
        or "000000"
    )
    report_dir = runtime_dir("reports") / "runs" / run_id / worker_id / tenant_id
    report_dir.mkdir(parents=True, exist_ok=True)
    return report_dir / "cleanup-failures.jsonl"


class TestDataLifecycleManager:
    """测试数据生命周期管理器（含级联删除策略和兜底清理机制）"""

    # 数据类型的数据库表映射（用于DB兜底清理）
    TABLE_MAP = {
        "order": "sales_order",
        "delivery": "delivery_order",
        "invoice": "invoice",
        "inventory": "oms_inventory",
        "sku": "oms_sku",
    }

    def __init__(
        self,
        env: str = "test",
        *,
        run_id: str | None = None,
        worker_id: str | None = None,
        tenant_id: str | None = None,
        simulation_only: bool = False,
        db_fallback_grant: DataOperationGrant | None = None,
        operation_grants: dict[str, DataOperationGrant] | None = None,
    ):
        self.env = str(env or "").strip().lower()
        self.run_id = run_id or os.getenv("TEST_RUN_ID") or uuid.uuid4().hex
        self.worker_id = worker_id or os.getenv("PYTEST_XDIST_WORKER") or "master"
        self.tenant_id = (
            tenant_id
            or os.getenv("TEST_TENANT_ID")
            or os.getenv("AUTO_TEST_TENANT_ID")
            or os.getenv("TENANT_ID")
            or "000000"
        )
        self._setup_tasks: list[tuple] = []
        self._setup_operations: dict[str, tuple[str, dict | None]] = {}
        self._cleanup_tasks: list[dict[str, Any]] = []
        self._retry_config = {
            "max_retries": 3,
            "retry_delay": 2,  # seconds
        }
        # 依赖关系图（用于拓扑排序）
        self._dependency_graph: dict[str, list[str]] = {}
        # 已创建的测试数据记录（用于清理）
        self._created_data: list[dict[str, Any]] = []
        self._retired_targets: set[tuple[str, str]] = set()
        self._simulation_cleanup_grants: dict[tuple[str, str], DataOperationGrant] = {}
        self._cleanup_failures: list[dict[str, Any]] = []
        # DB 兜底只允许项目认可的测试环境，未知环境默认关闭。
        self.simulation_only = simulation_only
        self.db_fallback_grant = db_fallback_grant
        self.operation_grants = dict(operation_grants or {})
        self._sample_pool: dict[str, tuple[tuple, datetime]] = {}
        self._sample_pool_lock = threading.RLock()
        self._enable_db_fallback = not simulation_only and self.env in {"test", "test_env", "uat"}
        self.db_helper = DBHelper(env=self.env) if self._enable_db_fallback else None

    def sample_pool_get(self, key: str, now: datetime) -> tuple:
        with self._sample_pool_lock:
            entry = self._sample_pool.get(key)
            if entry is None:
                return ()
            refs, expiry = entry
            if expiry <= now:
                self._sample_pool.pop(key, None)
                return ()
            return refs

    def sample_pool_put(self, key: str, refs: tuple, expiry: datetime) -> None:
        with self._sample_pool_lock:
            if key not in self._sample_pool and len(self._sample_pool) >= 256:
                self._sample_pool.pop(next(iter(self._sample_pool)))
            self._sample_pool[key] = (refs, expiry)

    def sample_pool_drop(self, key: str) -> None:
        with self._sample_pool_lock:
            self._sample_pool.pop(key, None)

    def authorize_simulated_operation(self, operation: str, grant: DataOperationGrant, target: dict) -> None:
        if not self.simulation_only or self.env not in {"test", "uat"}:
            raise CleanupOwnershipError("仅隔离模拟管理器允许执行模拟数据操作")
        check_authorization()
        if (
            not isinstance(grant, DataOperationGrant)
            or not grant.simulation_only
            or not grant.authorized_by.strip()
            or operation not in grant.operations
            or grant.environment != self.env
            or (grant.run_id, grant.worker_id, grant.tenant_id) != (self.run_id, self.worker_id, self.tenant_id)
        ):
            raise CleanupOwnershipError(f"模拟操作 {operation} 缺少匹配的授权")
        self._validate_owned_target(target)

    def authorize_source_read(self, source_name: str, environment: str) -> None:
        """真实来源读取需要独立、按来源和运行范围登记的授权。"""
        check_authorization()
        grant = self.operation_grants.get(f"read:{source_name}")
        if (
            self.simulation_only
            or environment != self.env
            or not isinstance(grant, DataOperationGrant)
            or grant.simulation_only
            or not grant.authorized_by.strip()
            or "read" not in grant.operations
            or grant.environment != environment
            or (grant.run_id, grant.worker_id, grant.tenant_id) != (self.run_id, self.worker_id, self.tenant_id)
        ):
            raise CleanupOwnershipError("数据来源读取缺少匹配的独立授权")

    def create_simulated(self, data_type: str, creator: Callable, cleanup: Callable, grant: DataOperationGrant) -> str:
        """创建仅限本地模拟回调的数据，并登记本轮所有权。"""
        target = {
            "type": data_type,
            "id": "pending",
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "tenant_id": self.tenant_id,
            "environment": self.env,
        }
        self.authorize_simulated_operation("create", grant, target)
        self.authorize_simulated_operation("cleanup", grant, target)
        created_id = creator()
        if isinstance(created_id, bool) or not isinstance(created_id, (str, int)) or not str(created_id).strip():
            raise CleanupOwnershipError("模拟创建未返回有效标识")
        data_id = str(created_id)
        target["id"] = data_id
        self._validate_owned_target(target)

        def owned_cleanup():
            self.authorize_simulated_operation("cleanup", grant, target)
            return cleanup(data_id)

        self.register_created_data(
            data_type,
            data_id,
            owned_cleanup,
            owner_run_id=self.run_id,
            owner_worker_id=self.worker_id,
            owner_tenant_id=self.tenant_id,
            owner_environment=self.env,
        )
        self._simulation_cleanup_grants[data_type, data_id] = grant
        return data_id

    def _registered_simulated_target(self, data_type: str, data_id: str) -> dict:
        for item in self._created_data:
            if item["type"] == data_type and item["id"] == data_id:
                self._validate_owned_target(item)
                return item
        raise CleanupOwnershipError("目标不属于本轮已登记的模拟数据")

    def modify_simulated(self, data_type: str, data_id: str, modify: Callable, grant: DataOperationGrant) -> Any:
        target = self._registered_simulated_target(data_type, data_id)
        self.authorize_simulated_operation("modify", grant, target)
        return modify(data_id)

    def cleanup_simulated(self, data_type: str, data_id: str, grant: DataOperationGrant) -> None:
        target = self._registered_simulated_target(data_type, data_id)
        self.authorize_simulated_operation("cleanup", grant, target)
        if target["cleanup"]() is False:
            raise CleanupFailureError("模拟清理未确认成功")
        self._complete_cleanup(target)

    def _authorize_db_fallback(self, target: dict) -> None:
        if not self._enable_db_fallback or self.simulation_only:
            raise CleanupOwnershipError("当前环境禁止数据库兜底")
        check_authorization()
        grant = self.db_fallback_grant
        if (
            not isinstance(grant, DataOperationGrant)
            or grant.simulation_only
            or not grant.authorized_by.strip()
            or "db_fallback" not in grant.operations
            or grant.environment != self.env
            or (grant.run_id, grant.worker_id, grant.tenant_id) != (self.run_id, self.worker_id, self.tenant_id)
        ):
            raise CleanupOwnershipError("数据库兜底缺少匹配的独立授权")
        self._validate_owned_target(target)
        self._require_registered_target(target)

    def _authorize_owned_operation(self, operation: str, target: dict | None) -> None:
        if operation not in {"create", "modify", "cleanup"} or not isinstance(target, dict):
            raise CleanupOwnershipError("数据操作需要明确操作类型和归属目标")
        check_authorization()
        grant = self.operation_grants.get(operation)
        if (
            not isinstance(grant, DataOperationGrant)
            or grant.simulation_only != self.simulation_only
            or not grant.authorized_by.strip()
            or operation not in grant.operations
            or grant.environment != self.env
            or (grant.run_id, grant.worker_id, grant.tenant_id) != (self.run_id, self.worker_id, self.tenant_id)
        ):
            raise CleanupOwnershipError(f"数据操作 {operation} 缺少匹配的独立授权")
        self._validate_owned_target(target)
        if operation == "modify" and not any(
            item["type"] == target["type"] and item["id"] == target["id"] for item in self._created_data
        ):
            raise CleanupOwnershipError("修改目标未登记为本轮拥有的数据")
        if operation == "cleanup":
            self._require_registered_target(target)

    def _require_registered_target(self, target: dict) -> dict:
        self._validate_owned_target(target)
        for record in self._created_data:
            if all(
                record.get(k) == target.get(k)
                for k in ("type", "id", "run_id", "worker_id", "tenant_id", "environment")
            ):
                return record
        raise CleanupOwnershipError("清理目标未登记为本轮拥有的数据")

    def register_setup_task(
        self,
        task: Callable,
        *args,
        dependencies: list[str] | None = None,
        task_name: str | None = None,
        operation_kind: str = "create",
        operation_target: dict | None = None,
        **kwargs,
    ) -> None:
        """注册数据准备任务

        Args:
            task: 准备任务函数
            dependencies: 依赖的其他任务名称列表
            task_name: 任务名称（用于依赖关系标识），默认自动生成
        """
        if task_name is None:
            task_name = f"task_{len(self._setup_tasks)}"
        self._setup_tasks.append((task_name, task, args, kwargs))
        self._setup_operations[task_name] = (operation_kind, operation_target)

        # 注册依赖关系
        if dependencies:
            self._dependency_graph[task_name] = dependencies

    def register_cleanup_task(
        self,
        task: Callable,
        *args,
        fallback: Callable | None = None,
        bind_target: bool = False,
        data_type: str | None = None,
        data_id: str | None = None,
        owner_run_id: str | None = None,
        owner_worker_id: str | None = None,
        owner_tenant_id: str | None = None,
        worker_id: str | None = None,
        tenant_id: str | None = None,
        **kwargs,
    ) -> None:
        """注册数据清理任务

        Args:
            task: 清理任务函数（通常是API删除）
            fallback: 兜底清理任务（DB直连硬删除，仅限测试环境）
            data_type: 兜底清理对应的白名单数据类型
            data_id: 兜底清理对应的数据主键
            owner_run_id: 数据所属测试运行ID，必须与当前运行一致
        """
        record = next((r for r in self._created_data if r["type"] == data_type and r["id"] == data_id), None)
        if record is None:
            raise CleanupOwnershipError("清理目标未登记为本轮拥有的数据")
        target = {k: record[k] for k in ("type", "id", "run_id", "worker_id", "tenant_id", "environment")}
        for supplied, key in (
            (owner_run_id, "run_id"),
            (owner_worker_id or worker_id, "worker_id"),
            (owner_tenant_id or tenant_id, "tenant_id"),
        ):
            if supplied is not None and supplied != target[key]:
                raise CleanupOwnershipError("清理任务归属与登记记录不一致")
        self._require_registered_target(target)
        self._cleanup_call_args(record, task, args, kwargs, fallback, bind_target)
        if any(t["type"] == data_type and t["id"] == data_id for t in self._cleanup_tasks):
            raise CleanupOwnershipError("目标已注册清理任务")
        self._cleanup_tasks.append(
            {
                "task": task,
                "args": args,
                "kwargs": kwargs,
                "fallback": fallback,
                "bind_target": bind_target,
                "bound_target": tuple(
                    target[k] for k in ("type", "id", "run_id", "worker_id", "tenant_id", "environment")
                ),
                **target,
            }
        )

    @staticmethod
    def _cleanup_call_args(record, task, args, kwargs, fallback, bind_target) -> tuple:
        if args or kwargs:
            raise CleanupOwnershipError("清理目标参数必须由生命周期管理器绑定")
        if bind_target is True:
            return (record["id"],)
        if bind_target is not False or task is not record["cleanup"] or fallback is not None:
            raise CleanupOwnershipError("无参数清理必须使用登记时绑定的可信回调，兜底需显式绑定目标")
        return ()

    def _verified_cleanup_record(self, item: dict) -> dict:
        identity = tuple(item.get(k) for k in ("type", "id", "run_id", "worker_id", "tenant_id", "environment"))
        if identity != item.get("bound_target"):
            raise CleanupOwnershipError("清理目标与注册时绑定的目标不一致")
        return self._require_registered_target(item)

    def register_created_data(
        self,
        data_type: str,
        data_id: str,
        cleanup_func: Callable,
        *,
        owner_run_id: str | None = None,
        owner_worker_id: str | None = None,
        owner_tenant_id: str | None = None,
        run_id: str | None = None,
        worker_id: str | None = None,
        tenant_id: str | None = None,
        owner_environment: str | None = None,
    ) -> None:
        """注册已创建的测试数据，便于后续清理

        Args:
            data_type: 数据类型（如 order, delivery, invoice）
            data_id: 数据ID
            cleanup_func: 清理函数
        """
        data_item = {
            "type": data_type,
            "id": data_id,
            "cleanup": cleanup_func,
            "created_at": datetime.now(),
            "run_id": owner_run_id or run_id,
            "worker_id": owner_worker_id or worker_id,
            "tenant_id": owner_tenant_id or tenant_id,
            "environment": owner_environment,
        }
        self._validate_owned_target(data_item)
        if (
            any(r["type"] == data_type and r["id"] == data_id for r in self._created_data)
            or (data_type, data_id) in self._retired_targets
        ):
            raise CleanupOwnershipError("目标已登记或已完成清理")
        self._created_data.append(data_item)

    def execute_setup(self) -> None:
        """执行所有数据准备任务（按依赖顺序）"""
        if not self._setup_tasks:
            logger.info("No setup tasks registered, skipping setup phase")
            return

        # 拓扑排序任务执行顺序
        execution_order = self._topological_sort()

        for task_name in execution_order:
            for name, task, args, kwargs in self._setup_tasks:
                if name == task_name:
                    operation, target = self._setup_operations[name]
                    if operation not in {"create", "modify"}:
                        raise CleanupOwnershipError("准备任务仅允许显式授权的创建或修改")
                    self._authorize_owned_operation(operation, target)
                    self._execute_with_retry(task, *args, **kwargs)
                    break

    def execute_cleanup(self) -> None:
        """执行所有数据清理任务（按拓扑排序逆序）"""
        if not self._cleanup_tasks and not self._created_data:
            logger.info("No cleanup tasks registered, skipping cleanup phase")
            return

        # 获取清理顺序（依赖逆序）
        cleanup_order = self._get_cleanup_order()

        previous_failures = len(self._cleanup_failures)
        for item in cleanup_order:
            try:
                if isinstance(item, dict) and "task" in item:
                    # 执行普通清理任务
                    self._execute_cleanup_task(item)
                else:
                    # 执行已创建数据的清理
                    self._execute_data_cleanup(item)
            except Exception as unexpected_error:
                # A broken reporter or unexpected callback must not skip the
                # remaining cleanup items; the final aggregate error still blocks.
                self._record_cleanup_failure(item, unexpected_error, None)
                logger.error("Unexpected cleanup failure (%s)", type(unexpected_error).__name__)
        if len(self._cleanup_failures) > previous_failures:
            raise CleanupFailureError(
                f"{len(self._cleanup_failures) - previous_failures} cleanup operation(s) were not confirmed successful"
            )

    def _execute_cleanup_task(self, cleanup_item: dict[str, Any]) -> None:
        """执行单个清理任务（含兜底机制）"""
        task = cleanup_item["task"]
        args = cleanup_item["args"]
        kwargs = cleanup_item["kwargs"]
        fallback = cleanup_item.get("fallback")
        self._authorize_owned_operation("cleanup", cleanup_item)
        record = self._verified_cleanup_record(cleanup_item)
        args = self._cleanup_call_args(record, task, args, kwargs, fallback, cleanup_item.get("bind_target", False))

        try:
            result = task(*args, **kwargs)
            if result is False:
                raise RuntimeError("API cleanup returned False")
        except Exception as api_error:
            logger.warning("API cleanup failed (%s)", type(api_error).__name__)

            # 尝试兜底清理（DB直连）
            if fallback and self._enable_db_fallback:
                try:
                    record = self._verified_cleanup_record(cleanup_item)
                    self._authorize_db_fallback(cleanup_item)
                    fallback_args = self._cleanup_call_args(
                        record,
                        task,
                        args=(),
                        kwargs={},
                        fallback=fallback,
                        bind_target=cleanup_item.get("bind_target", False),
                    )
                    result = fallback(*fallback_args)
                    if result is False:
                        raise RuntimeError("DB fallback cleanup returned False")
                    logger.info("Fallback cleanup (DB) succeeded")
                    self._complete_cleanup(cleanup_item)
                except Exception as db_error:
                    logger.error("Both API and DB cleanup failed (%s)", type(db_error).__name__)
                    self._record_cleanup_failure(cleanup_item, api_error, db_error)
                    self._log_cleanup_failure(cleanup_item, str(api_error), str(db_error))
            else:
                fallback_error = None
                if fallback and not self._enable_db_fallback:
                    fallback_error = CleanupOwnershipError(f"DB fallback is disabled for environment {self.env!r}")
                self._record_cleanup_failure(cleanup_item, api_error, fallback_error)
                self._log_cleanup_failure(
                    cleanup_item,
                    str(api_error),
                    str(fallback_error) if fallback_error else None,
                )
        else:
            self._complete_cleanup(cleanup_item)

    def _complete_cleanup(self, item: dict) -> None:
        record = self._verified_cleanup_record(item) if "task" in item else self._require_registered_target(item)
        self._created_data.remove(record)
        if item in self._cleanup_tasks:
            self._cleanup_tasks.remove(item)
        key = (item["type"], item["id"])
        self._retired_targets.add(key)
        self._simulation_cleanup_grants.pop(key, None)

    def _execute_data_cleanup(self, data_item: dict[str, Any]) -> None:
        """执行已创建数据的清理"""
        self._validate_owned_target(data_item)
        key = (data_item["type"], data_item["id"])
        if self.simulation_only and key in self._simulation_cleanup_grants:
            self.authorize_simulated_operation("cleanup", self._simulation_cleanup_grants[key], data_item)
        else:
            self._authorize_owned_operation("cleanup", data_item)
        try:
            result = data_item["cleanup"]()
            if result is False:
                raise RuntimeError("API cleanup returned False")
        except Exception as e:
            logger.warning("Data cleanup failed for type %s (%s)", data_item["type"], type(e).__name__)
            # 尝试DB兜底清理
            try:
                if not self._enable_db_fallback:
                    raise CleanupOwnershipError(f"DB fallback is disabled for environment {self.env!r}")
                self._db_fallback_cleanup(data_item)
            except Exception as fallback_error:
                self._record_cleanup_failure(data_item, e, fallback_error)
                self._log_cleanup_failure(data_item, str(e), str(fallback_error))
                return
        self._complete_cleanup(data_item)

    def _record_cleanup_failure(self, item: Any, api_error: Exception, db_error: Exception | None) -> None:
        """Persist a local fallback record even when the database is unavailable."""
        failure = {
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "environment": self.env,
            "data_type": item.get("type") if isinstance(item, dict) else None,
            "api_error": type(api_error).__name__,
            "db_error": type(db_error).__name__ if db_error else None,
            "created_at": datetime.now().isoformat(),
        }
        self._cleanup_failures.append(failure)
        try:
            with _cleanup_failure_path(self.run_id, self.worker_id, self.tenant_id).open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(json.dumps(failure, ensure_ascii=False) + "\n")
        except Exception:
            logger.exception("Failed to persist cleanup failure locally")

    @property
    def cleanup_failures(self) -> list[dict[str, Any]]:
        return list(self._cleanup_failures)

    def _validate_owned_target(self, data_item: dict[str, Any]) -> None:
        if data_item.get("environment") != self.env:
            raise CleanupOwnershipError("目标环境与当前运行不一致")
        owner_run_id = data_item.get("run_id")
        if owner_run_id != self.run_id:
            raise CleanupOwnershipError(
                f"Cleanup target belongs to run {owner_run_id!r}, not current run {self.run_id!r}"
            )
        for field, current_value in (
            ("worker_id", self.worker_id),
            ("tenant_id", self.tenant_id),
        ):
            if data_item.get(field) != current_value:
                raise CleanupOwnershipError(
                    f"Cleanup target {field} {data_item.get(field)!r} does not match current {current_value!r}"
                )
        data_type = data_item.get("type")
        if data_type not in self.TABLE_MAP:
            raise CleanupOwnershipError(f"Unsupported cleanup data type: {data_type!r}")
        data_id = data_item.get("id")
        if data_id is None or not str(data_id).strip():
            raise CleanupOwnershipError("Cleanup target must have a non-empty data id")

    def _db_fallback_cleanup(self, data_item: dict[str, Any]) -> None:
        """DB直连兜底清理（仅限当前测试运行拥有的目标）。"""
        self._authorize_db_fallback(data_item)
        table_name = self.TABLE_MAP[data_item["type"]]
        if self.db_helper is None:
            raise CleanupOwnershipError(f"DB fallback is disabled for environment {self.env!r}")
        db = self.db_helper.connect()
        try:
            # table_name 只能来自 TABLE_MAP，记录标识和租户标识使用参数绑定。
            db.execute(
                f"DELETE FROM {table_name} WHERE id = %s AND tenant_id = %s",  # nosec B608
                (data_item["id"], data_item["tenant_id"]),
            )
            rowcount = getattr(getattr(db, "cursor", None), "rowcount", None)
            if isinstance(rowcount, int) and rowcount > 1:
                raise RuntimeError(f"DB fallback matched {rowcount} rows; refusing ambiguous cleanup")
            if isinstance(rowcount, int) and rowcount == 0:
                raise RuntimeError("DB fallback matched no owned rows")
            logger.info("DB fallback cleanup succeeded for type %s", data_item["type"])
        finally:
            db.close()

    def _topological_sort(self) -> list[str]:
        """拓扑排序任务依赖（使用Kahn算法，天然支持环检测）

        Kahn算法流程：
        1. 计算每个节点的入度（依赖数量）
        2. 将入度为0的节点加入队列
        3. 依次取出节点，减少其邻居的入度
        4. 如果存在环，剩余节点的入度不会全部变为0

        Returns:
            拓扑排序后的任务名称列表

        Raises:
            ValueError: 检测到循环依赖时抛出
        """
        # 获取所有任务名称
        task_names = [name for name, _, _, _ in self._setup_tasks]

        # 构建邻接表和入度表
        in_degree: dict[str, int] = dict.fromkeys(task_names, 0)
        adjacency: dict[str, list[str]] = {name: [] for name in task_names}

        for node, dependencies in self._dependency_graph.items():
            for dep in dependencies:
                if dep not in adjacency:
                    adjacency[dep] = []
                    in_degree[dep] = 0
                adjacency[dep].append(node)
                in_degree[node] = in_degree.get(node, 0) + 1

        # 将入度为0的节点加入队列
        queue: deque = deque([node for node in task_names if in_degree[node] == 0])

        result: list[str] = []
        while queue:
            node = queue.popleft()
            result.append(node)

            for neighbor in adjacency.get(node, []):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        # 检测环：如果结果长度小于任务总数，说明存在循环依赖
        if len(result) != len(task_names):
            remaining_nodes = [node for node in task_names if node not in result]
            raise ValueError(
                f"Circular dependency detected in tasks: {remaining_nodes}. "
                f"Dependency graph: {self._dependency_graph}"
            )

        return result

    def _get_cleanup_order(self) -> list[Any]:
        """获取清理顺序（依赖逆序）"""
        # 先清理已创建的数据（按创建时间逆序，后创建的先清理）
        # 使用注册时的绑定，避免损坏的任务身份使原记录被另一条清理路径执行。
        task_keys = {tuple(t["bound_target"][:2]) for t in self._cleanup_tasks}
        data_order = sorted(
            (r for r in self._created_data if (r["type"], r["id"]) not in task_keys),
            key=lambda x: x["created_at"],
            reverse=True,
        )

        # 再清理注册的清理任务（逆序）
        task_order = list(reversed(self._cleanup_tasks))

        return data_order + task_order

    def _log_cleanup_failure(self, item, api_error, db_error) -> None:
        """Failure details are already recorded locally."""
        logger.warning("Cleanup failure recorded locally; no database log write requested")

    def _execute_with_retry(self, task: Callable, *args, **kwargs) -> None:
        """带重试机制的任务执行"""
        max_retries = self._retry_config["max_retries"]
        retry_delay = self._retry_config["retry_delay"]

        for attempt in range(max_retries):
            try:
                return task(*args, **kwargs)
            except Exception as e:
                if attempt < max_retries - 1:
                    logger.warning(f"Setup task failed (attempt {attempt + 1}/{max_retries}): {e}")
                    time.sleep(retry_delay)
                else:
                    raise
