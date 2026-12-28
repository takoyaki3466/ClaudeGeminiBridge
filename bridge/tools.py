"""agy に渡す専用ツール。引数を検査し、複製の中だけを対象に、登録された処理だけを動かす。"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import shutil
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import projects, skills, testrun
from .config import ROOT, Config
from .context import clip, decode
from .process import run_process
from .schema import BridgeError, RequestError
from .security import SKIP_DIRS, child_env, mask, mask_tree, resolve_inside
from .store import Job, remove_tree
from .workspace import OUT, SCRATCH, Workspace

PLUGIN, SERVER = "bridge", "tools"
SERVER_ID = f"{PLUGIN}_{SERVER}"  # agy は「プラグイン名_サーバー名」で呼ぶ（段階0で確かめた）
_ENTRY = ROOT / "bridge" / "toolserver.py"
_SEARCH_SEC = 60
_SEARCH_FILE_BYTES = 2_000_000
_CHECK_FILES = 5000
_MAX_OUTPUTS = 50
_MAX_OUTPUT_BYTES = 200_000_000
_FOLDER = {"type": "path", "kind": "dir", "description": "対象のフォルダ（省くと全体）", "required": False}

BUILTIN: dict[str, dict[str, Any]] = {
    "find_files": {
        "description": "名前でファイルを探す。* と ? が使える（例: *.py、src/*/test_*.py）",
        "params": {
            "pattern": {"type": "string", "pattern": r"[^\r\n]+", "max_chars": 200, "required": True},
            "folder": _FOLDER,
        },
    },
    "search_text": {
        "description": "正規表現（Python の re）で中身を行ごとに探し、パス:行番号: 本文 を返す",
        "params": {
            "pattern": {"type": "string", "pattern": r"[^\r\n]+", "max_chars": 500, "required": True},
            "folder": _FOLDER,
            "glob": {
                "type": "string", "pattern": r"[^\r\n]+", "max_chars": 200, "required": False,
                "description": "ファイル名の絞り込み（例: *.py）",
            },
            "ignore_case": {
                "type": "boolean", "required": False, "description": "大文字と小文字を区別しない",
            },
        },
    },
    "check_code": {
        "description": "構文と静的チェック（入っていれば ruff など）を行う。コードは変えない",
        "params": {
            "path": {
                "type": "path", "kind": "any", "required": False, "description": "対象（省くと全体）",
            },
        },
    },
}  # fmt: skip


# --- 窓口の側：道具の一覧と、agy に渡す設定 ---


def catalog(
    cfg: Config, root: Path, role: str
) -> tuple[list[dict[str, Any]], list[skills.Skill], dict[str, Any]]:
    """役割で使える道具・スキル・テスト。"""
    chosen = [s for s in skills.load(cfg, {*BUILTIN, "run_tests"}) if role in s.roles]
    names = ["find_files", "search_text"]
    tests: dict[str, Any] = {}
    if role in ("general", "checker", "fixer"):
        names.append("check_code")
        if cfg.agent_tests:
            tests = projects.load(cfg).get(projects.key(root), {}).get("tests", {})
    tools = [{"name": n, "builtin": True, "timeout_sec": 300, **BUILTIN[n]} for n in names]
    if tests:
        tools.append(_test_tool(tests))
    return tools + [t for s in chosen for t in s.tools], chosen, tests


def _test_tool(tests: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {
        "test": {"type": "enum", "choices": sorted(tests), "required": True, "description": "テストの名前"}
    }
    if targeted := sorted(n for n, t in tests.items() if t["allow_targets"]):
        params["target"] = {
            "type": "string", "pattern": r"[^\r\n]+", "max_chars": 300, "required": False,
            "description": "対象を1つに絞る（例: tests/test_a.py::test_x）。"
            f"使えるテスト: {', '.join(targeted)}",
        }  # fmt: skip
    return {
        "name": "run_tests",
        "builtin": True,
        "description": "登録済みのテストを、作業フォルダの今の内容の写しで実行する",
        "params": params,
        "timeout_sec": 3600,
    }


def json_schema(tool: dict[str, Any]) -> dict[str, Any]:
    kinds = {"integer": "integer", "boolean": "boolean"}
    props: dict[str, Any] = {}
    for name, param in tool["params"].items():
        item: dict[str, Any] = {"type": kinds.get(param["type"], "string")}
        if param.get("description"):
            item["description"] = param["description"]
        if param["type"] == "enum":
            item["enum"] = param["choices"]
        if param["type"] == "integer":
            item |= {"minimum": param["min"], "maximum": param["max"]}
        props[name] = item
    required = [n for n, p in tool["params"].items() if p.get("required")]
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def install(
    cfg: Config, job: Job, space: Workspace, root: Path, tools: list[dict[str, Any]],
    chosen: list[skills.Skill], tests: dict[str, Any], deadline: float,
) -> None:  # fmt: skip
    """複製の親に、サーバーの設定と手順書を置く（毎回作り直す。agy の全体設定は変えない）。"""
    agents = space.guides.parent
    if agents.exists():
        remove_tree(agents)
    plugin = agents / "plugins" / PLUGIN
    plugin.mkdir(parents=True)
    space.guides.mkdir()
    for name in SCRATCH:
        (space.base / name).mkdir(exist_ok=True)  # 規則を作る前に置き、agy に読ませない
    for skill in chosen:
        if skill.guide:
            target = space.guides / skill.name / "SKILL.md"
            target.parent.mkdir()
            target.write_bytes(skill.guide.read_bytes())
    spec = {
        "base": str(space.base.resolve()),
        "root": str(root),
        "var": str(cfg.var.resolve()),
        "job_id": job.id,
        "deadline": deadline,
        "pass_env": cfg.pass_env,
        "agent_tests": cfg.agent_tests,
        "tests": tests,
        "tools": tools,
    }
    path = job.dir / "toolserver.json"  # コマンドが変わらないよう、マスクせずに書く（登録内容とパスだけ）
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    server = {"command": sys.executable, "args": ["-I", str(_ENTRY), str(path.resolve())]}
    (plugin / "plugin.json").write_text(json.dumps({"name": PLUGIN}), encoding="utf-8")
    (plugin / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {SERVER: server}}, ensure_ascii=False), encoding="utf-8"
    )


def other_servers(cfg: Config) -> list[str]:
    """利用者が agy に入れている、ほかの MCP サーバー。名前を挙げて拒む。"""
    home = cfg.brain.parent
    cache = home / "mcp"
    found = {p.name for p in cache.iterdir()} if cache.is_dir() else set()
    try:
        config = home.parent / "config" / "mcp_config.json"
        found |= set(json.loads(config.read_text(encoding="utf-8-sig"))["mcpServers"])
    except (OSError, ValueError, KeyError, TypeError):
        pass  # ない、または空
    return sorted(n for n in found if n != SERVER_ID and re.fullmatch(r"[^()\r\n]+", n))


def guide(space: Workspace, tools: list[dict[str, Any]], chosen: list[skills.Skill]) -> str:
    """指示文に入れる道具の説明（引数の形のファイルは agy に読めないので、ここに書く）。"""
    lines = [
        "## 専用ツール",
        f"`call_mcp_tool` で、ServerName に `{SERVER_ID}`、ToolName に下の名前、"
        "Arguments に下の形の JSON を渡す。",
        "引数の形はここに書いたとおりなので、スキーマのファイルは開かない。",
        "パスは作業フォルダの中だけを指せる。",
    ]
    for tool in tools:
        lines.append(f"- `{tool['name']}`：{tool['description']}")
        for name, param in tool["params"].items():
            kind = {"path": "パス", "integer": "整数", "boolean": "真偽値"}.get(param["type"], "文字列")
            if param["type"] == "enum":
                kind = " / ".join(param["choices"])
            if param["type"] == "integer":
                kind += f" {param['min']}〜{param['max']}"
            need = "必須" if param.get("required") else "任意"
            note = f"。{param['description']}" if param.get("description") else ""
            lines.append(f"  - `{name}`（{need}、{kind}）{note}")
    if not any(t["name"] == "run_tests" for t in tools):
        lines.append("- テストは実行できません。確かめられなかったことを書いてください。")
    guides = [s for s in chosen if s.guide]
    if guides:
        lines += ["", "## 手順書", "当てはまる作業のときは、先に `read_file` で読んで従ってください。"]
        lines += [f"- {space.guides / s.name / 'SKILL.md'}：{s.description or s.name}" for s in guides]
    return "\n".join(lines)


def collect(job: Job, space: Workspace, since: float) -> tuple[list[str], list[str]]:
    """この依頼で作られた成果物を var/artifacts/ に写す。"""
    source = space.tree / OUT
    saved: list[str] = []
    skipped = total = 0
    for base, _, names in os.walk(source):
        for name in sorted(names):
            path = Path(base) / name
            info = path.lstat()
            if path.is_symlink() or info.st_mtime < since - 2:
                continue
            total += info.st_size
            if len(saved) >= _MAX_OUTPUTS or total > _MAX_OUTPUT_BYTES:
                skipped += 1
                continue
            target = job.artifact_dir() / "out" / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            saved.append(str(target))
    job.artifacts += saved
    return saved, [f"多すぎるため、成果物を {skipped} 件写していません: {source}"] if skipped else []


# --- サーバーの側：道具の実行 ---


class Toolbox:
    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.base = Path(spec["base"])
        self.tree = (self.base / "b").resolve(strict=True)
        self.tools: dict[str, dict[str, Any]] = {t["name"]: t for t in spec["tools"]}
        self.job = Job.reopen(Config(var=Path(spec["var"])), spec["job_id"])
        self.lock = threading.Lock()
        self.mirror_lock = threading.Lock()
        done = [int(m[1]) for p in self.job.dir.glob("tool-*") if (m := re.match(r"tool-(\d+)", p.name))]
        self.count = max(done, default=0)

    def listing(self) -> list[dict[str, Any]]:
        return [
            {"name": t["name"], "description": t["description"], "inputSchema": json_schema(t)}
            for t in self.tools.values()
        ]

    def call(self, name: str, args: Any, stopped: Callable[[], bool] = lambda: False) -> tuple[str, bool]:
        """道具を1回動かし、伏せた結果と成否を返す。呼び出しはすべて記録する。"""
        with self.lock:
            self.count += 1
            number = self.count
        started = time.monotonic()
        try:
            tool = self.tools.get(name)
            if tool is None:
                raise RequestError(f"登録されていない道具です: {name}")
            text, ok = self._run(tool, self._check(tool, args), number, stopped)
        except BridgeError as exc:
            text, ok = f"エラー [{exc.code}]: {exc.message}", False
        except Exception as exc:  # noqa: BLE001  1回の失敗でサーバーを止めない
            text, ok = f"内部エラー: {type(exc).__name__}: {exc}", False
        text = clip(mask(text), (tool or {}).get("max_output_chars", 20_000))[0]
        self._record(number, name, args, text, ok, time.monotonic() - started)
        return text, ok

    def _record(self, number: int, name: str, args: Any, text: str, ok: bool, took: float) -> None:
        self.job.save_text(f"tool-{number:03d}.txt", text)
        row = {"number": number, "tool": name, "args": args, "ok": ok, "duration_sec": round(took, 2)}
        with self.lock, (self.job.dir / "tools.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(mask_tree(row), ensure_ascii=False) + "\n")

    def _check(self, tool: dict[str, Any], args: Any) -> dict[str, Any]:
        args = {} if args is None else args
        if not isinstance(args, dict):
            raise RequestError("引数はオブジェクトにしてください")
        params = tool["params"]
        if unknown := sorted(set(args) - set(params)):
            raise RequestError(f"使えない引数です: {', '.join(unknown)}")
        for name, param in params.items():
            if param.get("required") and args.get(name) is None:
                raise RequestError(f"引数 {name} が要ります")
        return {k: self._value(k, params[k], v) for k, v in args.items() if v is not None}

    def _value(self, name: str, param: dict[str, Any], value: Any) -> Any:
        kind = param["type"]
        if kind in ("boolean", "integer"):
            if type(value) is not (bool if kind == "boolean" else int):
                raise RequestError(f"{name} は{'真偽値' if kind == 'boolean' else '整数'}にしてください")
            if kind == "integer" and not param["min"] <= value <= param["max"]:
                raise RequestError(f"{name} は {param['min']}〜{param['max']} にしてください")
            return value
        if not isinstance(value, str) or not value or "\0" in value:
            raise RequestError(f"{name} は空でない文字列にしてください")
        if kind == "content":
            if len(value) > param["max_chars"]:
                raise RequestError(f"{name} は {param['max_chars']} 文字までです")
            if "forbid" in param and (bad := re.search(param["forbid"], value)):
                raise RequestError(f"{name} に使えない書き方があります: {bad[0][:80]}")
            return value
        if value.startswith("-"):
            raise RequestError(f"{name} を - で始めることはできません: {value[:80]}")
        if kind == "path":
            return self._path(name, param, value)
        if kind == "enum" and value not in param["choices"]:
            raise RequestError(f"{name} は {', '.join(param['choices'])} のどれかにしてください")
        if kind == "string" and not (
            len(value) <= param["max_chars"] and re.fullmatch(param["pattern"], value)
        ):
            raise RequestError(f"{name} の形が正しくありません: {value[:80]}")
        return value

    def _path(self, name: str, param: dict[str, Any], value: str) -> Path:
        path = resolve_inside(self.tree, value)
        if param["kind"] != "any" and path.is_dir() != (param["kind"] == "dir"):
            wanted = "フォルダ" if param["kind"] == "dir" else "ファイル"
            raise RequestError(f"{name} には{wanted}を指定してください: {value}")
        if "suffixes" in param and path.suffix.lower() not in param["suffixes"]:
            raise RequestError(f"{name} に使える形式は {', '.join(param['suffixes'])} です")
        return path

    def _left(self, limit: float) -> float:
        left = float(self.spec["deadline"]) - time.time() - 5  # 終わりの始末の分を残す
        if left <= 1:
            raise BridgeError("timeout", "依頼の時間切れが近いため、実行しませんでした。結論を書いてください")
        return min(limit, left)

    def _run(
        self, tool: dict[str, Any], args: dict[str, Any], number: int, stopped: Callable[[], bool]
    ) -> tuple[str, bool]:
        if not tool.get("builtin"):
            return self._external(tool, args, number, stopped)
        if tool["name"] == "find_files":
            return self._find(args), True
        if tool["name"] == "search_text":
            return self._helper("search", {**args, "root": self.tree}, _SEARCH_SEC, stopped), True
        if tool["name"] == "check_code":
            return self._lint(args.get("path", self.tree), stopped)
        return self._tests(args, number, stopped)

    # 組み込みの道具

    def _find(self, args: dict[str, Any]) -> str:
        wanted = args["pattern"].replace("\\", "/").lower()
        found = [
            rel for rel in _walk(self.tree, args.get("folder", self.tree))
            if fnmatch.fnmatchcase(rel.lower() if "/" in wanted else rel.lower().rpartition("/")[2], wanted)
        ]  # fmt: skip
        more = f"\n（ほか {len(found) - 300} 件。絞り込んでください）" if len(found) > 300 else ""
        return "\n".join(found[:300]) + more if found else "見つかりませんでした"

    def _helper(self, mode: str, data: dict[str, Any], limit: float, stopped: Callable[[], bool]) -> str:
        """終わらない正規表現や深い入れ子で止まらないよう、別のプロセスで動かす。"""
        payload = json.dumps(data, default=str).encode()
        argv = [sys.executable, "-I", str(_ENTRY), f"--{mode}"]
        done = run_process(argv, self.base, child_env([]), self._left(limit), payload, cancelled=stopped)
        if done.timed_out:
            raise BridgeError("timeout", "時間内に終わりませんでした。条件を絞ってください")
        if done.exit_code != 0:
            raise RequestError((done.stderr.strip() or "失敗しました")[-500:])
        return done.stdout.strip()

    def _lint(self, target: Path, stopped: Callable[[], bool]) -> tuple[str, bool]:
        syntax = self._helper("syntax", {"root": self.tree, "target": target}, 120, stopped)
        parts, ok = [f"[構文] {syntax or '問題なし'}"], not syntax
        # -P: 作業フォルダに置かれた同じ名前のモジュールを読ませない
        python = [sys.executable, "-P", "-m"]
        ruff = ["ruff", "check", "--no-cache", "--no-fix", "--output-format", "concise"]
        if not self.spec["agent_tests"]:
            ruff.append("--isolated")  # 設定の extend で、複製の外のファイルの中身がエラーに出るのを防ぐ
            parts.append("（ruff はプロジェクトの設定を使わず、既定の規則で調べています）")
        commands = {"ruff": [*python, *ruff, str(target)]}
        if self.spec["agent_tests"]:  # mypy は設定のプラグインでコードを動かせるので、テストと同じ扱いにする
            commands["mypy"] = [*python, "mypy", "--cache-dir", os.devnull, str(target)]
        env = {**child_env(self.spec["pass_env"]), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        has_python = any(r.endswith((".py", ".pyi")) for r in _walk(self.tree, target))
        for name, argv in commands.items() if has_python else ():
            done = run_process(argv, self.tree, env, self._left(240), cancelled=stopped)
            text = (done.stdout + done.stderr).strip()
            if f"No module named {name}" in text:
                parts.append(f"[{name}] 入っていないため、省きました")
                continue
            state = "時間切れ" if done.timed_out else "問題なし" if done.exit_code == 0 else "指摘あり"
            ok = ok and done.exit_code == 0
            parts.append(f"[{name}] {state}" + ("" if done.exit_code == 0 else f"\n{clip(text, 8000)[0]}"))
        return "\n".join(parts), ok

    def _tests(self, args: dict[str, Any], number: int, stopped: Callable[[], bool]) -> tuple[str, bool]:
        test = self.spec["tests"][args["test"]]
        targets = [args["target"]] if "target" in args else []
        copy = self.base / "test" / f"{number:03d}"
        limit = self._left(float(test.get("timeout_sec", 600)))
        try:
            shutil.copytree(self.tree, copy, ignore=lambda d, names: {OUT} if Path(d) == self.tree else set())
            result = testrun.execute(
                self.job, copy.resolve(), test, targets, limit, f"tool-{number:03d}-test",
                Path(self.spec["root"]), stopped,
            )  # fmt: skip
        finally:
            remove_tree(copy)
        state = "時間切れ" if result["timed_out"] else "成功" if result["passed"] else "失敗"
        head = f"{state}（終了コード {result['exit_code']}、{result['duration_sec']}秒）"
        failures = "".join(f"\n- {n}" for n in result["failures"][:50])
        note = f"\n件数: {result['counts']}" if result["counts"] else ""
        return f"{head}{note}{failures}\n--- ログ ---\n{result['log_excerpt']}", bool(result["passed"])

    # 登録されたスキルの道具

    def _external(
        self, tool: dict[str, Any], args: dict[str, Any], number: int, stopped: Callable[[], bool]
    ) -> tuple[str, bool]:
        words = [*tool["argv"], *tool.get("setup", {}).get("argv", [])]
        out = self._out_dir(tool["name"]) if any("{out}" in w for w in words) else None
        temporary: list[Path] = []
        try:
            for name, param in tool["params"].items():
                if param["type"] == "content" and name in args:
                    path = self.base / "tmp" / f"{number:03d}-{name}{param['suffix']}"
                    path.write_text(args[name], encoding="utf-8", newline="\n")
                    temporary.append(path)
                    args[name] = path
            if any("{mirror}" in w for w in words):
                with self.mirror_lock:
                    self._mirror(tool, stopped)
                    return self._command(tool, args, out, stopped)
            return self._command(tool, args, out, stopped)
        finally:
            for path in temporary:
                path.unlink(missing_ok=True)
            if out and not any(out.iterdir()):
                out.rmdir()

    def _out_dir(self, name: str) -> Path:
        folder = self.tree / OUT
        folder.mkdir(exist_ok=True)
        for i in range(1, 10_000):
            try:
                (folder / f"{name}-{i}").mkdir()
                return folder / f"{name}-{i}"
            except FileExistsError:
                continue
        raise BridgeError("too_many", "成果物が多すぎます")

    def _mirror(self, tool: dict[str, Any], stopped: Callable[[], bool]) -> None:
        """索引などを書き込む道具のための写し。差分を汚さないよう、複製とは分ける。"""
        mirror = self.base / "mirror"
        setup = tool.get("setup")
        keep = {Path(t["setup"]["creates"]).parts[0] for t in self.tools.values() if "setup" in t}
        now = {rel for rel in _walk(self.tree, self.tree, True) if Path(rel).parts[0] not in {OUT, *keep}}
        for rel in list(_walk(mirror, mirror, True)):
            if rel not in now and Path(rel).parts[0] not in keep:
                (mirror / rel).unlink()
        for rel in now:
            source, target = self.tree / rel, mirror / rel
            info = source.stat()
            if target.is_file():
                old = target.stat()
                if (old.st_size, old.st_mtime_ns) == (info.st_size, info.st_mtime_ns):
                    continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        if setup and not (mirror / setup["creates"]).exists():
            text, ok = self._command({**tool, "argv": setup["argv"], "params": {}}, {}, None, stopped)
            if not ok:
                raise BridgeError("setup_failed", f"準備に失敗しました: {text[-1000:]}")

    def _build(self, tool: dict[str, Any], args: dict[str, Any], out: Path | None) -> list[str]:
        fixed = {"{tree}": str(self.tree), "{mirror}": str(self.base / "mirror"), "{out}": str(out)}

        def words(name: str) -> list[str]:
            param, value = tool["params"][name], args.get(name)
            if value is None or value is False:
                return []
            flag = [param["flag"]] if "flag" in param else []
            return flag if value is True else [*flag, str(value)]

        placed = {n for n in tool["params"] if f"{{{n}}}" in tool["argv"]}
        argv: list[str] = []
        for item in tool["argv"]:
            if item == "{python}":
                argv.append(sys.executable)
            elif item == "{options}":
                argv += [w for n in tool["params"] if n not in placed for w in words(n)]
            elif item.startswith("{") and item[1:-1] in placed:
                argv += words(item[1:-1])
            else:
                for mark, value in fixed.items():
                    item = item.replace(mark, value)
                argv.append(item)
        program = shutil.which(argv[0])
        if program is None:
            raise BridgeError("tool_not_found", f"道具の実行ファイルがありません: {argv[0]}")
        return [program, *argv[1:]]

    def _command(
        self, tool: dict[str, Any], args: dict[str, Any], out: Path | None, stopped: Callable[[], bool]
    ) -> tuple[str, bool]:
        env = {**child_env(self.spec["pass_env"]), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        argv = self._build(tool, args, out)
        done = run_process(argv, self.base / "tmp", env, self._left(tool["timeout_sec"]), cancelled=stopped)
        ok = done.exit_code in tool["ok_codes"]
        parts = [done.stdout.strip()]
        if done.stderr.strip() and (not ok or not parts[0]):
            parts.append("--- stderr ---\n" + done.stderr.strip()[-3000:])
        if done.timed_out:
            parts.append(f"時間切れ（{done.duration:.0f}秒）")
        elif not ok:
            parts.append(f"終了コード {done.exit_code}")
        if out:
            made = sorted(str(p) for p in out.rglob("*") if p.is_file())
            if made:
                parts.append("作られたファイル（read_file で開ける）:\n" + "\n".join(made[:50]))
        return "\n".join(p for p in parts if p) or "（出力なし）", ok


def _walk(root: Path, start: Path, everything: bool = False) -> Iterator[str]:
    """root からの相対パス。リンクの先には入らない。"""
    if start.is_file():
        yield start.relative_to(root).as_posix()
        return
    for base, dirs, names in os.walk(start):
        here = Path(base)
        dirs[:] = sorted(
            d for d in dirs if (everything or d not in SKIP_DIRS) and not (here / d).is_junction()
        )
        for name in sorted(names):
            if not (here / name).is_symlink():
                yield (here / name).relative_to(root).as_posix()


# --- 別のプロセスで動かす処理 ---


def search_main(data: dict[str, Any]) -> str:
    root = Path(data["root"])
    try:
        pattern = re.compile(data["pattern"], re.I if data.get("ignore_case") else 0)
    except re.error as exc:
        raise RequestError(f"正規表現が正しくありません: {exc}") from exc
    glob = str(data.get("glob", "*")).replace("\\", "/").lower()
    hits: list[str] = []
    for rel in _walk(root, Path(data.get("folder", root))):
        name = rel.lower() if "/" in glob else rel.lower().rpartition("/")[2]
        path = root / rel
        if not fnmatch.fnmatchcase(name, glob) or path.stat().st_size > _SEARCH_FILE_BYTES:
            continue
        decoded = decode(path.read_bytes())
        for i, line in enumerate(decoded[0].splitlines() if decoded else (), 1):
            if pattern.search(line):
                hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                if len(hits) >= 200:
                    return "\n".join(hits) + "\n（200 件で打ち切りました。絞り込んでください）"
    return "\n".join(hits) or "見つかりませんでした"


def syntax_main(data: dict[str, Any]) -> str:
    root = Path(data["root"])
    problems: list[str] = []
    for i, rel in enumerate(_walk(root, Path(data["target"]))):
        if i >= _CHECK_FILES or len(problems) >= 50:
            problems.append("（ここで打ち切りました）")
            break
        path = root / rel
        suffix = path.suffix.lower()
        if suffix not in (".py", ".pyi", ".json", ".toml") or path.stat().st_size > _SEARCH_FILE_BYTES:
            continue
        if suffix == ".json" and (path.name.startswith(("tsconfig", "jsconfig")) or ".vscode" in path.parts):
            continue  # コメントを書ける形式
        try:
            raw = path.read_bytes()
            if suffix in (".py", ".pyi"):
                ast.parse(raw, rel)
            elif suffix == ".json":
                json.loads(raw.decode("utf-8-sig"))
            else:
                tomllib.loads(raw.decode("utf-8"))
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            line = f":{exc.lineno}" if isinstance(exc, SyntaxError) and exc.lineno else ""
            problems.append(f"{rel}{line}: {exc}")
    return "\n".join(problems)
