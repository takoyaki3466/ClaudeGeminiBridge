"""agy が起動する専用ツールのサーバー（MCP、stdio）。窓口が書いた設定の道具だけを出す。"""

from __future__ import annotations

import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # python -I で直接起動される
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridge.schema import RequestError
from bridge.security import child_env
from bridge.tools import Toolbox, search_main, syntax_main

_PROGRESS_SEC = 15


class Server:
    def __init__(self, box: Toolbox) -> None:
        self.box = box
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.active: dict[Any, threading.Event] = {}
        self.pool = ThreadPoolExecutor(4)

    def send(self, message: dict[str, Any]) -> None:
        text = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n"
        data = text.encode("utf-8", "replace")
        with self.lock:
            try:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            except OSError:
                self.closing.set()  # 相手がいなくなった

    def handle(self, message: Any) -> None:
        if not isinstance(message, dict):
            return
        method, ident = message.get("method"), message.get("id")
        raw = message.get("params")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if ident is None:
            if method == "notifications/cancelled" and (stop := self.active.get(params.get("requestId"))):
                stop.set()
            return
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": str(params.get("protocolVersion", "2025-06-18")),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "claude-gemini-bridge", "version": "1"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.box.listing()}
        elif method == "tools/call":
            self.active[ident] = threading.Event()
            self.pool.submit(self.call, ident, params)
            return
        else:
            self.send({"id": ident, "error": {"code": -32601, "message": f"unknown method: {method}"}})
            return
        self.send({"id": ident, "result": result})

    def call(self, ident: Any, params: dict[str, Any]) -> None:
        stop, finished = self.active[ident], threading.Event()
        token = (params.get("_meta") or {}).get("progressToken")
        if token is not None:
            threading.Thread(target=self.report, args=(token, finished), daemon=True).start()
        try:
            name, args = str(params.get("name")), params.get("arguments")
            text, ok = self.box.call(name, args, lambda: stop.is_set() or self.closing.is_set())
        except Exception as exc:  # noqa: BLE001  記録の失敗などでも、必ず返事をする
            text, ok = f"内部エラー: {type(exc).__name__}", False
        finished.set()
        self.active.pop(ident, None)
        self.send({"id": ident, "result": {"content": [{"type": "text", "text": text}], "isError": not ok}})

    def report(self, token: Any, finished: threading.Event) -> None:
        """長い処理の間、動いていることを知らせる。"""
        count = 0
        while not finished.wait(_PROGRESS_SEC):
            count += 1
            self.send(
                {"method": "notifications/progress", "params": {"progressToken": token, "progress": count}}
            )

    def serve(self) -> None:
        for line in sys.stdin.buffer:
            try:
                message = json.loads(line)
            except ValueError:
                self.send({"id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            self.handle(message)
        self.closing.set()  # agy が終わった。動いている処理も止める
        self.pool.shutdown(wait=True, cancel_futures=True)


def main(argv: list[str]) -> int:
    if argv[0] in ("--search", "--syntax"):
        data = json.loads(sys.stdin.buffer.read())
        try:
            text = search_main(data) if argv[0] == "--search" else syntax_main(data)
        except RequestError as exc:
            sys.stderr.buffer.write(exc.message.encode("utf-8", "replace"))
            return 2
        sys.stdout.buffer.write(text.encode("utf-8", "replace"))
        return 0
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    kept = child_env(spec["pass_env"])
    os.environ.clear()
    os.environ.update(kept)
    Server(Toolbox(spec)).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
