"""偽の agy。FAKE_AGY_MODE に従って、応答・異常を再現する。"""

import json
import os
import struct
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MODE = os.environ.get("FAKE_AGY_MODE", "ok")
ARGS = sys.argv[1:]


def emit(event: dict[str, Any]) -> None:
    sys.stdout.buffer.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
    sys.stdout.buffer.flush()


def sample(schema: dict[str, Any]) -> object:
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema["type"]
    if kind == "object":
        return {k: sample(v) for k, v in schema["properties"].items()}
    if kind == "array":
        return [sample(schema["items"])]
    return {"string": "見本", "integer": 1, "number": 1, "boolean": True}[kind]


def finish(status: str = "SUCCESS", response: str = "", code: int = 0, **extra: object) -> None:
    result = {"conversation_id": "conv-1", "status": status, "response": response, **extra}
    emit({"event": "result", "result": result})
    sys.exit(code)


if ARGS == ["--version"]:
    print("9.9.9-fake")
    sys.exit(0)
if ARGS[:2] == ["login", "--status"]:
    print("Signed in as someone@example.com (Google OAuth).")
    sys.exit(0)

if ARGS == ["usage"]:
    print("Gemini Models\tWeekly Limit Remaining\t94%\t2027-01-01T17:00:24Z")
    print("Claude and GPT models\tFive Hour Limit Remaining\t100%\t")
    sys.exit(0)

message = json.loads(sys.stdin.buffer.readline())
prompt = message["message"]["content"]
record = os.environ.get("FAKE_AGY_RECORD")
if record:
    settings = json.loads(Path(ARGS[ARGS.index("--settings") + 1]).read_text(encoding="utf-8"))
    info = {
        "prompt": prompt,
        "args": ARGS,
        "settings": settings,
        "cwd": str(Path.cwd()),
        "cwd_files": [p.name for p in Path.cwd().iterdir()],
        "env": dict(os.environ),
    }
    with Path(record).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(info, ensure_ascii=False) + "\n")

Path(ARGS[ARGS.index("--log-file") + 1]).write_text("login someone@example.com", encoding="utf-8")
first_try = MODE == "transient_once" and not Path(os.environ["FAKE_AGY_MARKER"]).exists()
emit({"event": "init", "conversation_id": "conv-0" if first_try else "conv-1", "init": {}})


def tool(path: str, state: str = "DONE") -> None:
    info = {"name": "read_file", "parameters": {"Path": path}}
    step = {"state": state, "step_type": "tool", "tool_name": "read_file", "tool_info": info}
    emit({"event": "step_update", "step_update": step})


def transcript(conversation: str, *rows: dict[str, Any]) -> None:
    folder = Path(os.environ["FAKE_AGY_BRAIN"]) / conversation / ".system_generated" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    text = "".join(json.dumps({"created_at": now, **row}) + "\n" for row in rows)
    (folder / "transcript.jsonl").write_text(text, encoding="utf-8")


if MODE == "edit":  # FAKE_AGY_EDIT: {名前: 新しい内容。null なら消す}
    for name, text in json.loads(os.environ["FAKE_AGY_EDIT"]).items():
        target = Path.cwd() / name
        if text is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
    finish(response="編集しました")
if MODE == "tools":  # FAKE_AGY_CALLS: [[道具の名前, 引数], ...]
    config = json.loads((Path.cwd().parent / ".agents/plugins/bridge/mcp_config.json").read_text("utf-8"))
    entry = config["mcpServers"]["tools"]
    argv = [entry["command"], *entry["args"]]
    server = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=Path.cwd().parent)
    assert server.stdin and server.stdout

    def rpc(ident: int, method: str, **params: Any) -> dict[str, Any]:
        assert server.stdin and server.stdout
        body = {"jsonrpc": "2.0", "id": ident, "method": method, "params": params}
        server.stdin.write(json.dumps(body).encode() + b"\n")
        server.stdin.flush()
        while True:
            answer: dict[str, Any] = json.loads(server.stdout.readline())
            if answer.get("id") == ident:
                return answer

    replies: list[Any] = [
        rpc(1, "server/discover"),
        rpc(2, "initialize", protocolVersion="2025-11-25"),
        rpc(3, "tools/list"),
    ]
    for number, (name, arguments) in enumerate(json.loads(os.environ["FAKE_AGY_CALLS"]), 4):
        used = {"ServerName": "bridge_tools", "ToolName": name, "Arguments": arguments}
        step = {"step_type": "tool", "tool_name": "call_mcp_tool", "tool_info": {"parameters": used}}
        emit({"event": "step_update", "step_update": {**step, "state": "RUNNING"}})
        replies.append(rpc(number, "tools/call", name=name, arguments=arguments))
        emit({"event": "step_update", "step_update": {**step, "state": "DONE"}})
    server.stdin.close()
    server.wait(20)
    finish(response=json.dumps(replies, ensure_ascii=False))
if MODE in ("read", "read_denied", "read_hang"):
    tool(os.environ["FAKE_AGY_PATH"], "ERROR" if MODE == "read_denied" else "DONE")
    if MODE == "read_hang":
        time.sleep(60)
    finish(response="読みました")
if MODE == "sub_read":  # サブエージェントが読んだものは、記録にだけ残る
    call = {"name": "read_file", "args": {"Path": json.dumps(os.environ["FAKE_AGY_PATH"])}}
    status = os.environ.get("FAKE_AGY_STATUS", "DONE")
    transcript("conv-1", {"status": "DONE", "tool_calls": [call]}, {"status": status})
    finish(response="読みました")
if MODE == "long":
    finish(response="長い回答" * 5000)
if MODE == "image_quota":
    wait = "RESOURCE_EXHAUSTED (code 429): Your quota will reset after 4h56m28s."
    transcript("conv-1", {"status": "ERROR", "error": wait})
    finish(response="枠を超えたため作れませんでした")
if MODE == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(os.environ["FAKE_AGY_PID"]).write_text(str(child.pid))
    time.sleep(60)
if MODE == "transient_once":
    marker = Path(os.environ["FAKE_AGY_MARKER"])
    if not marker.exists():
        marker.write_text("1")
        finish("ERROR", error="503 Service Unavailable", code=1)
if MODE == "transient":
    finish("ERROR", error="503 Service Unavailable", code=1)
if MODE == "auth":
    print("authentication required", file=sys.stderr)
    sys.exit(1)
if MODE == "quota":
    finish("ERROR", error="429 RESOURCE_EXHAUSTED: quota exceeded", code=1)
if MODE == "broken":
    finish(response="JSON ではない普通の文章です。password = 'hunter2hunter2'")
if MODE == "garbage":
    sys.stdout.write("not json at all\n")
    sys.exit(0)
if MODE == "touch":
    Path(os.environ["FAKE_AGY_TOUCH"]).write_text("changed", encoding="utf-8")
if MODE == "image":
    folder = Path(os.environ["FAKE_AGY_BRAIN"]) / "conv-sub"
    folder.mkdir(parents=True, exist_ok=True)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", 64, 32)
        + b"\x08\x02\0\0\0"
    )
    (folder / "icon_1.png").write_bytes(png)
    sub = {"subagents": [{"type_name": "image-generator", "conversation_id": "conv-sub"}]}
    emit(
        {
            "event": "step_update",
            "step_update": {"state": "DONE", "step_type": "subagent", "subagent_info": sub},
        }
    )
    finish(response="保存しました")
if MODE == "denied":
    emit(
        {
            "event": "step_update",
            "step_update": {"state": "ERROR", "step_type": "tool", "tool_name": "run_command"},
        }
    )

if MODE == "image_busy":
    finish(response="作れませんでした: HTTP 503 No capacity available")
if "--json-schema" not in ARGS:
    finish(response="画像は作れません")
schema = json.loads(Path(ARGS[ARGS.index("--json-schema") + 1]).read_text(encoding="utf-8"))
data = sample(schema)
override = os.environ.get("FAKE_AGY_DATA")
if override:
    data |= json.loads(override)
if MODE == "in_text":
    finish(response="結果です。\n" + json.dumps(data, ensure_ascii=False))
finish(response=json.dumps(data), structured_output=data)
