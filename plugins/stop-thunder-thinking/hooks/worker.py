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
        "agent_id": {"type": ["string", "null"]}, "tool_use_id": {"type": ["string", "null"]},
        "cwd": {"type": "string"}, "tool_name": {"enum": ["Bash", "apply_patch"]},
        "tool_input": {"type": "object"}, "tool_response": {}},
        "required": ["hook_event_name", "session_id", "turn_id", "cwd", "tool_name", "tool_input"]}}


def dispatch(request, folder, connection=None):
    name, params = request["method"], request.get("params", {})
    if name == "initialize":
        version = params.get("protocolVersion", "2025-06-18")
        return {"protocolVersion": version, "capabilities": {"tools": {}},
<<<<<<< HEAD
                "serverInfo": {"name": "stop-thunder-local", "version": "2.4.0"}}
=======
                "serverInfo": {"name": "stop-thunder-local", "version": "2.2.0"}}
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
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
    tool_input = args.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        raise ValueError
    ev["tool_input"] = {name: tool_input[name] for name in ("command", "workdir", "cwd")
                        if isinstance(tool_input.get(name), str)}
    if not ev.get("agent_id"):
        ev.pop("agent_id", None)
    ev["_worker"] = True
<<<<<<< HEAD
    # When the host has no stable call id, only the async companion may
    # account for Post. A content hash cannot distinguish legitimate repeats.
    if (guard.lifecycle.RUNTIME.get("engine") == "mcp" and ev["hook_event_name"] == "PostToolUse"
            and not ev.get("tool_use_id")):
        result = {}
    else:
        result = guard.handle(ev, folder, time.time(), connection) or {}
=======
    result = guard.handle(ev, folder, time.time(), connection) or {}
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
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
