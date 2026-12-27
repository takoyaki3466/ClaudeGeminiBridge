from __future__ import annotations

import sys
from typing import Any

import pytest
from conftest import Bridge, git

from bridge.testrun import parse_log

UNIT = {"argv": [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], "allow_targets": True}
GOOD = "def test_a():\n    assert True\n"
BAD = "def test_a():\n    assert True\n\ndef test_b():\n    assert 1 == 2\n"


def exits(code: int, text: str = "") -> dict[str, Any]:
    return {"argv": [sys.executable, "-c", f"print({text!r}); raise SystemExit({code})"]}


@pytest.mark.parametrize("code", [0, 1, 7])
def test_exit_code_is_exact(bridge: Bridge, code: int) -> None:
    bridge.register(unit=exits(code, "=== 5 passed in 0.1s ==="))
    exit_code, res = bridge.run("test", inputs={"test": "unit"})
    assert (exit_code, res["status"]) == (0, "ok")
    assert res["exit_code"] == res["data"]["test"]["exit_code"] == code
    assert res["data"]["test"]["passed"] is (code == 0)


def test_failures_and_agy_down(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.write("test_x.py", BAD)
    bridge.register(unit=UNIT)
    _, res = bridge.run("test", inputs={"test": "unit", "test_targets": ["test_x.py::test_b"]})
    run = res["data"]["test"]
    assert (run["exit_code"], run["counts"]["failed"], run["failures"]) == (1, 1, ["test_x.py::test_b"])
    monkeypatch.setenv("FAKE_AGY_MODE", "quota")
    code, res = bridge.run("test", inputs={"test": "unit"})
    assert (code, res["status"], res["exit_code"]) == (0, "partial", 1)
    assert res["data"]["analysis_error"]["code"] == "quota"


def test_analyze_false_skips_agy(bridge: Bridge) -> None:
    bridge.register(unit=exits(0))
    _, res = bridge.run("test", inputs={"test": "unit"}, options={"analyze": False})
    assert (res["status"], res["backend"], bridge.calls()) == ("ok", "local", [])


def test_only_registered(bridge: Bridge) -> None:
    code, res = bridge.run("test", inputs={"test": "unit"})
    assert (code, res["error"]["code"]) == (4, "not_registered")
    bridge.register(unit=exits(0))
    assert bridge.run("test", inputs={"test": "other"})[1]["error"]["code"] == "test_not_allowed"
    bridge.write("t.py", GOOD)
    assert bridge.run("test", inputs={"test": "unit", "test_targets": ["t.py"]})[0] == 2
    bridge.register(unit=UNIT)
    for target in ("--co", "-x", "../t.py", "missing.py"):
        code, _ = bridge.run("test", inputs={"test": "unit", "test_targets": [target]})
        assert code == 2, target


@pytest.mark.skipif(sys.platform != "win32", reason="バッチは Windows だけ")
def test_batch_injection(bridge: Bridge) -> None:
    bridge.write("run.cmd", "@echo ran %*\r\n")
    bridge.write("a&b.py", "")
    bridge.register(unit={"argv": ["./run.cmd"], "allow_targets": True})
    assert bridge.run("test", inputs={"test": "unit"})[1]["exit_code"] == 0
    assert bridge.run("test", inputs={"test": "unit", "test_targets": ["a&b.py"]})[0] == 2


def test_test_timeout(bridge: Bridge) -> None:
    bridge.register(unit={"argv": [sys.executable, "-c", "import time; time.sleep(30)"], "timeout_sec": 1})
    code, res = bridge.run("test", inputs={"test": "unit"})
    assert (code, res["status"], res["exit_code"]) == (3, "timeout", None)


@pytest.mark.parametrize("bad", [{"argv": "pytest -q"}, {"argv": []}, {"argv": ["x"], "shell": True}])
def test_register_rejects(bridge: Bridge, bad: dict[str, Any]) -> None:
    assert bridge.register(unit=bad)[0] == 2


def test_register_list_remove(bridge: Bridge) -> None:
    assert bridge.register(unit=exits(0))[1]["replaced"] is False
    assert bridge.register(unit=exits(0))[1]["replaced"] is True
    assert len(bridge.cli("register", "--list")[1]["projects"]) == 1
    assert bridge.cli("register", "--remove", str(bridge.repo))[0] == 0
    assert bridge.cli("register", "--list")[1]["projects"] == []


@pytest.mark.parametrize(
    ("before", "after", "verdict"),
    [
        (GOOD, GOOD + "\n", "no_regression"),
        (GOOD, BAD, "regressed"),
        (BAD, GOOD, "fixed"),
        (BAD, BAD + "\n", "already_failing"),
    ],
)
def test_regression(bridge: Bridge, before: str, after: str, verdict: str) -> None:
    bridge.write("test_x.py", before)
    bridge.init_git()
    bridge.write("test_x.py", after)
    index = (bridge.repo / ".git" / "index").read_bytes()
    bridge.register(unit=UNIT)
    _, res = bridge.run("regression", inputs={"test": "unit"}, options={"analyze": False})
    assert res["data"]["regression"]["verdict"] == verdict, res
    assert (bridge.repo / ".git" / "index").read_bytes() == index
    assert git(bridge.repo, "status", "--porcelain").split() == ["M", "test_x.py"]
    assert not list((bridge.var / "work").iterdir())


def test_regression_ignores_editable_install(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    """元のコードを指す検索パスがあっても、基準版は基準版のコードで動く。"""
    site = bridge.tmp / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(f"import sys; sys.path.append({str(bridge.repo / 'src')!r})")
    monkeypatch.setenv("PYTHONPATH", str(site))
    bridge.write("src/pkg_x.py", "V = 1\n")
    bridge.write("test_x.py", "from pkg_x import V\n\ndef test_v():\n    assert V == 1\n")
    bridge.init_git()
    bridge.write("src/pkg_x.py", "V = 2\n")
    bridge.register(unit=UNIT)
    _, res = bridge.run("regression", inputs={"test": "unit"}, options={"analyze": False})
    assert res["data"]["regression"]["verdict"] == "regressed", res


def test_agy_cannot_override_facts(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_DATA", '{"test": {"passed": true}, "patch": 5}')
    bridge.register(unit=exits(1))
    _, res = bridge.run("test", inputs={"test": "unit"})
    assert (res["status"], res["data"]["test"]["passed"], res["artifacts"]) == ("ok", False, [])


@pytest.mark.parametrize(
    ("text", "parser", "counts", "failures"),
    [
        (
            "FAILED t.py::a - x\n== 1 failed, 2 passed, 1 error in 0.1s ==",
            "pytest",
            (2, 1, 0, 1),
            ["t.py::a"],
        ),
        (
            "FAIL: test_a (m.T)\nRan 4 tests in 0.1s\n\nFAILED (failures=1, skipped=1)",
            "unittest",
            (2, 1, 1, 0),
            ["test_a (m.T)"],
        ),
        ("Tests:       1 failed, 3 passed, 4 total", "jest", (3, 1, 0, 0), []),
        ("--- PASS: TestA (0.0s)\n--- FAIL: TestB (0.0s)\nFAIL", "go", (1, 1, 0, 0), ["TestB"]),
        (
            "ERROR    root:a.py:3 boom\nFAILED t.py::a\n== 1 failed in 0.1s ==",
            "pytest",
            (0, 1, 0, 0),
            ["t.py::a"],
        ),
        ("hello", "none", None, []),
    ],
)
def test_parse_log(text: str, parser: str, counts: tuple[int, ...] | None, failures: list[str]) -> None:
    got = parse_log(text, "auto")
    assert got["parser"] == parser
    assert got["failures"] == failures
    keys = ("passed", "failed", "skipped", "errors")
    assert (tuple(got["counts"][k] for k in keys) if got["counts"] else None) == counts
