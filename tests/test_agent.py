"""ask（調査・編集案・続き）、batch、quota、自動利用の判定。"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import Bridge, git

SECRET = "ghp_" + "Z" * 36


def tree(bridge: Bridge, call: int = -1) -> Path:
    return Path(bridge.calls()[call]["cwd"])


def test_ask_shows_only_a_clean_copy(bridge: Bridge) -> None:
    bridge.write("src/a.py", f'KEY = "{SECRET}"\r\napi_token: abcdefghijkl\r\nx = 1\r\n')
    bridge.write(".env", "TOKEN=topsecretvalue\n")
    bridge.write(".agents/hooks.json", "{}")
    bridge.write("sub/.mcp.json", "{}")
    bridge.write("node_modules/m.js", "m")
    bridge.write("ignored.log", "log")
    bridge.write(".gitignore", "*.log\n")
    (bridge.repo / "p.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(16))
    bridge.init_git()
    code, res = bridge.ask("-f", "p.png")
    assert (code, res["status"], res["task"]) == (0, "ok", "ask"), res
    copy = tree(bridge)
    names = sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file())
    assert names == [".gitignore", "p.png", "src/a.py"]
    assert (copy / "p.png").read_bytes() == (bridge.repo / "p.png").read_bytes()
    text = (copy / "src/a.py").read_bytes()
    assert SECRET.encode() not in text and b"abcdefghijkl" not in text and text.count(b"\r\n") == 3
    prompt = bridge.calls()[0]["prompt"]
    assert str(copy / "p.png") in prompt and "全 3 件" in prompt and "\nsrc/a.py" in prompt
    assert "topsecretvalue" not in bridge.saved()
    assert any("機密の可能性 1 件" in w and "agy の設定 2 件" in w for w in res["warnings"])


def test_rules_deny_everything_outside(bridge: Bridge) -> None:
    (bridge.tmp / "mcp" / "other-server").mkdir(parents=True)  # 利用者が agy に入れたサーバーの控え
    bridge.write("a.py", "x\n")
    bridge.ask()
    copy = tree(bridge)
    settings = bridge.calls()[0]["settings"]
    allow, deny = settings["permissions"]["allow"], settings["permissions"]["deny"]
    guides = copy.parent / ".agents" / "skills"
    names = ("find_files", "search_text", "check_code")
    mine = [f"mcp(bridge_tools/{n})" for n in names]
    assert settings["agentMode"] == "" and allow == [f"read_file({p})" for p in (copy, guides)] + mine
    assert {"command(*)", "read_url(*)", "execute_url(*)", "write_file(*)"} <= set(deny)
    # 許可より拒否が優先されるので、専用ツールまで止める mcp(*) は入れない
    assert "mcp(*)" not in deny and "mcp(other-server/*)" in deny
    assert f"read_file({guides.parent})" not in deny and f"write_file({guides.parent})" in deny
    assert f"read_file({guides.parent / 'plugins'})" in deny
    for path in (
        copy.parent / "a",
        copy.parent / "test",
        copy.parent / "mirror",
        bridge.repo,
        bridge.tmp / "config.json",
    ):
        assert f"read_file({path})" in deny and f"write_file({path})" in deny
    denied = [d[10:-1] for d in deny if d.startswith("read_file(")]
    links = [os.path.realpath(d) for d in denied if Path(d).is_junction() or Path(d).is_symlink()]
    assert not any(copy.is_relative_to(d) for d in [*denied, *links])
    bridge.ask("--edit")
    rules = bridge.calls()[1]["settings"]["permissions"]
    assert f"write_file({tree(bridge)})" in rules["allow"] and "write_file(*)" not in rules["deny"]


def test_selected_files_and_limits(bridge: Bridge) -> None:
    for name in ("a.txt", "b.txt", "big.txt"):
        bridge.write(name, "x" * (500 if name == "big.txt" else 5))
    bridge.settings["limits"] = {"max_copy_files": 2}
    _, res = bridge.ask("-f", "big.txt")
    assert sorted(p.name for p in tree(bridge).iterdir()) == ["a.txt", "big.txt"]
    assert any("1 件を複製に入れていません" in w for w in res["warnings"])
    (bridge.tmp / "x.txt").write_text("x")
    assert bridge.ask("-f", "../x.txt")[0] == 2
    assert bridge.ask("-f", "none.txt")[0] == 2
    assert len(bridge.calls()) == 1


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("autocrlf", ["true", "false"])
def test_edit_returns_patch(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch, newline: str, autocrlf: str
) -> None:
    bridge.write("日本語.txt", f"一{newline}二{newline}")
    bridge.write("old.txt", "old\n")
    bridge.init_git()
    git(bridge.repo, "config", "core.autocrlf", autocrlf)
    monkeypatch.setenv("FAKE_AGY_MODE", "edit")
    changes = {"日本語.txt": f"一{newline}三{newline}", "new/n.txt": "new\n", "old.txt": None}
    monkeypatch.setenv("FAKE_AGY_EDIT", json.dumps(changes))
    code, res = bridge.ask("--edit")
    assert (code, res["status"]) == (0, "ok"), res
    assert res["data"]["edited_files"] == ["new/n.txt", "old.txt", "日本語.txt"]
    assert res["data"]["patch_applies"] is True, res
    assert (bridge.repo / "old.txt").exists() and not (bridge.repo / "new").exists()
    subprocess.run(["git", "-C", str(bridge.repo), "apply", res["data"]["patch_file"]], check=True)
    written = "\r\n" if autocrlf == "true" else newline  # autocrlf の git は、書き出すときに CRLF にする
    assert (bridge.repo / "日本語.txt").read_bytes().decode() == f"一{written}三{written}"
    assert (bridge.repo / "new/n.txt").exists() and not (bridge.repo / "old.txt").exists()


def test_edit_in_plain_folder_and_cp932(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    (bridge.repo / "s.txt").write_bytes("表\n旧\n".encode("cp932"))
    bridge.write("a.py", "x = 1\n")
    monkeypatch.setenv("FAKE_AGY_MODE", "edit")
    monkeypatch.setenv("FAKE_AGY_EDIT", json.dumps({"a.py": "x = 2\n"}))
    _, res = bridge.ask("--edit")
    assert res["data"]["edited_files"] == ["a.py"] and res["data"]["patch_applies"] is True
    assert (tree(bridge) / "s.txt").read_bytes() == "表\n旧\n".encode("cp932")
    monkeypatch.setenv("FAKE_AGY_MODE", "ok")
    assert any("編集しませんでした" in w for w in bridge.ask("--edit")[1]["warnings"])


def test_continue_refreshes_and_keeps_edits(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("mine.txt", "agy.txt", "both.txt", "gone.txt"):
        bridge.write(name, "1\n")
    changes = {"agy.txt": "agy\n", "both.txt": "agy\n", ".agents/hooks.json": "{}"}
    monkeypatch.setenv("FAKE_AGY_MODE", "edit")
    monkeypatch.setenv("FAKE_AGY_EDIT", json.dumps(changes))
    first = bridge.ask("--edit")[1]
    bridge.write("mine.txt", "2\n")
    bridge.write("both.txt", "claude\n")
    (bridge.repo / "gone.txt").unlink()
    monkeypatch.setenv("FAKE_AGY_MODE", "ok")
    _, second = bridge.ask("--edit", "--continue", first["job_id"])
    copy = tree(bridge)
    assert copy == tree(bridge, 0)
    args = bridge.calls()[1]["args"]
    assert args[args.index("--conversation") + 1] == "conv-1"
    assert (copy / "mine.txt").read_text() == "2\n" and not (copy / "gone.txt").exists()
    assert (copy / "agy.txt").read_text() == (copy / "both.txt").read_text() == "agy\n"
    assert not (copy / ".agents").exists()
    assert second["data"]["edited_files"] == ["agy.txt", "both.txt"]
    assert second["data"]["patch_applies"] is False  # both.txt は元も変わった
    assert any("元のファイルも変わった" in w and "both.txt" in w for w in second["warnings"])
    bridge.write("agy.txt", "agy\n")  # Claude が適用した
    bridge.write("both.txt", "agy\n")
    third = bridge.ask("--edit", "--continue", second["job_id"])[1]
    assert third["data"]["edited_files"] == []
    assert not any("残した" in w for w in third["warnings"])


def test_continue_errors(bridge: Bridge) -> None:
    bridge.write("a.py", "x\n")
    job = bridge.ask()[1]["job_id"]
    for bad in ("no-such", "../x"):
        assert bridge.ask("--continue", bad)[0] == 2
    other = bridge.tmp / "other"
    other.mkdir()
    code, res = bridge.cli("ask", "x", "-p", str(other), "--asked", "--json", "--continue", job)
    assert (code, res["error"]["code"]) == (2, "wrong_project")
    lock = bridge.var / "work" / job / "busy"
    lock.touch()
    assert bridge.ask("--continue", job)[1]["error"]["code"] == "busy"
    lock.unlink()
    assert bridge.ask("--continue", job)[0] == 0
    assert not lock.exists()


def test_old_copies_are_pruned(bridge: Bridge) -> None:
    bridge.write("a.py", "x\n")
    old = bridge.var / "work" / bridge.ask()[1]["job_id"]
    other = bridge.var / "work" / "not-a-copy"
    other.mkdir()
    past = time.time() - 4 * 86400
    os.utime(old / "session.json", (past, past))
    os.utime(other, (past, past))
    bridge.ask()
    assert not old.exists() and other.exists()


@pytest.mark.parametrize("mode", ["read", "sub_read", "read_hang"])
def test_outside_access_is_error(bridge: Bridge, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", mode)
    monkeypatch.setenv("FAKE_AGY_PATH", str(bridge.repo / "a.py"))
    code, res = bridge.ask(*(["--timeout", "3"] if mode == "read_hang" else []))
    assert (code, res["error"]["code"]) == (1, "outside_access")
    assert "a.py" in res["error"]["message"]


def test_inside_and_denied_access_is_fine(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_PATH", str(bridge.repo / "a.py"))
    monkeypatch.setenv("FAKE_AGY_MODE", "read_denied")
    assert bridge.ask()[0] == 0
    monkeypatch.setenv("FAKE_AGY_MODE", "sub_read")
    monkeypatch.setenv("FAKE_AGY_STATUS", "ERROR")
    assert bridge.ask()[0] == 0
    monkeypatch.setenv("FAKE_AGY_MODE", "read")
    for path in ("src/a.py", "file:///" + (bridge.brain / "conv-1" / "x.md").as_posix()):
        monkeypatch.setenv("FAKE_AGY_PATH", path)
        assert bridge.ask()[0] == 0, path


def test_project_change_is_error(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    target = bridge.write("a.py", "x = 1\n")
    monkeypatch.setenv("FAKE_AGY_MODE", "touch")
    monkeypatch.setenv("FAKE_AGY_TOUCH", str(target))
    assert bridge.ask()[1]["error"]["code"] == "project_modified"


def test_auto_permission(bridge: Bridge) -> None:
    bridge.write("sub/a.py", "x\n")
    plain = ("ask", "x", "--json", "-p")
    code, res = bridge.cli(*plain, str(bridge.repo))
    assert (code, res["error"]["code"]) == (4, "auto_not_allowed")
    bridge.register()
    assert bridge.cli(*plain, str(bridge.repo))[0] == 4
    assert bridge.calls() == []
    path = bridge.tmp / "register.json"
    path.write_text(json.dumps({"project": str(bridge.repo), "auto": True}), encoding="utf-8")
    assert bridge.cli("register", "--request", str(path))[1]["registered"]["auto"] is True
    assert bridge.cli(*plain, str(bridge.repo))[0] == 0
    assert bridge.cli(*plain, str(bridge.repo / "sub"))[0] == 0
    path.write_text(json.dumps({"project": str(bridge.repo), "auto": "yes"}), encoding="utf-8")
    assert bridge.cli("register", "--request", str(path))[0] == 2


def test_default_project_prompt_file_and_text(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x\n")
    monkeypatch.chdir(bridge.repo)
    file = bridge.tmp / "prompt.txt"
    file.write_text("長い依頼 hunter2 " + SECRET, encoding="utf-8")
    code, out = bridge.text("ask", "--prompt-file", str(file), "--asked")
    assert code == 0 and out.startswith("状態: ok（ask") and "--continue" in out
    prompt = bridge.calls()[0]["prompt"]
    assert "長い依頼" in prompt and SECRET not in prompt
    assert bridge.text("ask", "--asked")[0] == 2
    code, out = bridge.text("ask", "x")
    assert code == 4 and "auto_not_allowed" in out and "--asked" in out


def test_batch(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x\n")
    monkeypatch.setenv("FAKE_AGY_MODE", "image")
    items = [
        {"prompt": "調べて"},
        {"prompt": "x", "files": ["none.py"]},
        {"kind": "image", "prompt": "花", "output": "img/"},
        {"kind": "image", "prompt": "花", "output": "img2/"},
    ]
    path = bridge.tmp / "batch.json"
    path.write_text(json.dumps(items), encoding="utf-8")
    code, res = bridge.cli("batch", str(path), "-p", str(bridge.repo), "--asked", "--json")
    assert (code, res["status"]) == (0, "partial")
    assert [r["status"] for r in res["results"]] == ["ok", "error", "ok", "ok"], [
        r.get("error") for r in res["results"]
    ]
    assert (bridge.repo / "img" / "image.png").exists() and (bridge.repo / "img2" / "image.png").exists()
    assert "4 件中 1 件成功" in bridge.text("batch", str(path), "-p", str(bridge.repo), "--asked")[1]
    for bad in ([], [{"prompt": "x", "typo": 1}], [{"kind": "run", "prompt": "x"}], "x"):
        path.write_text(json.dumps(bad), encoding="utf-8")
        assert bridge.cli("batch", str(path), "--asked", "--json")[0] == 2


def test_quota(bridge: Bridge) -> None:
    code, res = bridge.cli("quota", "--json")
    assert (code, res["limits"][0]["remaining"], res["image_blocked_until"]) == (0, "94%", None)
    assert "Gemini Models / Weekly Limit Remaining: 94%" in bridge.text("quota")[1]


def test_image_quota_is_remembered(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "image_quota")
    code, res = bridge.image()
    assert (code, res["status"], res["error"]["code"]) == (1, "error", "quota")
    assert "復帰" in res["error"]["hint"]
    assert bridge.image()[1]["error"]["code"] == "quota"
    assert bridge.run("image")[1]["error"]["code"] == "quota"
    assert len(bridge.calls()) == 1
    assert "枠切れ（" in bridge.text("quota")[1]
    (bridge.var / "image_quota.json").write_text('{"until": "2020-01-01T00:00:00+09:00"}')
    monkeypatch.setenv("FAKE_AGY_MODE", "image")
    assert bridge.image()[0] == 0


def test_image_output(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "image")
    code, res = bridge.image("--photo", "--aspect", "16:9", "-o", "assets/花.jpg")
    assert (code, res["status"]) == (0, "ok"), res
    saved = bridge.repo / "assets" / "花.png"
    assert res["data"]["images"][0]["saved_to"] == str(saved) and saved.stat().st_size > 0
    assert any(".png で保存" in w for w in res["warnings"])
    prompt = bridge.calls()[0]["prompt"]
    assert "焦点距離" in prompt and "16:9" in prompt
    for bad in ("assets/花.png", "../x.png", str(bridge.tmp / "x.png"), ".git/x.png", "a.txt"):
        assert bridge.image("-o", bad)[0] == 2, bad
    assert len(bridge.calls()) == 1
    assert "焦点距離" not in (bridge.image()[1], bridge.calls()[1]["prompt"])[1]


def test_continue_uses_successful_try_and_shown_files(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge.write("ignored.log", "log\n")
    bridge.write(".gitignore", "*.log\n")
    bridge.init_git()
    monkeypatch.setenv("FAKE_AGY_MODE", "transient_once")
    monkeypatch.setenv("FAKE_AGY_MARKER", str(bridge.tmp / "marker"))
    job = bridge.ask("-f", "ignored.log")[1]["job_id"]
    for _ in range(2):  # 続きの続きでも残る
        job = bridge.ask("--continue", job)[1]["job_id"]
        args = bridge.calls()[-1]["args"]
        assert args[args.index("--conversation") + 1] == "conv-1"
        assert (tree(bridge) / "ignored.log").exists()
    (bridge.repo / "ignored.log").unlink()
    assert bridge.ask("--continue", job)[0] == 0
    assert not (tree(bridge) / "ignored.log").exists()


def test_busy_copy_is_not_pruned(bridge: Bridge) -> None:
    bridge.write("a.py", "x\n")
    base = bridge.var / "work" / bridge.ask()[1]["job_id"]
    past = time.time() - 4 * 86400
    os.utime(base / "session.json", (past, past))
    (base / "busy").touch()
    bridge.ask()
    assert base.exists()
    os.utime(base / "busy", (past, past))
    bridge.ask()
    assert not base.exists()


def test_long_answer_shows_where_the_rest_is(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "long")
    code, out = bridge.text("ask", "x", "-p", str(bridge.repo), "--asked")
    folder = Path(next(x for x in out.splitlines() if x.startswith("全文: "))[4:])
    assert code == 0 and "長い回答" * 5000 in (folder / "response.json").read_text(encoding="utf-8")
