"""プロジェクトと、許可したテストの登録。登録先は対象リポジトリでなく本体側に置く。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import Config
from .schema import BridgeError, RequestError
from .security import resolve_project

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_TEST_KEYS = {"argv", "cwd", "parser", "allow_targets", "timeout_sec"}
PARSERS = ("auto", "pytest", "unittest", "jest", "go", "none")


def load(cfg: Config) -> dict[str, Any]:
    if not cfg.projects_file.is_file():
        return {}
    try:
        data = json.loads(cfg.projects_file.read_text(encoding="utf-8-sig"))["projects"]
        if not isinstance(data, dict):
            raise TypeError("projects がオブジェクトではありません")
        return data
    except (ValueError, KeyError, TypeError) as exc:
        raise BridgeError("bad_config", f"projects.json を読めません: {exc}", "config_required") from exc


def key(project: Path) -> str:
    return project.as_posix().casefold()


def _save(cfg: Config, data: dict[str, Any]) -> None:
    cfg.projects_file.parent.mkdir(parents=True, exist_ok=True)
    temp = cfg.projects_file.with_suffix(".tmp")
    temp.write_text(
        json.dumps({"projects": data}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    temp.replace(cfg.projects_file)


def _check_test(name: str, raw: Any) -> dict[str, Any]:
    if not _NAME.fullmatch(name):
        raise RequestError(f"テスト名は英数字・_・- にしてください: {name}")
    if not isinstance(raw, dict) or set(raw) - _TEST_KEYS:
        raise RequestError(f"tests.{name} に使える項目は {', '.join(sorted(_TEST_KEYS))} です")
    argv = raw.get("argv")
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(a, str) and a and "\0" not in a for a in argv)
    ):
        raise RequestError(f"tests.{name}.argv は空でない文字列の配列にしてください（シェルの1行ではなく）")
    test: dict[str, Any] = {
        "argv": argv,
        "cwd": raw.get("cwd", "."),
        "parser": raw.get("parser", "auto"),
        "allow_targets": raw.get("allow_targets", False),
    }
    if test["parser"] not in PARSERS:
        raise RequestError(f"tests.{name}.parser は {', '.join(PARSERS)} のどれかにしてください")
    if not isinstance(test["cwd"], str) or not isinstance(test["allow_targets"], bool):
        raise RequestError(f"tests.{name} の cwd は文字列、allow_targets は真偽値にしてください")
    if "timeout_sec" in raw:
        if type(raw["timeout_sec"]) is not int or not 1 <= raw["timeout_sec"] <= 3600:
            raise RequestError(f"tests.{name}.timeout_sec は 1〜3600 の整数にしてください")
        test["timeout_sec"] = raw["timeout_sec"]
    return test


def register(cfg: Config, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {"project", "name", "tests", "auto"}:
        raise RequestError("登録に使える項目は project, name, tests, auto です")
    project = resolve_project(str(raw.get("project", "")))
    tests = raw.get("tests", {})
    if not isinstance(tests, dict):
        raise RequestError("tests はオブジェクトにしてください")
    if not isinstance(raw.get("auto", False), bool):
        raise RequestError("auto は true か false にしてください")
    entry = {
        "path": str(project),
        "name": str(raw.get("name") or project.name),
        "tests": {name: _check_test(name, value) for name, value in tests.items()},
        "auto": raw.get("auto", False),
    }
    data = load(cfg)
    replaced = key(project) in data
    data[key(project)] = entry
    _save(cfg, data)
    return {"registered": entry, "replaced": replaced}


def remove(cfg: Config, raw_path: str) -> dict[str, Any]:
    data = load(cfg)
    entry = data.pop(key(Path(raw_path)), None)
    if entry is None:
        raise RequestError(f"登録されていません: {raw_path}", "not_found")
    _save(cfg, data)
    return {"removed": entry}


def require_auto(cfg: Config, project: Path, asked: bool) -> None:
    """ユーザーに頼まれた依頼か、自動利用を許したプロジェクト（とその中）だけを通す。"""
    if asked:
        return
    entries = load(cfg)
    if any(entries.get(key(p), {}).get("auto") is True for p in (project, *project.parents)):
        return
    raise BridgeError(
        "auto_not_allowed",
        f"このプロジェクトでは Gemini の自動利用が許可されていません: {project}",
        "config_required",
        "ユーザーが頼んだ依頼なら --asked を付けてください。許可の登録は /init_cooperation_gemini です",
    )


def get_test(cfg: Config, project: Path, name: str) -> dict[str, Any]:
    entry = load(cfg).get(key(project))
    if entry is None:
        raise BridgeError(
            "not_registered",
            f"プロジェクトが登録されていません: {project}",
            "config_required",
            "/init_cooperation_gemini で登録してください",
        )
    if name not in entry["tests"]:
        known = ", ".join(entry["tests"]) or "なし"
        raise BridgeError(
            "test_not_allowed", f"登録されていないテストです: {name}（登録済み: {known}）", "config_required"
        )
    test: dict[str, Any] = entry["tests"][name]
    return test
