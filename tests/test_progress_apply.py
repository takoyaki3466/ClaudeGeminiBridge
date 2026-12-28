"""途中経過（status）・中断（cancel）・反映（apply）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import Bridge

from bridge import apply as applying
from bridge import progress
from bridge.config import load_config


def edit(bridge: Bridge, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], *args: str) -> str:
    monkeypatch.setenv("FAKE_AGY_MODE", "edit")
    monkeypatch.setenv("FAKE_AGY_EDIT", json.dumps(changes))
    code, res = bridge.ask("--edit", *args)
    assert code == 0, res
    return str(res["job_id"])


def files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_apply_writes_everything(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.txt", "1\r\n")
    bridge.write("gone.txt", "x\n")
    job = edit(bridge, monkeypatch, {"a.txt": "2\r\n", "new/日本.txt": "n\n", "gone.txt": None})
    before = files(bridge.repo)
    code, res = bridge.cli("apply", job, "--check", "--json")
    assert (code, res["applied"]) == (0, False) and files(bridge.repo) == before
    code, res = bridge.cli("apply", job, "--json")
    assert (code, res["applied"], res["files"]) == (0, True, ["a.txt", "gone.txt", "new/日本.txt"])
    assert files(bridge.repo) == {"a.txt": b"2\r\n", "new/日本.txt": b"n\n"}
    code, res = bridge.cli("apply", job, "--json")
    assert (code, res["error"]["code"]) == (2, "already_applied")


@pytest.mark.parametrize("case", ["changed", "deleted", "created"])
def test_apply_refuses_when_original_moved(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    bridge.write("a.txt", "1\n")
    bridge.write("b.txt", "1\n")
    job = edit(bridge, monkeypatch, {"a.txt": "2\n", "b.txt": "2\n", "c.txt": "2\n"})
    if case == "deleted":
        (bridge.repo / "b.txt").unlink()
    else:
        bridge.write("b.txt" if case == "changed" else "c.txt", "mine\n")
    before = files(bridge.repo)
    code, res = bridge.cli("apply", job, "--json")
    assert (code, res["error"]["code"]) == (1, "apply_refused") and files(bridge.repo) == before


def test_apply_refuses_masked_and_dangerous_files(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "token = 'ghp_" + "Z" * 36 + "'\nx = 1\n")
    changes = {
        "a.py": "x = 2\n",
        ".env": "A=1\n",
        ".git/hooks/post-commit": "x",
        ".claude/settings.json": "{}",
    }
    job = edit(bridge, monkeypatch, changes)
    before = files(bridge.repo)
    _, res = bridge.cli("apply", job, "--json")
    message = res["error"]["message"]
    assert res["error"]["code"] == "apply_refused" and files(bridge.repo) == before
    assert all(name in message for name in ("a.py（機密", ".env（", "post-commit（", "settings.json（"))


def test_apply_refuses_links_and_tampering(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.txt", "1\n")
    job = edit(bridge, monkeypatch, {"sub/new.txt": "2\n"})
    outside = bridge.tmp / "outside"
    outside.mkdir()
    link = bridge.repo / "sub"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True)
    else:
        link.symlink_to(outside)
    assert bridge.cli("apply", job, "--json")[1]["error"]["code"] == "path_denied"
    assert not list(outside.iterdir())
    link.rmdir() if os.name == "nt" else link.unlink()
    (bridge.var / "artifacts" / job / "new" / "0000").write_text("other")
    assert bridge.cli("apply", job, "--json")[1]["error"]["code"] == "bad_proposal"
    for bad in ("none", "../x"):
        assert bridge.cli("apply", bad, "--json")[0] == 2


def test_apply_rolls_back(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.txt", "1\n")
    bridge.write("z.txt", "1\n")
    job = edit(bridge, monkeypatch, {"a.txt": "2\n", "m/new.txt": "2\n", "z.txt": "2\n"})
    before = files(bridge.repo)
    real = Path.write_bytes

    def broken(self: Path, data: Any) -> int:
        if self.name == "z.txt" and data == b"2\n":
            raise OSError("disk")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", broken)
    _, res = bridge.cli("apply", job, "--json")
    assert res["error"]["code"] == "apply_failed" and "すべて元に戻しました" in res["error"]["message"]
    assert files(bridge.repo) == before and not (bridge.repo / "m").exists()


def test_apply_after_continue(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.txt", "1\n")
    bridge.write("b.txt", "1\n")
    first = edit(bridge, monkeypatch, {"a.txt": "2\n"})
    second = edit(bridge, monkeypatch, {"b.txt": "2\n"}, "--continue", first)
    assert bridge.cli("apply", second, "--json")[1]["files"] == ["a.txt", "b.txt"]
    third = edit(bridge, monkeypatch, {"a.txt": "3\n"}, "--continue", second)
    assert bridge.cli("apply", third, "--json")[1]["files"] == ["a.txt"]
    assert (bridge.repo / "a.txt").read_text() == "3\n"
    text = bridge.text("apply", third)[1]
    assert "すでに反映されています" in text


def test_status_lists_finished_jobs(bridge: Bridge) -> None:
    assert "まだありません" in bridge.text("status")[1]
    bridge.write("a.txt", "1\n")
    job = bridge.ask()[1]["job_id"]
    view = bridge.cli("status", job, "--json")[1]["jobs"][0]
    assert (view["state"], view["status"], view["task"]) == ("finished", "ok", "ask")
    assert job in bridge.text("status")[1]
    assert bridge.cli("status", "none", "--json")[0] == 2
    assert bridge.cli("cancel", job, "--json")[1]["jobs"][0]["state"] == "finished"


def test_interrupted_job(bridge: Bridge) -> None:
    bridge.write("a.txt", "1\n")
    job = bridge.ask()[1]["job_id"]
    path = bridge.var / "jobs" / job / "progress.json"
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    orphan = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=os.name != "nt"
    )
    data = json.loads(path.read_text("utf-8")) | {"state": "running", "status": None}
    data["process"] = {"pid": dead.pid, "identity": "1"}
    data["agy"] = {"pid": orphan.pid, "identity": "not this one"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert "窓口が途中で止まった" in bridge.text("status", job)[1]
    bridge.cli("cancel", job, "--json")
    assert orphan.poll() is None  # 番号が使い回された別のプロセスは止めない
    data["agy"]["identity"] = progress.identity(orphan.pid)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert bridge.cli("cancel", job, "--json")[1]["jobs"][0]["killed_agy"] is True
    assert orphan.wait(10) != 0


def test_cancel_stops_children(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.txt", "1\n")
    pid_file = bridge.tmp / "pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PID", str(pid_file))
    seen: list[dict[str, Any]] = []

    def stop() -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text()):
            time.sleep(0.1)
        cfg = load_config(bridge.tmp / "config.json")
        view = progress.status(cfg, None)[0]
        seen.append(view)
        seen.append(progress.cancel(cfg, view["job_id"]))

    thread = threading.Thread(target=stop)
    thread.start()
    started = time.monotonic()
    code, res = bridge.ask()
    thread.join()
    assert (code, res["error"]["code"]) == (1, "cancelled") and time.monotonic() - started < 40
    assert seen[0]["state"] == "running" and seen[1]["state"] == "finished"
    time.sleep(0.3)
    assert progress.identity(int(pid_file.read_text())) is None


def test_describe_and_bad_lines(tmp_path: Path) -> None:
    watch = progress.Progress(tmp_path, "j", "ask", "p")
    for line in (b"x", b"[]", b'{"step_update": 1}', b'{"step_update": {"state": "DONE"}}'):
        watch.line(line)
    info = {"parameters": {"ToolName": "search_text", "Arguments": {"pattern": "token: abcdefghijkl"}}}
    step = {"state": "RUNNING", "step_type": "tool", "tool_name": "call_mcp_tool", "tool_info": info}
    watch.line(json.dumps({"step_update": step}).encode())
    assert watch.data["current"].startswith("search_text: ") and "abcdefghijkl" not in watch.data["current"]
    assert applying._refused("a/../b") and applying._refused("C:/x") and not applying._refused("a/b.txt")
