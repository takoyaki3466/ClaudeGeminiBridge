"""添付ファイルと差分の収集。機密の除外・マスク・上限の管理を行う。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .schema import RequestError
from .security import git, is_git, is_secret_path, mask, resolve_inside


@dataclass
class Context:
    sections: list[tuple[str, str]] = field(default_factory=list)
    line_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    truncated: list[str] = field(default_factory=list)

    def render(self) -> str:
        return "\n\n".join(
            f"<<<添付開始 {name}>>>\n{body}\n<<<添付終了 {name}>>>" for name, body in self.sections
        )


def clip(text: str, limit: int) -> tuple[str, bool]:
    """先頭7割と末尾3割を残して切り詰める。"""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.7)
    tail = limit - head
    return f"{text[:head]}\n…（{len(text) - limit} 文字を省略）…\n{text[-tail:]}", True


def clip_bytes(text: str, limit: int) -> tuple[str, bool]:
    size = len(text.encode("utf-8", "replace"))
    if size <= limit:
        return text, False
    chars = max(200, int(len(text) * limit / size) - 60)
    while True:
        cut, _ = clip(text, chars)
        if len(cut.encode("utf-8", "replace")) <= limit or chars <= 200:
            return cut, True
        chars = max(200, int(chars * 0.9))


def decode(data: bytes) -> tuple[str, str] | None:
    """文字と、書き戻すときの文字コード。バイナリなら None。"""
    for bom, codec in ((b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig")):
        if data.startswith(bom):
            return data.decode(codec, "replace"), codec
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp932", "replace"), "cp932"


def read_text(path: Path) -> str | None:
    """文字のファイルだけを読む。バイナリなら None。"""
    decoded = decode(path.read_bytes())
    return decoded[0] if decoded else None


def _number(text: str) -> str:
    return "\n".join(f"{i:>5}| {line}" for i, line in enumerate(text.splitlines(), 1))


def add_files(ctx: Context, cfg: Config, root: Path, names: list[str], numbered: bool) -> None:
    limit = cfg.limits["max_files"]
    if len(names) > limit:
        ctx.warnings.append(f"ファイルが {len(names)} 件あるため、先頭の {limit} 件だけを添付しました")
    for raw in names[:limit]:
        real = resolve_inside(root, raw)
        rel = real.relative_to(root)
        name = rel.as_posix()
        if is_secret_path(rel) or is_secret_path(Path(raw.replace("\\", "/"))):
            ctx.warnings.append(f"機密の可能性があるため添付しませんでした: {name}")
            continue
        if not real.is_file():
            raise RequestError(f"files にはファイルを指定してください（フォルダは不可）: {raw}")
        text = read_text(real)
        if text is None:
            ctx.warnings.append(f"バイナリのため添付しませんでした: {name}")
            continue
        text = mask(text)
        ctx.line_counts[name] = len(text.splitlines())
        body, cut = clip(_number(text) if numbered else text, cfg.limits["max_file_chars"])
        if cut:
            ctx.truncated.append(name)
            ctx.warnings.append(f"上限を超えたため一部を省略しました: {name}")
        ctx.sections.append((f"ファイル {name}", body))


def verify_ref(root: Path, ref: str) -> str:
    if ref.startswith("-") or any(c.isspace() or ord(c) < 32 for c in ref):
        raise RequestError(f"基準の指定が正しくありません: {ref}")
    if not is_git(root):
        raise RequestError("対象が git リポジトリでないため、差分を取れません", "not_git")
    done = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")
    if done.returncode != 0:
        raise RequestError(f"基準が見つかりません: {ref}", "not_found")
    return done.stdout.decode("ascii").strip()


def add_diff(ctx: Context, cfg: Config, root: Path, ref: str) -> list[str]:
    """基準と作業ツリーの差分を、ファイルごとに集める。未追跡の新しいファイルは全文を添える。"""
    commit = verify_ref(root, ref)
    listed = git(root, "diff", "--name-only", "--no-renames", "--relative", "-z", commit).stdout.split(b"\0")
    names = [os.fsdecode(n) for n in listed if n]
    fresh = git(root, "ls-files", "-o", "--exclude-standard", "-z").stdout.split(b"\0")
    new_names: list[str] = []
    for name in (os.fsdecode(n) for n in fresh if n):
        path = root / name
        if path.is_file() and path.resolve().is_relative_to(root):
            new_names.append(name)
        else:
            ctx.warnings.append(f"未追跡の項目を除きました（入れ子のリポジトリか、外へのリンク）: {name}")
    limit = cfg.limits["max_files"]
    if len(names) > limit:
        ctx.warnings.append(f"変更が {len(names)} 件あるため、先頭の {limit} 件の差分だけを添付しました")
    parts: list[str] = []
    for name in names[:limit]:
        if is_secret_path(Path(name)):
            ctx.warnings.append(f"機密の可能性があるため差分から除きました: {name}")
            continue
        args = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--relative")
        text = git(root, "diff", *args, commit, "--", f":(literal){name}").stdout.decode("utf-8", "replace")
        body, cut = clip(mask(text), cfg.limits["max_file_chars"])
        if cut:
            ctx.truncated.append(name)
            ctx.warnings.append(f"上限を超えたため差分の一部を省略しました: {name}")
        parts.append(body)
        path = root / name
        if path.is_file() and not path.is_symlink():
            ctx.line_counts.setdefault(name, len((read_text(path) or "").splitlines()))
    if parts:
        ctx.sections.append((f"差分 {ref} から現在まで", "\n".join(parts)))
    if new_names:
        add_files(ctx, cfg, root, new_names, numbered=True)
    if not names and not new_names:
        ctx.warnings.append(f"{ref} からの変更はありません")
    return names + new_names
