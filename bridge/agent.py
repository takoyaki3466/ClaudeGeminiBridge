"""調査・編集案・会話の続き（ask）。agy は複製の中だけで、自分で調べて答える。"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import apply, tools, workspace
from .agy import AgyResult, ask
from .config import ROOT, Config
from .schema import BridgeError, RequestError, is_job_id
from .security import mask
from .skills import ROLES
from .store import Job

_LISTED = 300
_LINK = re.compile(r"\[([^\]\n]+)\]\(file:///[^)\n]*\)")  # 複製を指すリンクは、文字だけ残す


@dataclass
class AskRequest:
    prompt: str
    files: list[str] = field(default_factory=list)
    edit: bool = False
    resume: str | None = None
    model: str | None = None
    effort: str | None = None
    role: str | None = None


def _base(cfg: Config, job: Job, resume: str | None) -> Path:
    """複製の置き場所。続きの依頼では、最初の依頼のものを使う。"""
    if resume is None:
        return cfg.var / "work" / job.id
    if not is_job_id(resume):
        raise RequestError(f"--continue の ID が正しくありません: {resume}")
    try:
        link = json.loads((cfg.var / "jobs" / resume / "workspace.json").read_text(encoding="utf-8"))
        name = str(link["workspace"])
    except (OSError, ValueError, KeyError, TypeError):
        name = resume
    if not is_job_id(name) or not (cfg.var / "work" / name).is_dir():
        raise RequestError(
            "続ける会話が見つかりません（ID の誤りか、整理済みです）。新しく依頼してください", "not_found"
        )
    return cfg.var / "work" / name


def _role(req: AskRequest, previous: str | None) -> str:
    """役割を決める。続きの依頼で省いたら、前の役割を引き継ぐ。"""
    role = req.role or previous or "general"
    if role not in ROLES:
        raise RequestError(f"role は {', '.join(ROLES[1:])} のどれかにしてください")
    if role == "fixer":
        req.edit = True
    elif req.edit and role != "general":
        if req.role:
            raise RequestError(f"--role {role} では編集できません（編集は fixer か、役割なし）")
        role = "general"
    return role


def _prompt(req: AskRequest, space: workspace.Workspace, root: Path, role: str, guide: str) -> str:
    parts = []
    if req.resume is None:
        parts.append(
            (ROOT / "prompts" / "ask.md").read_text(encoding="utf-8").replace("{tree}", str(space.tree))
        )
    mode = "edit" if req.edit else "read"
    parts.append((ROOT / "prompts" / f"ask_{mode}.md").read_text(encoding="utf-8"))
    if role != "general":
        parts.append((ROOT / "prompts" / "roles" / f"{role}.md").read_text(encoding="utf-8"))
    parts.append(guide)
    if req.resume is None:
        parts.append(_file_list(space))
    if req.files:
        names = [workspace.relative_name(root, raw) for raw in req.files]
        parts.append("## 最初に開くファイル\n" + "\n".join(f"- {space.tree / n}" for n in names))
    parts.append("## 依頼\n" + mask(req.prompt))
    return "\n\n".join(p.strip() for p in parts) + "\n"


def _file_list(space: workspace.Workspace) -> str:
    names = workspace.names(space.tree)
    more = (
        f"\n（ほか {len(names) - _LISTED} 件は省略。`find_files` で探せます）" if len(names) > _LISTED else ""
    )
    return f"## 作業フォルダのファイル（全 {len(names)} 件）\n" + "\n".join(names[:_LISTED]) + more


def _audit(cfg: Config, job: Job, space: workspace.Workspace) -> BridgeError | None:
    own = [space.guides, *(cfg.brain / Path(c).name for c in job.conversations)]
    leaked = workspace.outside_paths(space.tree, own, job.uses)
    if not leaked:
        return None
    shown = "、".join(leaked[:10])
    return BridgeError(
        "outside_access",
        f"agy が複製の外のパスを使えていました: {shown}",
        hint="内容が Google に送信された可能性があります。ユーザーに知らせてください",
    )


def _save_patch(job: Job, root: Path, space: workspace.Workspace) -> tuple[dict[str, Any], list[str]]:
    names = workspace.edited(space)
    if not names:
        return {"edited_files": []}, ["agy はファイルを編集しませんでした"]
    warnings: list[str] = []
    patch = workspace.make_patch(space)
    path = job.artifact_dir() / "proposal.patch"
    path.write_bytes(patch)
    job.artifacts.append(str(path))
    apply.save(job, root, space, names)
    applies = workspace.applies(root, path)
    if b"[MASKED]" in patch:
        warnings.append("差分に機密を伏せた箇所が含まれます。そのまま適用しないでください")
    if not applies:
        warnings.append("差分はそのままでは適用できません（参考として扱ってください）")
    return {"edited_files": names, "patch_file": str(path), "patch_applies": applies}, warnings


def run(
    cfg: Config, job: Job, root: Path, req: AskRequest, timeout: float
) -> tuple[AgyResult, dict[str, Any], list[str]]:
    base = _base(cfg, job, req.resume)
    conversation, shown, previous = workspace.load_session(base, root) if req.resume else (None, [], None)
    role = _role(req, previous)
    started = time.time()
    toolset, chosen, tests = tools.catalog(cfg, root, role)
    files = list(dict.fromkeys([*(f for f in shown if (root / f).is_file()), *req.files]))
    workspace.prune(cfg, keep=base)
    base.mkdir(parents=True, exist_ok=True)
    lock = workspace.acquire(base)
    try:
        space = workspace.prepare(cfg, root, base, files)
        tools.install(cfg, job, space, root, toolset, chosen, tests, started + timeout)
        allowed = [f"{tools.SERVER_ID}/{t['name']}" for t in toolset]
        settings = workspace.rules(space.tree, req.edit, allowed, tools.other_servers(cfg))
        prompt = _prompt(req, space, root, role, tools.guide(space, toolset, chosen))
        if len(prompt.encode("utf-8", "replace")) > cfg.limits["max_prompt_bytes"]:
            raise RequestError(
                "依頼文が上限を超えています。ファイルに書いて -f で渡してください", "too_large"
            )
        failure: BridgeError | None = None
        answer = AgyResult()
        try:
            answer = ask(
                cfg, job, prompt, None, timeout, req.model, req.effort,
                settings=settings, cwd=space.tree, conversation=conversation,
            )  # fmt: skip
        except BridgeError as exc:
            failure = exc
        # 失敗・時間切れでも、外を読んでいないかは必ず調べる
        leak = _audit(cfg, job, space)
        if leak:
            raise leak
        if job.conversations:
            # 再試行したときは、成功した回の会話を続ける
            current = conversation or (answer.conversations or job.conversations)[0]
            workspace.save_session(base, current, root, files, role)
            job.save_json("workspace.json", {"workspace": base.name})
        if failure:
            raise failure
        data: dict[str, Any] = {"answer": _LINK.sub(r"\1", answer.response).strip(), "continue_id": job.id}
        outputs, skipped = tools.collect(job, space, started)
        if outputs:
            data["outputs"] = outputs
        warnings = [*space.warnings, *answer.warnings, *answer.problems, *skipped]
        if req.edit:
            extra, notes = _save_patch(job, root, space)
            data |= extra
            warnings += notes
        return answer, data, warnings
    finally:
        lock.unlink(missing_ok=True)
