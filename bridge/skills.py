"""スキル（agy に使わせる外部ツールと手順書）の登録ファイル config/skills.json の読み込みと検査。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .schema import BridgeError

ROLES = ("general", "explorer", "researcher", "checker", "fixer")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_SKILL_KEYS = {"name", "description", "guide", "roles", "tools"}
_TOOL_KEYS = {
    "name", "description", "argv", "params", "timeout_sec", "max_output_chars", "ok_codes", "setup",
}  # fmt: skip
_PARAM_KEYS = {
    "path": {"kind", "suffixes"},
    "enum": {"choices"},
    "integer": {"min", "max"},
    "boolean": set(),
    "string": {"pattern", "max_chars"},
    "content": {"suffix", "forbid", "max_chars"},
}
_PARAM_COMMON = {"type", "description", "required", "flag"}
RESERVED = {"python", "tree", "mirror", "out", "options"}
_PLACE = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_MAX_GUIDE = 40_000


@dataclass
class Skill:
    name: str
    description: str
    guide: Path | None
    roles: tuple[str, ...]
    tools: list[dict[str, Any]] = field(default_factory=list)


def _need(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _strings(value: Any, where: str) -> list[str]:
    good = isinstance(value, list) and all(isinstance(v, str) and v and "\0" not in v for v in value)
    _need(good and bool(value), f"{where} は空でない文字列の配列にしてください")
    return list(value)


def _param(raw: Any, where: str) -> dict[str, Any]:
    known = isinstance(raw, dict) and raw.get("type") in _PARAM_KEYS
    _need(known, f"{where}.type は {', '.join(_PARAM_KEYS)}")
    kind = raw["type"]
    unknown = sorted(set(raw) - _PARAM_COMMON - _PARAM_KEYS[kind])
    _need(not unknown, f"{where} に使えない項目があります: {', '.join(unknown)}")
    out = {"description": "", "required": False, **raw}
    _need(isinstance(out["description"], str), f"{where}.description は文字列")
    _need(isinstance(out["required"], bool), f"{where}.required は真偽値")
    flag = out.get("flag", "-")
    _need(isinstance(flag, str) and flag.startswith("-"), f"{where}.flag は - で始まる文字列")
    if kind == "path":
        out.setdefault("kind", "file")
        _need(out["kind"] in ("file", "dir", "any"), f"{where}.kind は file, dir, any のどれか")
        if "suffixes" in out:
            out["suffixes"] = [s.lower() for s in _strings(out["suffixes"], f"{where}.suffixes")]
    elif kind == "enum":
        _strings(out.get("choices"), f"{where}.choices")
    elif kind == "integer":
        whole = all(type(out.get(k)) is int for k in ("min", "max"))
        _need(whole, f"{where} には整数の min と max が要ります")
    elif kind == "boolean":
        _need("flag" in out, f"{where} には flag が要ります")
    else:
        out.setdefault("max_chars", 200 if kind == "string" else 100_000)
        _need(type(out["max_chars"]) is int and out["max_chars"] > 0, f"{where}.max_chars は正の整数")
        for key in ("pattern", "forbid"):
            if key in out:
                re.compile(out[key])
        if kind == "string":
            _need("pattern" in out, f"{where} には pattern（全体に一致する正規表現）が要ります")
        else:
            suffix = re.fullmatch(r"\.[a-z0-9]{1,8}", str(out.get("suffix")))
            _need(bool(suffix), f"{where}.suffix は .mmd など")
    return out


def _argv(raw: Any, params: dict[str, Any], where: str) -> list[str]:
    argv = _strings(raw, where)
    for item in argv:
        for name in _PLACE.findall(item):
            _need(name in RESERVED or name in params, f"{where} の {{{name}}} は params にありません")
            whole = item == f"{{{name}}}"
            _need(whole or name in ("out", "mirror", "tree"), f"{where} の {{{name}}} は単独で書いてください")
    first = argv[0]
    _need(first == "{python}" or not _PLACE.search(first), f"{where} の先頭は実行ファイルにしてください")
    _need(Path(first).suffix.lower() not in (".cmd", ".bat"), f"{where} にバッチファイルは使えません")
    return argv


def _tool(raw: Any, where: str) -> dict[str, Any]:
    _need(isinstance(raw, dict), f"{where} はオブジェクトにしてください")
    unknown = sorted(set(raw) - _TOOL_KEYS)
    _need(not unknown, f"{where} に使えない項目があります: {', '.join(unknown)}")
    name = raw.get("name")
    _need(isinstance(name, str) and bool(_NAME.fullmatch(name)), f"{where}.name は英小文字・数字・_")
    text = raw.get("description")
    _need(isinstance(text, str) and bool(text), f"{where}.description が要ります")
    params = raw.get("params", {})
    _need(isinstance(params, dict), f"{where}.params はオブジェクトにしてください")
    for key in params:
        _need(bool(_NAME.fullmatch(key)) and key not in RESERVED, f"{where}.params の名前が使えません: {key}")
    checked = {key: _param(value, f"{where}.params.{key}") for key, value in params.items()}
    tool = {
        "name": name,
        "description": raw["description"],
        "params": checked,
        "argv": _argv(raw.get("argv"), checked, f"{where}.argv"),
        "timeout_sec": raw.get("timeout_sec", 120),
        "max_output_chars": raw.get("max_output_chars", 20_000),
        "ok_codes": raw.get("ok_codes", [0]),
    }
    placed = {n for item in tool["argv"] for n in _PLACE.findall(item)}
    for key, value in checked.items():
        reachable = key in placed or ("options" in placed and "flag" in value)
        _need(reachable, f"{where}.params.{key} が argv で使われていません")
    for key, top in (("timeout_sec", 3600), ("max_output_chars", 200_000)):
        _need(type(tool[key]) is int and 1 <= tool[key] <= top, f"{where}.{key} は 1〜{top} の整数")
    codes = tool["ok_codes"]
    _need(isinstance(codes, list) and all(type(c) is int for c in codes), f"{where}.ok_codes は整数の配列")
    if "setup" in raw:
        setup = raw["setup"]
        keys = isinstance(setup, dict) and set(setup) == {"argv", "creates"}
        _need(keys, f"{where}.setup は argv と creates")
        creates = setup["creates"]
        good = isinstance(creates, str) and bool(creates) and ".." not in creates
        _need(good and not Path(creates).is_absolute(), f"{where}.setup.creates は複製の中の相対パス")
        tool["setup"] = {"argv": _argv(setup["argv"], {}, f"{where}.setup.argv"), "creates": creates}
    return tool


def _skill(raw: Any, base: Path, where: str) -> Skill:
    _need(isinstance(raw, dict), f"{where} はオブジェクトにしてください")
    unknown = sorted(set(raw) - _SKILL_KEYS)
    _need(not unknown, f"{where} に使えない項目があります: {', '.join(unknown)}")
    name = raw.get("name")
    _need(isinstance(name, str) and bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name)), f"{where}.name")
    roles = tuple(_strings(raw["roles"], f"{where}.roles")) if "roles" in raw else ROLES
    _need(set(roles) <= set(ROLES), f"{where}.roles は {', '.join(ROLES)} から選んでください")
    guide = None
    if raw.get("guide") is not None:
        guide = base / str(raw["guide"])
        _need(guide.is_file(), f"{where}.guide がありません: {guide}")
        _need(guide.stat().st_size <= _MAX_GUIDE, f"{where}.guide が長すぎます（{_MAX_GUIDE} バイトまで）")
    tools = raw.get("tools", [])
    _need(isinstance(tools, list) and bool(tools or guide), f"{where} には tools か guide が要ります")
    checked = [_tool(item, f"{where}.tools[{i}]") for i, item in enumerate(tools)]
    return Skill(name, str(raw.get("description", "")), guide, roles, checked)


def load(cfg: Config, taken: set[str] | None = None) -> list[Skill]:
    """登録されたスキル。ファイルがなければ空。taken は組み込みの道具の名前。"""
    path = cfg.skills_file
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        _need(isinstance(raw, dict) and isinstance(raw.get("skills"), list), "skills は配列にしてください")
        found = [_skill(item, path.parent, f"skills[{i}]") for i, item in enumerate(raw["skills"])]
        names = [s.name for s in found]
        _need(len(names) == len(set(names)), "同じ名前のスキルがあります")
        tools = [*(taken or ()), *(t["name"] for s in found for t in s.tools)]
        repeated = sorted({t for t in tools if tools.count(t) > 1})
        _need(not repeated, f"道具の名前が重なっています: {', '.join(repeated)}")
        return found
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        raise BridgeError(
            "bad_config", f"スキルの登録を読めません（{path}）: {exc}", "config_required"
        ) from exc


def missing(skill: Skill) -> list[str]:
    """登録に書かれた絶対パスのうち、実際にはないもの（doctor 用）。"""
    words = [w for t in skill.tools for w in (*t["argv"], *t.get("setup", {}).get("argv", []))]
    return sorted({w for w in words if "{" not in w and Path(w).is_absolute() and not Path(w).exists()})
