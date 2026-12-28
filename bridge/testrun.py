"""登録済みテストの実行と集計、基準版との比較。合否は終了コードだけで決める。"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import projects
from .config import Config
from .context import clip, verify_ref
from .process import run_process
from .schema import BridgeError, RequestError
from .security import DEPTH_ENV, current_depth, git, list_files, resolve_inside
from .store import Job

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_FAILED = {
    "pytest": re.compile(r"(?m)^(?:FAILED|ERROR) (\S.*?)(?: - .*)?$"),
    "unittest": re.compile(r"(?m)^(?:FAIL|ERROR): (.+)$"),
    "jest": re.compile(r"(?m)^\s+● (.+)$"),
    "go": re.compile(r"(?m)^\s*--- FAIL: (\S+)"),
}
_LAUNCHER_UNSAFE = set('&|<>^%!"()\r\n')


def _count(pattern: str, text: str) -> int:
    return sum(int(n) for n in re.findall(pattern, text))


def _last(pattern: str, text: str) -> str:
    found = re.findall(pattern, text)
    return found[-1] if found else ""


def parse_log(text: str, parser: str) -> dict[str, Any]:
    """ログから件数と失敗したテスト名を集計する。読めない形式なら counts は null。"""
    text = _ANSI.sub("", text)
    if parser == "auto":
        if re.search(r"(?m)^=*.*\b\d+ (?:passed|failed|errors?)\b.* in [\d.]+s", text):
            parser = "pytest"
        elif re.search(r"(?m)^Ran \d+ tests? in ", text):
            parser = "unittest"
        elif re.search(r"(?m)^Tests:\s", text):
            parser = "jest"
        elif re.search(r"(?m)^(?:ok|FAIL|---)\s", text):
            parser = "go"
        else:
            parser = "none"
    counts: dict[str, int] | None = None
    if parser == "pytest":
        line = _last(
            r"(?m)^.*\b\d+ (?:passed|failed|skipped|errors?|deselected|xfailed|xpassed)\b.* in [\d.]+s.*$",
            text,
        )
        if line:
            counts = {k: _count(rf"(\d+) {k}\b", line) for k in ("passed", "failed", "skipped")}
            counts["errors"] = _count(r"(\d+) errors?\b", line)
    elif parser == "unittest":
        total = _count(r"(?m)^Ran (\d+) tests?", text)
        bad = {k: _count(rf"\b{k}=(\d+)", text) for k in ("failures", "errors", "skipped")}
        counts = {
            "passed": max(0, total - sum(bad.values())),
            "failed": bad["failures"],
            "skipped": bad["skipped"],
            "errors": bad["errors"],
        }
    elif parser == "jest":
        line = _last(r"(?m)^Tests:.*$", text)
        if line:
            counts = {k: _count(rf"(\d+) {k}", line) for k in ("passed", "failed", "skipped")} | {"errors": 0}
    elif parser == "go" and "--- " in text:
        counts = {
            k: len(re.findall(rf"(?m)^\s*--- {w}:", text))
            for k, w in (("passed", "PASS"), ("failed", "FAIL"), ("skipped", "SKIP"))
        } | {"errors": 0}
    names = _FAILED[parser].findall(text) if parser in _FAILED else []
    return {"parser": parser, "counts": counts, "failures": list(dict.fromkeys(n.strip() for n in names))}


def _check_targets(root: Path, targets: list[str], test: dict[str, Any]) -> list[str]:
    if targets and not test["allow_targets"]:
        raise RequestError("このテストは対象の指定（test_targets）を許可していません", "test_not_allowed")
    for target in targets:
        if target.startswith("-"):
            raise RequestError(f"対象をオプションとして渡すことはできません: {target}", "test_not_allowed")
        resolve_inside(root, target.split("::", 1)[0])
    return targets


def build_argv(
    root: Path, test: dict[str, Any], targets: list[str], original: Path | None = None
) -> list[str]:
    checked = _check_targets(root, targets, test)
    program = test["argv"][0]
    local = root / program
    if original and not local.is_file():
        local = original / program  # 複製に入らない .venv など
    found = str(local) if ("/" in program or "\\" in program) and local.is_file() else shutil.which(program)
    if found is None:
        raise BridgeError(
            "test_command_not_found", f"テストのコマンドが見つかりません: {program}", "config_required"
        )
    if Path(found).suffix.lower() in (".cmd", ".bat") and any(_LAUNCHER_UNSAFE & set(t) for t in checked):
        raise RequestError(
            'バッチ経由のテストでは、対象に記号（& | < > ^ % ! " ( )）を使えません', "test_not_allowed"
        )
    return [found, *test["argv"][1:], *checked]


def _python_path(copy: Path, original: Path) -> dict[str, str]:
    inherited = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    kept = [p for p in inherited if not Path(p).resolve().is_relative_to(original)]
    own = [str(p) for p in (copy / "src", copy) if p.is_dir()]
    return {"PYTHONPATH": os.pathsep.join(own + kept)}


def execute(
    job: Job,
    root: Path,
    test: dict[str, Any],
    targets: list[str],
    timeout: float,
    label: str,
    original: Path | None = None,
    stopped: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    argv = build_argv(root, test, targets, original)
    cwd = resolve_inside(root, test["cwd"])
    # 複製の中では、editable install が指す元のコードより、複製のコードを先に読ませる
    python_path = _python_path(root, original) if original else {}
    env = {
        **os.environ,
        DEPTH_ENV: str(current_depth() + 1),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        **python_path,
    }
    proc = run_process(argv, cwd, env, timeout, cancelled=stopped or job.cancelled)
    if proc.cancelled:
        job.check_cancel()
    log = proc.stdout + ("\n--- stderr ---\n" + proc.stderr if proc.stderr.strip() else "")
    path = job.save_text(f"{label}.log", log)
    parsed = parse_log(log, test["parser"])
    return {
        "command": argv,
        "exit_code": proc.exit_code,
        "timed_out": proc.timed_out,
        "passed": proc.exit_code == 0,
        "duration_sec": round(proc.duration, 2),
        **parsed,
        "log": str(path),
        "log_excerpt": clip(path.read_text(encoding="utf-8"), 12000)[0],
    }


def run_registered(
    cfg: Config, job: Job, root: Path, name: str, targets: list[str], timeout: float
) -> dict[str, Any]:
    test = projects.get_test(cfg, root, name)
    return execute(job, root, test, targets, min(timeout, test.get("timeout_sec", timeout)), "test")


def _copy_current(root: Path, dest: Path, own_var: Path) -> None:
    for path in list_files(root, own_var):
        if path.is_symlink() or not path.is_file():
            continue
        target = dest / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _checkout(root: Path, commit: str, dest: Path, index: Path) -> None:
    """一時的な index を使い、対象リポジトリの index と作業ツリーに触れずに基準版を書き出す。"""
    env = {"GIT_INDEX_FILE": str(index)}
    top = os.fsdecode(git(root, "rev-parse", "--show-toplevel").stdout.strip())
    if Path(top).resolve() != root:
        raise RequestError("回帰テストの project には git リポジトリの最上位を指定してください")
    for args in (("read-tree", commit), ("checkout-index", "-a", "-f", f"--prefix={dest.as_posix()}/")):
        done = git(root, *args, env=env)
        if done.returncode != 0:
            raise BridgeError(
                "git_failed", "基準版を取り出せません: " + done.stderr.decode("utf-8", "replace")[:500]
            )


def compare(base: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    new = [n for n in now["failures"] if n not in base["failures"]]
    fixed = [n for n in base["failures"] if n not in now["failures"]]
    if base["timed_out"] or now["timed_out"]:
        verdict = "inconclusive"
    elif base["passed"]:
        verdict = "no_regression" if now["passed"] else "regressed"
    elif now["passed"]:
        verdict = "fixed"
    elif new:
        verdict = "regressed"
    elif now["failures"]:
        verdict = "already_failing"
    else:
        verdict = "inconclusive"
    return {"verdict": verdict, "new_failures": new, "fixed": fixed}


def regression(
    cfg: Config, job: Job, root: Path, name: str, targets: list[str], ref: str, timeout: float
) -> tuple[dict[str, Any], list[str]]:
    test = projects.get_test(cfg, root, name)
    commit = verify_ref(root, ref)
    limit = min(timeout, test.get("timeout_sec", timeout)) / 2
    work = job.work_dir()
    warnings: list[str] = []
    try:
        (work / "base").mkdir()
        (work / "current").mkdir()
        _checkout(root, commit, work / "base", work / "index")
        _copy_current(root, work / "current", cfg.var)
        current = execute(job, work / "current", test, targets, limit, "test-current", root)
        try:
            base = execute(job, work / "base", test, targets, limit, "test-base", root)
        except RequestError as exc:
            if exc.code != "not_found":
                raise
            base = {"passed": False, "timed_out": False, "exit_code": None, "failures": [], "counts": None}
            base |= {"error": exc.message, "log_excerpt": ""}
            warnings.append("基準版にテストの対象がないため、比較できません")
    finally:
        if not job.remove_work():
            warnings.append("作業用の複製の一部が残りました（cleanup で消えます）")
    result = {
        "base_ref": ref,
        "base_commit": commit,
        "base": base,
        "current": current,
        **compare(base, current),
    }
    if "error" in base:
        result["verdict"] = "inconclusive"
    return result, warnings
