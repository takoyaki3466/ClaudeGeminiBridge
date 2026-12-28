"""子プロセスの実行。時間切れのときは、起動した子孫のプロセスごと止める。"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

_KEEP = 20_000_000
_POLL_SEC = 0.25


@dataclass
class ProcResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration: float
    cancelled: bool = False


def kill_pid(pid: int) -> None:
    """プロセスを、起動した子孫ごと止める。"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # もう終わっている


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    kill_pid(proc.pid)
    if proc.poll() is None:
        proc.kill()


def _drain(stream: IO[bytes], sink: bytearray, on_line: Callable[[bytes], None] | None = None) -> None:
    rest = b""
    while chunk := stream.read1(65536):  # type: ignore[attr-defined]
        if len(sink) < _KEEP:
            sink += chunk
        if on_line:
            *lines, rest = (rest + chunk).split(b"\n")
            for line in lines:
                on_line(line)


def run_process(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    stdin: bytes | None = None,
    *,
    cancelled: Callable[[], bool] | None = None,
    on_line: Callable[[bytes], None] | None = None,
    on_start: Callable[[int], None] | None = None,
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
        threading.Thread(target=_drain, args=(proc.stdout, out, on_line), daemon=True),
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
    if on_start:
        on_start(proc.pid)
    timed_out = stopped = False
    deadline = start + max(0.1, timeout)
    while True:
        try:
            left = max(0.01, deadline - time.monotonic())
            proc.wait(timeout=min(_POLL_SEC, left) if cancelled else left)
            break
        except subprocess.TimeoutExpired:
            stopped = bool(cancelled and cancelled())
            timed_out = not stopped and time.monotonic() >= deadline
            if stopped or timed_out:
                _kill_tree(proc)
                proc.wait(timeout=30)
                break
    for thread in threads:
        thread.join(timeout=5)
    return ProcResult(
        None if timed_out or stopped else proc.returncode,
        bytes(out).decode("utf-8", "replace"),
        bytes(err).decode("utf-8", "replace"),
        timed_out,
        time.monotonic() - start,
        stopped,
    )
