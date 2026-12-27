"""パスの制限、機密の除外とマスク、再帰の検知、実行前後の照合。"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .schema import BridgeError, RequestError

DEPTH_ENV = "CLAUDE_GEMINI_BRIDGE_DEPTH"
MASK = "[MASKED]"

_SECRET_FILES = (
    ".env*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx", "*.ppk",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", "_netrc", ".npmrc", ".pypirc",
    ".git-credentials", "credentials", "credentials*.json", "client_secret*.json", "service-account*.json",
    "service_account*.json", "secrets.json", "secrets.y*ml", "secrets.toml", "oauth_creds.json", "token.json",
)  # fmt: skip
_SECRET_DIRS = {".ssh", ".aws", ".gnupg", ".azure", ".kube", ".git"}
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".gradle",
}  # fmt: skip
_SNAPSHOT_LIMIT = 50000

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_TOKENS = re.compile(
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bAIza[0-9A-Za-z_-]{35}"
    r"|\bya29\.[0-9A-Za-z_-]{20,}"
    r"|\bgh[pousr]_[0-9A-Za-z]{20,}"
    r"|\bgithub_pat_[0-9A-Za-z_]{20,}"
    r"|\bglpat-[0-9A-Za-z_-]{20,}"
    r"|\bsk-[0-9A-Za-z_-]{20,}"
    r"|\b[sr]k_(?:live|test)_[0-9A-Za-z]{16,}"
    r"|\bxox[abeoprs]-[0-9A-Za-z-]{10,}"
    r"|\beyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)(\s+)[0-9a-z+/._~=-]{16,}")
_URL_LOGIN = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://[^\s:/@]*:)[^\s/@]+(@)")
# 語の途中からは照合しない（空白のない長い行で、時間が文字数の2乗になるのを防ぐ）
_NAME = (
    r"(?<![\w.-])[\w.-]*(?:passw(?:or)?d|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
    r"[\w-]*"
)
_QUOTED = re.compile(rf"(?i)({_NAME}[\"']?\s*(?::=|=>|[:=])\s*)([\"'])(?:(?!\2)[^\r\n]){{6,}}\2")
_BARE = re.compile(
    rf"(?im)^([+\- ]?\s*(?:export\s+|set\s+)?{_NAME}\s*[:=]\s*)([^\s\"'(){{}}\[\];,]{{8,}})(?=[ \t]*\r?$)"
)
_SECRET_ENV = re.compile(r"(?i)(passw|secret|token|api_?key|access_?key|private_?key|credential)")


def is_secret_path(path: Path) -> bool:
    parts = [p.lower() for p in path.parts]
    if any(p in _SECRET_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], pattern) for pattern in _SECRET_FILES) if parts else False


def _env_secrets(env: Mapping[str, str]) -> list[str]:
    values = {
        v for k, v in env.items() if _SECRET_ENV.search(k) and len(v) >= 8 and not Path(v).is_absolute()
    }
    return sorted(values, key=len, reverse=True)


def mask(text: str, env: Mapping[str, str] | None = None) -> str:
    """機密の形をした値を伏せる。行番号がずれないよう、改行の数は保つ。"""
    for value in _env_secrets(os.environ if env is None else env):
        text = text.replace(value, MASK)
    text = _PEM.sub(lambda m: MASK + "\n" * m.group().count("\n"), text)
    text = _TOKENS.sub(MASK, text)
    text = _BEARER.sub(rf"\1\2{MASK}", text)
    text = _URL_LOGIN.sub(rf"\1{MASK}\2", text)
    text = _QUOTED.sub(rf"\1\2{MASK}\2", text)
    return _BARE.sub(rf"\1{MASK}", text)


def mask_tree(value: object) -> object:
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [mask_tree(v) for v in value]
    if isinstance(value, dict):
        return {k: mask_tree(v) for k, v in value.items()}
    return value


def child_env(pass_env: list[str]) -> dict[str, str]:
    """agy に渡す環境変数。機密らしい名前の変数は、設定で許可したもの以外を外す。"""
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k) or k in pass_env}
    env[DEPTH_ENV] = str(current_depth() + 1)
    return env


def current_depth() -> int:
    raw = os.environ.get(DEPTH_ENV, "0")
    return int(raw) if raw.isdigit() else 1


def block_recursion() -> None:
    if current_depth() >= 1:
        raise BridgeError("recursion_blocked", "窓口の中から窓口は呼べません（再帰呼び出しを遮断しました）")


def reject_odd_path(raw: str) -> None:
    if raw.startswith(("\\\\", "//")):
        raise RequestError(f"UNC・デバイスパスは使えません: {raw}", "path_denied")
    if ".." in re.split(r"[\\/]", raw):
        raise RequestError(f"パスに .. は使えません: {raw}", "path_denied")
    if ":" in re.sub(r"^[A-Za-z]:(?=[\\/])", "", raw):
        raise RequestError(f"パスに : は使えません: {raw}", "path_denied")


def resolve_project(raw: str) -> Path:
    reject_odd_path(raw)
    path = Path(raw)
    if not path.is_absolute() or not path.is_dir():
        raise RequestError(f"project は存在するフォルダの絶対パスにしてください: {raw}")
    real = path.resolve(strict=True)
    if str(real).startswith("\\\\"):
        raise RequestError(f"ネットワーク上のフォルダは使えません: {raw}", "path_denied")
    home = Path.home().resolve()
    if real == Path(real.anchor) or real == home or real in home.parents:
        raise RequestError(f"範囲が広すぎるため project にできません: {raw}", "path_denied")
    return real


def resolve_inside(root: Path, raw: str) -> Path:
    """root（実パス）の中にある既存のパスだけを返す。リンクで外へ出るものは拒否する。"""
    reject_odd_path(raw)
    path = Path(raw)
    joined = path if path.is_absolute() else root / path
    try:
        real = joined.resolve(strict=True)
    except OSError as exc:
        raise RequestError(f"ファイルが見つかりません: {raw}", "not_found") from exc
    if not real.is_relative_to(root):
        raise RequestError(f"対象リポジトリの外は参照できません: {raw}", "path_denied")
    return real


def git(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    """対象リポジトリの設定で外部コマンドが動かないようにして git を呼ぶ。"""
    cmd = ["git", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-C", str(root), *args]
    full = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    return subprocess.run(cmd, capture_output=True, env=full, stdin=subprocess.DEVNULL, timeout=120)


def is_git(root: Path) -> bool:
    try:
        return git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == b"true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def list_files(root: Path, own_var: Path | None = None) -> list[Path]:
    """git なら追跡中と未追跡（無視対象を除く）、git でなければ依存・キャッシュを除く全ファイル。"""
    if is_git(root):
        out = git(root, "ls-files", "-co", "--exclude-standard", "-z").stdout
        return [root / os.fsdecode(n) for n in sorted(set(out.split(b"\0"))) if n]
    found: list[Path] = []
    for base, dirs, names in os.walk(root):
        here = Path(base)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and here / d != own_var]
        found += [here / n for n in names]
        if len(found) > _SNAPSHOT_LIMIT:
            break
    return found


def snapshot(root: Path, own_var: Path | None = None) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    paths = list_files(root, own_var)
    git_dir = root / ".git"
    if git_dir.is_dir():
        paths += [git_dir / "HEAD", git_dir / "config", *(git_dir / "hooks").glob("*")]
    for path in paths[:_SNAPSHOT_LIMIT]:
        try:
            info = path.lstat()
        except OSError:
            continue
        result[path.relative_to(root).as_posix()] = (info.st_size, info.st_mtime_ns)
    return result


def changed(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
