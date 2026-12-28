"""設定の読み込みと、保存先フォルダの決定。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import BridgeError

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    agy_command: list[str] | None = None
    model: str | None = None
    effort: str | None = None
    timeout_sec: dict[str, int] = field(
        default_factory=lambda: {"text": 180, "image": 300, "test": 600, "ask": 600}
    )
    limits: dict[str, int] = field(
        default_factory=lambda: {
            "max_file_chars": 40000,
            "max_prompt_bytes": 160000,
            "max_files": 50,
            "max_output_chars": 12000,
            "max_copy_files": 5000,
            "max_copy_mb": 300,
        }
    )
    max_retries: int = 2
    backoff_sec: list[float] = field(default_factory=lambda: [2.0, 6.0])
    image_backend: str = "agy"
    retention_days: int = 30
    work_days: int = 3
    parallel: int = 3
    pass_env: list[str] = field(default_factory=list)
    agent_tests: bool = False  # agy に登録済みのテストを実行させるか（config/local.json で決める）
    var: Path = ROOT / "var"
    projects_file: Path = ROOT / "config" / "projects.json"
    skills_file: Path = ROOT / "config" / "skills.json"
    brain: Path = field(default_factory=lambda: Path.home() / ".gemini" / "antigravity-cli" / "brain")


def load_config(path: Path | None = None) -> Config:
    path = path or ROOT / "config" / "config.json"
    try:
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
        cfg = Config()
        command = raw.get("agy_command")
        cfg.agy_command = [command] if isinstance(command, str) else command
        cfg.model = raw.get("model")
        cfg.effort = raw.get("effort")
        cfg.timeout_sec |= {k: int(v) for k, v in raw.get("timeout_sec", {}).items()}
        cfg.limits |= {k: int(v) for k, v in raw.get("limits", {}).items()}
        retry = raw.get("retry", {})
        cfg.max_retries = max(0, min(2, int(retry.get("max_retries", 2))))
        cfg.backoff_sec = [float(v) for v in retry.get("backoff_sec", [2, 6])] or [2.0]
        cfg.image_backend = str(raw.get("image_backend", "agy"))
        cfg.retention_days = int(raw.get("retention_days", 30))
        cfg.work_days = int(raw.get("work_days", 3))
        cfg.parallel = max(1, min(8, int(raw.get("parallel", 3))))
        cfg.pass_env = [str(v) for v in raw.get("pass_env", [])]
        cfg.skills_file = path.with_name("skills.json")
        for key in ("var", "projects_file", "skills_file", "brain"):
            if key in raw:
                setattr(cfg, key, Path(raw[key]))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise BridgeError(
            "bad_config", f"設定ファイルを読めません（{path}）: {exc}", "config_required"
        ) from exc
    _load_local(cfg, path.with_name("local.json"))
    return cfg


def _load_local(cfg: Config, path: Path) -> None:
    """端末ごとの設定（git 管理外）。"""
    if not path.is_file():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or not isinstance(raw.get("agent_tests", False), bool):
            raise ValueError("agent_tests は true か false にしてください")
    except (OSError, ValueError) as exc:
        raise BridgeError(
            "bad_config", f"設定ファイルを読めません（{path}）: {exc}", "config_required"
        ) from exc
    cfg.agent_tests = raw.get("agent_tests", False)
