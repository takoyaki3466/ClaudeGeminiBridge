"""利用枠の残りの表示と、画像の枠切れ（復帰時刻）の記録。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .agy import quick
from .config import Config
from .schema import BridgeError

EXHAUSTED = re.compile(
    r"(?i)resource.?exhausted|\b429\b|quota (?:exceeded|will reset)|exhausted your capacity"
)
_RESET = re.compile(r"(?i)reset (?:after|in) ((?:\d+(?:\.\d+)?[dhms])+)")
_UNIT = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def reset_after(text: str) -> timedelta | None:
    """「Your quota will reset after 4h56m28s」の待ち時間。"""
    found = _RESET.search(text)
    if not found:
        return None
    parts = re.findall(r"([\d.]+)([dhms])", found.group(1).lower())
    return timedelta(seconds=sum(float(n) * _UNIT[u] for n, u in parts))


def _file(cfg: Config) -> Path:
    return cfg.var / "image_quota.json"


def blocked_until(cfg: Config) -> datetime | None:
    try:
        until = datetime.fromisoformat(json.loads(_file(cfg).read_text(encoding="utf-8"))["until"])
        return until if until > datetime.now().astimezone() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _error(message: str, until: datetime | None) -> BridgeError:
    hint = "時間を空けてから頼むか、画像なしで続けてください"
    if until:
        hint = f"{until:%m/%d %H:%M} に復帰する見込みです。それまで画像は頼まないでください"
    return BridgeError("quota", message, hint=hint)


def check_image(cfg: Config) -> None:
    until = blocked_until(cfg)
    if until:
        raise _error(
            f"画像の利用枠を使い切っています（復帰 {until:%m/%d %H:%M}）。agy は呼んでいません", until
        )


def image_exhausted(cfg: Config, text: str) -> BridgeError | None:
    """画像の応答・記録が枠切れなら、復帰時刻を覚えてエラーを返す。"""
    if not EXHAUSTED.search(text):
        return None
    wait = reset_after(text)
    until = datetime.now().astimezone() + wait if wait else None
    if until:
        _file(cfg).write_text(json.dumps({"until": until.isoformat(timespec="seconds")}), encoding="utf-8")
    return _error("画像の利用枠を使い切りました", until)


def report(cfg: Config) -> dict[str, Any]:
    cfg.var.mkdir(parents=True, exist_ok=True)
    done = quick(cfg, "usage")
    if done.exit_code != 0:
        raise BridgeError(
            "usage_failed", "利用枠を読めませんでした: " + (done.stderr or done.stdout).strip()[-500:]
        )
    limits: list[dict[str, str | None]] = []
    for line in done.stdout.splitlines():
        cells = [c.strip() for c in line.split("\t")]
        if len(cells) >= 3:
            limits.append(
                {
                    "group": cells[0],
                    "limit": cells[1],
                    "remaining": cells[2],
                    "resets_at": _local(cells[3]) if len(cells) > 3 and cells[3] else None,
                }
            )
    until = blocked_until(cfg)
    return {"limits": limits, "image_blocked_until": until.isoformat(timespec="minutes") if until else None}


def _local(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().isoformat(timespec="minutes")
    except ValueError:
        return stamp
