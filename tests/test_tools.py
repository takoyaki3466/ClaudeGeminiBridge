"""専用ツール（検査・検索・テスト・スキル）と、agy から呼ぶサーバー。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import Bridge

from bridge import skills, tools, workspace
from bridge.config import Config
from bridge.schema import BridgeError, RequestError
from bridge.store import Job
from bridge.tools import Toolbox

SECRET = "ghp_" + "Z" * 36
PASS = [sys.executable, "-c", "print('1 passed in 0.1s')"]

SCRIPT = """
import json, os, sys, pathlib
args = sys.argv[1:]
if "--out" in args:
    pathlib.Path(args[args.index("--out") + 1], "made.txt").write_text("made")
if "--fail" in args:
    print("bad thing", file=sys.stderr); sys.exit(3)
if "--index" in args:
    folder = pathlib.Path(args[args.index("--index") + 1], ".idx"); folder.mkdir(exist_ok=True)
    (folder / "db").write_text("x")
source = [a for a in args if a.endswith(".mmd")]
body = pathlib.Path(source[0]).read_text() if source else ""
print(json.dumps({"args": args, "cwd": os.getcwd(), "body": body, "env": sorted(os.environ)}))
"""


class Env:
    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "repo"
        self.repo.mkdir()
        self.cfg = Config(
            var=tmp / "var",
            projects_file=tmp / "projects.json",
            skills_file=tmp / "skills.json",
            brain=tmp / "home" / "brain",
        )
        self.script = tmp / "tool.py"
        self.script.write_text(SCRIPT, encoding="utf-8")

    def skills(self, *items: dict[str, Any], **extra: Any) -> None:
        data = {"skills": [{"name": "demo", "tools": list(items), **extra}]}
        self.cfg.skills_file.write_text(json.dumps(data), encoding="utf-8")

    def tool(self, argv: list[str], **extra: Any) -> dict[str, Any]:
        return {
            "name": "demo",
            "description": "d",
            "argv": ["{python}", str(self.script), *argv],
            **extra,
        }

    def box(self, role: str = "general", left: float = 60) -> Toolbox:
        job = Job(self.cfg, None)
        space = workspace.prepare(self.cfg, self.repo, self._base(job), [])
        found, chosen, tests = tools.catalog(self.cfg, self.repo, role)
        tools.install(self.cfg, job, space, self.repo, found, chosen, tests, time.time() + left)
        return Toolbox(json.loads((job.dir / "toolserver.json").read_text(encoding="utf-8")))

    def _base(self, job: Job) -> Path:
        base = self.cfg.var / "work" / job.id
        base.mkdir(parents=True)
        return base


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def put(folder: Path, name: str, text: str) -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_find_and_search(env: Env) -> None:
    put(env.repo, "src/a.py", f"x = 1\nKEY = '{SECRET}'\n")
    put(env.repo, "src/日本.txt", "りんご\n")
    put(env.repo, "b.PY", "X = 2\n")
    box = env.box()
    assert box.call("find_files", {"pattern": "*.py"}) == ("b.PY\nsrc/a.py", True)
    assert box.call("find_files", {"pattern": "src/*.py"})[0] == "src/a.py"
    assert box.call("search_text", {"pattern": "^x"})[0] == "src/a.py:1: x = 1"
    text = box.call("search_text", {"pattern": "^x", "ignore_case": True, "glob": "*.py"})[0]
    assert text.splitlines() == ["b.PY:1: X = 2", "src/a.py:1: x = 1"]
    assert "日本.txt:1: りんご" in box.call("search_text", {"pattern": "んご", "folder": "src"})[0]
    assert SECRET not in box.call("search_text", {"pattern": "KEY"})[0]
    assert box.call("search_text", {"pattern": "("})[1] is False
    assert box.call("find_files", {"pattern": "none"}) == ("見つかりませんでした", True)


def test_endless_pattern_is_stopped(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    put(env.repo, "a.txt", "a" * 60 + "b\n")
    monkeypatch.setattr(tools, "_SEARCH_SEC", 2)
    text, ok = env.box().call("search_text", {"pattern": "(a+)+$"})
    assert not ok and "timeout" in text


@pytest.mark.parametrize(
    "bad",
    [
        "../a",
        "..",
        "C:\\Windows",
        "\\\\host\\share",
        "//host/share",
        "-x",
        "a.txt:s",
        "/etc",
        "NUL",
        "b/../../a",
    ],
)
def test_paths_stay_inside(env: Env, bad: str) -> None:
    put(env.repo, "a.txt", "x\n")
    text, ok = env.box().call("search_text", {"pattern": "x", "folder": bad})
    assert not ok and "エラー" in text and "a.txt:1" not in text


def test_links_are_not_followed(env: Env, tmp_path: Path) -> None:
    put(env.repo, "a.txt", "x\n")
    put(tmp_path, "outside/s.txt", "x secret\n")
    box = env.box()
    link = box.tree / "link"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "outside")], check=True)
    else:
        link.symlink_to(tmp_path / "outside")
    assert box.call("search_text", {"pattern": "x"})[0] == "a.txt:1: x"
    assert box.call("search_text", {"pattern": "x", "folder": "link"})[1] is False


def test_arguments_are_checked(env: Env) -> None:
    params = {
        "file": {"type": "path", "required": True, "suffixes": [".txt"]},
        "mode": {"type": "enum", "choices": ["a", "b"], "flag": "--mode"},
        "num": {"type": "integer", "min": 1, "max": 3, "flag": "--num"},
        "pages": {"type": "string", "pattern": "[0-9,-]+", "flag": "--pages"},
        "big": {"type": "boolean", "flag": "--big"},
    }
    env.skills(env.tool(["{file}", "{options}"], params=params))
    put(env.repo, "a.txt", "x")
    put(env.repo, "b.md", "x")
    box = env.box()
    good = {"file": "a.txt", "mode": "b", "num": 2, "pages": "1-3", "big": True}
    text, ok = box.call("demo", good)
    assert ok, text
    expected = [str(box.tree / "a.txt"), "--mode", "b", "--num", "2", "--pages", "1-3", "--big"]
    assert json.loads(text)["args"] == expected
    assert json.loads(box.call("demo", {"file": "a.txt", "big": False})[0])["args"] == expected[:1]
    for bad in (
        {}, {"file": "b.md"}, {"file": "."}, {**good, "mode": "c"}, {**good, "num": 9}, {**good, "num": True},
        {**good, "num": "2"}, {**good, "pages": "--out"}, {**good, "pages": "1;x"}, {**good, "extra": 1},
        {**good, "big": "yes"}, {**good, "file": "--big"}, {**good, "file": 3}, [], "x",
    ):  # fmt: skip
        assert box.call("demo", bad)[1] is False, bad
    assert box.call("nothing", {})[1] is False
    rows = [json.loads(r) for r in (box.job.dir / "tools.jsonl").read_text("utf-8").splitlines()]
    assert len(rows) == 18 and rows[0]["args"] == good and rows[0]["ok"] is True


def test_skill_output_content_and_env(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_API_KEY", "topsecretvalue")
    params = {
        "source": {
            "type": "content",
            "suffix": ".mmd",
            "forbid": "https?:",
            "required": True,
            "max_chars": 50,
        }
    }
    env.skills(env.tool(["{source}", "--out", "{out}"], params=params))
    box = env.box()
    text, ok = box.call("demo", {"source": "graph"})
    made = box.tree / "_out" / "demo-1" / "made.txt"
    assert ok and made.read_text() == "made" and str(made) in text
    result = json.loads(text.splitlines()[0])
    assert result["body"] == "graph" and "MY_API_KEY" not in result["env"]
    assert not list((box.base / "tmp").iterdir())
    assert box.call("demo", {"source": "see http://x"})[1] is False
    assert box.call("demo", {"source": "x" * 51})[1] is False
    space = workspace.Workspace(box.base)
    assert workspace.edited(space) == []  # 成果物は差分に入らない
    saved, _ = tools.collect(box.job, space, 0)
    assert [Path(p).name for p in saved] == ["made.txt"] and Path(saved[0]).is_relative_to(env.cfg.var)


def test_failure_and_mask(env: Env) -> None:
    env.skills(env.tool(["--fail", SECRET, "--out", "{out}"]))
    box = env.box()
    text, ok = box.call("demo", {})
    assert not ok and "bad thing" in text and "終了コード 3" in text
    env.skills(env.tool(["--fail", SECRET], ok_codes=[0, 3]))
    assert env.box().call("demo", {})[1] is True
    env.skills(env.tool([SECRET]))
    box = env.box()
    assert SECRET not in box.call("demo", {})[0]
    assert SECRET not in (box.job.dir / "tool-001.txt").read_text("utf-8")


def test_mirror_keeps_the_copy_clean(env: Env) -> None:
    setup = {"argv": ["{python}", str(env.script), "--index", "{mirror}"], "creates": ".idx/db"}
    env.skills(env.tool(["{mirror}"], setup=setup))
    put(env.repo, "a.txt", "x")
    put(env.repo, "sub/b.txt", "x")
    box = env.box()
    assert box.call("demo", {})[1]
    mirror = box.base / "mirror"
    assert (mirror / ".idx/db").is_file() and (mirror / "sub/b.txt").is_file()
    assert not (box.tree / ".idx").exists()
    (box.tree / "a.txt").write_text("changed")
    (box.tree / "sub/b.txt").unlink()
    assert box.call("demo", {})[1]
    assert (mirror / "a.txt").read_text() == "changed" and not (mirror / "sub/b.txt").exists()


def register(env: Env, **tests: Any) -> None:
    full = {k: {"argv": v, "cwd": ".", "parser": "auto", "allow_targets": True} for k, v in tests.items()}
    entry = {"path": str(env.repo), "name": "r", "tests": full}
    data = {"projects": {env.repo.as_posix().casefold(): entry}}
    env.cfg.projects_file.write_text(json.dumps(data), encoding="utf-8")


def test_run_tests_only_when_allowed(env: Env) -> None:
    probe = "import pathlib, sys; pathlib.Path('left.txt').write_text('x'); print(sys.argv[1:]); sys.exit(1)"
    register(env, unit=PASS, probe=[sys.executable, "-c", probe])
    put(env.repo, "t.py", "x = 1\n")
    assert "run_tests" not in env.box().tools
    env.cfg.agent_tests = True
    for role, there in (("general", 1), ("checker", 1), ("fixer", 1), ("explorer", 0), ("researcher", 0)):
        assert ("run_tests" in env.box(role).tools) is bool(there), role
    box = env.box()
    text, ok = box.call("run_tests", {"test": "unit"})
    assert ok and text.startswith("成功") and "'passed': 1" in text
    text, ok = box.call("run_tests", {"test": "probe", "target": "t.py"})
    assert not ok and "失敗（終了コード 1" in text and "['t.py']" in text
    assert not list(box.tree.rglob("left.txt")) and not list(env.repo.rglob("left.txt"))
    assert not list((box.base / "test").iterdir())
    for bad in ({"test": "other"}, {"test": "unit", "target": "-x"}, {"test": "unit", "target": "../x"}):
        assert box.call("run_tests", bad)[1] is False


def test_time_left_and_stop(env: Env) -> None:
    register(env, slow=[sys.executable, "-c", "import time; time.sleep(60)"])
    env.cfg.agent_tests = True
    assert "時間切れが近い" in env.box(left=3).call("run_tests", {"test": "slow"})[0]
    started = time.monotonic()
    box = env.box()
    text, ok = box.call("run_tests", {"test": "slow"}, lambda: time.monotonic() - started > 1)
    assert not ok and time.monotonic() - started < 20, text


def test_check_code_ignores_settings_in_the_copy(env: Env, tmp_path: Path) -> None:
    pytest.importorskip("ruff")
    put(tmp_path, "outside.toml", "region = plainoutsidevalue\n")
    put(env.repo, "a.py", "import os\n")
    box = env.box()
    put(box.tree, "ruff.toml", f"extend = '{tmp_path / 'outside.toml'}'\n")
    assert "plainoutsidevalue" not in box.call("check_code", {})[0]
    env.cfg.agent_tests = True
    box = env.box()
    put(box.tree, "ruff.toml", "fix = true\n")
    text, ok = box.call("check_code", {})
    assert not ok and "F401" in text and (box.tree / "a.py").read_text() == "import os\n"


def test_fixed_words_are_not_parameters(env: Env) -> None:
    params = {"in": {"type": "string", "pattern": ".*"}}
    env.skills(env.tool(["lint", "{in}"], params=params))
    assert json.loads(env.box().call("demo", {"in": "v"})[0])["args"] == ["lint", "v"]


def test_check_code(env: Env) -> None:
    put(env.repo, "good.py", "x = 1\n")
    put(env.repo, "ruff.py", "raise SystemExit('planted')\n")  # 同じ名前のモジュールは読ませない
    box = env.box()
    text, ok = box.call("check_code", {})
    assert ok and "planted" not in text and "mypy" not in text, text
    put(box.tree, "bad.py", "def f(:\n")
    put(box.tree, "bad.json", "{,}")
    put(box.tree, "tsconfig.json", "{ /* c */ }")
    text, ok = box.call("check_code", {})
    assert not ok and "bad.py:1" in text and "bad.json" in text and "tsconfig" not in text
    assert box.call("check_code", {"path": "good.py"})[1] is True


@pytest.mark.parametrize(
    "change",
    [
        {"argv": "x"}, {"argv": ["{nothing}"]}, {"argv": ["a.bat"]}, {"argv": ["{python}", "x{file}"]},
        {"name": "find_files"}, {"name": "A b"}, {"extra": 1}, {"timeout_sec": 0}, {"description": ""},
        {"params": {"file": {"type": "path"}}}, {"params": {"out": {"type": "path"}}},
        {"params": {"n": {"type": "integer", "flag": "--n"}}}, {"params": {"n": {"type": "text"}}},
        {"params": {"n": {"type": "string", "flag": "--n"}}}, {"setup": {"argv": ["x"], "creates": "../x"}},
    ],
)  # fmt: skip
def test_bad_registration_is_refused(env: Env, change: dict[str, Any]) -> None:
    env.skills({**env.tool(["{options}"]), **change})
    with pytest.raises(BridgeError) as caught:
        tools.catalog(env.cfg, env.repo, "general")
    assert caught.value.status == "config_required"


def test_roles_and_missing_files(env: Env, tmp_path: Path) -> None:
    put(tmp_path, "g.md", "手順")
    gone = str(tmp_path / "gone.py")
    env.skills({**env.tool([]), "argv": ["{python}", gone]}, roles=["explorer"], guide="g.md")
    assert "demo" in env.box("explorer").tools and "demo" not in env.box("general").tools
    assert skills.missing(skills.load(env.cfg)[0]) == [gone]


def test_example_registration_is_valid(env: Env) -> None:
    env.cfg.skills_file = Path(__file__).parent.parent / "config" / "skills.example.json"
    assert skills.load(env.cfg)


# --- 窓口から通しで（偽の agy が、設定されたサーバーを起動して呼ぶ）---


def ask_tools(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch, calls: list[Any], *args: str
) -> tuple[dict[str, Any], list[Any]]:
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_CALLS", json.dumps(calls))
    code, res = bridge.ask(*args)
    assert code == 0, res
    return res, json.loads(res["data"]["answer"])


def test_server_end_to_end(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x = 1\n")
    script = bridge.tmp / "tool.py"
    script.write_text(SCRIPT, encoding="utf-8")
    argv = ["{python}", str(script), "--out", "{out}"]
    tool = {"name": "demo", "description": "作る", "argv": argv}
    (bridge.tmp / "g.md").write_text("手順の本文", encoding="utf-8")
    skill = {"name": "demo", "description": "見本", "guide": "g.md", "tools": [tool]}
    (bridge.tmp / "skills.json").write_text(json.dumps({"skills": [skill]}), encoding="utf-8")
    calls = [["search_text", {"pattern": "x"}], ["demo", {}], ["nothing", {}], ["find_files", {"pattern": 1}]]
    res, replies = ask_tools(bridge, monkeypatch, calls)
    assert replies[0]["error"]["code"] == -32601
    assert replies[1]["result"]["protocolVersion"] == "2025-11-25"
    listed = [t["name"] for t in replies[2]["result"]["tools"]]
    assert listed == ["find_files", "search_text", "check_code", "demo"]
    assert replies[3]["result"] == {"content": [{"type": "text", "text": "a.py:1: x = 1"}], "isError": False}
    assert [r["result"]["isError"] for r in replies[3:]] == [False, False, True, True]
    assert [Path(p).name for p in res["data"]["outputs"]] == ["made.txt"]
    call = bridge.calls()[0]
    guide = Path(call["cwd"]).parent / ".agents" / "skills" / "demo" / "SKILL.md"
    assert guide.read_text(encoding="utf-8") == "手順の本文" and str(guide) in call["prompt"]
    assert (
        "`demo`：作る" in call["prompt"]
        and "mcp(bridge_tools/demo)" in call["settings"]["permissions"]["allow"]
    )
    assert bridge.cli("status", res["job_id"], "--json")[1]["jobs"][0]["tools"]["demo"] == 1


def test_roles(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x = 1\n")
    _, first = bridge.ask("--role", "explorer")
    call = bridge.calls()[0]
    assert "調査係" in call["prompt"] and "check_code" not in call["prompt"]
    assert bridge.ask("--role", "checker", "--edit")[0] == 2
    monkeypatch.setenv("FAKE_AGY_MODE", "edit")
    monkeypatch.setenv("FAKE_AGY_EDIT", json.dumps({"a.py": "x = 2\n"}))
    _, fixed = bridge.ask("--role", "fixer")
    assert fixed["data"]["edited_files"] == ["a.py"] and "修正係" in bridge.calls()[1]["prompt"]
    bridge.ask("--continue", first["job_id"])
    assert "調査係" in bridge.calls()[2]["prompt"]  # 役割は引き継ぐ
    path = bridge.tmp / "batch.json"
    path.write_text(json.dumps([{"prompt": "x", "role": "boss"}]), encoding="utf-8")
    _, res = bridge.cli("batch", str(path), "-p", str(bridge.repo), "--asked", "--json")
    assert res["results"][0]["error"]["code"] == "bad_request"


def test_guides_are_readable_but_plugins_are_not(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("a.py", "x = 1\n")
    _, first = bridge.ask()
    agents = Path(bridge.calls()[0]["cwd"]).parent / ".agents"
    monkeypatch.setenv("FAKE_AGY_MODE", "read")
    monkeypatch.setenv("FAKE_AGY_PATH", str(agents / "skills" / "x" / "SKILL.md"))
    assert bridge.ask("--continue", first["job_id"])[1]["status"] == "ok"
    monkeypatch.setenv("FAKE_AGY_PATH", str(agents / "plugins" / "bridge" / "mcp_config.json"))
    assert bridge.ask("--continue", first["job_id"])[1]["error"]["code"] == "outside_access"


def test_local_settings(bridge: Bridge) -> None:
    assert bridge.cli("doctor")[1]["checks"]["agent_tests"] is False
    (bridge.tmp / "local.json").write_text('{"agent_tests": true}', encoding="utf-8")
    assert bridge.cli("doctor")[1]["checks"]["agent_tests"] is True
    (bridge.tmp / "local.json").write_text('{"agent_tests": "yes"}', encoding="utf-8")
    assert bridge.cli("doctor")[1]["error"]["code"] == "bad_config"


def test_reserved_folder_is_not_copied(env: Env) -> None:
    put(env.repo, "_out/x.txt", "x")
    put(env.repo, "a.txt", "x")
    base = env.cfg.var / "work" / "job"
    base.mkdir(parents=True)
    space = workspace.prepare(env.cfg, env.repo, base, [])
    assert workspace.names(space.tree) == ["a.txt"] and any("_out" in w for w in space.warnings)
    with pytest.raises(RequestError):
        workspace.prepare(env.cfg, env.repo, base, ["none.txt"])
