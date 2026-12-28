"""編集案の保存と、対象への反映（apply）。元のファイルが複製したときのままの場合だけ、まとめて書く。"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from . import workspace
from .config import Config
from .schema import BridgeError, RequestError, is_job_id
from .security import MASK, is_secret_path, resolve_project
from .store import Job, record_saved

_MANIFEST = "proposal.json"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save(job: Job, root: Path, space: workspace.Workspace, names: list[str]) -> None:
    """反映に使う新しい中身と、元のファイルの目印を残す。"""
    raw = workspace.load_raw(space)
    folder = job.artifact_dir()
    files: list[dict[str, Any]] = []
    for i, name in enumerate(names):
        shown = workspace.read(space.original / name)
        after = workspace.read(space.tree / name)
        entry: dict[str, Any] = {"name": name, "before": raw.get(name), "after": None, "blocked": None}
        if shown is not None and name not in raw:
            entry["blocked"] = "元の内容の記録がありません"
        elif shown is not None and sha(shown) != raw[name]:
            entry["blocked"] = "機密を伏せた箇所があります"
        elif after is not None and MASK.encode() in after and MASK.encode() not in (shown or b""):
            entry["blocked"] = "伏せた機密の目印が書き込まれています"
        elif reason := _refused(name):
            entry["blocked"] = reason
        if after is not None:
            stored = folder / "new" / f"{i:04d}"
            stored.parent.mkdir(exist_ok=True)
            stored.write_bytes(after)
            entry |= {"after": sha(after), "stored": stored.name}
        files.append(entry)
    data = {"project": str(root), "files": files}
    (folder / _MANIFEST).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _refused(name: str) -> str | None:
    rel = Path(name)
    if rel.is_absolute() or rel.drive or ".." in rel.parts or ":" in name:
        return "対象の外を指しています"
    if ".git" in (p.lower() for p in rel.parts) or workspace.is_agent_config(rel):
        return "エージェントや git の設定です"
    if is_secret_path(rel):
        return "機密の可能性があるファイルです"
    return None


def _place(root: Path, name: str) -> Path:
    """書き込む場所。途中にリンクがあれば断る。"""
    path = root / name
    here = path
    while not (here.exists() or here.is_symlink()):
        here = here.parent
    if os.path.normcase(os.path.realpath(here)) != os.path.normcase(here):
        raise BridgeError("path_denied", f"リンクを通る場所には反映できません: {name}")
    return path


def _load(cfg: Config, job_id: str) -> tuple[Path, Path, list[dict[str, Any]]]:
    folder = cfg.var / "artifacts" / job_id
    if not is_job_id(job_id) or not (folder / _MANIFEST).is_file():
        raise RequestError(f"反映できる編集案がありません: {job_id}", "not_found")
    try:
        data = json.loads((folder / _MANIFEST).read_text(encoding="utf-8"))
        return folder, resolve_project(data["project"]), list(data["files"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BridgeError("bad_proposal", f"編集案の記録を読めません: {exc}") from exc


def _write_all(cfg: Config, changes: list[tuple[Path, bytes | None, bytes | None]]) -> None:
    """途中で失敗したら、書いた分を元に戻す。"""
    done: list[tuple[Path, bytes | None]] = []
    made: list[Path] = []
    try:
        for path, before, after in changes:
            record_saved(cfg, path)
            if after is None:
                done.append((path, before))
                path.unlink()
                continue
            missing = [d for d in (path.parent, *path.parent.parents) if not d.exists()]
            path.parent.mkdir(parents=True, exist_ok=True)
            made += missing
            done.append((path, before))
            path.write_bytes(after)  # その場で書く（権限・リンクの数を変えない）
    except OSError as exc:
        failed = []
        for path, old in reversed(done):
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(old)
            except OSError:
                failed.append(str(path))
        for folder in sorted(made, key=lambda d: len(d.parts), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                failed.append(str(folder))
        note = "元に戻せなかったもの: " + "、".join(failed) if failed else "すべて元に戻しました"
        raise BridgeError("apply_failed", f"反映に失敗しました（{note}）: {exc}") from exc


def apply(cfg: Config, job_id: str, check_only: bool) -> dict[str, Any]:
    folder, root, files = _load(cfg, job_id)
    if not files:
        raise RequestError("この依頼に編集はありません", "not_found")
    problems: list[dict[str, str]] = []
    changes: list[tuple[Path, bytes | None, bytes | None]] = []
    already = 0
    for item in files:
        name = str(item["name"])
        reason = item.get("blocked") or _refused(name)
        if reason:
            problems.append({"file": name, "reason": reason})
            continue
        path = _place(root, name)
        if path.is_dir():
            problems.append({"file": name, "reason": "同じ名前のフォルダがあります"})
            continue
        current = workspace.read(path)
        now = None if current is None else sha(current)
        already += now == item["after"]
        if now != item["before"]:
            problems.append({"file": name, "reason": "複製した後に、元のファイルが変わっています"})
            continue
        after = None
        if item["after"] is not None:
            after = workspace.read(folder / "new" / str(item["stored"]))
            if after is None or sha(after) != item["after"]:
                raise BridgeError("bad_proposal", f"保存した編集案が壊れています: {name}")
        changes.append((path, current, after))
    if already == len(files):
        raise RequestError("この編集案は、すでに反映されています", "already_applied")
    if problems:
        listed = "、".join(f"{p['file']}（{p['reason']}）" for p in problems[:10])
        raise BridgeError(
            "apply_refused",
            f"反映しませんでした（何も書いていません）: {listed}",
            hint="差分ファイルを見て手で直すか、（--continue ではなく）新しい依頼として頼み直してください",
        )
    if not check_only:
        _write_all(cfg, changes)
        stamp = {"job_id": job_id, "time": time.time(), "project": str(root)}
        (folder / "applied.json").write_text(json.dumps(stamp, ensure_ascii=False), encoding="utf-8")
    return {
        "job_id": job_id,
        "project": str(root),
        "applied": not check_only,
        "files": [str(item["name"]) for item in files],
    }
