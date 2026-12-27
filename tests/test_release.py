"""公開版を作るスクリプトのテスト。"""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from conftest import ROOT

sys.path.insert(0, str(ROOT / "tools"))

import make_release as release  # noqa: E402

import install  # noqa: E402

WORD = "ta" + "rou"  # このファイル自身も検査されるので、そのままの形では書かない


@pytest.fixture(autouse=True)
def words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release, "private_words", lambda: {WORD})


def git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(folder), *args], check=True, capture_output=True, text=True
    ).stdout


def test_release_has_only_public_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "private@example.com")
    assert release.main(["--out", str(tmp_path)]) == 0
    folder = tmp_path / release.NAME
    tracked = set(git(folder, "ls-files").split())
    assert not {"AGENTS.md", "CLAUDE.md", "PROGRESS.md", "claude_code_gemini_cli.md"} & tracked
    assert not [n for n in tracked if n.startswith(("var/", "docs/SPEC", ".architect/"))]
    assert git(folder, "log", "--format=%an <%ae> %cn <%ce>").split("\n")[0] == (
        f"{release.AUTHOR} <{release.AUTHOR_EMAIL}> {release.AUTHOR} <{release.AUTHOR_EMAIL}>"
    )
    with zipfile.ZipFile(tmp_path / f"{release.NAME}-{install.VERSION}.zip") as archive:
        assert {n.removeprefix(f"{release.NAME}/") for n in archive.namelist()} == tracked
        assert b"\r" not in archive.read(f"{release.NAME}/install.py")


def test_second_release_adds_to_the_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / release.NAME
    assert release.main(["--out", str(tmp_path)]) == 0
    first = release.collect()
    assert release.main(["--out", str(tmp_path)]) == 0
    assert git(folder, "rev-list", "--count", "HEAD").strip() == "1"
    changed = {k: v for k, v in first.items() if k != "SECURITY.md"}
    monkeypatch.setattr(release, "collect", lambda: changed)
    assert release.main(["--out", str(tmp_path)]) == 0
    assert git(folder, "rev-list", "--count", "HEAD").strip() == "2"
    assert not (folder / "SECURITY.md").exists()
    (folder / "README.md").write_text("edited", encoding="utf-8")
    assert release.main(["--out", str(tmp_path)]) == 1
    assert (folder / "README.md").read_text(encoding="utf-8") == "edited"


@pytest.mark.parametrize(
    "text",
    [
        "mail someone" + "@" + "mail.test",
        "C:" + "/Users/" + "hanako/x",
        "C:" + "\\\\Users\\\\" + "hanako",
        f"by {WORD.title()}.",
        "/home" + "/hanako/.claude",
    ],
)
def test_private_text_stops_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    files = {**release.collect(), "README.md": text.encode()}
    monkeypatch.setattr(release, "collect", lambda: files)
    assert release.main(["--out", str(tmp_path)]) == 1
    assert list(tmp_path.iterdir()) == []


def test_private_message_stops_everything(tmp_path: Path) -> None:
    assert release.main(["--out", str(tmp_path), "--message", f"fix by {WORD}"]) == 1
    assert list(tmp_path.iterdir()) == []


def test_public_text_is_allowed(capsys: Any) -> None:
    text = f"a@example.com {release.AUTHOR_EMAIL} {release.AUTHOR} $HOME/.claude C:/Users/you/x"
    assert release.inspect({"a.md": text.encode()}, {WORD}) == []
