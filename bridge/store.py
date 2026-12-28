"""ジョブの保存、実行履歴、古いログの整理。保存する内容は必ずマスクする。"""

from __future__ import annotations

import json
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config
from .progress import CANCEL, Progress
from .schema import BridgeError, RequestError, is_job_id
from .security import mask, mask_tree

_SAVE_MARGIN_SEC = 60


def new_job_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


class Job:
    def __init__(self, cfg: Config, job_id: str | None) -> None:
        self.cfg = cfg
        self.id = job_id or new_job_id()
        self.dir = cfg.var / "jobs" / self.id
        try:
            self.dir.mkdir(parents=True)
        except FileExistsError as exc:
            raise RequestError(f"job_id はすでに使われています: {self.id}") from exc
        self.agy_cwd = self.dir / "work"
        self.agy_cwd.mkdir()
        self.artifacts: list[str] = []
        self.uses: list[dict[str, Any]] = []  # agy が使えた道具の引数（失敗した回も残す）
        self.conversations: list[str] = []
        self.progress: Progress | None = None

    @classmethod
    def reopen(cls, cfg: Config, job_id: str) -> Job:
        """別のプロセス（専用ツールのサーバー）から、実行中のジョブに記録する。"""
        job = cls.__new__(cls)
        job.cfg, job.id, job.dir = cfg, job_id, cfg.var / "jobs" / job_id
        job.agy_cwd = job.dir / "work"
        job.artifacts, job.uses, job.conversations, job.progress = [], [], [], None
        return job

    def cancelled(self) -> bool:
        return (self.dir / CANCEL).exists()

    def check_cancel(self) -> None:
        if self.cancelled():
            raise BridgeError("cancelled", "頼まれたので、途中で中断しました")

    def save_text(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(mask(text), encoding="utf-8", newline="\n")
        return path

    def save_json(self, name: str, data: Any) -> Path:
        path = self.dir / name
        text = json.dumps(mask_tree(data), ensure_ascii=False, indent=2)
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
        return path

    def artifact_dir(self) -> Path:
        path = self.cfg.var / "artifacts" / self.id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def work_dir(self) -> Path:
        path = self.cfg.var / "work" / self.id
        path.mkdir(parents=True)
        return path

    def remove_work(self) -> bool:
        path = self.cfg.var / "work" / self.id
        remove_tree(path)
        return not path.exists()


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, onexc=_make_writable)


def _make_writable(func: Any, path: str, _exc: BaseException) -> None:
    try:
        Path(path).chmod(0o700)
        func(path)
    except OSError:
        pass  # 残ったものは cleanup が次に消す


def append_history(cfg: Config, response: dict[str, Any], project: str) -> None:
    error = response.get("error") or {}
    row = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "job_id": response["job_id"],
        "task": response["task"],
        "project": project,
        "status": response["status"],
        "exit_code": response["exit_code"],
        "duration_sec": response["duration_sec"],
        "backend": response["backend"],
        "error": error.get("code"),
    }
    cfg.var.mkdir(parents=True, exist_ok=True)
    with (cfg.var / "history.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(mask_tree(row), ensure_ascii=False) + "\n")


def record_saved(cfg: Config, path: Path) -> None:
    """対象リポジトリに保存するファイルを、書く前に記録する（照合で変更と誤らないため）。"""
    with (cfg.var / "saved.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"time": time.time(), "path": str(path)}, ensure_ascii=False) + "\n")


def saved_since(cfg: Config, start: float) -> set[str]:
    try:
        lines = (cfg.var / "saved.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    found: set[str] = set()
    for line in lines:
        try:
            row = json.loads(line)
            # 記録してから書くまでの間に照合が始まることがあるので、少し前の記録も含める
            if row["time"] >= start - _SAVE_MARGIN_SEC:
                found.add(str(row["path"]).casefold())
        except (ValueError, KeyError, TypeError):
            continue  # 別のプロセスが書きかけの行
    return found


def cleanup(cfg: Config, days: int, artifacts: bool, dry_run: bool) -> dict[str, Any]:
    now = time.time()
    removed: list[str] = []
    for kind in ("jobs", "work", *(("artifacts",) if artifacts else ())):
        base = cfg.var / kind
        limit = now - (min(days, cfg.work_days) if kind == "work" else days) * 86400
        for path in sorted(base.iterdir()) if base.is_dir() else []:
            if not is_job_id(path.name) or path.is_symlink() or path.is_junction() or not path.is_dir():
                continue
            if path.stat().st_mtime >= limit:
                continue
            if not dry_run:
                remove_tree(path)
            removed.append(f"{kind}/{path.name}")
    return {"days": days, "dry_run": dry_run, "removed": removed}
