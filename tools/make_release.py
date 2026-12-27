"""公開版のフォルダと ZIP を dist/ に作る。

使い方: python tools/make_release.py [--out dist] [--message "コミットの説明"]
許可リストのファイルだけを使い、個人情報が1つでも見つかれば、何も書かずに失敗する。
push はしない。
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import install  # noqa: E402

NAME = "claude-gemini-bridge"
AUTHOR = "takoyaki3466"
AUTHOR_EMAIL = "takoyaki3466@users.noreply.github.com"
PUBLIC = [
    *install.PAYLOAD,
    ".gitattributes",
    ".gitignore",
    ".github/workflows/test.yml",
    "pyproject.toml",
    "tests/*.py",
    "tools/make_release.py",
]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PUBLIC_EMAIL = re.compile(
    r"@(?:[\w-]+\.)*(?:example\.com|users\.noreply\.github\.com)$|^noreply@anthropic\.com$"
)
USER_PATH = re.compile(r"(?i)(?:[a-z]:|/mnt/[a-z]|/[a-z])?[\\/]+(?:Users|home)[\\/]+(?!you\b|<|\{)[\w.-]+")


class ReleaseError(Exception):
    pass


def git(folder: Path, *args: str) -> str:
    command = ["git", "-C", str(folder), *args]
    # GIT_AUTHOR_EMAIL などは設定より優先されるので渡さない
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=env)
    if done.returncode:
        raise ReleaseError(f"git {args[0]} に失敗しました: {done.stderr.strip()}")
    return done.stdout


def private_words() -> set[str]:
    """この PC の利用者を表す語（中身はどこにも書き残さない）。"""
    words = {Path.home().name, getpass.getuser()}
    for args in (["config", "user.email"], ["log", "--format=%ae"]):
        done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
        words.update(done.stdout.split())
    return {w for w in words if len(w) >= 4 and w != AUTHOR and not PUBLIC_EMAIL.search(w)}


def inspect(files: dict[str, bytes], words: set[str]) -> list[str]:
    found = []
    for name, data in files.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            found.append(f"{name}: UTF-8 の文章ではありません")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if any(not PUBLIC_EMAIL.search(m) for m in EMAIL.findall(line)):
                found.append(f"{name}:{number}: メールアドレス")
            if USER_PATH.search(line):
                found.append(f"{name}:{number}: 個人のフォルダのパス")
            if any(re.search(rf"(?i)(?<!\w){re.escape(w)}(?!\w)", line) for w in words):
                found.append(f"{name}:{number}: この PC の利用者の名前かアドレス")
    return found


def collect() -> dict[str, bytes]:
    paths = install.collect(PUBLIC, ROOT)
    return {name: path.read_bytes().replace(b"\r\n", b"\n") for name, path in sorted(paths.items())}


def write_folder(folder: Path, files: dict[str, bytes], message: str) -> str:
    """公開用のフォルダを新しい中身にそろえ、公開用の履歴にコミットする。"""
    if (folder / ".git").is_dir():
        if git(folder, "status", "--porcelain").strip():
            raise ReleaseError(f"公開用のフォルダに、コミットしていない変更があります: {folder}")
        for name in git(folder, "ls-files", "-z").split("\0"):
            if name and name not in files:
                (folder / name).unlink()
    elif folder.exists() and any(folder.iterdir()):
        raise ReleaseError(f"git の履歴がないフォルダがあります。中身を確かめて、どけてください: {folder}")
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if not (folder / ".git").is_dir():
        git(folder, "init", "-q", "-b", "main")
    settings = {"user.name": AUTHOR, "user.email": AUTHOR_EMAIL, "core.autocrlf": "false"}
    for key, value in settings.items():  # このあと手で足すコミットにも、公開用の作者を使う
        git(folder, "config", key, value)
    git(folder, "add", "-A")
    tracked = set(filter(None, git(folder, "ls-files", "-z").split("\0")))
    if tracked != set(files):
        raise ReleaseError(f"履歴に入るファイルが許可リストと違います: {sorted(tracked ^ set(files))}")
    if git(folder, "status", "--porcelain").strip():
        git(folder, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
    return git(folder, "log", "-1", "--format=%h %an <%ae>").strip()


def write_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():  # 日時を固定し、同じ中身なら同じ ZIP にする
            info = zipfile.ZipInfo(f"{NAME}/{name}", (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公開版のフォルダと ZIP を作る（push はしない）")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--message", default=f"Release {install.VERSION}")
    args = parser.parse_args(argv)
    try:
        files = collect()
        found = inspect({**files, "--message": args.message.encode()}, private_words())
        if found:
            raise ReleaseError("個人情報の疑いがあるので、何も作っていません:\n" + "\n".join(found))
        if f"## {install.VERSION}" not in files["CHANGELOG.md"].decode("utf-8"):
            raise ReleaseError(f"CHANGELOG.md に {install.VERSION} の節がありません")
        folder = args.out.resolve() / NAME
        commit = write_folder(folder, files, args.message)
        archive = folder.with_name(f"{NAME}-{install.VERSION}.zip")
        write_zip(archive, files)
    except (ReleaseError, install.InstallError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    result = {"folder": str(folder), "zip": str(archive), "files": len(files), "commit": commit}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
