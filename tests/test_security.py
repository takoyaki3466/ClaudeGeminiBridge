from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from bridge.schema import RequestError, check_schema, parse_request
from bridge.security import is_secret_path, mask, resolve_inside, resolve_project


@pytest.mark.parametrize(
    "text",
    [
        "key AKIA" + "ABCDEFGHIJKLMNOP",
        "AIza" + "a" * 35,
        "ghp_" + "b" * 36,
        "sk-ant-" + "c" * 40,
        "Authorization: Bearer " + "d" * 30,
        "https://user:" + "s3cretvalue" + "@example.com/x",
        'password = "' + "correcthorse" + '"',
        "DB_PASSWORD=" + "correcthorse",
        "+API_KEY: " + "abcdefgh1234",
        '{"client_secret": "' + "zzzzzzzzzz" + '"}',
        "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12,
    ],
)
def test_mask_hides(text: str) -> None:
    masked = mask(text, {})
    assert "[MASKED]" in masked
    for part in ("ABCDEFGHIJKLMNOP", "a" * 35, "b" * 36, "c" * 40, "d" * 30, "s3cretvalue", "correcthorse"):
        assert part not in masked


@pytest.mark.parametrize(
    "text", ["token = get_token(user)", "def f(password: str) -> None:", "max_tokens = 4096"]
)
def test_mask_keeps_code(text: str) -> None:
    assert mask(text, {}) == text


def test_mask_env_value_and_pem_lines() -> None:
    assert mask("x=plainvalue99", {"MY_TOKEN": "plainvalue99"}) == "x=[MASKED]"
    pem = "a\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\nxyz\n-----END RSA PRIVATE KEY-----\nb"
    masked = mask(pem, {})
    assert "MIIabc" not in masked
    assert masked.count("\n") == pem.count("\n")


@pytest.mark.parametrize(
    "name",
    [".env", ".env.local", "a/.ENV", "k.pem", "id_rsa", ".ssh/config", "x/credentials.json", ".git/config"],
)
def test_secret_names(name: str) -> None:
    assert is_secret_path(Path(name))


@pytest.mark.parametrize("name", ["src/env.py", "token.py", "keys.md", "credentials.py"])
def test_normal_names(name: str) -> None:
    assert not is_secret_path(Path(name))


@pytest.mark.parametrize(
    "raw",
    [
        "../x.txt",
        "a/../../x.txt",
        "..\\x.txt",
        "\\\\server\\s\\x",
        "//server/s/x",
        "\\\\?\\C:\\x",
        "a.txt:stream",
        "C:x.txt",
    ],
)
def test_traversal_rejected(tmp_path: Path, raw: str) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "x.txt").write_text("x")
    with pytest.raises(RequestError) as err:
        resolve_inside(root.resolve(), raw)
    assert err.value.code == "path_denied"


def test_absolute_and_link_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "x.txt").write_text("x")
    (root / "in.txt").write_text("in")
    assert resolve_inside(root.resolve(), str(root / "in.txt")).name == "in.txt"
    with pytest.raises(RequestError):
        resolve_inside(root.resolve(), str(outside / "x.txt"))
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(root / "link"), str(outside)], check=True, capture_output=True
        )
    else:
        (root / "link").symlink_to(outside)
    with pytest.raises(RequestError) as err:
        resolve_inside(root.resolve(), "link/x.txt")
    assert err.value.code == "path_denied"


def test_project_scope(tmp_path: Path) -> None:
    for raw in (str(Path.home()), Path(tmp_path.anchor).as_posix(), "relative", str(tmp_path / "none")):
        with pytest.raises(RequestError):
            resolve_project(raw)


@pytest.mark.parametrize(
    "change",
    [
        {"task": "unknown"},
        {"extra": 1},
        {"inputs": {"nope": 1}},
        {"options": {"timeout_sec": True}},
        {"options": {"allow_write": "yes"}},
        {"job_id": "../x"},
        {"job_id": "con"},
        {"options": {"image": {"name": "a/b"}}},
        {"options": {"model": "--dangerously-skip-permissions"}},
        {"prompt": ""},
    ],
)
def test_bad_requests(change: dict[str, Any]) -> None:
    with pytest.raises(RequestError):
        parse_request({"task": "delegate", "project": "C:/x", "prompt": "p", **change})


def test_check_schema() -> None:
    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "v": {"type": "string", "enum": ["a"]}},
        "required": ["n"],
    }
    assert check_schema({"n": 1, "v": "a"}, schema) == []
    assert check_schema({"n": True}, schema)
    assert check_schema({"v": "b"}, schema)
    assert check_schema([], schema)


def test_mask_crlf_and_long_lines() -> None:
    assert mask("api_token: abcdefghijkl\r\nx\r\n", {}) == "api_token: [MASKED]\r\nx\r\n"
    long = "あ" * 300_000 + ' my.app_secret_key = "abcdefgh1234" ' + "a1b2" * 75_000 + "-a.b" * 5_000
    start = time.monotonic()
    masked = mask(long, {})
    assert "abcdefgh1234" not in masked and len(masked) > 600_000
    assert time.monotonic() - start < 5
