"""claude-gemini-bridge の導入スクリプト（標準ライブラリだけで動く）。

使い方: python install.py check | test | install | uninstall
結果は JSON を1つだけ stdout に出す。終了コードは 0=成功、1=失敗、2=使い方の誤り、4=ユーザーの対応が要る。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

VERSION = "1.1.0"
MIN_PYTHON = (3, 12)
ROOT = Path(__file__).resolve().parent
MANIFEST = "install-manifest.json"
USER_CONFIG = "config/config.json"
LOCAL_CONFIG = "config/local.json"  # 端末ごとの設定。更新では変えない
BEGIN = "<!-- claude-gemini-bridge:begin -->"
END = "<!-- claude-gemini-bridge:end -->"
TEST_PACKAGES = ["pytest==9.2.0"]
TEST_TIMEOUT = 900

# 導入先に写すもの（tools/make_release.py も使う）
PAYLOAD = [
    "gemini_bridge.py",
    "install.py",
    "README.md",
    "README.ja.md",
    "INSTALL_REQUEST.md",
    "INSTALL_REQUEST.ja.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "LICENSE",
    "bridge/*.py",
    "prompts/*.md",
    "prompts/*.json",
    "prompts/roles/*.md",
    USER_CONFIG,
    "config/skills.example.json",
    "docs/RULES.md",
    "claude/CLAUDE.section.md",
    "claude/agents/*.md",
    "claude/skills/*/SKILL.md",
]
# ~/.claude に置くもの（claude/ からの相対パス）
CLAUDE_FILES = [
    "skills/gemini/SKILL.md",
    "skills/init_cooperation_gemini/SKILL.md",
    "agents/gemini.md",
]


class InstallError(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 1, **extra: Any) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.data = {"status": "error", "code": code, "message": message, **extra}


# --- 小さな道具 ---


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read(path: Path) -> bytes | None:
    """ファイルの中身。なければ None。"""
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def claude_dir() -> Path:
    custom = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(custom).expanduser().absolute() if custom else Path.home() / ".claude"


def collect(patterns: list[str], root: Path = ROOT) -> dict[str, Path]:
    """許可リストに合うファイル。1つも合わない行があれば、壊れた配布物とみなす。"""
    found: dict[str, Path] = {}
    for pattern in patterns:
        matches = [p for p in sorted(root.glob(pattern)) if p.is_file()]
        if not matches:
            raise InstallError("incomplete_package", f"配布物にファイルがありません: {pattern}")
        found.update({p.relative_to(root).as_posix(): p for p in matches})
    return found


class Files:
    """書き込みと削除を記録し、with の中で失敗したら元に戻す。"""

    def __init__(self) -> None:
        self.undo: list[tuple[Path, bytes | None]] = []
        self.new_dirs: list[Path] = []

    def __enter__(self) -> Files:
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace: object) -> None:
        if exc is None:
            return
        failed = self.rollback()
        if isinstance(exc, OSError):
            note = "一部を元に戻せませんでした" if failed else "途中で失敗したので、元に戻しました"
            raise InstallError("write_failed", f"{note}: {exc}", not_restored=failed) from exc

    def write(self, path: Path, data: bytes) -> None:
        path = path.resolve()  # リンクなら、リンクを壊さずに先のファイルを書く
        missing = [d for d in (path.parent, *path.parent.parents) if not d.exists()]
        path.parent.mkdir(parents=True, exist_ok=True)
        self.new_dirs += reversed(missing)
        self.undo.append((path, read(path)))
        temp = path.with_name(path.name + ".cgb-tmp")
        try:
            temp.write_bytes(data)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)

    def delete(self, path: Path) -> None:
        self.undo.append((path, read(path)))
        path.unlink(missing_ok=True)

    def rollback(self) -> list[str]:
        failed = []
        for path, data in reversed(self.undo):
            try:
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(data)
            except OSError as exc:
                failed.append(f"{path}: {exc}")
        remove_empty(self.new_dirs)
        return failed


def remove_empty(dirs: list[Path]) -> None:
    for folder in sorted(set(dirs), key=lambda d: len(d.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            continue  # 中身がある、またはもうない


# --- 記録（install-manifest.json）---


def load_manifest(dest: Path) -> dict[str, Any] | None:
    raw = read(dest / MANIFEST)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        if data["schema"] != 1:
            raise ValueError("schema")
        roots = (dest, Path(data["claude_dir"]))
        for name, entry in data["files"].items():
            inside = any(Path(name).is_relative_to(r) for r in roots) and ".." not in Path(name).parts
            if not inside or not isinstance(entry["sha256"], str):
                raise ValueError(name)
        for key in ("dirs", "section"):
            data[key]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InstallError("bad_manifest", f"導入の記録を読めません（{dest / MANIFEST}）: {exc}") from exc
    return dict(data)


# --- CLAUDE.md の範囲 ---


MARKER = re.compile(rb"^(?:%s|%s)\r?$" % (re.escape(BEGIN.encode()), re.escape(END.encode())), re.M)


def find_block(data: bytes) -> bytes | None:
    """行として書かれた目印で囲まれた範囲（1組だけのとき）。"""
    marks = list(MARKER.finditer(data))
    if [m[0].strip().decode() for m in marks] != [BEGIN, END]:
        return None
    return data[marks[0].start() : marks[1].start() + len(END)]


def match_record(data: bytes, record: dict[str, Any]) -> dict[str, Any] | None:
    """記録どおりの範囲が1つだけあれば、その記録（改行の変換だけは許す）。"""
    for eol in ("\n", "\r\n"):
        found = dict(record)
        for key in ("lead", "block", "tail"):
            found[key] = record[key].replace("\r\n", "\n").replace("\n", eol)
        if data.count(found["block"].encode()) == 1:
            return found
    return None


def add_section(data: bytes, body: str) -> tuple[bytes, dict[str, Any]]:
    """末尾に範囲を足した中身と、あとで正確に取り除くための記録を返す。"""
    eol = "\r\n" if b"\r\n" in data else "\n"
    lead = "" if not data else eol if data.endswith(b"\n") else eol * 2
    block = make_block(body, eol)
    return data + (lead + block + eol).encode(), {"lead": lead, "block": block, "tail": eol}


def make_block(body: str, eol: str) -> str:
    return eol.join([BEGIN, *body.strip().splitlines(), END])


def remove_section(data: bytes, record: dict[str, Any]) -> bytes:
    """match_record で見つけた範囲を取り除いた（または元の範囲に戻した）中身。"""
    lead, block, tail = (str(record[k]).encode() for k in ("lead", "block", "tail"))
    before, after = data.split(block)
    if record["original"] is not None:
        return before + str(record["original"]).encode() + after
    if before.endswith(lead):
        before = before[: len(before) - len(lead)]
    if after.startswith(tail):
        after = after[len(tail) :]
    if after and before and not before.endswith(b"\n"):
        before += tail  # 後ろに書き足された行とつながらないようにする
    return before + after


# --- 導入 ---


def check_places(dest: Path, target: Path) -> None:
    home = Path.home().resolve()
    real, source = dest.resolve(), ROOT
    if real == source or real.is_relative_to(source) or source.is_relative_to(real):
        raise InstallError(
            "bad_dest",
            "導入先は、展開したフォルダの外にしてください（導入は、展開したフォルダの install.py で行う）",
            2,
        )
    if home.is_relative_to(real) or target.resolve().is_relative_to(real):
        raise InstallError("bad_dest", f"この場所は導入先にできません: {dest}", 2)
    if real.is_relative_to(target.resolve()):
        raise InstallError("bad_dest", f"導入先を {target} の中にはできません", 2)
    if re.search(r'["$`]', dest.as_posix()):
        raise InstallError("bad_dest", '導入先のパスに " $ ` は使えません', 2)


class Plan:
    """導入ですることを、何も変えずに組み立てる。"""

    def __init__(self, dest: Path, agent_tests: bool | None = None) -> None:
        self.dest = dest
        self.target = claude_dir().absolute()
        check_places(dest, self.target)
        self.old = load_manifest(dest)
        if self.old and Path(self.old["claude_dir"]) != self.target:
            raise InstallError(
                "claude_dir_changed",
                f"前回は {self.old['claude_dir']} に導入しています。先に uninstall してください",
                4,
            )
        self.old_files = {os.path.normcase(k): v for k, v in (self.old["files"] if self.old else {}).items()}
        self.stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6:06d}"
        self.conflicts: list[dict[str, str]] = []
        self.kept: list[str] = []
        self.writes: dict[Path, bytes] = {}
        self.backups: dict[Path, bytes] = {}
        self.entries: dict[str, dict[str, Any]] = {}
        for rel, path in collect(PAYLOAD).items():
            self._file(dest / rel, path.read_bytes(), keep_user=rel == USER_CONFIG)
        self._local(agent_tests)
        for rel in CLAUDE_FILES:
            self._file(self.target / rel, self._render(rel).encode())
        self._section()
        self._stale()

    def _local(self, agent_tests: bool | None) -> None:
        """agy にテストの実行を許すかどうか。指定がなければ、今の設定のまま（なければ許さない）。"""
        path = self.dest / LOCAL_CONFIG
        current, old_entry = read(path), self.old_files.get(os.path.normcase(path))
        try:
            data = json.loads(current.decode("utf-8-sig")) if current is not None else {}
            self.agent_tests = bool(data.get("agent_tests", False))
        except (ValueError, AttributeError) as exc:
            raise InstallError("bad_config", f"設定ファイルを読めません（{path}）: {exc}", 4) from exc
        if agent_tests is None or (current is not None and agent_tests == self.agent_tests):
            if old_entry:
                self.entries[str(path)] = old_entry
            return
        self.agent_tests = agent_tests
        new = (json.dumps({**data, "agent_tests": agent_tests}, ensure_ascii=False, indent=2) + "\n").encode()
        self.writes[path] = new
        if old_entry or current is None:  # 利用者が自分で作ったファイルは、削除のときに残す
            self.entries[str(path)] = {"sha256": digest(new), "backup": None}

    def _render(self, rel: str) -> str:
        text = (ROOT / "claude" / rel).read_text(encoding="utf-8")
        return text.replace("{{BRIDGE_HOME}}", self.dest.as_posix())

    def _conflict(self, path: Path, reason: str) -> None:
        self.conflicts.append({"path": str(path), "reason": reason})

    def _file(self, path: Path, data: bytes, keep_user: bool = False) -> None:
        old_entry = self.old_files.get(os.path.normcase(path))
        entry: dict[str, Any] = {"sha256": digest(data), "backup": (old_entry or {}).get("backup")}
        if path.is_dir():
            raise InstallError("bad_target", f"同じ名前のフォルダがあります: {path}")
        current = read(path)
        if current is not None and not (old_entry and digest(current) == old_entry["sha256"]):
            if keep_user:  # 利用者の設定は、いつも残す
                self.kept.append(str(path))
                if old_entry:
                    self.entries[str(path)] = old_entry
                return
            if not (old_entry and current == data):
                self._conflict(path, "modified" if old_entry else "exists")
                self.backups[path] = current
                if not old_entry:
                    entry["backup"] = self._backup_name(path)
        self.entries[str(path)] = entry
        if current != data:
            self.writes[path] = data

    def _backup_name(self, path: Path) -> str:
        """もとのファイルの控えの場所（backup/ からの相対パス）。"""
        base, root = ("dest", self.dest) if path.is_relative_to(self.dest) else ("claude", self.target)
        return f"{self.stamp}/{base}/{path.relative_to(root).as_posix()}"

    def _section(self) -> None:
        path = self.target / "CLAUDE.md"
        current = read(path)
        data = current or b""
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InstallError("not_utf8", f"UTF-8 ではないので追記できません: {path}", 4) from exc
        record: dict[str, Any] | None = self.old["section"] if self.old else None
        body = self._render("CLAUDE.section.md")
        eol = "\r\n" if b"\r\n" in data else "\n"
        found = match_record(data, record) if record else None
        block = find_block(data)
        if found:  # 前に足した範囲を、その場で新しくする
            old_block = found["block"].encode()
            self.section = {**found, "block": make_block(body, eol)}
        elif block:  # 範囲の中が書き換えられている、または記録にない範囲がある
            self._conflict(path, "section_modified" if record else "section_exists")
            old_block = block
            self.section = dict(
                record or {"lead": "", "tail": "", "created": False, "original": block.decode("utf-8")}
            )
            self.section["block"] = make_block(body, eol)
        elif MARKER.search(data):
            message = f"目印（{BEGIN} と {END}）が1組になっていません。残りを手で消してください: {path}"
            raise InstallError("section_broken", message, 4)
        else:
            old_block = b""
            new, self.section = add_section(data, body)
            self.section |= {"created": current is None, "original": None}
        if old_block:
            new = data.replace(old_block, self.section["block"].encode(), 1)
        if new != current:
            self.writes[path] = new
            if current is not None:
                self.backups[path] = current

    def _stale(self) -> None:
        """前の版にだけあったファイル。"""
        now = {os.path.normcase(name) for name in self.entries}
        self.stale = [(Path(k), v) for k, v in self.old_files.items() if k not in now]

    def summary(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "installed_version": self.old["version"] if self.old else None,
            "dest": str(self.dest),
            "claude_dir": str(self.target),
            "write": [str(p) for p in self.writes if not p.is_relative_to(self.dest)],
            "write_in_dest": sum(p.is_relative_to(self.dest) for p in self.writes),
            "backup": [str(p) for p in self.backups],
            "keep": self.kept,
            "conflicts": self.conflicts,
            "agent_tests": self.agent_tests,
        }

    def apply(self) -> None:
        with Files() as files:
            for path, data in self.backups.items():
                files.write(self.dest / "backup" / self._backup_name(path), data)
            for path, data in self.writes.items():
                files.write(path, data)
            for path, entry in self.stale:
                if not drop(files, self.dest, path, entry):
                    self.kept.append(str(path))
            old_dirs = self.old["dirs"] if self.old else []
            manifest = {
                "schema": 1,
                "version": VERSION,
                "claude_dir": str(self.target),
                "files": self.entries,
                "section": self.section,
                "dirs": list(dict.fromkeys([*old_dirs, *map(str, files.new_dirs)])),
            }
            text = json.dumps(manifest, ensure_ascii=False, indent=1)
            files.write(self.dest / MANIFEST, text.encode())


def drop(files: Files, dest: Path, path: Path, entry: dict[str, Any]) -> bool:
    """自分が置いたファイルを消し、控えがあれば戻す。書き換えられていれば何もせず False。"""
    current = read(path)
    if current is not None and digest(current) != entry["sha256"]:
        return False
    if entry["backup"]:
        saved = dest / "backup" / entry["backup"]
        original = read(saved)
        if original is None:
            return False
        files.write(path, original)
        files.delete(saved)
    elif current is not None:
        files.delete(path)
    return True


# --- コマンド ---


def tool_version(command: str) -> str | None:
    found = shutil.which(command)
    if not found:
        return None
    try:
        done = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def find_agy(dest: Path, hints: list[str]) -> str | None:
    from bridge.agy import find_agy as find
    from bridge.config import load_config
    from bridge.schema import BridgeError

    installed = dest / USER_CONFIG
    try:
        command = find(load_config(installed if installed.is_file() else None))
    except BridgeError as exc:
        hints.append(exc.message)
        return None
    if not command:
        hints.append(
            "agy: 見つかりません。導入の後でも入れられます（https://antigravity.google/docs/install）"
        )
    return command[0] if command else None


def cmd_check(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    problems: list[str] = []
    hints: list[str] = []
    checks: dict[str, Any] = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "python_command": tool_version("python"),
        "git": tool_version("git"),
        "agy": None,
    }
    if sys.platform != "win32":
        hints.append("Windows 以外では動作を確かめていません")
    match = re.match(r"Python (\d+)\.(\d+)", checks["python_command"] or "")
    if not match or (int(match[1]), int(match[2])) < MIN_PYTHON:
        problems.append(
            "python: PATH の python が 3.12 以上ではありません（スキルは python コマンドを使います）"
        )
    if not checks["git"]:
        problems.append("git: 見つかりません")
    result: dict[str, Any] = {"status": "ok", "checks": checks, "problems": problems, "hints": hints}
    if sys.version_info >= MIN_PYTHON:
        checks["agy"] = find_agy(args.dest, hints)
        result["plan"] = Plan(args.dest).summary()
        if result["plan"]["conflicts"]:
            result["status"] = "conflict"
    if problems:
        result["status"] = "needs_action"
    return (0 if result["status"] == "ok" else 4), result


def cmd_install(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    chosen = {"on": True, "off": False}.get(args.agent_tests)
    plan = Plan(args.dest, chosen)
    summary = plan.summary()
    if plan.conflicts and not args.replace:
        message = (
            "既存のファイルとぶつかるので、何も変えていません。置き換えてよければ --replace を付けてください"
        )
        return 4, {"status": "conflict", "message": message, **summary}
    if args.dry_run:
        return 0, {"status": "dry_run", **summary}
    plan.apply()
    summary["keep"] = plan.kept
    summary["bridge"] = (args.dest / "gemini_bridge.py").as_posix()
    summary["next"] = "新しいセッションから /gemini が使えます。先に agy login と doctor を済ませてください"
    return 0, {"status": "updated" if plan.old else "installed", **summary}


def cmd_uninstall(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    dest: Path = args.dest
    manifest = load_manifest(dest)
    if manifest is None:
        raise InstallError("not_installed", f"導入の記録がありません: {dest}")
    if args.dry_run:
        listed = [*manifest["files"], str(Path(manifest["claude_dir"]) / "CLAUDE.md")]
        return 0, {"status": "dry_run", "dest": str(dest), "remove_or_restore": listed}
    kept: list[str] = []
    target = Path(manifest["claude_dir"])
    with Files() as files:
        for name, entry in manifest["files"].items():
            if not drop(files, dest, Path(name), entry):
                kept.append(name)
        path = target / "CLAUDE.md"
        current = read(path)
        found = match_record(current, manifest["section"]) if current is not None else None
        if current is not None and found:
            rest = remove_section(current, found)
            if not rest and found["created"]:
                files.delete(path)
            else:
                files.write(path, rest)
        elif current is not None and (MARKER.search(current) or dest.as_posix().encode() in current):
            kept.append(str(path))  # 足した節が書き換えられて残っている
        for saved in [p for p in (dest / "backup").glob("*/claude/CLAUDE.md") if read(p) == read(path)]:
            files.delete(saved)  # 今の中身と同じ控えは要らない
        files.delete(dest / MANIFEST)
    # ここから先は、実行で自動的にできたものと空のフォルダだけを消す
    for cache in (dest / "__pycache__", dest / "bridge" / "__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    remove_empty([*map(Path, manifest["dirs"]), dest / "var"])
    left = sorted(p.name + ("/" if p.is_dir() else "") for p in dest.iterdir()) if dest.exists() else []
    return 0, {"status": "uninstalled", "dest": str(dest), "kept_modified": kept, "left_in_dest": left}


def cmd_test(_: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    if sys.version_info < MIN_PYTHON:
        raise InstallError("old_python", "Python 3.12 以上で実行してください", 4)
    suites = sorted((ROOT / "tests").glob("test_*.py"))
    if not suites:
        raise InstallError("no_tests", "tests/ がありません。展開したフォルダで実行してください")
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "PYTHONPATH", "PYTHONHOME")}
    env |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    started = time.monotonic()

    def call(command: list[str]) -> tuple[int, str]:
        try:
            done = subprocess.run(
                command, cwd=ROOT, env=env, timeout=TEST_TIMEOUT, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return -1, f"{TEST_TIMEOUT} 秒で終わりませんでした"
        return done.returncode, done.stdout.decode("utf-8", "replace")

    with tempfile.TemporaryDirectory(prefix="cgb-test-", ignore_cleanup_errors=True) as temp:
        venv = Path(temp) / "venv"
        python = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        for command in (
            [sys.executable, "-m", "venv", str(venv)],
            [python, "-m", "pip", "install", "-q", *TEST_PACKAGES],
        ):
            code, out = call(command)
            if code:
                raise InstallError("venv_failed", "テスト用の仮想環境を作れませんでした", output=out[-1500:])

        def run(suite: Path) -> dict[str, Any]:
            base = str(Path(temp) / suite.stem)
            code, out = call([python, "-m", "pytest", "-q", "--tb=short", f"--basetemp={base}", str(suite)])
            counts = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|errors?|skipped)", out)}
            info: dict[str, Any] = {"file": suite.name, "exit_code": code, **counts}
            if code:
                info["output"] = out[-3000:]
            return info

        with ThreadPoolExecutor(len(suites)) as pool:
            results = list(pool.map(run, suites))
    passed = all(r["exit_code"] == 0 for r in results)
    total = {k: sum(r.get(k, 0) for r in results) for k in ("passed", "failed", "skipped")}
    seconds = round(time.monotonic() - started)
    return (0 if passed else 1), {
        "status": "ok" if passed else "failed", **total, "seconds": seconds, "files": results,
    }  # fmt: skip


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="claude-gemini-bridge の導入")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    place = argparse.ArgumentParser(add_help=False)
    place.add_argument("--dest", type=Path, help="導入先（既定は ~/.claude-gemini-bridge）")
    dry = argparse.ArgumentParser(add_help=False)
    dry.add_argument("--dry-run", action="store_true", help="することを表示するだけで、何も変えない")
    sub.add_parser("check", parents=[place], help="環境と衝突を調べる（何も変えない）").set_defaults(
        run=cmd_check
    )
    sub.add_parser("test", help="一時的な仮想環境でテストを動かす").set_defaults(run=cmd_test)
    install = sub.add_parser("install", parents=[place, dry], help="導入・更新する")
    install.add_argument("--replace", action="store_true", help="ぶつかるファイルを、控えを取って置き換える")
    install.add_argument(
        "--agent-tests", choices=("on", "off"),
        help="agy に登録済みのテストの実行を許すか（省くと今の設定のまま。初めは off）",
    )  # fmt: skip
    install.set_defaults(run=cmd_install)
    remove = sub.add_parser("uninstall", parents=[place, dry], help="置いたものを消し、控えを戻す")
    remove.set_defaults(run=cmd_uninstall)
    return parser


def main(argv: list[str] | None = None) -> int:
    sys.dont_write_bytecode = True
    args = build_parser().parse_args(argv)
    if args.command != "test":
        installed = ROOT if (ROOT / MANIFEST).is_file() else Path.home() / ".claude-gemini-bridge"
        args.dest = (args.dest or installed).expanduser().absolute()
    try:
        code, data = args.run(args)
    except InstallError as exc:
        code, data = exc.exit_code, exc.data
    except OSError as exc:
        code, data = 1, {"status": "error", "code": "os_error", "message": str(exc)}
    sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    sys.stdout.buffer.flush()
    return int(code)


if __name__ == "__main__":
    sys.exit(main())
