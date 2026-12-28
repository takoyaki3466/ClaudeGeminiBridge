"""1行コマンド（ask・image・batch）の受付と、読みやすい出力。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import tasks
from .agent import AskRequest
from .config import Config
from .projects import require_auto
from .schema import STATUS_EXIT, BridgeError, RequestError, parse_request
from .security import resolve_project

_COMMON = {"kind", "prompt", "project", "model", "effort", "timeout"}
_KEYS = {
    "ask": _COMMON | {"files", "edit", "resume", "role"},
    "image": _COMMON | {"output", "photo", "aspect", "count", "ref"},
}
_MAX_BATCH = 20


def _checked(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or item.get("kind", "ask") not in _KEYS:
        raise RequestError('依頼は {"kind": "ask" か "image", "prompt": "…"} の形にしてください')
    kind = item.get("kind", "ask")
    unknown = sorted(set(item) - _KEYS[kind])
    if unknown:
        raise RequestError(f"{kind} に使えない項目があります: {', '.join(unknown)}")
    return {**item, "kind": kind}


def _options(item: dict[str, Any]) -> dict[str, Any]:
    pairs = (("model", "model"), ("effort", "effort"), ("timeout", "timeout_sec"))
    return {name: item[key] for key, name in pairs if key in item}


def run_single(cfg: Config, raw: Any, asked: bool) -> dict[str, Any]:
    item = _checked(raw)
    folder = Path.cwd() / str(item.get("project") or ".")
    project = str(resolve_project(str(folder if ".." not in folder.parts else folder.resolve())))
    require_auto(cfg, Path(project), asked)
    request: dict[str, Any] = {"project": project, "prompt": item.get("prompt"), "options": _options(item)}
    if item["kind"] == "image":
        names = (("output", "save_to"), ("photo", "photo"), ("aspect", "aspect_ratio"), ("count", "count"))
        image = {name: item[key] for key, name in names if key in item}
        request["options"]["image"] = {**image, "references": item.get("ref", [])}
        return tasks.run(cfg, parse_request({**request, "task": "image"}))
    # 型の検証は従来のリクエストと同じものを使う
    checked = parse_request({**request, "task": "delegate", "inputs": {"files": item.get("files", [])}})
    edit, resume, role = item.get("edit", False), item.get("resume"), item.get("role")
    if not isinstance(edit, bool) or not all(v is None or isinstance(v, str) for v in (resume, role)):
        raise RequestError("edit は真偽値、resume と role は文字列にしてください")
    options = checked.options
    ask = AskRequest(checked.prompt, checked.inputs.files, edit, resume, options.model, options.effort, role)
    return tasks.run_ask(cfg, project, ask, options.timeout_sec)


def run_batch(cfg: Config, raw: Any, project: str | None, asked: bool) -> dict[str, Any]:
    items = raw.get("requests") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_BATCH:
        raise RequestError(f"batch は、依頼の配列（1〜{_MAX_BATCH} 件）にしてください")
    checked = [_checked(item) for item in items]
    if project:
        checked = [{"project": project, **item} for item in checked]
    resumed = [item["resume"] for item in checked if item.get("resume")]
    if len(resumed) != len(set(resumed)):
        raise RequestError("同じ会話の続きは、同時に頼めません")

    def one(item: dict[str, Any]) -> dict[str, Any]:
        try:
            response = run_single(cfg, item, asked)
            response.pop("_exit", None)
            return response
        except BridgeError as exc:
            return {
                "task": item["kind"],
                "status": exc.status,
                "summary": exc.message,
                "error": exc.as_dict(),
            }
        except Exception as exc:  # noqa: BLE001  1件の失敗でほかを止めない
            error = {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}
            return {"task": item["kind"], "status": "error", "summary": error["message"], "error": error}

    with ThreadPoolExecutor(cfg.parallel) as pool:
        results = list(pool.map(one, checked))
    good = sum(STATUS_EXIT[r["status"]] == 0 for r in results)
    clean = all(r["status"] == "ok" for r in results)
    status = "ok" if clean else "partial" if good else "error"
    return {
        "task": "batch",
        "status": status,
        "summary": f"{len(results)} 件中 {good} 件成功",
        "results": results,
    }


def show(response: dict[str, Any]) -> str:
    """そのまま読める短い文章にする。"""
    if "results" in response:
        parts = [f"状態: {response['status']}（{response['summary']}）"]
        for i, item in enumerate(response["results"], 1):
            parts.append(f"===== {i}. {item['task']} =====\n{show(item)}")
        return "\n\n".join(parts)
    head = f"状態: {response['status']}"
    if response.get("job_id"):
        head += f"（{response['task']}、{response['duration_sec']}秒、ジョブ {response['job_id']}）"
    lines = [head]
    data = response.get("data") or {}
    error = response.get("error")
    if error:
        lines.append(f"エラー [{error['code']}]: {error['message']}")
        if error.get("hint"):
            lines.append(f"対処: {error['hint']}")
    if data.get("answer"):
        lines += ["", data["answer"], ""]
    for name in data.get("changed_files", []):
        lines.append(f"変わったファイル: {name}")
    if data.get("edited_files"):
        lines.append("編集したファイル: " + "、".join(data["edited_files"]))
    if data.get("patch_file"):
        state = "そのまま適用できます" if data["patch_applies"] else "そのままでは適用できません"
        lines.append(f"差分: {data['patch_file']}（{state}）")
        lines.append(f"反映する: apply {response['job_id']}（確認だけなら --check）")
    lines += [f"成果物: {name}" for name in data.get("outputs", [])]
    for image in data.get("images", []):
        lines.append(f"画像: {image.get('saved_to') or image['path']}（{image['width']}x{image['height']}）")
    lines += [f"警告: {w}" for w in response.get("warnings") or []]
    if any("縮めました" in w for w in response.get("warnings") or []):
        lines.append(f"全文: {response['log_dir']}")
    if data.get("continue_id"):
        lines.append(f"続きを頼む: --continue {data['continue_id']}")
    return "\n".join(lines)
