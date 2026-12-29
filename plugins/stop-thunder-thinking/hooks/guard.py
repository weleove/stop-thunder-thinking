"""Local Codex hook. Never run tool input or pass it back as instructions."""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing

# Thresholds are checkpoints, never limits on work or time available.
MODES = {"默认": (6, 16, 300), "快修": (4, 10, 150), "深查": (12, 32, 720),
         "观察": (6, 16, 300)}
TAG = re.compile(r"^\s*(?:\[(快修|深查|观察|关闭提速|统计)\]|【(快修|深查|观察|关闭提速|统计)】)")
CODE = re.compile(r"修复|改动|代码|项目|仓库|测试|实现|排查|调试|报错|崩溃|脚本|插件|函数|编译|构建|开发|接口|优化|重构|部署|前端|后端|文件|"
                  r"\b(?:fix|build|implement|repo|code|test|error|debug|refactor|bug|patch|lint|crash)\b", re.I)
READ = re.compile(r"^(?:rg|findstr|grep|git\s+(?:status|diff|log|show|grep|ls-files)|"
                  r"get-(?:childitem|content|location|item|command)|select-string|"
                  r"ls|dir|pwd|cat|head|tail|type|sed|gci|gc|tree|where(?:\.exe)?)\b", re.I)
# Deliberately small allowlist. No pipes, redirects, globs, variables or dynamic files.
SIMPLE = re.compile(
    r"""^(?:cat|type|(?:get-content|gc)(?:\s+-(?:raw|encoding\s+utf-?8|(?:literal)?path))*)"""
    r"""\s+(?P<q>['"]?)(?P<file>[\w./\\-]+\.(?:[cm]?[jt]sx?|vue|svelte|py|go|rs|java|kt|cpp|c|h|cs|rb|php|swift|dart|css|scss|html|sql|md|toml|yaml|yml))(?P=q)"""
    r"""(?:\s+-(?:raw|encoding\s+utf-?8))*$""", re.I)
FAILED = re.compile(r"(?:commandnotfoundexception|command not found|not recognized as (?:an? |the )|"
                    r"无法将.{0,80}识别为|cannot find path|找不到路径|permission denied|access is denied|"
                    r"no such file or directory|traceback \(most recent call last\)|"
                    r"(?m:^(?:fatal:|npm (?:err!|error) |error(?:\[[\w-]+\])?: |failed\s+\S+::|\s*[1-9]\d* failed\b)))", re.I)


def digest(*parts):
    return hashlib.blake2s(json.dumps(parts, ensure_ascii=True).encode(), digest_size=16).hexdigest()


def options(prompt):
    mode, stats, explicit = "默认", False, False
    while True:
        tag = TAG.match(prompt)
        if not tag:
            return mode, stats, explicit or bool(CODE.search(prompt))
        token = tag.group(1) or tag.group(2)
        prompt = prompt[tag.end():]
        if token == "关闭提速":
            return token, False, False
        if token == "统计":
            stats = True
        else:
            explicit, mode = True, token


def project_hints(cwd):
    """Only test fixed marker names. Never copy project text into developer context."""
    if not cwd or cwd.startswith(("\\\\", "//")) or not os.path.isabs(cwd):
        return ""
    def exists(name):
        return os.path.isfile(os.path.join(cwd, name))
    hints = []
    for marker, label in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "Yarn"),
                          ("bun.lock", "Bun"), ("bun.lockb", "Bun"), ("package-lock.json", "npm"),
                          ("package.json", "Node")):
        if exists(marker):
            hints.append(label)
            break
    for marker, label in (("uv.lock", "uv"), ("pytest.ini", "pytest"), ("pyproject.toml", "Python"),
                          ("Cargo.toml", "Cargo"), ("go.mod", "Go"), ("pom.xml", "Maven"),
                          ("gradlew.bat", "Gradle")):
        if exists(marker):
            hints.append(label)
            if len(hints) >= 3:
                break
    return (" 当前目录检测到 " + "、".join(hints) + " 的项目文件，优先复用现有工具。") if hints else ""


def advice(mode, cwd):
    style = {"快修": "优先复现具体失败，直接做最小修复。", "默认": "先确定一个可验证的完成条件。",
             "深查": "按风险分段验证，每次只排除一个关键假设。"}[mode]
    return ("止雷提速（" + mode + "）。方括号内的模式和统计标签由插件处理。"
            "仅对开发任务：" + style + "合并独立只读查询，先看报错和相关行。证据够就行动，"
            "小问题省去长计划，优先做可证伪的实验。同一方案失败两次就换假设。改后先跑针对性检查，再补必要回归。"
            "遵守用户范围、项目约定及审批，未验证要明说。" + project_hints(cwd))


def result(response):
    """Return output and tri-state failure. Unified exec may supply only raw text."""
    code = None
    output = response
    if isinstance(response, dict):
        meta = response.get("metadata")
        code = response.get("exit_code", response.get("exitCode", response.get("returncode")))
        if code is None and isinstance(meta, dict):
            code = meta.get("exit_code")
        output = response.get("output", response.get("stdout", response.get("text", "")))
        if response.get("stderr"):
            output = str(output) + "\n" + str(response["stderr"])
    if not isinstance(output, str):
        output = ""
    header = re.match(r"^(?:Chunk ID: [^\r\n]+\r?\n)?(?:Exit code: |Process exited with code )(-?\d+)\r?\n"
                      r"(?:Wall time: [^\r\n]*\r?\n)?(?:Original token count: \d+\r?\n)?Output:\r?\n", output)
    if header:
        code = header.group(1) if code is None else code
        output = output[header.end():]
    if re.fullmatch(r"-?\d+", str(code)):
        return output, int(code)
    return output, None


def context(event, advice_text):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": advice_text}}


def initial(now, mode, stats):
    return dict(start=now, mode=mode, stats=stats, shells=0, patches=0, failures=0, streak=0,
                reads=0, duplicates=0, blocked=0, tips=0, sent=[], recent=[], series=[])


def static_read(cmd):
    found = SIMPLE.fullmatch(cmd)
    if not found:
        return False
    path = found["file"].replace("\\", "/")
    return not (path.startswith(("/", "-")) or ".." in path.split("/") or
                any(p.lower() in {"dist", "build", "target", "logs", "tmp", "generated"} for p in path.split("/")))


def before(state, key, cmd, now):
    series = state["series"]
    if state["mode"] not in ("默认", "快修") or not static_read(cmd):
        state["series"] = []
        return
    if not series or series[-1][0] != key or not 0 <= now - series[0][2] <= 45:
        state["series"] = []
        return
    if len(series) == 2 and series[0][1] == series[1][1] and state["blocked"] == 0:
        state["blocked"] += 1
        state["series"] = []
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "止雷提速：45 秒内前两次读取内容相同，本轮仅跳过这一次。请复用结果、缩小到目标行或验证假设。确需刷新可再次读取。"}}


def after(state, key, cmd, response, now):
    output, code = result(response)
    scan = output[:2048] + "\n" + output[-2048:]
    no_match = code == 1 and re.match(r"^(?:rg|grep|git grep|findstr)\s", cmd, re.I) and not output.strip()
    failed = (code != 0 and not no_match) if code is not None else bool(FAILED.search(scan))
    read = bool(READ.match(cmd))
    state["shells"] += 1
    state["failures"] += int(failed)
    state["streak"] = state["streak"] + 1 if failed else 0
    state["reads"] = state["reads"] + 1 if read else 0
    signature = digest(key, output, code)
    repeated = signature in state["recent"] and bool(output.strip())
    state["duplicates"] += int(repeated)
    state["recent"] = (state["recent"] + [signature])[-6:]
    if static_read(cmd) and output.strip() and not failed and not FAILED.search(scan):
        history = state["series"]
        if history and history[-1][0] != key:
            history = []
        state["series"] = (history + [[key, signature, now]])[-2:]
    else:
        state["series"] = []
    if state["mode"] == "观察":
        return
    reads, calls, seconds = MODES[state["mode"]]
    # Send at most one targeted suggestion per result and four per turn.
    missing = re.search(r"commandnotfoundexception|command not found|not recognized as|无法将.{0,80}识别为", scan, re.I)
    rg_missing = missing and re.match(r"^rg(?:\.exe)?\s", cmd, re.I) and os.name == "nt"
    fallback = ("当前终端找不到 rg。直接用 Get-ChildItem 限定目录，配合 Select-String 或 Select-Object -First，避免重复探测。"
                if rg_missing else "疑似缺少命令。核对当前终端和项目自带工具，用已有等价命令继续，避免重复尝试同一调用。")
    tips = [
        (failed and missing, "missing", fallback),
        (state["streak"] >= 2, "errors", "连续两次疑似失败。先区分命令、环境与代码错误，保留首个有效报错，用一个不同的最小实验验证新假设。"),
        (repeated and read, "repeat", "相同查询刚返回过相同内容。复用上次结果，只补缺失的行或调用点。"),
        (len(output) > 12000, "size", "输出过长。下次限定目录、匹配数和上下文行，保留首个错误和退出状态。"),
        (state["reads"] >= reads, "explore", "已连续查询多次。用现有证据验证最可能的原因；只读任务可直接归纳，缺证据时只补关键项。"),
        (now - state["start"] >= seconds, "time", "本轮已用约 %d 分钟。核对验收条件，优先完成一个可验证结果。若受阻，明确阻塞证据和下一步。" % ((now - state["start"]) / 60)),
        (state["shells"] >= calls, "budget", "本轮已有 %d 次命令。对照目标检查剩余差距，合并独立查询，保留必要的回归验证。" % state["shells"])
    ]
    if state["tips"] < 4:
        for ready, name, tip in tips:
            if ready and name not in state["sent"]:
                state["sent"].append(name)
                state["tips"] += 1
                return context("PostToolUse", "止雷提速：" + tip)


def process(state, event, now):
    kind, tool = event["hook_event_name"], event.get("tool_name")
    if kind == "Stop":
        if state["stats"] or state["mode"] == "观察":
            elapsed = max(0, int(now - state["start"]))
            first = f"首次命令前 {state['first']}秒 · " if "first" in state else ""
            return {"systemMessage": (
                f"止雷提速 · {state['mode']} | {elapsed // 60}分{elapsed % 60:02d}秒 | "
                f"{first}命令 {state['shells']} · 补丁调用 {state['patches']} · 近重复 {state['duplicates']} · "
                f"疑似失败 {state['failures']} · 提醒 {state['tips']} · 跳过 {state['blocked']}")}
        return
    if tool == "apply_patch" and kind == "PostToolUse":
        state.update(patches=state["patches"] + 1, reads=0, streak=0, series=[], recent=[])
        return
    if tool != "Bash":
        return
    args = event.get("tool_input") or {}
    cmd = args.get("command", "")
    if not isinstance(cmd, str) or not cmd.strip():
        return
    cmd = cmd.strip()
    key = digest(event.get("cwd"), args.get("workdir"), args.get("cwd"), cmd)
    if kind == "PreToolUse":
        state.setdefault("first", max(0, int(now - state["start"])))
        return before(state, key, cmd, now)
    if kind == "PostToolUse":
        return after(state, key, cmd, event.get("tool_response"), now)


def handle(event, data_dir, now):
    kind = event.get("hook_event_name")
    if kind not in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
        return
    session, turn = event.get("session_id"), event.get("turn_id")
    out = None
    if kind == "UserPromptSubmit":
        mode, stats, coding = options(event.get("prompt", ""))
        if mode in ("默认", "快修", "深查") and coding:
            out = context(kind, advice(mode, event.get("cwd")))
    if not (data_dir and os.path.isabs(data_dir) and session and turn):
        return out
    key = digest(session, turn, event.get("agent_id"))
    os.makedirs(data_dir, exist_ok=True)
    # Serialize concurrent hook updates, keep no logs and discard state at Stop.
    with closing(sqlite3.connect(os.path.join(data_dir, "turns.sqlite3"), timeout=0.18)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, at REAL, body TEXT)")
        if kind == "UserPromptSubmit":
            db.execute("DELETE FROM turns WHERE at < ?", (now - 86400,))
            db.execute("DELETE FROM turns WHERE id IN (SELECT id FROM turns ORDER BY at DESC LIMIT -1 OFFSET 127)")
            state = initial(now, mode, stats) if mode != "关闭提速" else None
        else:
            row = db.execute("SELECT body FROM turns WHERE id=?", (key,)).fetchone()
            if not row:
                return
            state = json.loads(row[0])
            out = process(state, event, now)
        if kind == "Stop" or not state:
            db.execute("DELETE FROM turns WHERE id=?", (key,))
        else:
            db.execute("INSERT OR REPLACE INTO turns VALUES(?,?,?)", (key, now, json.dumps(state)))
        db.commit()
    return out


def main():
    try:
        raw = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return
        event = json.loads(raw)
        out = handle(event, os.environ.get("PLUGIN_DATA"), time.time())
        if out:
            print(json.dumps(out, ensure_ascii=True))
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        # A malformed event, read-only data directory or lock must not derail a task.
        return


if __name__ == "__main__":
    main()
