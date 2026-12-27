"""画像生成のバックエンド。新しいものは BACKENDS に関数を足す。"""

from __future__ import annotations

import shutil
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import quota
from .agy import TRANSIENT, ask, transcript
from .config import ROOT, Config
from .schema import BridgeError, ImageOptions, Request, RequestError
from .security import is_secret_path, mask, reject_odd_path, resolve_inside
from .store import Job, record_saved

_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
_MAX_REFERENCE = 20_000_000
_MAX_REFERENCES = 4


def image_info(path: Path) -> tuple[str, int, int] | None:
    """中身から形式と大きさを読む。画像でなければ None。"""
    data = path.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return "png", width, height
    if data.startswith(b"\xff\xd8"):
        pos = 2
        while pos + 9 <= len(data) and data[pos] == 0xFF:
            marker = data[pos + 1]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
                return "jpg", width, height
            pos += 2 + int(struct.unpack(">H", data[pos + 2 : pos + 4])[0])
        return "jpg", 0, 0
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", 0, 0
    return None


def _copy_references(job: Job, root: Path, names: list[str]) -> list[str]:
    if len(names) > _MAX_REFERENCES:
        raise RequestError(f"参照画像は {_MAX_REFERENCES} 枚までです")
    copied: list[str] = []
    for i, raw in enumerate(names, 1):
        real = resolve_inside(root, raw)
        if (
            is_secret_path(real.relative_to(root))
            or not real.is_file()
            or real.stat().st_size > _MAX_REFERENCE
        ):
            raise RequestError(f"参照画像に使えません: {raw}")
        if image_info(real) is None:
            raise RequestError(f"PNG・JPEG・WebP の画像ではありません: {raw}")
        name = f"reference_{i}{real.suffix.lower()}"
        shutil.copyfile(real, job.agy_cwd / name)
        copied.append(name)
    return copied


def _with_agy(
    cfg: Config, job: Job, root: Path, req: Request, timeout: float
) -> tuple[list[Path], list[str]]:
    opts = req.options.image
    refs = _copy_references(job, root, opts.references)
    prompt = (ROOT / "prompts" / "image.md").read_text(encoding="utf-8")
    prompt = prompt.replace("{count}", str(opts.count)).replace("{name}", opts.name)
    if opts.aspect_ratio:
        prompt += f"- 縦横比は {opts.aspect_ratio} にしてください。\n"
    if opts.size:
        prompt += f"- 大きさは {opts.size} ピクセルを目安にしてください。\n"
    if refs:
        paths = "、".join(str(job.agy_cwd / name) for name in refs)
        prompt += f"- 参照画像: {paths}\n"
        prompt += "- 参照画像は読み取らず、パスを画像生成の ImagePaths にそのまま渡してください。\n"
    if opts.photo:
        prompt += (ROOT / "prompts" / "photo.md").read_text(encoding="utf-8")
    prompt += "\n## 作る画像\n" + mask(req.prompt)
    started = time.time()
    try:
        answer = ask(cfg, job, prompt, None, timeout, req.options.model, req.options.effort)
    except BridgeError as exc:
        # 本体の枠切れは画像の枠とは別。生成の記録に残っているときだけ、画像の枠切れとして扱う
        raise quota.image_exhausted(cfg, _errors(cfg, job, started)) or exc from exc
    found: list[Path] = []
    for conversation in answer.conversations:
        folder = cfg.brain / Path(conversation).name
        if folder.is_dir():
            found += [
                p
                for p in folder.rglob("*")
                if p.suffix.lower() in _TYPES and p.stat().st_mtime >= started - 2
            ]
    unique = sorted(set(found), key=lambda p: p.stat().st_mtime)
    exhausted = quota.image_exhausted(
        cfg, _errors(cfg, job, started) + ("" if unique else "\n" + answer.response)
    )
    if exhausted and not unique:
        raise exhausted
    if exhausted:
        answer.warnings.append(f"{exhausted.message}。{exhausted.hint}")
    if not unique and TRANSIENT.search(answer.response):
        raise BridgeError(
            "transient",
            "画像生成のサーバーが一時的に使えません: " + answer.response.strip()[:500],
            hint="時間を空けて、もう一度だけ試してください",
        )
    if not unique:
        raise BridgeError(
            "image_not_created",
            "agy は画像を作りませんでした: " + answer.response.strip()[:500],
            "unsupported",
            "agy の画像生成が使えるプランか、内容が拒否されていないかを確かめてください",
        )
    return unique, answer.warnings


def _errors(cfg: Config, job: Job, since: float) -> str:
    rows = [row for c in job.conversations for row in transcript(cfg, c, since)]
    return "\n".join(str(row.get("error")) for row in rows if row.get("status") == "ERROR")


def _destination(root: Path, opts: ImageOptions) -> tuple[Path, str] | None:
    """-o の保存先（フォルダと、拡張子を除いた名前）。対象リポジトリの中だけを許す。"""
    if opts.save_to is None:
        return None
    raw = opts.save_to
    reject_odd_path(raw)
    target = Path(raw) if Path(raw).is_absolute() else root / raw
    is_folder = raw.endswith(("/", "\\")) or target.is_dir()
    folder = (target if is_folder else target.parent).resolve()
    if not folder.is_relative_to(root) or ".git" in (p.lower() for p in folder.relative_to(root).parts):
        raise RequestError(f"保存先は対象リポジトリの中にしてください: {raw}", "path_denied")
    if not is_folder and target.suffix.lower() not in {*_TYPES, ""}:
        raise RequestError(f"保存先の拡張子は .png・.jpg・.webp にしてください: {raw}")
    stem = opts.name if is_folder else target.stem
    for number in range(opts.count + 1):
        name = stem if number == 0 else f"{stem}_{number}"
        taken = [name + ext for ext in _TYPES if (folder / (name + ext)).exists()]
        if taken:
            raise RequestError(
                f"保存先に同じ名前のファイルがあります（上書きしません）: {taken[0]}", "exists"
            )
    return folder, stem


def _save_copy(cfg: Config, source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    record_saved(cfg, target)
    with target.open("xb") as fh:
        fh.write(source.read_bytes())


Backend = Callable[[Config, Job, Path, Request, float], tuple[list[Path], list[str]]]
BACKENDS: dict[str, Backend] = {"agy": _with_agy}


def generate(
    cfg: Config, job: Job, root: Path, req: Request, timeout: float
) -> tuple[dict[str, Any], list[str]]:
    if cfg.image_backend == "none":
        raise BridgeError(
            "image_not_configured",
            "画像生成のバックエンドが設定されていません",
            "config_required",
            'config/config.json の image_backend を "agy" にしてください',
        )
    backend = BACKENDS.get(cfg.image_backend)
    if backend is None:
        raise BridgeError(
            "image_backend_unknown", f"未対応のバックエンドです: {cfg.image_backend}", "unsupported"
        )
    destination = _destination(root, req.options.image)
    quota.check_image(cfg)
    sources, warnings = backend(cfg, job, root, req, timeout)
    opts = req.options.image
    images: list[dict[str, Any]] = []
    for source in sources:
        info = image_info(source)
        if info is None:
            warnings.append(f"画像として読めないファイルを除きました: {source.name}")
            continue
        kind, width, height = info
        suffix = f"_{len(images) + 1}" if len(sources) > 1 else ""
        target = job.artifact_dir() / f"{opts.name}{suffix}.{kind}"
        shutil.copyfile(source, target)
        job.artifacts.append(str(target))
        image = {"path": str(target), "format": kind, "width": width, "height": height}
        if destination:
            saved = destination[0] / f"{destination[1]}{suffix}.{kind}"
            try:
                _save_copy(cfg, target, saved)
                image["saved_to"] = str(saved)
            except OSError as exc:
                warnings.append(f"保存先に書けませんでした（画像は path にあります）: {exc}")
        images.append(image)
        if opts.size and opts.size != f"{width}x{height}":
            warnings.append(
                f"指定の大きさ {opts.size} と違います（{width}x{height}）。必要なら変換してください"
            )
    if not images:
        raise BridgeError("image_invalid", "生成されたファイルを画像として読めませんでした")
    wanted = Path(opts.save_to or "").suffix.lower().replace("jpeg", "jpg")
    if wanted and any(f".{i['format']}" != wanted for i in images):
        warnings.append(f"agy が作った形式に合わせ、{wanted} でなく .{images[0]['format']} で保存しました")
    if len(images) != opts.count:
        warnings.append(f"指定の {opts.count} 枚に対して {len(images)} 枚できました")
    return {"images": images, "image_backend": cfg.image_backend}, warnings
