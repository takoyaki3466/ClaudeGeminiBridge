"""agy に見せる複製の作成・更新、複製の外を拒む規則、使ったパスの監査、差分の作成。

var/work/<ID>/ の中は、a = 元の内容（agy には見せない）、b = agy が使う複製。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import string
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .config import Config
from .context import decode
from .schema import BridgeError, RequestError
from .security import SKIP_DIRS, git, is_git, is_secret_path, list_files, mask, resolve_inside
from .store import remove_tree

# agy がコマンドの実行や接続の設定として読みうるもの
AGENT_DIRS = {
    ".agents", ".agent", "_agents", "_agent", ".gemini", ".claude", ".cursor",
    ".antigravity", ".antigravity-plugin", ".claude-plugin",
}  # fmt: skip
AGENT_FILES = {".mcp.json", "mcp.json", "mcp_config.json", "hooks.json", "sidecar.json"}
_DENY_ALWAYS = ["command(*)", "execute_url(*)", "read_url(*)"]
_PATH_KEY = re.compile(r"(?i)path|file|dir|folder|uri|cwd|root")
_LOCK_STALE_SEC = 2 * 3600
OUT = "_out"  # 専用ツールが作ったものの置き場所（差分には入れない）
SCRATCH = ("mirror", "test", "tmp")  # 専用ツールの作業場所（agy には見せない）


@dataclass
class Workspace:
    base: Path
    warnings: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)

    @property
    def original(self) -> Path:
        return self.base / "a"

    @property
    def tree(self) -> Path:
        return self.base / "b"

    @property
    def guides(self) -> Path:
        """agy に読ませる手順書。複製の外にあるので、agy は書けない。"""
        return self.base / ".agents" / "skills"


def is_agent_config(rel: Path) -> bool:
    parts = [p.lower() for p in rel.parts]
    return any(p in AGENT_DIRS for p in parts[:-1]) or parts[-1] in AGENT_FILES or parts[-1] in AGENT_DIRS


def _select(cfg: Config, root: Path, wanted: list[str], warnings: list[str]) -> list[Path]:
    """写すファイルを決める。指定されたファイルを先に、残りは小さい順に、上限まで入れる。"""
    first: list[Path] = []
    for raw in wanted:
        real = resolve_inside(root, raw)
        if not real.is_file():
            raise RequestError(f"-f にはファイルを指定してください（フォルダは不可）: {raw}")
        first.append(real)
    counts = {"機密の可能性": 0, "agy の設定": 0, "リンク・入れ子のリポジトリ": 0, f"予約名 {OUT}": 0}
    sized: list[tuple[int, int, Path]] = []
    seen: set[Path] = set()
    for order, path in enumerate([*first, *list_files(root, cfg.var)]):
        rel = path.relative_to(root)
        if rel in seen:
            continue
        seen.add(rel)
        if is_secret_path(rel):
            counts["機密の可能性"] += 1
            if order < len(first):
                warnings.append(f"機密の可能性があるため見せていません: {rel.as_posix()}")
            continue
        if is_agent_config(rel):
            counts["agy の設定"] += 1
            continue
        if len(rel.parts) > 1 and rel.parts[0].lower() == OUT:
            counts[f"予約名 {OUT}"] += 1
            continue
        if order >= len(first) and any(p in SKIP_DIRS for p in rel.parts[:-1]):
            continue
        try:
            if not path.is_file():
                counts["リンク・入れ子のリポジトリ"] += path.exists()
                continue
            if os.path.normcase(path.resolve(strict=True)) != os.path.normcase(root / rel):
                counts["リンク・入れ子のリポジトリ"] += 1
                continue
            sized.append((0 if order < len(first) else 1, path.stat().st_size, rel))
        except OSError:
            continue
    skipped = [f"{name} {n} 件" for name, n in counts.items() if n]
    if skipped:
        warnings.append("複製に入れなかったもの: " + "、".join(skipped))
    limit_bytes = cfg.limits["max_copy_mb"] * 1_000_000
    chosen: list[Path] = []
    total = 0
    for _, size, rel in sorted(sized, key=lambda item: item[:2]):
        if len(chosen) >= cfg.limits["max_copy_files"] or total + size > limit_bytes:
            break
        chosen.append(rel)
        total += size
    if len(chosen) < len(sized):
        warnings.append(
            f"上限を超えたため、大きいものから {len(sized) - len(chosen)} 件を複製に入れていません"
            "（必要なファイルは -f で指定してください）"
        )
    return chosen


def _masked_bytes(data: bytes) -> bytes:
    """文字のファイルは機密の値を伏せる。伏せる値がなければ元のバイト列のまま返す。"""
    decoded = decode(data)
    if decoded is None:
        return data
    text, codec = decoded
    masked = mask(text)
    return data if masked == text else masked.encode(codec, "replace")


def read(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _files(root: Path) -> Iterator[Path]:
    for base, dirs, names in os.walk(root):
        if Path(base) == root:
            dirs[:] = [d for d in dirs if d.lower() != OUT]
        for name in names:
            yield (Path(base) / name).relative_to(root)


def names(tree: Path) -> list[str]:
    return sorted(p.as_posix() for p in _files(tree))


def _drop_agent_config(space: Workspace) -> None:
    """agy が前の回に作った設定を、次の回に読ませない。"""
    for base, dirs, names in os.walk(space.tree):
        for name in [d for d in dirs if d.lower() in AGENT_DIRS]:
            dirs.remove(name)
            remove_tree(Path(base) / name)
            space.warnings.append(f"agy が作った設定フォルダを複製から消しました: {name}")
        for name in names:
            if name.lower() in AGENT_FILES:
                (Path(base) / name).unlink()
                space.warnings.append(f"agy が作った設定ファイルを複製から消しました: {name}")


def prepare(cfg: Config, root: Path, base: Path, wanted: list[str]) -> Workspace:
    """複製を作る。すでにあれば最新にし、agy が編集したファイルだけは残す。"""
    space = Workspace(base)
    space.original.mkdir(parents=True, exist_ok=True)
    space.tree.mkdir(exist_ok=True)
    if not (base / ".git").is_dir():  # 上の階層のリポジトリ（窓口自身の AGENTS.md など）を agy に読ませない
        git(base, "init", "-q", env=isolated(base))
    _drop_agent_config(space)
    chosen = set(_select(cfg, root, wanted, space.warnings))
    diverged: list[str] = []
    known, raw = load_raw(space), {}
    for rel in sorted({*chosen, *_files(space.original), *_files(space.tree)}):
        source = read(root / rel) if rel in chosen else None
        fresh = None if source is None else _masked_bytes(source)
        old, current = read(space.original / rel), read(space.tree / rel)
        if current != old and current != fresh:
            space.kept.append(rel.as_posix())  # 差分の基準も、agy が見た版のまま残す
            if fresh != old:
                diverged.append(rel.as_posix())
            if rel.as_posix() in known:
                raw[rel.as_posix()] = known[rel.as_posix()]
            continue
        if source is not None:
            raw[rel.as_posix()] = hashlib.sha256(source).hexdigest()
        for target, now in ((space.original / rel, old), (space.tree / rel, current)):
            if fresh is None:
                target.unlink(missing_ok=True)
            elif now != fresh:
                _write(target, fresh)
    (base / "raw.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    if space.kept:
        space.warnings.append("agy が編集済みのため、前の内容を残したファイル: " + _names(space.kept))
    if diverged:
        space.warnings.append(
            "そのうち、元のファイルも変わったもの（差分が当たらない場合があります）: " + _names(diverged)
        )
    return space


def load_raw(space: Workspace) -> dict[str, str]:
    """複製したときの、元のファイル（伏せる前）の目印。"""
    try:
        data = json.loads((space.base / "raw.json").read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _names(names: list[str]) -> str:
    more = f" ほか {len(names) - 10} 件" if len(names) > 10 else ""
    return "、".join(names[:10]) + more


def rules(
    tree: Path, edit: bool, mcp: list[str] | None = None, others: list[str] | None = None
) -> dict[str, Any]:
    """複製だけを許す規則。複製から先祖をたどり、各階層の兄弟とほかのドライブをすべて拒む。

    mcp は許す専用ツール（サーバー/ツール）、others は拒むほかの MCP サーバー。許可より拒否が
    優先されるので、専用ツールを使うときは mcp(*) を拒否に入れない（書かれていないものは、
    非対話の実行では agy が自動で拒む）。
    """
    tree = tree.resolve(strict=True)
    outside: list[str] = []
    here = tree
    while here != here.parent:
        with os.scandir(here.parent) as entries:
            for entry in entries:
                path = here.parent / entry.name
                if os.path.normcase(path) == os.path.normcase(here):
                    continue
                is_link = entry.is_symlink() or entry.is_junction()
                if is_link and tree.is_relative_to(os.path.realpath(path)):
                    continue  # 先祖を指すリンク（C:\Documents and Settings など）。拒むと複製も読めなくなる
                outside.append(str(path))
        here = here.parent
    if os.name == "nt":
        outside += [
            f"{letter}:\\"
            for letter in string.ascii_uppercase
            if letter != tree.drive[:1].upper() and Path(f"{letter}:\\").exists()
        ]
    agents = tree.parent / ".agents"
    guides = agents / "skills"
    deny = [
        f"{action}({path})"
        for path in outside
        for action in ("read_file", "write_file")
        if not (mcp and action == "read_file" and Path(path) == agents)
    ]
    allow = [f"read_file({tree})"]
    if mcp:
        deny += [f"read_file({agents / 'plugins'})", *(f"mcp({name}/*)" for name in others or [])]
        allow += [f"read_file({guides})", *(f"mcp({name})" for name in mcp)]
    else:
        deny.append("mcp(*)")
    if edit:
        allow.append(f"write_file({tree})")
        deny += [f"write_file({tree / name})" for name in sorted(AGENT_DIRS | AGENT_FILES)]
    else:
        deny.append("write_file(*)")
    return {"agentMode": "", "permissions": {"allow": allow, "deny": [*_DENY_ALWAYS, *deny]}}


def _paths(value: Any, key: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _paths(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from _paths(item, key)
    elif isinstance(value, str) and _PATH_KEY.search(key):
        text = value.strip().strip('"').strip()
        if text and "\n" not in text and not re.match(r"(?i)https?:", text):
            yield text


def _locate(tree: Path, raw: str) -> str:
    if raw.lower().startswith("file:"):
        raw = re.sub(r"^/+(?=[A-Za-z]:)", "", unquote(raw[5:]))
    raw = re.sub(r"^\\\\\?\\(?=[A-Za-z]:)", "", raw.replace("/", "\\") if os.name == "nt" else raw)
    return os.path.realpath(tree / raw)


def outside_paths(tree: Path, own: list[Path], uses: list[dict[str, Any]]) -> list[str]:
    """成功した道具のうち、複製（と、その会話の記録フォルダ）の外を指すパス。"""
    allowed = [Path(os.path.realpath(p)) for p in (tree, *own)]
    found: list[str] = []
    for use in uses:
        for raw in _paths(use):
            real = _locate(tree, raw)
            if not any(Path(real).is_relative_to(p) for p in allowed):
                found.append(raw)
    return list(dict.fromkeys(found))


def edited(space: Workspace) -> list[str]:
    names = {*_files(space.original), *_files(space.tree)}
    return sorted(r.as_posix() for r in names if read(space.original / r) != read(space.tree / r))


def make_patch(space: Workspace) -> bytes:
    """a と b を比べた差分。対象の最上位で git apply できる形になる。"""
    args = ("--no-index", "--binary", "--no-prefix", "--no-ext-diff", "--no-textconv", "--no-color")
    options = ("-c", "core.autocrlf=false", "-c", "core.quotepath=false", "-c", "core.safecrlf=false")
    done = git(space.base, *options, "diff", *args, "--no-renames", "a", "b", env=isolated(space.base))
    if done.returncode not in (0, 1):
        raise BridgeError("diff_failed", "差分を作れませんでした: " + done.stderr.decode("utf-8", "replace"))
    return done.stdout


def applies(root: Path, patch: Path) -> bool:
    """対象の最上位から確かめる（サブフォルダで apply すると、対象外のパスが黙って読み飛ばされる）。"""
    top, place = root, []
    if is_git(root):
        top = Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").stdout.strip())).resolve()
        place = [] if top == root else [f"--directory={root.relative_to(top).as_posix()}"]
    return git(top, "apply", "--check", *place, str(patch), env=isolated(top)).returncode == 0


def relative_name(root: Path, raw: str) -> str:
    return str(resolve_inside(root, raw).relative_to(root))


def isolated(folder: Path) -> dict[str, str]:
    """上の階層にある別のリポジトリを、git に見つけさせない。"""
    return {"GIT_CEILING_DIRECTORIES": str(folder.parent)}


def _in_use(base: Path) -> bool:
    try:
        return time.time() - (base / "busy").stat().st_mtime <= _LOCK_STALE_SEC
    except OSError:
        return False


def acquire(base: Path) -> Path:
    """同じ複製を同時に使わせない。"""
    lock = base / "busy"
    if not _in_use(base):
        lock.unlink(missing_ok=True)  # 強制終了で残ったもの
    try:
        lock.touch(exist_ok=False)
    except FileExistsError as exc:
        raise BridgeError("busy", "この会話は別の依頼で使用中です。終わってから続けてください") from exc
    return lock


def save_session(base: Path, conversation: str, project: Path, files: list[str], role: str) -> None:
    data = {"conversation": conversation, "project": str(project), "files": files, "role": role}
    (base / "session.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_session(base: Path, project: Path) -> tuple[str, list[str], str | None]:
    """会話 ID・これまでに -f で見せたファイル・役割。"""
    try:
        data = json.loads((base / "session.json").read_text(encoding="utf-8"))
        conversation, owner = str(data["conversation"]), str(data["project"])
        files, role = [str(f) for f in data.get("files", [])], data.get("role")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RequestError("続ける会話の記録がありません。新しく依頼してください", "not_found") from exc
    if Path(owner) != project:
        raise RequestError(f"この会話は別のプロジェクトのものです: {owner}", "wrong_project")
    return conversation, files, role


def prune(cfg: Config, keep: Path) -> None:
    """期限を過ぎた複製を消す（窓口が作ったものだけ）。"""
    base = cfg.var / "work"
    limit = time.time() - cfg.work_days * 86400
    for path in base.iterdir() if base.is_dir() else []:
        if _in_use(path):
            continue
        try:
            if path != keep and (path / "session.json").stat().st_mtime < limit and not path.is_junction():
                remove_tree(path)
        except OSError:
            continue
