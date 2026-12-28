"""Claude Code から agy（Antigravity CLI）へ依頼する唯一の窓口。

使い方: python gemini_bridge.py ask "依頼" / image "内容" / batch 依頼.json / quota
        python gemini_bridge.py run --request request.json（従来の7タスク。結果は JSON を1つだけ出す）
診断は stderr に出す。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from bridge import apply, progress, projects, quota, skills, store, tasks, tools
from bridge.agy import find_agy, quick
from bridge.commands import run_batch, run_single, show
from bridge.config import Config, load_config
from bridge.schema import EXIT_BAD_REQUEST, STATUS_EXIT, BridgeError, RequestError, parse_request
from bridge.security import block_recursion


def _read_json(source: str) -> Any:
    try:
        data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
        return json.loads(data.decode("utf-8-sig"))
    except OSError as exc:
        raise RequestError(f"リクエストを読めません: {exc}") from exc
    except ValueError as exc:
        raise RequestError(f"リクエストが正しい JSON（UTF-8）ではありません: {exc}") from exc


def _print(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def _emit(data: dict[str, Any]) -> None:
    _print(json.dumps(data, ensure_ascii=False, indent=2))


def _failure(exc: BridgeError, raw: Any) -> dict[str, Any]:
    info = raw if isinstance(raw, dict) else {}
    return {
        "job_id": info.get("job_id"),
        "task": info.get("task"),
        "status": exc.status,
        "exit_code": None,
        "duration_sec": 0,
        "backend": None,
        "summary": exc.message,
        "data": {},
        "artifacts": [],
        "warnings": [],
        "error": exc.as_dict(),
        "log_dir": None,
    }


def _run(cfg: Config, args: argparse.Namespace) -> int:
    raw: Any = None
    try:
        raw = _read_json(args.request)
        request = parse_request(raw)
        request.options.dry_run |= args.dry_run
        print(f"[gemini_bridge] {request.task} を開始します", file=sys.stderr)
        response = tasks.run(cfg, request)
    except BridgeError as exc:
        _emit(_failure(exc, raw))
        return EXIT_BAD_REQUEST if isinstance(exc, RequestError) else STATUS_EXIT[exc.status]
    code = int(response.pop("_exit", STATUS_EXIT[response["status"]]))
    _emit(response)
    return code


def _prompt_text(args: argparse.Namespace) -> str:
    if args.prompt_file and args.prompt:
        raise RequestError("依頼文は、引数か --prompt-file のどちらか一方にしてください")
    if not args.prompt_file:
        return args.prompt or ""
    try:
        source = args.prompt_file
        data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
        return data.decode("utf-8-sig")
    except (OSError, ValueError) as exc:
        raise RequestError(f"依頼文（UTF-8）を読めません: {exc}") from exc


def _agent(cfg: Config, args: argparse.Namespace) -> int:
    """ask・image・batch。既定は読みやすい文章、--json で従来の形。"""
    if args.command == "batch":
        response = run_batch(cfg, _read_json(args.request), args.project, args.asked)
    else:
        item = {k: v for k, v in vars(args).items() if k in _ITEM_KEYS and v not in (None, [], False)}
        response = run_single(cfg, {"kind": args.command, "prompt": _prompt_text(args), **item}, args.asked)
    code = int(response.pop("_exit", STATUS_EXIT[response["status"]]))
    if args.json:
        _emit(response)
    else:
        _print(show(response))
    return code


def _quota(cfg: Config, args: argparse.Namespace) -> int:
    data = quota.report(cfg)
    if args.json:
        _emit({"status": "ok", **data})
        return 0
    lines = [
        f"{r['group']} / {r['limit']}: {r['remaining']}"
        + (f"（リセット {r['resets_at']}）" if r["resets_at"] else "")
        for r in data["limits"]
    ]
    until = data["image_blocked_until"]
    lines.append(
        f"画像: 枠切れ（{until} に復帰する見込み）" if until else "画像: 枠切れの記録なし（残りは不明）"
    )
    _print("\n".join(lines))
    return 0


def _status(cfg: Config, args: argparse.Namespace) -> int:
    if args.command == "cancel":
        views = [progress.cancel(cfg, args.job_id)]
    else:
        views = progress.status(cfg, args.job_id)
    if args.json:
        _emit({"status": "ok", "jobs": views})
    else:
        _print(progress.show(views))
    stuck = args.command == "cancel" and views[0]["state"] == "running"
    return STATUS_EXIT["error"] if stuck else 0


def _apply(cfg: Config, args: argparse.Namespace) -> int:
    data = apply.apply(cfg, args.job_id, args.check)
    if args.json:
        _emit({"status": "ok", **data})
        return 0
    head = "反映しました" if data["applied"] else "そのまま反映できます（まだ書いていません）"
    _print("\n".join([f"{head}: {data['project']}", *(f"- {name}" for name in data["files"])]))
    return 0


def _doctor(cfg: Config) -> int:
    checks: dict[str, Any] = {"python": sys.version.split()[0], "git": shutil.which("git") is not None}
    cfg.var.mkdir(parents=True, exist_ok=True)
    command = find_agy(cfg)
    checks["agy"] = command[0] if command else None
    hints: list[str] = []
    if command:
        version = quick(cfg, "--version")
        checks["agy_version"] = version.stdout.strip() if version.exit_code == 0 else None
        login = quick(cfg, "login", "--status")
        checks["signed_in"] = login.exit_code == 0
        checks["account"] = re.sub(r"(\S)\S*@\S+", r"\1***", login.stdout.strip()) or None
        if not checks["signed_in"]:
            hints.append("ターミナルで agy login を実行してください")
    else:
        hints.append("agy が見つかりません。README.md の「導入」を見てください")
    checks["image_backend"] = cfg.image_backend
    checks["projects"] = [
        {"path": e["path"], "tests": sorted(e["tests"]), "auto": e.get("auto") is True}
        for e in projects.load(cfg).values()
    ]
    checks["agent_tests"] = cfg.agent_tests
    found = skills.load(cfg, {*tools.BUILTIN, "run_tests"})
    checks["skills"] = [
        {"name": s.name, "tools": [t["name"] for t in s.tools], "missing": skills.missing(s)} for s in found
    ]
    for item in checks["skills"]:
        if item["missing"]:
            hints.append(f"スキル {item['name']} のファイルがありません: {item['missing']}")
    ready = bool(command) and checks.get("signed_in") is True
    _emit({"status": "ok" if ready else "config_required", "checks": checks, "hints": hints})
    return STATUS_EXIT["ok" if ready else "config_required"]


def _register(cfg: Config, args: argparse.Namespace) -> int:
    if args.list:
        _emit({"status": "ok", "projects": list(projects.load(cfg).values())})
    elif args.remove:
        _emit({"status": "ok", **projects.remove(cfg, args.remove)})
    else:
        _emit({"status": "ok", **projects.register(cfg, _read_json(args.request))})
    return 0


_TEXT_COMMANDS = ("ask", "image", "batch", "quota", "status", "cancel", "apply")
_ITEM_KEYS = {
    "project", "files", "edit", "resume", "output", "photo", "aspect", "count", "ref", "model", "effort",
    "timeout", "role",
}  # fmt: skip


def _agent_parsers(sub: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--project", help="対象のフォルダ（既定は今いるフォルダ）")
    common.add_argument(
        "--asked", action="store_true", help="ユーザーに頼まれた依頼（自動利用の許可がなくても動く）"
    )
    common.add_argument("--json", action="store_true", help="結果を JSON で出す")
    single = argparse.ArgumentParser(add_help=False)
    single.add_argument("prompt", nargs="?", help="依頼の内容")
    single.add_argument("--prompt-file", help="依頼文のファイル（UTF-8。- で標準入力）")
    single.add_argument("--model")
    single.add_argument("--effort")
    single.add_argument("--timeout", type=int, help="時間の上限（秒）")
    ask = sub.add_parser(
        "ask", parents=[common, single], help="調査・編集案を任せる（複製の中で agy が自分で調べる）"
    )
    ask.add_argument(
        "-f", "--files", nargs="+", action="extend", default=[], help="最初に見せるファイル（画像も可）"
    )
    ask.add_argument("--edit", action="store_true", help="複製を編集させ、差分ファイルで返す")
    ask.add_argument("--continue", dest="resume", metavar="JOB_ID", help="前の依頼の続きを頼む")
    ask.add_argument(
        "--role", choices=skills.ROLES[1:], help="役割（使える道具と指示が変わる。fixer は --edit を兼ねる）"
    )
    image = sub.add_parser("image", parents=[common, single], help="画像を作る")
    image.add_argument("-o", "--output", help="プロジェクト内の保存先（上書きしない）")
    image.add_argument("--photo", action="store_true", help="写実的な写真にする指示を補う")
    image.add_argument("--aspect", help="縦横比（例 16:9）")
    image.add_argument("--count", type=int, help="枚数（1〜4）")
    image.add_argument("--ref", nargs="+", action="extend", default=[], help="参照画像")
    batch = sub.add_parser("batch", parents=[common], help="独立した依頼を同時に実行する")
    batch.add_argument("request", help="依頼の JSON ファイル（- で標準入力）")
    left = sub.add_parser("quota", help="利用枠の残りを見る")
    left.add_argument("--json", action="store_true")
    state = sub.add_parser("status", help="実行中・最近のジョブの様子を見る")
    state.add_argument("job_id", nargs="?", help="ジョブ ID（省くと最近の一覧）")
    state.add_argument("--json", action="store_true")
    stop = sub.add_parser("cancel", help="実行中のジョブを、子プロセスごと止める")
    stop.add_argument("job_id")
    stop.add_argument("--json", action="store_true")
    put = sub.add_parser("apply", help="編集案を対象に反映する（元のファイルが変わっていなければ）")
    put.add_argument("job_id")
    put.add_argument("--check", action="store_true", help="確認だけで、書かない")
    put.add_argument("--json", action="store_true")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Claude Code から agy へ依頼する共通窓口")
    parser.add_argument("--config", type=Path, help="設定ファイル（既定は config/config.json）")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="タスクを1つ実行する")
    run.add_argument("--request", required=True, help="リクエストの JSON ファイル（- で標準入力）")
    run.add_argument("--dry-run", action="store_true", help="検証だけを行い、外部実行をしない")
    _agent_parsers(sub)
    sub.add_parser("doctor", help="環境を確かめる（モデルは使わない）")
    register = sub.add_parser("register", help="プロジェクトと許可するテストを登録する")
    group = register.add_mutually_exclusive_group(required=True)
    group.add_argument("--request", help="登録内容の JSON ファイル（- で標準入力）")
    group.add_argument("--list", action="store_true", help="登録の一覧")
    group.add_argument("--remove", metavar="PATH", help="登録を外す")
    clean = sub.add_parser("cleanup", help="古いログを消す")
    clean.add_argument("--days", type=int, help="残す日数（既定は設定の retention_days）")
    clean.add_argument("--artifacts", action="store_true", help="生成物（画像・修正案）も対象にする")
    clean.add_argument("--dry-run", action="store_true", help="消す対象を表示するだけ")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "run":
            return _run(cfg, args)
        block_recursion()
        if args.command in ("ask", "image", "batch"):
            return _agent(cfg, args)
        if args.command == "quota":
            return _quota(cfg, args)
        if args.command in ("status", "cancel"):
            return _status(cfg, args)
        if args.command == "apply":
            return _apply(cfg, args)
        if args.command == "doctor":
            return _doctor(cfg)
        if args.command == "register":
            return _register(cfg, args)
        days = cfg.retention_days if args.days is None else args.days
        if days < 0:
            raise RequestError("--days は 0 以上にしてください")
        _emit({"status": "ok", **store.cleanup(cfg, days, args.artifacts, args.dry_run)})
        return 0
    except BridgeError as exc:
        failed = _failure(exc, None)
        if args.command in _TEXT_COMMANDS and not args.json:
            _print(show(failed))
        else:
            _emit(failed)
        return EXIT_BAD_REQUEST if isinstance(exc, RequestError) else STATUS_EXIT[exc.status]


if __name__ == "__main__":
    sys.exit(main())
