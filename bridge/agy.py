"""agy の検出・実行・再試行と、応答の解析。"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any

from .config import Config
from .process import ProcResult, run_process
from .progress import describe
from .schema import BridgeError, check_schema
from .security import child_env
from .store import Job

BACKEND = "agy"
DENY_ALL = [f"{a}(*)" for a in ("read_file", "write_file", "command", "read_url", "execute_url", "mcp")]

_AUTH = re.compile(
    r"(?i)authentication required|not signed in|unauthenticated|sign in|login required|\b401\b"
)
_QUOTA = re.compile(r"(?i)quota|rate.?limit|resource.?exhausted|too many requests|\b429\b|usage limit")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
TRANSIENT = re.compile(
    r"(?i)\b50[0234]\b|unavailable|overloaded|temporar|connection (?:reset|refused|closed|error)|network"
    r"|deadline exceeded|broken pipe|unexpected eof|no such host|no capacity"
)
_INSTALL_HINT = (
    "agy が見つかりません。README.md の「導入」に従って入れ、gemini_bridge.py doctor で確かめてください"
)


@dataclass
class AgyResult:
    response: str = ""
    data: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conversations: list[str] = field(default_factory=list)


def find_agy(cfg: Config) -> list[str] | None:
    if cfg.agy_command:
        found = shutil.which(cfg.agy_command[0])
        return [found, *cfg.agy_command[1:]] if found else None
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    if local.is_file():
        return [str(local)]
    found = shutil.which("agy")
    return [found] if found else None


def require_agy(cfg: Config) -> list[str]:
    command = find_agy(cfg)
    if command is None:
        raise BridgeError("agy_not_found", _INSTALL_HINT, "config_required")
    return command


def parse_stream(stdout: str) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """結果イベント、拒否・失敗した道具の名前、会話 ID（サブエージェントを含む）を取り出す。"""
    result: dict[str, Any] | None = None
    failed: list[str] = []
    ids: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("conversation_id"), str):
            ids.append(event["conversation_id"])
        step = event.get("step_update")
        if isinstance(step, dict):
            reason = str(((step.get("tool_info") or {}).get("error") or {}).get("message", ""))
            if step.get("state") == "ERROR" and "does not exist" not in reason:
                failed.append(describe(step).split(":", 1)[0])
            for sub in (step.get("subagent_info") or {}).get("subagents", []):
                if isinstance(sub.get("conversation_id"), str):
                    ids.append(sub["conversation_id"])
        if isinstance(event.get("result"), dict):
            result = event["result"]
    return result, sorted(set(failed)), list(dict.fromkeys(ids))


def _stream_uses(stdout: str) -> list[dict[str, Any]]:
    """本体の会話で成功した道具の引数。"""
    uses: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        try:
            step = json.loads(line)["step_update"]
            if step["state"] == "DONE" and step["step_type"] == "tool":
                uses.append(dict(step["tool_info"]["parameters"]))
        except (ValueError, KeyError, TypeError):
            continue
    return uses


def transcript(cfg: Config, conversation: str, since: float) -> list[dict[str, Any]]:
    """agy が残す会話の記録（サブエージェントの分も同じ形で残る）。"""
    path = cfg.brain / Path(conversation).name / ".system_generated" / "logs" / "transcript.jsonl"
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            row = json.loads(line)
            if datetime.fromisoformat(row["created_at"]).timestamp() >= since - 2:
                rows.append(row)
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def _plain(value: Any) -> Any:
    """記録の引数は、値ごとに JSON の文字列になっている。"""
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return value


def _transcript_uses(cfg: Config, ids: list[str], since: float) -> list[dict[str, Any]]:
    """記録から成功した道具の引数を取り出す。結果との対応が取れないものは、成功とみなす。"""
    uses: list[dict[str, Any]] = []
    for conversation in ids:
        rows = transcript(cfg, conversation, since)
        for i, row in enumerate(rows):
            calls = row.get("tool_calls") or []
            for call, after in zip_longest(calls, rows[i + 1 : i + 1 + len(calls)]):
                if call and not (after and after.get("status") == "ERROR"):
                    uses.append({k: _plain(v) for k, v in (call.get("args") or {}).items()})
    return uses


def _failure(proc: ProcResult, result: dict[str, Any] | None) -> BridgeError | None:
    if result and result.get("status") == "SUCCESS" and proc.exit_code == 0:
        return None
    detail = str((result or {}).get("error") or proc.stderr.strip() or "応答がありませんでした")[-1500:]
    if _QUOTA.search(detail):
        return BridgeError(
            "quota", f"agy の利用枠を超えました: {detail}", hint="時間を空けるか、Claude だけで続けてください"
        )
    if _AUTH.search(detail):
        return BridgeError(
            "auth_required",
            f"agy にログインしていません: {detail}",
            "config_required",
            "ターミナルで agy login を実行してください",
        )
    return BridgeError(
        "transient" if TRANSIENT.search(detail) else "agy_failed", f"agy が失敗しました: {detail}"
    )


def _extract_json(text: str) -> Any:
    """応答の本文に混ざった JSON オブジェクトのうち、最後に読めるものを返す。"""
    decoder = json.JSONDecoder()
    found: Any = None
    pos = text.find("{")
    while pos != -1:
        try:
            found, end = decoder.raw_decode(text, pos)
            pos = text.find("{", end)
        except ValueError:
            pos = text.find("{", pos + 1)
    return found


def ask(
    cfg: Config,
    job: Job,
    prompt: str,
    schema: dict[str, Any] | None,
    timeout: float,
    model: str | None = None,
    effort: str | None = None,
    label: str = "agy",
    *,
    settings: dict[str, Any] | None = None,
    cwd: Path | None = None,
    conversation: str | None = None,
) -> AgyResult:
    """agy を1回（一時エラーなら再試行して）動かす。既定は空の作業フォルダと全拒否。"""
    command = require_agy(cfg)
    rules = settings or {"permissions": {"deny": DENY_ALL}}
    rule_file = job.dir / f"{label}-settings.json"  # 規則が変わらないよう、マスクせずに書く（パスだけ）
    rule_file.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    argv = [*command, "--no-server", "--disable-slash-commands"]
    argv += ["--input-format", "stream-json", "--output-format", "stream-json"]
    argv += ["--settings", str(rule_file), "--log-file", str(job.dir / f"{label}.log")]
    if conversation:
        argv += ["--conversation", conversation]
    if schema is not None:
        argv += ["--json-schema", str(job.save_json(f"{label}-schema.json", schema))]
    for flag, value in (("--model", model or cfg.model), ("--effort", effort or cfg.effort)):
        if value:
            argv += [flag, value]
    job.save_text(f"{label}-prompt.md", prompt)
    message = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    deadline = time.monotonic() + timeout
    warnings: list[str] = []
    for attempt in range(cfg.max_retries + 1):
        left = deadline - time.monotonic()
        started = time.time()
        watch = job.progress
        proc = run_process(
            argv, cwd or job.agy_cwd, child_env(cfg.pass_env), left, message.encode("utf-8", "replace"),
            cancelled=job.cancelled,
            on_line=watch.line if watch else None,
            on_start=watch.agy_started if watch else None,
        )  # fmt: skip
        job.save_text(f"{label}-stdout.ndjson", proc.stdout)
        job.save_text(f"{label}-stderr.txt", proc.stderr)
        _mask_log(job, f"{label}.log")
        result, failed, ids = parse_stream(proc.stdout)
        job.conversations = list(dict.fromkeys([*job.conversations, *ids]))
        job.uses += _stream_uses(proc.stdout) + _transcript_uses(cfg, ids, started)
        if proc.cancelled:
            job.check_cancel()
        if proc.timed_out:
            raise BridgeError("timeout", f"agy が {timeout:.0f} 秒以内に終わりませんでした", "timeout")
        error = _failure(proc, result)
        if error is None and result is not None:
            break
        wait = cfg.backoff_sec[min(attempt, len(cfg.backoff_sec) - 1)]
        if error and (
            error.code != "transient" or attempt == cfg.max_retries or deadline - time.monotonic() <= wait
        ):
            raise error
        warnings.append(f"一時エラーのため再試行しました（{attempt + 1} 回目）")
        time.sleep(wait)
        job.check_cancel()
    assert result is not None  # noqa: S101  break は result があるときだけ
    out = AgyResult(str(result.get("response") or ""), warnings=warnings, conversations=ids)
    job.save_text(f"{label}-response.txt", out.response)
    if failed:
        out.warnings.append("agy が使おうとして拒否・失敗した道具: " + ", ".join(failed))
    if schema is not None:
        data = result.get("structured_output")
        if data is None:
            data = _extract_json(out.response)
        out.problems = check_schema(data, schema) if data is not None else ["構造化された出力がありません"]
        if not out.problems:
            out.data = {k: data[k] for k in schema["properties"] if k in data}  # 頼んでいない項目は捨てる
    elif not out.response.strip():
        out.problems = ["応答が空です"]
    return out


def _mask_log(job: Job, name: str) -> None:
    path = job.dir / name
    if path.is_file():
        text = path.read_text(encoding="utf-8", errors="replace")
        job.save_text(name, _EMAIL.sub("[MASKED]", text))  # agy のログにはアカウントが出る


def quick(cfg: Config, *args: str) -> ProcResult:
    """doctor 用の短い呼び出し（モデルは使わない）。"""
    return run_process([*require_agy(cfg), *args], cfg.var, child_env(cfg.pass_env), 45)
