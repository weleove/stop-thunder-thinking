"""Optional persistent, local stdio transport for the two high-frequency hooks."""
import json
import os
import sys
import time
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guard

TOOL = {
    "name": "on_event",
    "description": "Internal callback for Codex tool hooks only. Do not call manually.",
    "inputSchema": {"type": "object", "properties": {
        "hook_event_name": {"enum": ["PreToolUse", "PostToolUse"]},
        "session_id": {"type": "string"}, "turn_id": {"type": "string"},
        "cwd": {"type": "string"}, "tool_name": {"enum": ["Bash", "apply_patch"]},
        "tool_input": {"type": "object"}, "tool_response": {}},
        "required": ["hook_event_name", "session_id", "turn_id", "cwd", "tool_name", "tool_input"]}}


def dispatch(request, folder, connection=None):
    name, params = request["method"], request.get("params", {})
    if name == "initialize":
        version = params.get("protocolVersion", "2025-06-18")
        return {"protocolVersion": version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "stop-thunder-local", "version": "2.2.0"}}
    if name == "ping":
        return {}
    if name == "tools/list":
        return {"tools": [TOOL]}
    if name != "tools/call" or params.get("name") != "on_event":
        raise LookupError
    args = params["arguments"]
    if args.get("hook_event_name") not in ("PreToolUse", "PostToolUse") or args.get("tool_name") not in ("Bash", "apply_patch"):
        raise ValueError
    ev = {k: args[k] for k in TOOL["inputSchema"]["properties"] if k in args}
    ev["tool_input"] = {"command": args["tool_input"].get("command", "")}
    ev["_worker"] = True
    result = guard.handle(ev, folder, time.time(), connection) or {}
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result}


def serve():
    folder = os.environ.get("PLUGIN_DATA")
    connection = None
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            if len(line) > 5 * 1024 * 1024:
                raise ValueError
            request = json.loads(line)
            if "id" not in request:
                continue
            reply["id"] = request["id"]
            if connection is None and folder and os.path.isabs(folder) and request.get("method") == "tools/call":
                connection = guard.connect(folder)
            reply["result"] = dispatch(request, folder, connection)
        except LookupError:
            reply["error"] = {"code": -32601, "message": "Unknown method or tool"}
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error, RecursionError):
            reply["error"] = {"code": -32602, "message": "Invalid event or storage unavailable"}
        print(json.dumps(reply), flush=True)
    if connection:
        connection.close()


if __name__ == "__main__":
    serve()
