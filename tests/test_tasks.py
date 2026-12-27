from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any

import pytest
from conftest import ROOT, Bridge, git

from bridge.security import DEPTH_ENV

ALL_TASKS = ["summary", "review", "opinion", "test", "regression", "image", "delegate"]
FAKE_SECRET = "ghp_" + "Z" * 36


def fields(task: str) -> dict[str, Any]:
    if task in ("summary", "review"):
        return {"inputs": {"files": ["a.py"]}}
    if task in ("test", "regression"):
        return {"inputs": {"test": "unit"}}
    return {}


@pytest.mark.parametrize("task", ALL_TASKS)
def test_dry_run_all_tasks(bridge: Bridge, task: str) -> None:
    bridge.write("a.py", "x = 1\n")
    bridge.register(unit={"argv": [sys.executable, "-c", "raise SystemExit(9)"]})
    code, res = bridge.run(task, "--dry-run", **fields(task))
    assert (code, res["status"], res["backend"]) == (0, "ok", "dry-run")
    assert set(res) == {
        "job_id", "task", "status", "exit_code", "duration_sec", "backend", "summary", "data", "artifacts",
        "warnings", "error", "log_dir",
    }  # fmt: skip
    assert bridge.calls() == []


@pytest.mark.parametrize("task", ["summary", "review", "opinion", "delegate"])
def test_text_tasks(bridge: Bridge, task: str) -> None:
    bridge.write("a.py", "x = 1\n")
    code, res = bridge.run(task, **fields(task))
    assert (code, res["status"]) == (0, "ok"), res
    call = bridge.calls()[0]
    assert call["cwd_files"] == []
    assert "command(*)" in call["settings"]["permissions"]["deny"]
    assert "read_file(*)" in call["settings"]["permissions"]["deny"]
    assert "お願いします" not in " ".join(call["args"])
    assert call["env"][DEPTH_ENV] == "1"


def test_review_flags_unknown_places(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x = 1\ny = 2\n")
    base = {"severity": "high", "category": "bug", "problem": "p", "reason": "r", "fix": "f"}
    places = (("a.py", 2), ("a.py", 99), ("ghost.py", 1))
    monkeypatch.setenv(
        "FAKE_AGY_DATA", json.dumps({"findings": [{**base, "file": f, "line": n} for f, n in places]})
    )
    _, res = bridge.run("review", inputs={"files": ["a.py"]})
    assert ["warning" in f for f in res["data"]["findings"]] == [False, True, True]
    assert "    2| y = 2" in bridge.calls()[0]["prompt"]


def test_opinion_without_objection_is_partial(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    keys = ("counterexamples", "assumption_gaps", "operational_risks", "simpler_alternatives")
    monkeypatch.setenv("FAKE_AGY_DATA", json.dumps({k: [] for k in keys}))
    code, res = bridge.run("opinion")
    assert (code, res["status"]) == (0, "partial")


def test_broken_output_is_partial_and_masked(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "broken")
    code, res = bridge.run("delegate")
    assert (code, res["status"]) == (0, "partial")
    assert "普通の文章" in res["data"]["response_excerpt"]
    assert "普通の文章" in bridge.saved()
    assert "hunter2" not in bridge.saved() + json.dumps(res)


def test_json_inside_text_is_used(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "in_text")
    assert bridge.run("delegate")[1]["status"] == "ok"


def test_garbage_output(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "garbage")
    code, res = bridge.run("delegate")
    assert (code, res["status"]) == (1, "error")


def test_timeout_kills_children(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = bridge.tmp / "pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PID", str(pid_file))
    start = time.monotonic()
    code, res = bridge.run("delegate", options={"timeout_sec": 3})
    assert (code, res["status"]) == (3, "timeout")
    assert time.monotonic() - start < 15
    pid = pid_file.read_text()
    if sys.platform == "win32":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        assert pid.encode() not in listed


@pytest.mark.parametrize(
    ("mode", "status", "error", "exit_code", "calls"),
    [
        ("auth", "config_required", "auth_required", 4, 1),
        ("quota", "error", "quota", 1, 1),
        ("transient", "error", "transient", 1, 3),
    ],
)
def test_failures(
    bridge: Bridge,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    status: str,
    error: str,
    exit_code: int,
    calls: int,
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", mode)
    code, res = bridge.run("delegate")
    assert (code, res["status"], res["error"]["code"]) == (exit_code, status, error)
    assert len(bridge.calls()) == calls


def test_transient_recovers(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "transient_once")
    monkeypatch.setenv("FAKE_AGY_MARKER", str(bridge.tmp / "marker"))
    _, res = bridge.run("delegate")
    assert res["status"] == "ok"
    assert any("再試行" in w for w in res["warnings"])


def test_missing_agy(bridge: Bridge) -> None:
    bridge.settings["agy_command"] = ["no-such-agy-command"]
    code, res = bridge.run("delegate")
    assert (code, res["status"], res["error"]["code"]) == (4, "config_required", "agy_not_found")


def test_denied_tool_is_reported(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "denied")
    assert any("run_command" in w for w in bridge.run("delegate")[1]["warnings"])


def test_secrets_never_leave(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_API_KEY", "env-value-12345")
    bridge.write(".env", "TOKEN=topsecretvalue\n")
    bridge.write("a.py", f'KEY = "{FAKE_SECRET}"\n')
    bridge.init_git()
    bridge.write("a.py", f'KEY = "{FAKE_SECRET}"\nx = 2\n')
    bridge.write(".env", "TOKEN=othersecretvalue\n")
    inputs = {"files": [".env", "a.py"], "diff_base": "HEAD"}
    _, res = bridge.run("review", prompt=f"見て {FAKE_SECRET} env-value-12345", inputs=inputs)
    assert res["status"] == "ok", res
    call = bridge.calls()[0]
    everything = call["prompt"] + bridge.saved() + json.dumps(res)
    for value in (FAKE_SECRET, "topsecretvalue", "othersecretvalue", "env-value-12345"):
        assert value not in everything
    assert "SOME_API_KEY" not in call["env"]
    assert "someone@example.com" not in bridge.saved()
    assert sum(".env" in w for w in res["warnings"]) == 2


def test_only_secret_file(bridge: Bridge) -> None:
    bridge.write(".env", "A=1\n")
    code, res = bridge.run("summary", inputs={"files": [".env"]})
    assert (code, res["error"]["code"]) == (1, "nothing_to_send")
    assert bridge.calls() == []


def test_traversal_through_cli(bridge: Bridge) -> None:
    (bridge.tmp / "x.txt").write_text("x")
    code, res = bridge.run("summary", inputs={"files": ["../x.txt"]})
    assert (code, res["error"]["code"]) == (2, "path_denied")
    assert bridge.calls() == []


def test_recursion_blocked(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DEPTH_ENV, "1")
    code, res = bridge.run("delegate")
    assert (code, res["error"]["code"]) == (1, "recursion_blocked")
    assert bridge.calls() == []


def test_project_change_is_error(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    target = bridge.write("a.py", "x = 1\n")
    monkeypatch.setenv("FAKE_AGY_MODE", "touch")
    monkeypatch.setenv("FAKE_AGY_TOUCH", str(target))
    code, res = bridge.run("delegate")
    assert (code, res["error"]["code"]) == (1, "project_modified")
    assert res["data"]["changed_files"] == ["a.py"]


def test_input_and_output_limits(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.settings["limits"] = {"max_file_chars": 5000, "max_prompt_bytes": 9000}
    for name in ("a.txt", "b.txt", "c.txt"):
        bridge.write(name, "あいうえお\n" * 3000)
    monkeypatch.setenv("FAKE_AGY_DATA", json.dumps({"key_points": ["長い" * 300] * 8}))
    options = {"max_output_chars": 3000}
    _, res = bridge.run("summary", inputs={"files": ["a.txt", "b.txt", "c.txt"]}, options=options)
    assert res["status"] == "ok", res
    assert len(bridge.calls()[0]["prompt"].encode()) <= 9000
    assert any("省略" in w for w in res["warnings"]) and any("縮めました" in w for w in res["warnings"])
    assert len(json.dumps({"summary": res["summary"], "data": res["data"]}, ensure_ascii=False)) <= 3000


def test_diff_with_untracked(bridge: Bridge) -> None:
    bridge.write("日本語.py", "x = 1\n")
    bridge.init_git()
    bridge.write("日本語.py", "x = 2\n")
    bridge.write("new.py", "y = 3\n")
    _, res = bridge.run("review", inputs={"diff_base": "HEAD"})
    assert res["status"] == "ok", res
    prompt = bridge.calls()[0]["prompt"]
    assert "+x = 2" in prompt and "y = 3" in prompt
    for ref in ("--output=x", "no-such"):
        assert bridge.run("review", inputs={"diff_base": ref})[0] == 2


def test_allow_write_only_makes_patch(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x = 1\n")
    bridge.init_git()
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    monkeypatch.setenv("FAKE_AGY_DATA", json.dumps({"patch": patch}))
    _, res = bridge.run("delegate", options={"allow_write": True})
    assert res["status"] == "ok", res
    assert res["data"]["patch_applies"] is True
    assert len(res["artifacts"]) == 1
    assert (bridge.repo / "a.py").read_text() == "x = 1\n"
    assert git(bridge.repo, "status", "--porcelain") == ""


def test_patch_check_in_subfolder(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("sub/a.py", "x = 1\n")
    bridge.init_git()
    for old, applies in (("x = 1", True), ("WRONG", False)):
        patch = f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-{old}\n+x = 2\n"
        monkeypatch.setenv("FAKE_AGY_DATA", json.dumps({"patch": patch}))
        _, res = bridge.run("delegate", project=str(bridge.repo / "sub"), options={"allow_write": True})
        assert res["data"]["patch_applies"] is applies


def test_diff_skips_nested_repository(bridge: Bridge) -> None:
    bridge.write("a.py", "x = 1\n")
    bridge.init_git()
    bridge.write("a.py", "x = 2\n")
    bridge.write("nested/b.py", "y = 1\n")
    git(bridge.repo / "nested", "init", "-q")
    git(bridge.repo / "nested", "add", "-A")
    git(bridge.repo / "nested", "commit", "-q", "-m", "n")
    _, res = bridge.run("review", inputs={"diff_base": "HEAD"})
    assert res["status"] == "ok", res
    assert any("nested/" in w for w in res["warnings"])


def test_image(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "image")
    code, res = bridge.run("image", options={"image": {"name": "icon", "size": "100x100"}})
    assert (code, res["status"]) == (0, "ok"), res
    image = res["data"]["images"][0]
    assert (image["width"], image["height"], image["format"]) == (64, 32, "png")
    assert os.path.exists(res["artifacts"][0])  # noqa: PTH110
    assert any("違います" in w for w in res["warnings"])


@pytest.mark.parametrize(
    ("backend", "status"), [("agy", "unsupported"), ("none", "config_required"), ("x", "unsupported")]
)
def test_image_unavailable_makes_nothing(bridge: Bridge, backend: str, status: str) -> None:
    bridge.settings["image_backend"] = backend
    code, res = bridge.run("image")
    assert (code, res["status"], res["artifacts"]) == (4, status, [])
    assert res["error"]["hint" if backend != "x" else "message"]


def test_image_reference_and_busy(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "image_busy")
    (bridge.repo / "ref.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(16))
    code, res = bridge.run("image", options={"image": {"references": ["ref.png"]}})
    assert (code, res["error"]["code"], res["artifacts"]) == (1, "transient", [])
    call = bridge.calls()[0]
    assert call["cwd_files"] == ["reference_1.png"]
    assert "read_file(*)" in call["settings"]["permissions"]["deny"]
    bridge.write("fake.png", "text")
    assert bridge.run("image", options={"image": {"references": ["fake.png"]}})[0] == 2


def test_history_doctor_cleanup(bridge: Bridge) -> None:
    _, res = bridge.run("delegate", job_id="old-job")
    rows = [json.loads(x) for x in (bridge.var / "history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (rows[0]["job_id"], rows[0]["status"]) == ("old-job", "ok")
    assert bridge.run("delegate", job_id="old-job")[0] == 2
    code, doctor = bridge.cli("doctor")
    assert (code, doctor["checks"]["agy_version"]) == (0, "9.9.9-fake")
    assert "someone@" not in json.dumps(doctor)
    os.utime(res["log_dir"], (1, 1))
    keep = bridge.var / "jobs" / "new-job"
    keep.mkdir()
    assert bridge.cli("cleanup", "--dry-run")[1]["removed"] == ["jobs/old-job"]
    assert (bridge.var / "jobs" / "old-job").exists()
    bridge.cli("cleanup")
    assert not (bridge.var / "jobs" / "old-job").exists()
    assert keep.exists()


def test_stdout_is_one_json(bridge: Bridge) -> None:
    request = json.dumps(
        {"task": "delegate", "project": str(bridge.repo), "prompt": "依頼"}, ensure_ascii=False
    )
    cmd = [sys.executable, str(ROOT / "gemini_bridge.py"), "run", "--request", "-", "--dry-run"]
    config = bridge.tmp / "c.json"
    config.write_text(json.dumps(bridge.settings), encoding="utf-8")
    cmd[2:2] = ["--config", str(config)]
    done = subprocess.run(cmd, input=request.encode(), capture_output=True)
    assert done.returncode == 0
    assert json.loads(done.stdout.decode("utf-8"))["status"] == "ok"
    assert (
        "開始します" in done.stderr.decode("cp932" if sys.platform == "win32" else "utf-8", "replace")
        or done.stderr
    )
