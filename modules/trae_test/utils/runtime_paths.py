"""统一管理项目运行时产物路径。"""

from __future__ import annotations

import os
from pathlib import Path

_PROJECT_MARKERS = ("AGENTS.md", ".git")
RUNTIME_KINDS = frozenset({"cache", "downloads", "logs", "reports", "scripts", "sheet_build", "uploads"})


def project_root(start: str | Path | None = None) -> Path:
    """返回项目根目录。"""
    current = Path(start or __file__).resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if any((candidate / marker).exists() for marker in _PROJECT_MARKERS):
            return candidate
    raise RuntimeError("无法定位项目根目录")


def runtime_dir(kind: str, *, create: bool = True) -> Path:
    """返回 ``.runtime/<kind>``，并阻止路径越界。"""
    if kind not in RUNTIME_KINDS:
        raise ValueError(f"不支持的运行时目录: {kind}，允许值: {sorted(RUNTIME_KINDS)}")
    root = project_root()
    simulation_value = os.getenv("TEST_ERP_SIMULATION_ROOT", "").strip()
    if simulation_value:
        runtime_parent = root / ".runtime"
        simulations_path = runtime_parent / "simulations"
        if runtime_parent.is_symlink() or simulations_path.is_symlink():
            raise ValueError("simulation root cannot use a symlinked runtime directory")
        simulations_root = simulations_path.resolve()
        raw_simulation = Path(simulation_value)
        simulation_path = raw_simulation if raw_simulation.is_absolute() else root / raw_simulation
        absolute_simulation_path = Path(os.path.abspath(simulation_path))
        if not absolute_simulation_path.is_relative_to(simulations_path.absolute()):
            raise ValueError("simulation root must stay under .runtime/simulations")
        cursor = simulations_path
        for part in absolute_simulation_path.relative_to(simulations_path.absolute()).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError("simulation root cannot contain symlinks")
        simulation_root = absolute_simulation_path.resolve()
        if simulation_root == simulations_root or not simulation_root.is_relative_to(simulations_root):
            raise ValueError("simulation root must stay under .runtime/simulations")
        simulation_runtime_root = simulation_root / ".runtime"
        if simulation_runtime_root.is_symlink():
            raise ValueError("simulation runtime directory cannot be a symlink")
        runtime_root = simulation_runtime_root.resolve()
    else:
        runtime_root = (root / ".runtime").resolve()
    target_candidate = runtime_root / kind
    if simulation_value and target_candidate.is_symlink():
        raise ValueError("simulation artifact directory cannot be a symlink")
    target = target_candidate.resolve()
    if target != runtime_root and runtime_root not in target.parents:
        raise ValueError("运行时路径不能离开 .runtime 目录")
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target
