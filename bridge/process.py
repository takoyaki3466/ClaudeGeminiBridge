"""子プロセスの実行。時間切れのときは、起動した子孫のプロセスごと止める。"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO

_KEEP = 20_000_000


@dataclass
class ProcResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration: float


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30)
    else:
        os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        proc.kill()


def _drain(stream: IO[bytes], sink: bytearray) -> None:
    while chunk := stream.read1(65536):  # type: ignore[attr-defined]
        if len(sink) < _KEEP:
            sink += chunk


def run_process(
    argv: list[str], cwd: Path, env: dict[str, str], timeout: float, stdin: bytes | None = None
) -> ProcResult:
    """生の出力はメモリだけに置く（マスク前の内容をディスクに書かない）。"""
    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=sys.platform != "win32",
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    out, err = bytearray(), bytearray()
    assert proc.stdout and proc.stderr  # noqa: S101  PIPE を指定しているので必ずある
    threads = [
        threading.Thread(target=_drain, args=(proc.stdout, out), daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True),
    ]
    if stdin is not None and proc.stdin:
        pipe, payload = proc.stdin, stdin

        def feed() -> None:
            try:
                pipe.write(payload)
                pipe.close()
            except OSError:
                pass  # 子が先に終わった。結果は終了コードと出力で判断する

        threads.append(threading.Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        proc.wait(timeout=max(0.1, timeout))
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        proc.wait(timeout=30)
    for thread in threads:
        thread.join(timeout=5)
    return ProcResult(
        None if timed_out else proc.returncode,
        bytes(out).decode("utf-8", "replace"),
        bytes(err).decode("utf-8", "replace"),
        timed_out,
        time.monotonic() - start,
    )
