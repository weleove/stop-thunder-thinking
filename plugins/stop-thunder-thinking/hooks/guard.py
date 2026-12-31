"""Codex lifecycle events. Tool input is data, never executable instructions."""
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing, nullcontext


# Support -I without adding the user's current working directory to sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project
import policy
import diagnostics
import lifecycle
from project import digest

<<<<<<< HEAD
TAG = re.compile(r"^\s*(?:\[(快修|深查|观察|关闭提速|统计|默认)\]|【(快修|深查|观察|关闭提速|统计|默认)】)")
=======
TAG = re.compile(r"^\s*(?:\[(快修|深查|观察|关闭提速|统计)\]|【(快修|深查|观察|关闭提速|统计)】)")
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
ALTERNATIVES = {"rg": "Select-String" if os.name == "nt" else "grep",
                "mvn": "项目的 mvnw", "gradle": "项目的 gradlew", "pytest": "python -m pytest",
                "python3": "python", "grep": "Select-String" if os.name == "nt" else "git grep"}
CODE = re.compile(r"文案|样式|架构|并发|迁移|错别字|颜色|css|修复|改动|代码|项目|仓库|测试|实现|排查|调试|报错|崩溃|脚本|插件|函数|编译|构建|开发|接口|优化|重构|部署|前端|后端|文件|"
                  r"\b(?:fix|build|implement|repo|code|test|error|debug|refactor|bug|patch|lint|crash|gradlew?|mvnw?|cmake|ctest|javac|msbuild|gtest)\b", re.I)
READ = re.compile(r"^(?:rg|findstr|grep|git\s+(?:status|diff|log|show|grep|ls-files)|"
                  r"get-(?:childitem|content|location|item|command)|select-string|"
                  r"ls|dir|pwd|cat|head|tail|type|sed|gci|gc|tree|where(?:\.exe)?)\b", re.I)
# Deliberately small allowlist. No pipes, redirects, globs, variables or dynamic files.
SIMPLE = re.compile(
    r"""^(?:cat|type|(?:get-content|gc)(?:\s+-(?:raw|encoding\s+utf-?8|(?:literal)?path))*)"""
    r"""\s+(?P<q>['"]?)(?P<file>[\w./\\-]+\.(?:""" + project.EXTENSIONS + r"""))(?P=q)"""
    r"""(?:\s+-(?:raw|encoding\s+utf-?8))*$""", re.I)
FAILED = re.compile(r"(?:commandnotfoundexception|command not found|not recognized as (?:an? |the )|"
                    r"无法将.{0,80}识别为|cannot find path|找不到路径|permission denied|access is denied|"
                    r"no such file or directory|traceback \(most recent call last\)|"
                    r"(?m:^(?:fatal:|npm (?:err!|error) |error(?:\[[\w-]+\])?: |failed\s+\S+::|\s*[1-9]\d* failed\b)))", re.I)


def is_coding(prompt):
    if re.search(r"周报|会议纪要|出游|旅行计划|求职信|食谱|健身计划|宣传稿", prompt) and not re.search(
            r"代码|脚本|编译|接口|函数|前端|后端|单元测试|调试|修复|报错", prompt):
        return False
    return bool(CODE.search(prompt)) or policy.classify(prompt) != "开发"


def options(prompt):
    mode, stats, explicit = "默认", False, False
    while True:
        tag = TAG.match(prompt)
        if not tag:
            return mode, stats, explicit or is_coding(prompt)
        token = tag.group(1) or tag.group(2)
        prompt = prompt[tag.end():]
        if token == "关闭提速":
            return token, False, False
        if token == "统计":
            stats = True
        else:
            explicit, mode = True, token


def advice(mode, strategy, hints, past):
    if mode == "快修":
        style = "优先复现具体失败，直接做最小修复。"
    elif mode == "深查":
        style = "按风险分段验证，每次排除一个假设。"
    else:
        style = {"微调": "定位到目标就小改，省去长计划。",
                 "修复": "从首个有效报错复现，先验证最可能的原因。",
                 "开发": "拆成可单独验收的小改动。",
                 "复杂": "逐个验证关键依赖、边界和回归风险。"}[strategy["tier"]]
    prior = "该项目同一任务最近有重复失败，用不同的最小实验区分原因。" if past else ""
    return (f"止雷提速（{mode}）{strategy['tier']}。建议推理档 {strategy['effort']}，"
            f"约 {strategy['limit'][1]} 次命令时核对进展。{style}{prior}"
            "合并独立查询，只读关键行，复用已有结果。改动后先验原用例再补回归。遵守范围和权限，未验证要明说。" + hints)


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
    # Unified exec can put wall time before the exit code.
    output = re.sub(r"^Chunk ID: [^\r\n]+\r?\nWall time: [^\r\n]+\r?\n(?=Process exited with code )", "", output)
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


def initial(now, mode, stats, strategy, project_id, task, past):
    return dict(start=now, mode=mode, stats=stats, shells=0, patches=0, failures=0, streak=0,
                reads=0, duplicates=0, blocked=0, tips=0, sent=[], recent=[], series=[],
                skipped=[], cache=[], retry=None, queries=[], checks={}, verification="尚未检查", improved=0,
                idle=0, stalled=0, errors=[], last_error=None, project=project_id, task=task,
                past=past, revisits=0, phase="定位", hook_ms=0, **strategy)


def static_read(cmd):
    found = SIMPLE.fullmatch(cmd)
    if not found:
        return False
    path = found["file"].replace("\\", "/")
    return not (path.startswith(("/", "-")) or ".." in path.split("/") or
                any(p.lower() in {"dist", "build", "target", "logs", "tmp", "generated"} for p in path.split("/")))


def content_id(text):
    return digest(text.replace("\r\n", "\n").rstrip("\n"))


def same_file(cwd, cmd, previous):
    # Fast mode only. Do not trust stat alone, truncated command output or generated paths.
    name = SIMPLE.fullmatch(cmd)["file"]
    hit = project.safe(cwd, name)
    if not hit or not 0 < hit[1].st_size <= 131072:
        return False
    try:
        with open(hit[0], "rb") as src:
            data = src.read(131073)
        return len(data) == hit[1].st_size and content_id(data.decode("utf-8-sig")) == previous
    except (OSError, UnicodeError):
        return False


def before(state, key, cmd, now, cwd, worker=False):
    if state.get("passive") or state["mode"] not in ("默认", "快修") or not static_read(cmd):
        if state["series"]:
            state["series"] = []
        if not (READ.match(cmd) or policy.is_check(cmd)):
            state["cache"] = []
        return
    history = [entry for entry in state["series"] if 0 <= now - entry[2] <= 45]
    fast = state["mode"] == "快修" and not worker
    if state.get("retry") == key:
        state["retry"] = None
        return
    if (not fast and key in state["skipped"]) or state["blocked"] >= (4 if fast else 3):
        return
    span = policy.cycle(history, key)
    previous = next((h for h in reversed(state["cache"]) if h[0] == key and 0 <= now - h[2] <= 45), None)
    # The local command path may compare the requested file. The MCP endpoint never reads source.
    early = (fast and previous
             and len(previous) == 4 and same_file(cwd, cmd, previous[3]))
    if span or early:
        state["blocked"] += 1
        state["skipped"].append(key)
        state["retry"] = key
        state["series"] = []
        reason = "已核对文件内容与上次结果相同" if early else (
            "两次读取结果相同" if span == 1 else f"{span} 个文件交替读取且两轮结果相同")
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"止雷提速：45 秒内{reason}，跳过本次。复用已有内容或只查关键行，确需刷新可重读。"}}


def after(state, key, cmd, response, now):
    output, code = result(response)
    scan = diagnostics.ANSI.sub("", output if len(output) <= 8192 else output[:4096] + "\n" + output[-4096:])
    no_match = code == 1 and re.match(r"^(?:rg|grep|git grep|findstr)\s", cmd, re.I) and not output.strip()
    failed = (code != 0 and not no_match) if code is not None else bool(FAILED.search(scan))
    read = bool(READ.match(cmd))
    check = policy.is_check(cmd)
    count, ran = None, False
    if check:
        count, ran = diagnostics.counts(scan)
        match = policy.TEST_COUNT.search(scan)
        if count is None and match:
            count = int(match[1] or match[2])
        if count or diagnostics.DIAGNOSTIC.search(scan) or diagnostics.PY_ERRORS.search(scan):
            failed = True
    state["retry"] = None
    state["shells"] += 1
    state["failures"] += int(failed)
    state["streak"] = state["streak"] + 1 if failed else 0
    state["reads"] = state["reads"] + 1 if read else 0
    signature = digest(key, output, code)
    repeated = signature in state["recent"] and bool(output.strip())
    state["duplicates"] += int(repeated)
    state["recent"] = (state["recent"] + [signature])[-6:]
    state["revisits"] += int(static_read(cmd) and repeated)
    if static_read(cmd) and output.strip() and not failed and not FAILED.search(scan):
        item = [key, signature, now, content_id(output)]
        state["series"] = (state["series"] + [item])[-6:]
        if state["mode"] == "快修":
            state["cache"] = ([h for h in state["cache"] if h[0] != key] + [item])[-8:]
    else:
        state["series"] = []
        if failed or not (read or check):
            state["cache"] = []
    prior_improvements = state["improved"]
    extra = policy.assess(state, key, cmd, scan, code, failed, repeated, read, check, count, ran)
    elapsed = max(0, int(now - state["start"]))
    if (check and (failed or state["verified"])) or (read and not failed and output.strip() and not repeated):
        state.setdefault("evidence_at", elapsed)
    if state["verified"]:
        state.setdefault("passed_at", elapsed)
    if state["ran_tests"]:
        state.setdefault("tests_at", elapsed)
<<<<<<< HEAD
        if state["patches"] and state["phase"] == "收尾":
            state.setdefault("validated_patch_at", elapsed)
=======
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    if state["improved"] > prior_improvements:
        state["streak"] = 1 if failed else 0
    if state["mode"] == "观察" or state.get("passive"):
        return
    reads, calls, seconds = state["limit"]
    # Send at most one targeted suggestion per result and four per turn.
    missing = re.search(r"commandnotfoundexception|command not found|not recognized as|无法将.{0,80}识别为", scan, re.I)
    tool = cmd.split(maxsplit=1)[0].lower().removesuffix(".exe")
    if tool in ALTERNATIVES and (failed and missing or code == 0 or no_match):
        state["_tool"] = (tool, bool(failed and missing))
    rg_missing = missing and re.match(r"^rg(?:\.exe)?\s", cmd, re.I) and os.name == "nt"
    fallback = ("当前终端找不到 rg。直接用 Get-ChildItem 限定目录，配合 Select-String 或 Select-Object -First，避免重复探测。"
                if rg_missing else "疑似缺少命令。核对当前终端和项目自带工具，用已有等价命令继续，避免重复尝试同一调用。")
    tips = [
        (state["past"] and state["last_error"] == state["past"], "past",
         "上次在相同代码状态下该命令也出现了相同错误。先验证不同原因，勿原样反复重试。"),
        *extra,
        (failed and missing, "missing", fallback),
        (check and state["verification"] in ("复用已有结果", "未执行有效测试"), "empty",
         "未确认有用例执行。核对测试模块、构建配置和过滤条件，先列出可用测试，再复跑原用例。"),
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
            engine = state.get("engine", "command")
            extra = f" · 模式 {engine}"
            if "executed" in state:
                extra += f" · 实测用例 {state['executed']}"
            if state.get("inflight") or state.get("incomplete"):
                extra += " · 部分结果未到，统计不完整"
                if state["phase"] == "收尾":
                    state.update(phase="验证", verification="结果未齐")
            if state.get("late"):
                extra += f" · 前轮迟到 {state['late']}条"
            if state.get("stale"):
                extra += f" · 过期结果 {state['stale']}"
            if "prior_seconds" in state:
                extra += f" · 上次同任务 {state['prior_seconds']}秒"
            if state.get("fallback"):
                extra += f" · 轻量接管 {state['fallback']}次"
            if state.get("estimated_ms"):
                extra += f" · 同步等待估计 {state['estimated_ms']:.0f}ms"
            elapsed = max(0, int(now - state["start"]))
            first = f"首次命令前 {state['first']}秒 · " if "first" in state else ""
            milestones = "".join(f" · {label} {state[field]}秒" for field, label in (
                ("evidence_at", "首次线索"), ("patch_at", "首次补丁"), ("passed_at", "首次检查通过"),
<<<<<<< HEAD
                ("tests_at", "首次实测通过"), ("validated_patch_at", "首次改后实测通过")) if field in state)
=======
                ("tests_at", "首次实测通过")) if field in state)
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
            lookups = state.get("lookups", 0)
            repeats = state.get("repeat_lookups", 0)
            ratio = f" · 重复查询 {repeats}/{lookups} ({repeats/lookups:.0%})" if lookups else ""
            return {"systemMessage": (
                f"止雷提速 · {state['mode']} | {elapsed // 60}分{elapsed % 60:02d}秒 | "
                f"{first}命令 {state['shells']} · 补丁调用 {state['patches']} · 近重复 {state['duplicates']} · "
                f"重复读取 {state['revisits']} · {state['tier']} · 最近状态 {state['verification']} · 疑似失败 {state['failures']} · 提醒 {state['tips']} · 跳过 {state['blocked']}"
                f" · {state.get('phase', '定位')} · 重复失败 {state.get('repeat_failures', 0)}"
                f" · 待复测 {len(state.get('pending', {}))}{'+' if state.get('overflow') else ''}"
<<<<<<< HEAD
                f"{ratio}{milestones}{extra} · 钩子处理约 {state.get('hook_ms', 0):.1f}ms")}
        return
    if tool == "apply_patch" and kind == "PostToolUse":
        state["patch_seq"] = state.get("seq", 0) + 1
=======
                f"{ratio}{milestones} · 钩子处理约 {state.get('hook_ms', 0):.1f}ms")}
        return
    if tool == "apply_patch" and kind == "PostToolUse":
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
        state.setdefault("patch_at", max(0, int(now - state["start"])))
        state.update(patches=state["patches"] + 1, reads=0, streak=0, series=[], recent=[], skipped=[],
                     queries=[], cache=[], retry=None, verification="改后待检查", last_error=None, phase="修改", idle=0)
        return
    if tool != "Bash":
        return
    args = event.get("tool_input") or {}
    cmd = args.get("command", "")
    if not isinstance(cmd, str) or not cmd.strip():
        return
    cmd = cmd.strip()
    cwd = args.get("workdir") or args.get("cwd") or event.get("cwd")
    if cwd and not os.path.isabs(cwd) and event.get("cwd"):
        cwd = os.path.normpath(os.path.join(event["cwd"], cwd))
    # Untrusted worker arguments may identify a command's directory but cannot
    # grant the worker filesystem access outside the registered project.
    foreign = event.get("_worker") and os.path.normcase(cwd or "") != os.path.normcase(event.get("cwd") or "")
    if static_read(cmd) and not foreign and project.local(cwd):
        key = policy.normalize_read(SIMPLE.fullmatch(cmd), cwd)
    else:
        key = digest(os.path.normcase(os.path.normpath(cwd)) if cwd else "", cmd)
    if kind == "PreToolUse":
        state.setdefault("first", max(0, int(now - state["start"])))
        if foreign or not project.local(cwd):
            return
        return before(state, key, cmd, now, cwd, bool(event.get("_worker")))
    if kind == "PostToolUse":
        state["_check_key"] = key
        return after(state, key, cmd, event.get("tool_response"), now)


def start(event, now, db, key):
    prompt = event.get("prompt", "")
    mode, stats, coding = options(prompt)
    lifecycle.prepare(db, now)
    session = lifecycle.scope(event)
    prior_turn = lifecycle.previous(db, session)
    db.execute("DELETE FROM closed WHERE id=?", (key,))
    if mode == "关闭提速":
        db.execute("DELETE FROM sessions WHERE id=?", (session,))
        db.execute("DELETE FROM turns WHERE id=?", (key,))
        return
    cwd = event.get("cwd")
    project_id = digest(os.path.normcase(cwd or ""))
    tool_scope = project_id
    if os.environ.get("THUNDER_SHARE_TOOLS") == "1":
        tool_scope = digest("tools", os.name, os.environ.get("PATH"), os.environ.get("VIRTUAL_ENV"))
    clean = prompt
    explicit_mode = False
    while TAG.match(clean):
<<<<<<< HEAD
        tag = TAG.match(clean)
        explicit_mode |= (tag[1] or tag[2]) != "统计"
        clean = clean[tag.end():]
    follow = bool(prior_turn and lifecycle.FOLLOW.fullmatch(clean.strip()) and mode != "观察")
    if follow:
        coding = True
        if not explicit_mode:
            mode = prior_turn["mode"]
        task = prior_turn["task"]
        strategy = policy.tier_plan(prior_turn["tier"], mode)
    else:
        task = digest(" ".join(clean.split()), event.get("agent_id"))
        strategy = policy.plan(clean, mode)
    if not coding:
        db.execute("DELETE FROM sessions WHERE id=?", (session,))
        if not stats:
            db.execute("DELETE FROM turns WHERE id=?", (key,))
            return
=======
        clean = clean[TAG.match(clean).end():]
    task = digest(" ".join(clean.split()))
    strategy = policy.plan(clean, mode)
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    prior = history = None
    out = None
    if coding and mode != "观察":
        info = project.hints(cwd, db, project_id)
        for (name,) in db.execute("SELECT tool FROM missing WHERE project=? AND at>? ORDER BY at DESC LIMIT 3",
                                  (tool_scope, now - 3600)):
            if name in ALTERNATIVES:
                info += f" 近期未找到 {name}，可先用{ALTERNATIVES[name]}。"
        prior = db.execute("SELECT version,signature FROM failures WHERE id=? AND at>=?",
                           (digest(project_id, task), now - 86400)).fetchone()
        if prior:
            revision = project.inspect(cwd)[1]
            if revision and prior[0] == revision:
                history = prior[1].split(":")[-1]
<<<<<<< HEAD
        if follow:
            info += " 沿用本会话上一项任务。"
            if prior_turn.get("pending"):
                info += f" 前轮有 {len(prior_turn['pending'])} 项原失败待复测。"
        if prior_turn.get("late"):
            info += f" 前轮有 {prior_turn['late']} 条迟到结果，仍有 {len(prior_turn.get('pending', {}))} 项待复测。"
        out = context("UserPromptSubmit", advice(mode, strategy, info, history))
    body = initial(now, mode, stats, strategy, project_id, task, history)
    body.update(tool_scope=tool_scope, session=session, passive=not coding,
                engine=event.get("_engine", lifecycle.RUNTIME.get("engine", "command")))
    cold = lifecycle.RUNTIME.get("latency", {}).get("python_ms")
    if cold:
        body["estimated_ms"] = 2 * cold
    if follow:
        body["pending"] = prior_turn.get("pending", {})
        body["overflow"] = prior_turn.get("overflow", False)
    if prior and history and ":" in prior[1]:
        body.setdefault("pending", {})[prior[1].split(":")[0]] = history
    lifecycle.remember(db, key, body, now, create=True)
=======
        out = context("UserPromptSubmit", advice(mode, strategy, info, history))
    body = initial(now, mode, stats, strategy, project_id, task, history)
    body["tool_scope"] = tool_scope
    if prior and history and ":" in prior[1]:
        body["pending"] = {prior[1].split(":")[0]: history}
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    db.execute("DELETE FROM missing WHERE at<=?", (now - 3600,))
    db.execute("DELETE FROM turns WHERE at < ?", (now - 86400,))
    db.execute("DELETE FROM turns WHERE id IN (SELECT id FROM turns ORDER BY at DESC LIMIT -1 OFFSET 127)")
    db.execute("DELETE FROM failures WHERE at < ?", (now - 86400,))
    db.execute("INSERT OR REPLACE INTO turns VALUES(?,?,?)", (key, now, json.dumps(body)))
    return out


def connect(data_dir):
    os.makedirs(data_dir, exist_ok=True)
    return sqlite3.connect(os.path.join(data_dir, "turns.sqlite3"), timeout=.35)


def handle(event, data_dir, now, connection=None):
    started = time.perf_counter()
    kind = event.get("hook_event_name")
    if kind not in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
        return
    session, turn = event.get("session_id"), event.get("turn_id")
    if not (data_dir and os.path.isabs(data_dir) and session and turn):
        if kind == "UserPromptSubmit":
            prompt = event.get("prompt", "")
            mode, _, coding = options(prompt)
            if coding and mode in ("默认", "快修", "深查"):
                return context(kind, advice(mode, policy.plan(prompt, mode), "", False))
        return
    key = digest(session, turn, event.get("agent_id"))
    with (nullcontext(connection) if connection is not None else closing(connect(data_dir))) as db, db:
        if kind == "UserPromptSubmit":
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS missing (project TEXT, tool TEXT, at REAL, PRIMARY KEY(project,tool))")
            db.execute("CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, at REAL, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, version TEXT, hints TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS failures (id TEXT PRIMARY KEY, at REAL, version TEXT, signature TEXT)")
            out = start(event, now, db, key)
            db.commit()
            if out or db.execute("SELECT 1 FROM turns WHERE id=?", (key,)).fetchone():
                lifecycle.heartbeat("submit")
            return out
        # A pre-hook for a non-read usually needs no mutation. Never take the
        # write lock for this case, re-read under lock before any mutation.
        if kind == "PreToolUse":
            try:
                row = db.execute("SELECT body FROM turns WHERE id=?", (key,)).fetchone()
            except sqlite3.OperationalError:
                return
            if not row:
                return
            snapshot = json.loads(row[0])
<<<<<<< HEAD
            if (not lifecycle.call_id(event) and "first" in snapshot and not snapshot.get("series")
                    and not snapshot.get("cache") and not snapshot.get("estimated_ms")):
                return
        if kind == "Stop":
            try:
                lifecycle.wait_for_results(db, key)
            except sqlite3.OperationalError:
=======
            if "first" in snapshot and not snapshot.get("series") and not snapshot.get("cache"):
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
                return
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT body FROM turns WHERE id=?", (key,)).fetchone()
        except sqlite3.OperationalError:
            return
        late = False
        if not row and kind == "PostToolUse":
            row = db.execute("SELECT body,at FROM closed WHERE id=? AND at>=?",
                             (key, now-lifecycle.LATE_TTL)).fetchone()
            late = bool(row)
        if not row:
            return
        state = json.loads(row[0])
        if "tier" not in state:
            return
        # MCP events must refer to the active project. Do not take paths from hook arguments.
        if event.get("_worker") and state["project"] != digest(os.path.normcase(event.get("cwd") or "")):
            return
        first_pre = kind == "PreToolUse" and "first" not in state
<<<<<<< HEAD
        uid = lifecycle.call_id(event)
        if kind == "PostToolUse":
            before_stale = state.get("stale", 0)
            if not lifecycle.accept(state, uid, event):
                if not late and state.get("stale", 0) > before_stale:
                    db.execute("UPDATE turns SET body=? WHERE id=?", (json.dumps(state), key))
                return
            if event.get("_worker"):
                state["engine"] = "mcp"
            elif state.get("engine") in ("mcp", "lite-fallback"):
                state["engine"] = "lite-fallback"
                state["fallback"] = state.get("fallback", 0) + 1
        if kind == "Stop":
            lifecycle.close(db, key, state, now)
        elif kind == "PreToolUse" or event.get("_worker"):
            metric = "stdio_ms" if event.get("_worker") else "python_ms"
            cost = lifecycle.RUNTIME.get("latency", {}).get(metric)
            if cost:
                state["estimated_ms"] = state.get("estimated_ms", 0) + cost
        out = process(state, event, now)
        if kind == "PreToolUse" and not out:
            lifecycle.begin(state, uid)
        if late:
            lifecycle.amend(db, key, state, row[1])
            return
        check_key = state.pop("_check_key", None)
        if check_key and state.get("verified") and check_key not in state.get("pending", {}):
            state["resolved"] = (state.get("resolved", []) + [check_key])[-24:]
        changed_tool = state.pop("_tool", None)
        memory = digest(state["project"], state["task"])
        if kind != "Stop":
            if kind == "PostToolUse" and state["mode"] != "观察" and not state.get("passive"):
=======
        out = process(state, event, now)
        check_key = state.pop("_check_key", None)
        changed_tool = state.pop("_tool", None)
        memory = digest(state["project"], state["task"])
        if kind == "Stop":
            db.execute("DELETE FROM turns WHERE id=?", (key,))
        else:
            if kind == "PostToolUse" and state["mode"] != "观察":
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
                if changed_tool:
                    name, unavailable = changed_tool
                    scope = state.get("tool_scope", state["project"])
                    if unavailable:
                        db.execute("INSERT OR REPLACE INTO missing VALUES(?,?,?)", (scope, name, now))
                        db.execute("DELETE FROM missing WHERE rowid IN (SELECT rowid FROM missing ORDER BY at DESC LIMIT -1 OFFSET 128)")
                    else:
                        db.execute("DELETE FROM missing WHERE project=? AND tool=?", (scope, name))
                if (state["verification"] == "检查通过" and state.get("verified")) or event.get("tool_name") == "apply_patch":
                    db.execute("DELETE FROM failures WHERE id=?", (memory,))
                    state["past"] = None
                elif state["streak"] and state["last_error"] and state["stalled"] == 1:
                    cwd = event.get("cwd")
                    if state["project"] == digest(os.path.normcase(cwd or "")):
                        revision = project.inspect(cwd)[1]
                        if revision:
                            db.execute("INSERT OR REPLACE INTO failures VALUES(?,?,?,?)",
                                       (memory, now, revision, (check_key + ":" if check_key in state.get("pending", {}) else "") + state["last_error"]))
                            db.execute("DELETE FROM failures WHERE id IN (SELECT id FROM failures ORDER BY at DESC LIMIT -1 OFFSET 128)")
            if kind == "PostToolUse" or first_pre:
                state["hook_ms"] = state.get("hook_ms", 0) + (time.perf_counter() - started) * 1000
            body = json.dumps(state)
            if body != row[0]:
                db.execute("UPDATE turns SET at=?,body=? WHERE id=?", (now, body, key))
        db.commit()
        lifecycle.heartbeat({"PreToolUse":"pre", "PostToolUse":"post", "Stop":"stop"}[kind])
        if kind == "PostToolUse" and state.get("engine") in ("mcp", "lite-fallback"):
            lifecycle.heartbeat("mcp" if event.get("_worker") else "fallback")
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
