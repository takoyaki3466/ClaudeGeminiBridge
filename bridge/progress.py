"""途中経過の記録（status）と、中断（cancel）。"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config
from .process import kill_pid
from .schema import RequestError, is_job_id
from .security import mask, mask_tree

CANCEL = "cancel"
_FILE = "progress.json"
_SAVE_EVERY_SEC = 1.0
_LISTED = 10
_DETAIL = 120


def identity(pid: int) -> str | None:
    """動いているプロセスの目印（起動時刻）。番号の使い回しと区別する。止まっていれば None。"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            known = kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
            if not known or code.value != 259:  # STILL_ACTIVE
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(wintypes.HANDLE(handle), *(ctypes.byref(t) for t in times)):
                return None
            return str((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except PermissionError:
        pass
    except OSError:
        return None
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return "alive"


def describe(step: dict[str, Any]) -> str:
    """道具の名前と、主な引数1つ。"""
    info = step.get("tool_info") or {}
    params = info.get("parameters") or {}
    name = str(step.get("tool_name") or info.get("name") or step.get("step_type") or "?")
    if name == "call_mcp_tool" and isinstance(params, dict):
        name = str(params.get("ToolName") or name)
        params = params.get("Arguments") or {}
    values = [str(v) for v in params.values() if isinstance(v, str | int)] if isinstance(params, dict) else []
    detail = mask(values[0]).replace("\n", " ")[:_DETAIL] if values else ""
    return f"{name}: {detail}" if detail else name


class Progress:
    """実行中のジョブの様子を progress.json に書く。書けなくても、依頼は止めない。"""

    def __init__(self, folder: Path, job_id: str, task: str, project: str) -> None:
        self.path = folder / _FILE
        self.saved = 0.0
        self.data: dict[str, Any] = {
            "job_id": job_id,
            "task": task,
            "project": project,
            "state": "running",
            "started": time.time(),
            "updated": time.time(),
            "process": self._process(os.getpid()),
            "agy": None,
            "current": None,
            "steps": 0,
            "tools": {},
        }
        self.save()

    @staticmethod
    def _process(pid: int) -> dict[str, Any]:
        return {"pid": pid, "identity": identity(pid)}

    def save(self) -> None:
        self.saved = time.monotonic()
        self.data["updated"] = time.time()
        temp = self.path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(mask_tree(self.data), ensure_ascii=False), encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            pass  # 読んでいる最中など。次の更新で書く

    def agy_started(self, pid: int) -> None:
        self.data["agy"] = self._process(pid)
        self.save()

    def line(self, raw: bytes) -> None:
        """agy の出力の1行。形が違うものは無視する。"""
        try:
            step = json.loads(raw)["step_update"]
            state, kind = step["state"], step.get("step_type")
            label = describe(step)
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        done = state in ("DONE", "ERROR")
        if kind == "tool" and done:
            name = label.split(":", 1)[0]
            self.data["tools"][name] = self.data["tools"].get(name, 0) + 1
            self.data["steps"] += 1
        before = self.data["current"]
        self.data["current"] = label if kind == "tool" else (before if done else str(kind))
        if self.data["current"] != before or time.monotonic() - self.saved > _SAVE_EVERY_SEC:
            self.save()

    def finish(self, status: str) -> None:
        self.data |= {"state": "finished", "status": status, "finished": time.time()}
        for _ in range(5):
            self.save()
            if _load(self.path).get("state") == "finished":
                return
            time.sleep(0.05)


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _alive(process: Any) -> bool:
    if not isinstance(process, dict) or type(process.get("pid")) is not int:
        return False
    return process.get("identity") is not None and identity(process["pid"]) == process["identity"]


def _folder(cfg: Config, job_id: str) -> Path:
    folder = cfg.var / "jobs" / job_id
    if not is_job_id(job_id) or not (folder / _FILE).is_file():
        raise RequestError(f"ジョブが見つかりません: {job_id}", "not_found")
    return folder


def _view(folder: Path) -> dict[str, Any]:
    data = _load(folder / _FILE)
    state = data.get("state", "unknown")
    if state == "running" and not _alive(data.get("process")):
        state = "interrupted"  # 窓口が途中で落ちた
    end = time.time() if state == "running" else data.get("finished", data.get("updated", 0))
    return {
        "job_id": folder.name,
        "task": data.get("task"),
        "project": data.get("project"),
        "state": state,
        "status": data.get("status"),
        "elapsed_sec": round(max(0.0, end - data.get("started", end)), 1),
        "started_at": datetime.fromtimestamp(data.get("started", 0)).isoformat(timespec="seconds"),
        "current": data.get("current") if state == "running" else None,
        "steps": data.get("steps", 0),
        "tools": data.get("tools", {}),
        "cancel_requested": (folder / CANCEL).exists(),
        "log_dir": str(folder),
    }


def status(cfg: Config, job_id: str | None) -> list[dict[str, Any]]:
    """1件の様子。ID がなければ、新しいものから並べる。"""
    if job_id:
        return [_view(_folder(cfg, job_id))]
    base = cfg.var / "jobs"
    found = [p for p in base.iterdir() if (p / _FILE).is_file()] if base.is_dir() else []
    return [_view(p) for p in sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)[:_LISTED]]


def cancel(cfg: Config, job_id: str, wait: float = 15) -> dict[str, Any]:
    """窓口に中断を伝え、終わるのを待つ。窓口がもうなければ、残った agy を直接止める。"""
    folder = _folder(cfg, job_id)
    view = _view(folder)
    if view["state"] == "running":
        (folder / CANCEL).touch()
        deadline = time.monotonic() + wait
        while view["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
            view = _view(folder)
    if view["state"] == "interrupted":
        agy = _load(folder / _FILE).get("agy")
        if agy and _alive(agy):
            kill_pid(agy["pid"])
            view["killed_agy"] = True
    return view


_STATES = {"running": "実行中", "finished": "終了", "interrupted": "中断（窓口が途中で止まった）"}


def show(views: list[dict[str, Any]]) -> str:
    if not views:
        return "ジョブはまだありません"
    lines = []
    for view in views:
        state = _STATES.get(view["state"], view["state"])
        if view["status"]:
            state += f"・{view['status']}"
        lines.append(f"{view['job_id']}  {state}  {view['task']}  {view['elapsed_sec']}秒")
        if len(views) == 1 or view["state"] == "running":
            if view["current"]:
                lines.append(f"  今の手順: {view['current']}")
            if view["tools"]:
                used = "、".join(f"{k}×{v}" for k, v in view["tools"].items())
                lines.append(f"  使った道具: {used}")
            if view["cancel_requested"]:
                lines.append("  中断を頼まれています")
        if len(views) == 1:
            lines.append(f"  記録: {view['log_dir']}")
    return "\n".join(lines)
