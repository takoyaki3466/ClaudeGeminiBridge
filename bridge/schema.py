"""リクエスト・レスポンスの型と検証。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

TASKS = ("summary", "review", "opinion", "test", "regression", "image", "delegate")
STATUS_EXIT = {"ok": 0, "partial": 0, "error": 1, "timeout": 3, "unsupported": 4, "config_required": 4}
EXIT_BAD_REQUEST = 2

_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_IMAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,49}")
_ASPECT = re.compile(r"[1-9][0-9]?:[1-9][0-9]?")
_SIZE = re.compile(r"[1-9][0-9]{1,4}x[1-9][0-9]{1,4}")
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])")


class BridgeError(Exception):
    """利用者に返すエラー。status はレスポンスの status になる。"""

    def __init__(self, code: str, message: str, status: str = "error", hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.hint = hint

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        return out


class RequestError(BridgeError):
    """リクエストの誤り（終了コード 2）。"""

    def __init__(self, message: str, code: str = "bad_request") -> None:
        super().__init__(code, message)


@dataclass
class ImageOptions:
    size: str | None = None
    aspect_ratio: str | None = None
    count: int = 1
    name: str = "image"
    references: list[str] = field(default_factory=list)
    photo: bool = False
    save_to: str | None = None


@dataclass
class Inputs:
    files: list[str] = field(default_factory=list)
    diff_base: str | None = None
    test: str | None = None
    test_targets: list[str] = field(default_factory=list)
    claude_proposal: str | None = None
    constraints: list[str] = field(default_factory=list)
    focus: list[str] = field(default_factory=list)
    output_format: str | None = None


@dataclass
class Options:
    timeout_sec: int | None = None
    allow_write: bool = False
    dry_run: bool = False
    max_output_chars: int | None = None
    model: str | None = None
    effort: str | None = None
    analyze: bool = True
    image: ImageOptions = field(default_factory=ImageOptions)


@dataclass
class Request:
    task: str
    project: str
    prompt: str
    job_id: str | None
    inputs: Inputs
    options: Options


def is_job_id(value: str) -> bool:
    return bool(_JOB_ID.fullmatch(value)) and not _RESERVED.fullmatch(value)


def _obj(raw: Any, where: str, allowed: set[str]) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RequestError(f"{where} はオブジェクトにしてください")
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise RequestError(f"{where} に未知の項目があります: {', '.join(unknown)}")
    return raw


def _text(raw: dict[str, Any], key: str, where: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise RequestError(f"{where}{key} は空でない文字列にしてください")
    return value


def _texts(raw: dict[str, Any], key: str, where: str) -> list[str]:
    value = raw.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(
        isinstance(v, str) and v.strip() and "\0" not in v for v in value
    ):
        raise RequestError(f"{where}{key} は文字列の配列にしてください")
    return list(value)


def _integer(raw: dict[str, Any], key: str, where: str, low: int, high: int) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RequestError(f"{where}{key} は {low}〜{high} の整数にしてください")
    return value


def _flag(raw: dict[str, Any], key: str, where: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise RequestError(f"{where}{key} は true か false にしてください")
    return value


def _matched(value: str | None, pattern: re.Pattern[str], label: str) -> str | None:
    if value is not None and not pattern.fullmatch(value):
        raise RequestError(f"{label} の形式が正しくありません: {value}")
    return value


def _parse_image(raw: Any) -> ImageOptions:
    where = "options.image."
    data = _obj(raw, "options.image", set(ImageOptions.__dataclass_fields__))
    name = _matched(_text(data, "name", where), _IMAGE_NAME, where + "name") or "image"
    if _RESERVED.fullmatch(name):
        raise RequestError(f"{where}name に予約名は使えません: {name}")
    return ImageOptions(
        size=_matched(_text(data, "size", where), _SIZE, where + "size"),
        aspect_ratio=_matched(_text(data, "aspect_ratio", where), _ASPECT, where + "aspect_ratio"),
        count=_integer(data, "count", where, 1, 4) or 1,
        name=name,
        references=_texts(data, "references", where),
        photo=_flag(data, "photo", where, False),
        save_to=_text(data, "save_to", where),
    )


def _parse_inputs(raw: Any) -> Inputs:
    where = "inputs."
    data = _obj(raw, "inputs", set(Inputs.__dataclass_fields__))
    return Inputs(
        files=_texts(data, "files", where),
        diff_base=_text(data, "diff_base", where),
        test=_text(data, "test", where),
        test_targets=_texts(data, "test_targets", where),
        claude_proposal=_text(data, "claude_proposal", where),
        constraints=_texts(data, "constraints", where),
        focus=_texts(data, "focus", where),
        output_format=_text(data, "output_format", where),
    )


def _parse_options(raw: Any) -> Options:
    where = "options."
    data = _obj(raw, "options", set(Options.__dataclass_fields__))
    slug = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
    return Options(
        timeout_sec=_integer(data, "timeout_sec", where, 1, 3600),
        allow_write=_flag(data, "allow_write", where, False),
        dry_run=_flag(data, "dry_run", where, False),
        max_output_chars=_integer(data, "max_output_chars", where, 1000, 200000),
        model=_matched(_text(data, "model", where), slug, where + "model"),
        effort=_matched(
            _text(data, "effort", where), re.compile(r"none|low|medium|high|xhigh|max"), where + "effort"
        ),
        analyze=_flag(data, "analyze", where, True),
        image=_parse_image(data.get("image")),
    )


def parse_request(raw: Any) -> Request:
    if not isinstance(raw, dict):
        raise RequestError("リクエストは JSON オブジェクトにしてください")
    data = _obj(raw, "リクエスト", {"job_id", "task", "project", "prompt", "inputs", "options"})
    task = data.get("task")
    if task not in TASKS:
        raise RequestError(f"task は {', '.join(TASKS)} のどれかにしてください")
    project = _text(data, "project", "")
    if project is None:
        raise RequestError("project（対象リポジトリの絶対パス）が必要です")
    job_id = _text(data, "job_id", "")
    if job_id is not None and not is_job_id(job_id):
        raise RequestError("job_id は英数字で始まる64文字以内の英数字・_・- にしてください")
    inputs = _parse_inputs(data.get("inputs"))
    prompt = _text(data, "prompt", "") or ""
    if task in ("test", "regression"):
        if inputs.test is None:
            raise RequestError(f"{task} には inputs.test（登録済みのテスト名）が必要です")
    elif not prompt:
        raise RequestError(f"{task} には prompt が必要です")
    if task == "regression" and inputs.diff_base is None:
        inputs.diff_base = "HEAD"
    if task in ("summary", "review") and not inputs.files and inputs.diff_base is None:
        raise RequestError(f"{task} には inputs.files か inputs.diff_base が必要です")
    if inputs.test_targets and inputs.test is None:
        raise RequestError("inputs.test_targets は inputs.test と一緒に指定してください")
    return Request(task, project, prompt, job_id, inputs, _parse_options(data.get("options")))


def check_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """prompts/*.schema.json で使う範囲（type・required・properties・items・enum）だけを検証する。"""
    kinds: dict[str, tuple[type, ...]] = {
        "object": (dict,),
        "array": (list,),
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
    }
    kind = schema.get("type")
    if isinstance(kind, str):
        wrong_bool = isinstance(value, bool) and kind != "boolean"
        if wrong_bool or not isinstance(value, kinds[kind]):
            return [f"{path}: {kind} ではありません"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{path}: 許可されていない値です"]
    problems: list[str] = []
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}.{key}: ありません")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                problems += check_schema(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            problems += check_schema(item, schema["items"], f"{path}[{i}]")
    return problems
