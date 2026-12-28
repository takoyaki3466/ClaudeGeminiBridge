"""7つのタスクの組み立てと後処理。"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import agent, images, projects, testrun
from .agy import BACKEND, AgyResult, ask, find_agy
from .config import ROOT, Config
from .context import Context, add_diff, add_files, clip, clip_bytes
from .progress import Progress
from .schema import BridgeError, Request, RequestError
from .security import (
    block_recursion,
    changed,
    is_git,
    mask,
    mask_tree,
    resolve_inside,
    resolve_project,
    snapshot,
)
from .store import Job, append_history, saved_since
from .workspace import applies

_OPINION_KEYS = ("counterexamples", "assumption_gaps", "operational_risks", "simpler_alternatives")


class Outcome:
    def __init__(self) -> None:
        self.status = "ok"
        self.exit_code: int | None = None
        self.summary = ""
        self.data: dict[str, Any] = {}
        self.warnings: list[str] = []
        self.error: dict[str, Any] | None = None
        self.backend = BACKEND

    def partial(self, warning: str) -> None:
        self.status = "partial"
        self.warnings.append(warning)


def _prompt_file(name: str) -> str:
    return (ROOT / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def load_schema(task: str, with_patch: bool) -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(
        (ROOT / "prompts" / f"{task}.schema.json").read_text(encoding="utf-8")
    )
    if with_patch:
        schema["properties"]["patch"] = {"type": "string"}
        schema["required"].append("patch")
    return schema


def wants_patch(req: Request) -> bool:
    return req.options.allow_write and req.task in ("review", "test", "delegate")


def build_prompt(cfg: Config, req: Request, ctx: Context, facts: dict[str, Any] | None = None) -> str:
    parts = [_prompt_file("common"), _prompt_file(req.task)]
    if wants_patch(req):
        parts.append(_prompt_file("patch"))
    lists = (("制約", req.inputs.constraints), ("観点", req.inputs.focus))
    parts += [
        f"## {title}\n" + "\n".join(f"- {mask(v)}" for v in values) for title, values in lists if values
    ]
    if req.inputs.output_format:
        parts.append("## 期待する出力の形\n" + mask(req.inputs.output_format))
    if req.inputs.claude_proposal:
        parts.append("## 主担当の案・仮説\n" + mask(req.inputs.claude_proposal))
    if req.prompt:
        parts.append("## 依頼\n" + mask(req.prompt))
    if facts is not None:
        parts.append(
            "## 実行結果（確認済みの事実）\n" + json.dumps(mask_tree(facts), ensure_ascii=False, indent=2)
        )
    head = "\n\n".join(parts)
    limit = cfg.limits["max_prompt_bytes"]
    room = limit - len(head.encode("utf-8", "replace")) - 200
    if room < 1000 and ctx.sections:
        raise RequestError("依頼文だけで上限に達しました。短くするか、分けて依頼してください", "too_large")
    if not ctx.sections:
        if room < 0:
            raise RequestError("依頼文が上限を超えています。短くするか、分けて依頼してください", "too_large")
        return head
    sizes = [
        len(body.encode("utf-8", "replace")) + len(name.encode()) * 2 + 80 for name, body in ctx.sections
    ]
    if sum(sizes) > room:
        ctx.warnings.append(
            "添付の合計が上限を超えたため、各添付を縮めました。対象を分けて依頼すると正確です"
        )
        share = room / sum(sizes)
        shrunk: list[tuple[str, str]] = []
        for (name, body), size in zip(ctx.sections, sizes, strict=True):
            cut, was_cut = clip_bytes(body, max(200, int(size * share) - len(name.encode()) * 2 - 80))
            if was_cut:
                ctx.truncated.append(name)
            shrunk.append((name, cut))
        ctx.sections = shrunk
    prompt = f"{head}\n\n## 添付資料\n{ctx.render()}"
    if len(prompt.encode("utf-8", "replace")) > limit:
        raise RequestError("添付が多すぎます。ファイルを分けて依頼してください", "too_large")
    return prompt


def _collect(cfg: Config, req: Request, root: Path, dry_run: bool) -> Context:
    ctx = Context()
    add_files(ctx, cfg, root, req.inputs.files, numbered=req.task == "review")
    if req.inputs.diff_base is not None:
        if dry_run:
            ctx.warnings.append("ドライランのため、差分は集めていません（git を実行しません）")
        else:
            add_diff(ctx, cfg, root, req.inputs.diff_base)
    return ctx


def _save_patch(job: Job, root: Path, out: Outcome) -> None:
    patch = out.data.pop("patch", "")
    if not patch.strip():
        return
    if "[MASKED]" in patch or mask(patch) != patch:
        out.warnings.append("修正案に機密を伏せた箇所が含まれます。そのまま適用しないでください")
    path = job.artifact_dir() / "proposal.patch"
    path.write_text(mask(patch if patch.endswith("\n") else patch + "\n"), encoding="utf-8", newline="\n")
    job.artifacts.append(str(path))
    out.data["patch_file"] = str(path)
    if is_git(root):
        out.data["patch_applies"] = applies(root, path)
        if not out.data["patch_applies"]:
            out.warnings.append("修正案はそのままでは適用できません（参考として扱ってください）")


def _take(out: Outcome, answer: AgyResult) -> bool:
    """agy の応答を結果に移す。構造が崩れていれば partial にして抜粋を返す。"""
    out.warnings += answer.warnings
    if answer.data is None:
        out.partial("agy の出力が決めた形になっていません: " + "; ".join(answer.problems[:5]))
        out.data["response_excerpt"] = clip(answer.response, 4000)[0]
        out.summary = out.summary or clip(answer.response.strip(), 600)[0]
        return False
    out.data |= answer.data
    text = str(out.data.pop("summary", ""))
    out.summary = f"{out.summary} {text}".strip()
    return True


def _check_findings(out: Outcome, ctx: Context) -> None:
    for item in out.data.get("findings", []):
        name = item["file"].replace("\\", "/").removeprefix("./")
        if name not in ctx.line_counts:
            item["warning"] = "添付していないファイルへの指摘です"
        elif not 1 <= item["line"] <= max(1, ctx.line_counts[name]):
            item["warning"] = f"行が範囲外です（全 {ctx.line_counts[name]} 行）"
    odd = sum("warning" in f for f in out.data.get("findings", []))
    if odd:
        out.warnings.append(f"場所を確かめられない指摘が {odd} 件あります")


def _text_task(cfg: Config, job: Job, root: Path, req: Request, out: Outcome, timeout: float) -> None:
    ctx = _collect(cfg, req, root, False)
    out.warnings += ctx.warnings
    needs_input = req.task in ("summary", "review")
    if needs_input and not ctx.sections:
        raise BridgeError("nothing_to_send", "送れる内容がありません（除外されたか、変更がありません）")
    before_prompt = len(ctx.warnings)
    prompt = build_prompt(cfg, req, ctx)
    out.warnings += ctx.warnings[before_prompt:]
    schema = load_schema(req.task, wants_patch(req))
    answer = ask(cfg, job, prompt, schema, timeout, req.options.model, req.options.effort)
    if not _take(out, answer):
        return
    if req.task == "review":
        _check_findings(out, ctx)
    if req.task == "opinion" and not any(v.strip() for k in _OPINION_KEYS for v in out.data[k]):
        out.partial("反例・前提の穴・運用リスク・代替案が1つもありません。第3者意見としては不十分です")
    if ctx.truncated:
        out.data["truncated_inputs"] = sorted(set(ctx.truncated))
    _save_patch(job, root, out)


def _analyze(
    cfg: Config, job: Job, root: Path, req: Request, out: Outcome, facts: dict[str, Any], timeout: float
) -> None:
    """テストの事実は確定済み。agy の分析が失敗しても、事実は partial として返す。"""
    if not req.options.analyze:
        out.backend = "local"
        return
    try:
        ctx = _collect(cfg, req, root, False)
        prompt = build_prompt(cfg, req, ctx, facts)
        out.warnings += ctx.warnings
        schema = load_schema(req.task, wants_patch(req))
        if _take(out, ask(cfg, job, prompt, schema, timeout, req.options.model, req.options.effort)):
            _save_patch(job, root, out)
    except BridgeError as exc:
        out.partial(f"テストは実行できましたが、agy による分析はできませんでした: {exc.message}")
        out.data["analysis_error"] = exc.as_dict()


def _describe(run: dict[str, Any]) -> str:
    counts = run["counts"]
    detail = "件数は不明"
    if counts:
        labels = (("passed", "成功"), ("failed", "失敗"), ("errors", "エラー"), ("skipped", "省略"))
        detail = "・".join(f"{label} {counts[k]}" for k, label in labels)
    return f"終了コード {run['exit_code']}（{detail}）"


def _test_task(cfg: Config, job: Job, root: Path, req: Request, out: Outcome, timeout: float) -> None:
    inputs = req.inputs
    assert inputs.test is not None  # noqa: S101  parse_request で確かめている
    run = testrun.run_registered(cfg, job, root, inputs.test, inputs.test_targets, timeout)
    out.data["test"] = {k: v for k, v in run.items() if k != "log_excerpt"}
    out.exit_code = run["exit_code"]
    if run["timed_out"]:
        raise BridgeError(
            "test_timeout", f"テストが {run['duration_sec']} 秒で時間切れになりました", "timeout"
        )
    out.summary = f"テストは{'成功' if run['passed'] else '失敗'}：{_describe(run)}。"
    counts = run["counts"]
    if run["passed"] and counts and not counts["passed"]:
        out.warnings.append("終了コードは成功ですが、成功したテストが0件です")
    if run["passed"] and counts and (counts["failed"] or counts["errors"]):
        out.warnings.append("終了コードは成功ですが、ログには失敗があります。テストの設定を確かめてください")
    facts = {k: run[k] for k in ("command", "exit_code", "passed", "counts", "failures", "log_excerpt")}
    _analyze(cfg, job, root, req, out, facts, cfg.timeout_sec["text"])


def _regression_task(cfg: Config, job: Job, root: Path, req: Request, out: Outcome, timeout: float) -> None:
    inputs = req.inputs
    assert inputs.test is not None and inputs.diff_base is not None  # noqa: S101  parse_request で確かめている
    result, warnings = testrun.regression(
        cfg, job, root, inputs.test, inputs.test_targets, inputs.diff_base, timeout
    )
    out.warnings += warnings
    out.exit_code = result["current"]["exit_code"]
    facts = {k: result[k] for k in ("base_ref", "verdict", "new_failures", "fixed")}
    for side in ("base", "current"):
        facts[side] = {k: result[side].get(k) for k in ("exit_code", "passed", "counts", "failures")}
        facts[side]["log_excerpt"] = clip(result[side].pop("log_excerpt"), 6000)[0]
    out.data["regression"] = result
    label = {
        "no_regression": "回帰は見つかりませんでした",
        "regressed": "回帰があります",
        "fixed": "基準版で失敗していたテストが成功しました",
        "already_failing": "失敗は基準版からあるものです",
        "inconclusive": "比較できませんでした",
    }[result["verdict"]]
    out.summary = f"{label}（基準 {inputs.diff_base} → 現在の終了コード {out.exit_code}）。"
    if result["verdict"] == "inconclusive":
        out.partial("基準版と現在版を比較できませんでした。ログを確かめてください")
    _analyze(cfg, job, root, req, out, facts, cfg.timeout_sec["text"])


def _image_task(cfg: Config, job: Job, root: Path, req: Request, out: Outcome, timeout: float) -> None:
    out.backend = cfg.image_backend
    data, warnings = images.generate(cfg, job, root, req, timeout)
    out.data |= data
    out.warnings += warnings
    out.summary = f"画像を {len(data['images'])} 枚保存しました。"
    if len(data["images"]) < req.options.image.count:
        out.status = "partial"


def _sample(schema: dict[str, Any]) -> Any:
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema["type"]
    if kind == "object":
        return {k: _sample(v) for k, v in schema["properties"].items()}
    return {"array": [], "string": "", "integer": 0, "number": 0, "boolean": False}[kind]


def _dry_run(cfg: Config, job: Job, root: Path, req: Request, out: Outcome) -> None:
    """検証と組み立てだけを行う。外部コマンド（agy・git・テスト）は動かさない。"""
    out.backend = "dry-run"
    plan: dict[str, Any] = {"agy_found": find_agy(cfg) is not None}
    if req.task == "image":
        for name in req.options.image.references:
            resolve_inside(root, name)
        plan["image_backend"] = cfg.image_backend
        out.data = {"images": [], "dry_run": plan}
    else:
        ctx = _collect(cfg, req, root, True)
        prompt = build_prompt(cfg, req, ctx, {} if req.task in ("test", "regression") else None)
        out.warnings += ctx.warnings
        plan |= {
            "prompt_bytes": len(prompt.encode("utf-8", "replace")),
            "attached": [n for n, _ in ctx.sections],
        }
        plan["prompt_file"] = str(job.save_text("agy-prompt.md", prompt))
        if req.inputs.test is not None:
            test = projects.get_test(cfg, root, req.inputs.test)
            plan["test_command"] = testrun.build_argv(root, test, req.inputs.test_targets)
        out.data = {**_sample(load_schema(req.task, wants_patch(req))), "dry_run": plan}
        out.data.pop("summary", None)
    out.summary = "ドライラン：リクエストは正しく、外部実行はしていません。"


def _limit(out: Outcome, limit: int) -> dict[str, Any]:
    """返答が長すぎれば、長い文字列と配列から順に縮める（全体は response.json にある）。"""

    def shrink(value: Any, chars: int, items: int) -> Any:
        if isinstance(value, str):
            return clip(value, chars)[0]
        if isinstance(value, list):
            return [shrink(v, chars, items) for v in value[:items]]
        if isinstance(value, dict):
            return {k: shrink(v, chars, items) for k, v in value.items()}
        return value

    body = {"summary": out.summary, "data": out.data}
    if len(json.dumps(body, ensure_ascii=False)) <= limit:
        return body
    for chars, items in ((4000, 50), (2000, 30), (800, 20), (300, 10), (120, 5), (60, 2)):
        body = shrink({"summary": out.summary, "data": out.data}, chars, items)
        if len(json.dumps(body, ensure_ascii=False)) <= limit:
            break
    out.warnings.append("返答が長いため縮めました。全体は log_dir の response.json にあります")
    return body


_RUNNERS = {"test": _test_task, "regression": _regression_task, "image": _image_task}


def run(cfg: Config, req: Request) -> dict[str, Any]:
    kind = {"image": "image", "test": "test", "regression": "test"}.get(req.task, "text")
    timeout = float(req.options.timeout_sec or cfg.timeout_sec[kind])

    def work(job: Job, root: Path, out: Outcome) -> None:
        if req.options.dry_run:
            _dry_run(cfg, job, root, req, out)
        else:
            _RUNNERS.get(req.task, _text_task)(cfg, job, root, req, out, timeout)

    chars = req.options.max_output_chars
    return _execute(cfg, req.task, req.project, req.job_id, work, not req.options.dry_run, chars)


def run_ask(cfg: Config, project: str, req: agent.AskRequest, timeout: int | None) -> dict[str, Any]:
    def work(job: Job, root: Path, out: Outcome) -> None:
        answer, data, warnings = agent.run(cfg, job, root, req, float(timeout or cfg.timeout_sec["ask"]))
        out.data |= data
        out.warnings += warnings
        out.status = "partial" if answer.problems else "ok"
        out.summary = "編集案を作りました。" if data.get("edited_files") else "回答しました。"

    return _execute(cfg, "ask", project, None, work, True, None)


def _execute(
    cfg: Config,
    task: str,
    project: str,
    job_id: str | None,
    work: Callable[[Job, Path, Outcome], None],
    guard: bool,
    max_chars: int | None,
) -> dict[str, Any]:
    """ジョブの記録と、対象リポジトリの前後の照合。例外はすべてレスポンスに直す。"""
    block_recursion()
    root = resolve_project(project)
    started, clock = time.monotonic(), time.time()
    job = Job(cfg, job_id)
    out = Outcome()
    before: dict[str, tuple[int, int]] | None = None
    bad_request: RequestError | None = None
    try:
        if guard:
            before = snapshot(root, cfg.var)
        job.progress = Progress(job.dir, job.id, task, str(root))
        print(f"[gemini_bridge] {task} を開始しました（ジョブ {job.id}）", file=sys.stderr, flush=True)
        work(job, root, out)
    except BridgeError as exc:
        out.status, out.error = exc.status, exc.as_dict()
        out.summary = out.summary or exc.message
        bad_request = exc if isinstance(exc, RequestError) else None
    except Exception as exc:  # noqa: BLE001  窓口は必ず JSON を返す
        out.status, out.error = "error", {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}
        out.summary = "窓口の内部エラーです"
    if before is not None:
        after = snapshot(root, cfg.var)
        # 窓口自身が -o で保存したもの（同時に動く別の依頼の分も含む）は除く。
        # 記録は書く前に付くので、照合の後に読めば取りこぼさない
        saved = saved_since(cfg, clock)
        touched = [n for n in changed(before, after) if str(root / n).casefold() not in saved]
        if touched:
            out.status = "error"
            out.data["changed_files"] = touched[:100]
            message = (
                f"実行中に対象リポジトリのファイルが変わりました（{len(touched)} 件、自動では戻していません）"
            )
            out.warnings.append(message)
            out.error = out.error or {"code": "project_modified", "message": message}
    full = {
        "job_id": job.id,
        "task": task,
        "status": out.status,
        "exit_code": out.exit_code,
        "duration_sec": round(time.monotonic() - started, 2),
        "backend": out.backend,
        "summary": out.summary,
        "data": out.data,
        "artifacts": job.artifacts,
        "warnings": out.warnings,
        "error": out.error,
        "log_dir": str(job.dir),
    }
    job.save_json("response.json", full)
    append_history(cfg, full, str(root))
    if job.progress:
        job.progress.finish(out.status)
    limited = _limit(out, max_chars or cfg.limits["max_output_chars"])
    response: dict[str, Any] = mask_tree({**full, **limited, "warnings": out.warnings})  # type: ignore[assignment]
    if bad_request is not None:
        response["_exit"] = 2
    return response
