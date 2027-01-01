"""Bounded, digest-only session continuity and tool event ordering."""
import json
import os
import re
import time

from project import digest


FOLLOW = re.compile(
    r"^(?:(?:请|请你|那就|好[的吧]?[,， ]*)?(?:继续(?:吧|处理|修改|修复|排查|完成|执行|验证|刚才的任务)?|"
    r"还是(?:报错|失败|不行|有问题)|仍然?(?:报错|失败|不行)|接着(?:做|改|查)|"
    r"按(?:照)?(?:刚才|之前|上面|你)(?:说)?的(?:方案|建议|思路)(?:来|修改|执行|实现|处理|做)?|"
    r"keep going|continue|still (?:fails|broken|failing)))[。！!，,. ]*$", re.I)
SESSION_TTL = 3600
LATE_TTL = 90


def runtime():
    try:
        with open(os.path.join(os.path.dirname(__file__), "runtime.json"), "rb") as stream:
            info = json.load(stream)
        if info["engine"] in ("lite", "mcp", "command") and isinstance(info.get("latency"), dict):
            return info
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


RUNTIME = runtime()


def heartbeat(label):
    """Record only the timestamp of a successfully handled installed event."""
    if not RUNTIME:
        return
    try:
        home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        source = os.path.join(home, "stop-thunder-thinking-source")
        with open(os.path.join(source, ".stop-thunder-source"), "rb") as marker:
            if marker.read(32) != b"stop-thunder-local":
                return
        folder = os.path.join(source, "health")
        name = os.path.join(folder, label)
        try:
            os.utime(name, None)
        except FileNotFoundError:
            os.makedirs(folder, exist_ok=True)
            with open(name, "ab"):
                pass
    except (OSError, ValueError):
        pass


def prepare(db, now):
    db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, at REAL, owner TEXT, body TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS closed (id TEXT PRIMARY KEY, at REAL, body TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS timings (id TEXT PRIMARY KEY, at REAL, seconds INTEGER)")
    for table, ttl in (("sessions", SESSION_TTL), ("closed", LATE_TTL), ("timings", 86400*7)):
        db.execute(f"DELETE FROM {table} WHERE at<?", (now-ttl,))
        db.execute(f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} ORDER BY at DESC LIMIT -1 OFFSET 127)")


def scope(event):
    cwd = os.path.normcase(os.path.normpath(event.get("cwd") or "."))
    return digest(event["session_id"], event.get("agent_id"), cwd)


def previous(db, session):
    row = db.execute("SELECT body FROM sessions WHERE id=?", (session,)).fetchone()
    return json.loads(row[0]) if row else {}


def remember(db, key, state, now, create=False):
    if "session" not in state or state["mode"] == "观察" or state.get("passive"):
        return
    brief = {k: state[k] for k in ("tier", "mode", "task", "pending", "overflow", "late",
                                  "signal", "anchor") if k in state}
    values = (now, key, json.dumps(brief), state["session"])
    if create:
        db.execute("INSERT OR REPLACE INTO sessions(at,owner,body,id) VALUES(?,?,?,?)", values)
    else:
        db.execute("UPDATE sessions SET at=?,owner=?,body=? WHERE id=? AND owner=?", (*values, key))


def wait_for_results(db, key):
    # Stop runs in a separate process. Never wait with a write transaction open.
    deadline = time.monotonic() + .20
    while time.monotonic() < deadline:
        row = db.execute("SELECT body FROM turns WHERE id=?", (key,)).fetchone()
        if not row or not json.loads(row[0]).get("inflight"):
            return
        time.sleep(.01)


def call_id(event):
    uid = event.get("tool_use_id")
    if isinstance(uid, str) and uid:
        return digest(uid)


def begin(state, uid):
    if uid:
        active = state.setdefault("inflight", {})
        if len(active) >= 64:
            active.pop(next(iter(active)))
            state["incomplete"] = True
        state["seq"] = state.get("seq", 0) + 1
        active[uid] = state["seq"]


def accept(state, uid, event):
    """Process one Post per tool call, even with MCP and asynchronous fallback racing."""
    if not uid:
        return True
    done = state.setdefault("done", [])
    if uid in done:
        return False
    state["done"] = (done + [uid])[-128:]
    seq = state.get("inflight", {}).pop(uid, None)
    if seq is None:
        return True
    info = event.get("tool_input") or {}
    cwd = info.get("workdir") or info.get("cwd") or event.get("cwd") or "."
    if not os.path.isabs(cwd) and event.get("cwd"):
        cwd = os.path.join(event["cwd"], cwd)
    ident = digest(os.path.normcase(os.path.normpath(cwd)), (info.get("command") or "").strip())
    latest = state.setdefault("latest", {})
    if seq < max(latest.get(ident, 0), state.get("patch_seq", 0)):
        state["stale"] = state.get("stale", 0) + 1
        return False
    if len(latest) >= 64 and ident not in latest:
        latest.pop(next(iter(latest)))
    latest[ident] = seq
    return True


def close(db, key, state, now):
    db.execute("DELETE FROM turns WHERE id=?", (key,))
    if state.get("passive") or state["mode"] == "观察":
        return
    remember(db, key, state, now)
    if state["stats"]:
        timing = digest(state["project"], state["task"], state["tier"])
        prior = db.execute("SELECT seconds FROM timings WHERE id=?", (timing,)).fetchone()
        if prior:
            state["prior_seconds"] = prior[0]
        db.execute("INSERT OR REPLACE INTO timings VALUES(?,?,?)",
                   (timing, now, max(0, int(now-state["start"]))))
    # A late Post can amend the next turn's advice, never emit a second Stop.
    db.execute("INSERT OR REPLACE INTO closed VALUES(?,?,?)", (key, now, json.dumps(state)))


def amend(db, key, state, seen_at):
    state["late"] = state.get("late", 0) + 1
    db.execute("UPDATE closed SET body=? WHERE id=?", (json.dumps(state), key))
    row = db.execute("SELECT owner,body FROM sessions WHERE id=?", (state.get("session"),)).fetchone()
    if not row:
        return
    if row[0] == key:
        remember(db, key, state, seen_at)
        return
    # A follow-up can be submitted while the old async callback is starting.
    # Never remove a newer failure or override a completed recheck.
    current = json.loads(row[1])
    if current["task"] != state["task"]:
        return
    active = db.execute("SELECT body FROM turns WHERE id=?", (row[0],)).fetchone()
    if not active:
        return
    latest = json.loads(active[0])
    latest["late"] = latest.get("late", 0) + 1
    check = state.get("_check_key")
    if check in state.get("pending", {}) and check not in latest.get("resolved", []):
        pending = latest.setdefault("pending", {})
        if check in pending or len(pending) < 24:
            pending.setdefault(check, state["pending"][check])
        else:
            latest["overflow"] = True
        if state.get("anchor", [None])[-1] == check and pending.get(check) == state["pending"][check]:
            latest.setdefault("anchor", state["anchor"])
        latest.update(phase="验证", verification="原失败待复测")
    db.execute("UPDATE turns SET body=? WHERE id=?", (json.dumps(latest), row[0]))
