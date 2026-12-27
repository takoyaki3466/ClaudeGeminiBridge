from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gemini_bridge  # noqa: E402
from bridge.security import DEPTH_ENV  # noqa: E402

FAKE = Path(__file__).with_name("fake_agy.py")


def git(repo: Path, *args: str) -> str:
    base = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
    return subprocess.run([*base, "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


class Bridge:
    def __init__(self, tmp: Path, capsysbinary: Any) -> None:
        self.tmp = tmp
        self.capture = capsysbinary
        self.repo = tmp / "repo"
        self.repo.mkdir()
        self.var = tmp / "var"
        self.brain = tmp / "brain"
        self.projects = tmp / "projects.json"
        self.record = tmp / "record.jsonl"
        self.settings: dict[str, Any] = {
            "agy_command": [sys.executable, str(FAKE)],
            "retry": {"max_retries": 2, "backoff_sec": [0.05, 0.05]},
            "var": str(self.var),
            "projects_file": str(self.projects),
            "brain": str(self.brain),
        }

    def write(self, name: str, text: str) -> Path:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def init_git(self) -> None:
        git(self.repo, "init", "-q", "-b", "main")
        self.commit()

    def commit(self) -> None:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "c")

    def cli(self, *args: str) -> tuple[int, dict[str, Any]]:
        code, out = self.text(*args)
        return code, json.loads(out)

    def text(self, *args: str) -> tuple[int, str]:
        config = self.tmp / "config.json"
        config.write_text(json.dumps(self.settings), encoding="utf-8")
        self.capture.readouterr()
        code = gemini_bridge.main(["--config", str(config), *args])
        return code, self.capture.readouterr().out.decode("utf-8")

    def ask(self, *args: str) -> tuple[int, dict[str, Any]]:
        return self.cli("ask", "調べて", "-p", str(self.repo), "--asked", "--json", *args)

    def image(self, *args: str) -> tuple[int, dict[str, Any]]:
        return self.cli("image", "赤い花", "-p", str(self.repo), "--asked", "--json", *args)

    def run(self, task: str, *flags: str, **fields: Any) -> tuple[int, dict[str, Any]]:
        request = {"task": task, "project": str(self.repo), "prompt": "お願いします", **fields}
        path = self.tmp / "request.json"
        path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        return self.cli("run", "--request", str(path), *flags)

    def register(self, **tests: Any) -> tuple[int, dict[str, Any]]:
        path = self.tmp / "register.json"
        path.write_text(json.dumps({"project": str(self.repo), "tests": tests}), encoding="utf-8")
        return self.cli("register", "--request", str(path))

    def calls(self) -> list[dict[str, Any]]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text(encoding="utf-8").splitlines()]

    def saved(self) -> str:
        """var に残ったすべての文字（機密が残っていないかの確認用）。"""
        files = [p for p in self.var.rglob("*") if p.is_file()]
        return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in files)


@pytest.fixture
def bridge(tmp_path: Path, capsysbinary: Any, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    monkeypatch.delenv(DEPTH_ENV, raising=False)
    b = Bridge(tmp_path, capsysbinary)
    monkeypatch.setenv("FAKE_AGY_MODE", "ok")
    monkeypatch.setenv("FAKE_AGY_RECORD", str(b.record))
    monkeypatch.setenv("FAKE_AGY_BRAIN", str(b.brain))
    return b
