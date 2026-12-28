"""導入スクリプトのテスト。必ず仮のホームで動かし、本物の ~/.claude には触れない。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import FAKE, ROOT

import install


class Home:
    def __init__(self, tmp: Path, capture: Any) -> None:
        self.root = tmp / "home dir"
        self.claude = self.root / ".claude"
        self.dest = self.root / ".claude-gemini-bridge"
        self.skill = self.claude / "skills/gemini/SKILL.md"
        self.memo = self.claude / "CLAUDE.md"
        self.capture = capture
        self.root.mkdir()

    def cli(self, *args: str) -> tuple[int, dict[str, Any]]:
        self.capture.readouterr()
        code = install.main(list(args))
        return code, json.loads(self.capture.readouterr().out.decode("utf-8"))

    def put(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def tree(self) -> dict[str, bytes | None]:
        """ホームの中のすべて（フォルダは None）。"""
        items = self.root.rglob("*")
        return {p.relative_to(self.root).as_posix(): p.read_bytes() if p.is_file() else None for p in items}


@pytest.fixture
def home(tmp_path: Path, capsysbinary: Any, monkeypatch: pytest.MonkeyPatch) -> Home:
    h = Home(tmp_path, capsysbinary)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(h.root))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert Path.home() == h.root
    return h


def test_check_changes_nothing(home: Home) -> None:
    _, data = home.cli("check")
    assert data["plan"]["conflicts"] == []
    assert len(data["plan"]["write"]) == 4
    assert home.tree() == {}


def test_check_reports_missing_tools(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    code, data = home.cli("check")
    assert (code, data["status"], len(data["problems"])) == (4, "needs_action", 2)
    assert data["checks"]["agy"] is None


def test_fresh_install_and_uninstall_leave_nothing(home: Home) -> None:
    code, data = home.cli("install")
    assert (code, data["status"]) == (0, "installed")
    for path in (home.skill, home.claude / "agents/gemini.md", home.memo):
        text = path.read_text(encoding="utf-8")
        assert f"{home.dest.as_posix()}/gemini_bridge.py" in text
        assert "{{" not in text
    code, data = home.cli("uninstall")
    assert (code, data["kept_modified"], data["left_in_dest"]) == (0, [], [])
    assert home.tree() == {}


def test_dry_run_changes_nothing(home: Home) -> None:
    assert home.cli("install", "--dry-run")[1]["status"] == "dry_run"
    assert home.tree() == {}
    home.cli("install")
    before = home.tree()
    assert home.cli("uninstall", "--dry-run")[1]["status"] == "dry_run"
    assert home.tree() == before


@pytest.mark.parametrize(
    "memo",
    [
        b"",
        b"# rules\n",
        b"# rules",
        b"# rules\r\n- a\r\n",
        b"\xef\xbb\xbf# rules\r\n- a",
        "# 規則\n\n\n".encode(),
    ],
)
def test_claude_md_returns_to_the_same_bytes(home: Home, memo: bytes) -> None:
    home.put(home.memo, memo)
    home.put(home.claude / "skills/other/SKILL.md", b"other")
    before = home.tree()
    home.cli("install")
    after = home.memo.read_bytes()
    assert after.startswith(memo)
    if b"\r\n" in memo:
        assert after.count(b"\n") == after.count(b"\r\n")
    home.cli("install")
    assert home.memo.read_bytes() == after
    assert home.cli("uninstall")[1]["left_in_dest"] == []
    assert home.tree() == before


def test_text_added_after_the_section_stays(home: Home) -> None:
    home.put(home.memo, b"top")
    home.cli("install")
    home.memo.write_bytes(home.memo.read_bytes() + b"later\n")
    home.cli("uninstall")
    assert home.memo.read_bytes() == b"top\nlater\n"


def test_edited_section_is_reported_and_kept(home: Home) -> None:
    home.cli("install")
    edited = home.memo.read_bytes().replace(b"Google", b"G")
    home.memo.write_bytes(edited)
    code, data = home.cli("install")
    assert (code, data["conflicts"][0]["reason"]) == (4, "section_modified")
    assert home.memo.read_bytes() == edited
    assert home.cli("uninstall")[1]["kept_modified"] == [str(home.memo)]
    assert home.memo.read_bytes() == edited


def test_edited_section_can_be_replaced(home: Home) -> None:
    home.put(home.memo, b"top\n")
    home.cli("install")
    home.memo.write_bytes(home.memo.read_bytes().replace(b"Google", b"G") + b"end\n")
    assert home.cli("install", "--replace")[0] == 0
    home.cli("uninstall")
    assert home.memo.read_bytes() == b"top\nend\n"


def test_quoted_marker_is_not_a_section(home: Home) -> None:
    memo = f"marker is `{install.BEGIN}`\nIMPORTANT\n".encode()
    home.put(home.memo, memo)
    for _ in range(2):
        assert home.cli("install")[0] == 0
        assert home.memo.read_bytes().startswith(memo)
    home.cli("uninstall")
    assert home.memo.read_bytes() == memo


def test_section_of_someone_else_comes_back(home: Home) -> None:
    home.put(home.memo, f"a\n{install.BEGIN}\nmy own\n{install.END}\nb\n".encode())
    before = home.tree()
    code, data = home.cli("install")
    assert (code, data["conflicts"][0]["reason"]) == (4, "section_exists")
    assert home.cli("install", "--replace")[0] == 0
    assert b"my own" not in home.memo.read_bytes()
    assert home.cli("install")[0] == 0
    home.cli("uninstall")
    assert home.tree() == before


@pytest.mark.parametrize("lost", [[install.BEGIN], [install.END], [install.BEGIN, install.END]])
def test_section_without_markers_is_reported(home: Home, lost: list[str]) -> None:
    home.cli("install")
    text = home.memo.read_bytes()
    for mark in lost:
        text = text.replace(mark.encode() + b"\n", b"")
    home.memo.write_bytes(text)
    if len(lost) == 1:
        assert home.cli("install", "--replace")[1]["code"] == "section_broken"
    assert home.cli("uninstall")[1]["kept_modified"] == [str(home.memo)]
    assert home.memo.read_bytes() == text


def test_newline_conversion_does_not_block_uninstall(home: Home) -> None:
    home.put(home.memo, b"top\n")
    home.cli("install")
    home.memo.write_bytes(home.memo.read_bytes().replace(b"\n", b"\r\n"))
    assert home.cli("install")[0] == 0
    assert home.cli("uninstall")[1]["kept_modified"] == []
    assert home.memo.read_bytes() == b"top\r\n"


def test_non_utf8_claude_md_stops(home: Home) -> None:
    home.put(home.memo, "規則".encode("cp932"))
    before = home.tree()
    code, data = home.cli("install", "--replace")
    assert (code, data["code"]) == (4, "not_utf8")
    assert home.tree() == before


def test_conflict_stops_then_replace_and_restore(home: Home) -> None:
    home.put(home.skill, b"mine\r\n")
    home.put(home.memo, b"# rules\n")
    before = home.tree()
    code, data = home.cli("install")
    assert (code, data["status"]) == (4, "conflict")
    assert data["conflicts"] == [{"path": str(home.skill), "reason": "exists"}]
    assert home.cli("check")[1]["plan"]["conflicts"] == data["conflicts"]
    assert home.tree() == before
    assert home.cli("install", "--replace")[0] == 0
    assert home.skill.read_bytes() != b"mine\r\n"
    assert home.cli("install")[1]["status"] == "updated"
    assert home.cli("uninstall")[1]["left_in_dest"] == []
    assert home.tree() == before


def test_files_the_user_changed_are_not_deleted(home: Home) -> None:
    home.put(home.skill, b"original")
    home.cli("install", "--replace")
    home.skill.write_bytes(b"edited")
    code, data = home.cli("install")
    assert (code, data["conflicts"][0]["reason"]) == (4, "modified")
    data = home.cli("uninstall")[1]
    assert data["kept_modified"] == [str(home.skill)]
    assert data["left_in_dest"] == ["backup/"]
    # もう一度置き換えても、最初の控えは消えない
    home.cli("install", "--replace")
    saved = {p.read_bytes() for p in (home.dest / "backup").rglob("SKILL.md")}
    assert saved == {b"original", b"edited"}


def test_update_keeps_user_data_and_drops_old_files(home: Home) -> None:
    home.cli("install")
    config, projects = home.dest / "config/config.json", home.dest / "config/projects.json"
    config.write_bytes(b'{"parallel": 1}')
    projects.write_bytes(b"{}")
    home.put(home.dest / "var/history.jsonl", b"log")
    old = home.dest / "bridge/old.py"
    old.write_bytes(b"old")
    manifest = json.loads((home.dest / install.MANIFEST).read_text(encoding="utf-8"))
    manifest["files"][str(old)] = {"sha256": install.digest(b"old"), "backup": None}
    (home.dest / install.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    (home.dest / "gemini_bridge.py").unlink()

    code, data = home.cli("install")
    assert (code, data["status"], data["keep"]) == (0, "updated", [str(config)])
    assert not old.exists()
    assert (home.dest / "gemini_bridge.py").is_file()
    assert config.read_bytes() == b'{"parallel": 1}'

    data = home.cli("uninstall")[1]
    assert data["kept_modified"] == [str(config)]
    assert data["left_in_dest"] == ["config/", "var/"]
    assert projects.read_bytes() == b"{}"
    # 残った設定があっても、もう一度導入できる
    assert home.cli("install")[0] == 0
    assert config.read_bytes() == b'{"parallel": 1}'


@pytest.mark.parametrize("command", ["install", "uninstall"])
def test_failure_rolls_everything_back(home: Home, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    home.put(home.skill, b"mine")
    home.put(home.memo, b"# rules\n")
    if command == "uninstall":
        home.cli("install", "--replace")
    before = home.tree()
    real = install.Files.write

    def broken(self: install.Files, path: Path, data: bytes) -> None:
        if path.name == "CLAUDE.md" and "backup" not in path.parts:
            raise PermissionError("locked")
        real(self, path, data)

    monkeypatch.setattr(install.Files, "write", broken)
    code, data = home.cli(command, *(["--replace"] if command == "install" else []))
    assert (code, data["code"], data["not_restored"]) == (1, "write_failed", [])
    assert home.tree() == before


def test_config_dir_and_dest_can_be_changed(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    custom, dest = home.root / "cc", home.root / "tools/bridge"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    assert home.cli("install", "--dest", str(dest))[0] == 0
    assert dest.as_posix() in (custom / "skills/gemini/SKILL.md").read_text(encoding="utf-8")
    assert not home.claude.exists()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert home.cli("install", "--dest", str(dest))[1]["code"] == "claude_dir_changed"
    assert home.cli("uninstall", "--dest", str(dest))[0] == 0
    assert home.tree() == {}


def test_bad_places_are_refused(home: Home) -> None:
    for dest in (ROOT, ROOT / "x", ROOT.parent, home.root, home.claude / "x", home.root / "a$b"):
        code, data = home.cli("install", "--dest", str(dest))
        assert (code, data["code"]) == (2, "bad_dest"), dest
    assert home.tree() == {}


def test_manifest_pointing_outside_is_refused(home: Home) -> None:
    victim = home.root / "victim.txt"
    victim.write_bytes(b"x")
    home.cli("install")
    path = home.dest / install.MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for name in (str(victim), str(home.dest / ".." / "victim.txt")):
        manifest["files"] = {name: {"sha256": install.digest(b"x"), "backup": None}}
        path.write_text(json.dumps(manifest), encoding="utf-8")
        assert home.cli("uninstall")[1]["code"] == "bad_manifest"
    assert victim.exists()


def test_uninstall_without_install(home: Home) -> None:
    assert home.cli("uninstall")[1]["code"] == "not_installed"


def test_installed_copy_works_and_removes_itself(home: Home, tmp_path: Path) -> None:
    home.cli("install")
    config = json.loads((home.dest / "config/config.json").read_text(encoding="utf-8"))
    config["agy_command"] = [sys.executable, str(FAKE)]
    fake_config = tmp_path / "config.json"
    fake_config.write_text(json.dumps(config), encoding="utf-8")

    def run(name: str, *args: str) -> dict[str, Any]:
        command = [sys.executable, str(home.dest / name), *args]
        done = subprocess.run(command, capture_output=True, cwd=tmp_path, check=True)
        return dict(json.loads(done.stdout.decode("utf-8")))

    doctor = run("gemini_bridge.py", "--config", str(fake_config), "doctor")
    assert doctor["checks"]["signed_in"] is True
    assert run("install.py", "uninstall")["left_in_dest"] == []
    assert home.tree() == {}


def test_agent_tests_setting(home: Home) -> None:
    local = home.dest / "config/local.json"
    assert home.cli("install")[1]["agent_tests"] is False and not local.exists()
    assert home.cli("install", "--agent-tests", "on")[1]["agent_tests"] is True
    assert json.loads(local.read_text("utf-8")) == {"agent_tests": True}
    code, data = home.cli("install")  # 更新では、今の設定を保つ
    assert (code, data["agent_tests"], local.exists()) == (0, True, True)
    assert home.cli("check")[1]["plan"]["agent_tests"] is True
    assert home.cli("install", "--agent-tests", "off")[1]["agent_tests"] is False
    assert json.loads(local.read_text("utf-8")) == {"agent_tests": False}
    assert home.cli("uninstall")[1]["left_in_dest"] == [] and not home.dest.exists()


def test_own_local_settings_and_skills_are_kept(home: Home) -> None:
    home.cli("install")
    local, skills = home.dest / "config/local.json", home.dest / "config/skills.json"
    home.put(local, b'{"note": 1}')
    home.put(skills, b'{"skills": []}')
    home.cli("install", "--agent-tests", "on")
    assert json.loads(local.read_text("utf-8")) == {"note": 1, "agent_tests": True}
    assert home.cli("uninstall")[1]["left_in_dest"] == ["config/"]
    assert local.is_file() and skills.is_file()
    home.put(local, b"{")
    assert home.cli("install")[1]["code"] == "bad_config"
