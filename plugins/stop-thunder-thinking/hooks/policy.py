"""Deterministic policies. Suggestions never override the user's scope or verification."""
import os
import re
import diagnostics
from project import digest, safe, stamp

# read checkpoint, shell checkpoint, time checkpoint, requested reasoning level
TIERS = {"微调": (3, 4, 90, "low"), "修复": (5, 10, 240, "medium"),
         "开发": (6, 16, 300, "medium"), "复杂": (10, 25, 600, "high")}
OVERRIDE = {"快修": (4, 10, 150, "low"), "深查": (12, 32, 720, "high")}
CHECK = re.compile(r"^(?:python(?:3)?\s+-m\s+(?:pytest|unittest)|pytest|(?:npm|pnpm|bun|yarn)\s+(?:run\s+)?(?:test[\w:-]*|typecheck|lint|build)|(?:cargo|go|dotnet)\s+(?:test|check|build)|mvn\s+test|vitest|jest)\b", re.I)
TEST_COUNT = re.compile(r"(?i)\b(\d+)\s+failed\b|(?:failures|failed)\s*[=:]\s*(\d+)", re.I)
SUCCESS = re.compile(r"\b[1-9]\d* passed\b|^OK(?:\s|$)|^PASS\b|^Tests:\s+[1-9]\d* passed", re.M | re.I)
ERROR = re.compile(r"(?im)^.{0,70}(?:error\b|exception\b|failed\b|fatal:|permission denied|command not found|找不到路径|无法将)")
QUERY = re.compile(r"^(?:rg|grep|git grep|findstr|select-string)\s+(?:-[\w-]+\s+)*['" + '"' + r"]?([\w./:-]{2,100})", re.I)


def classify(prompt):
    if re.search(r"架构|迁移|重构|并发|跨模块|死锁|竞态|安全审计|分布式|性能瓶颈|\b(?:race condition|architecture|refactor|migration|deadlock|concurrency)\b", prompt, re.I):
        return "复杂"
    if re.search(r"报错|失败|异常|崩溃|修复|排查|调试|\b(?:fix|crash|bug|debug|error|fail\w*)\b", prompt, re.I):
        return "修复"
    if re.search(r"文案|拼写|颜色|样式|字体|边距|错别字|标题|改字|\b(?:css|typo|rename|padding|color|wording)\b", prompt, re.I):
        return "微调"
    return "开发"


def plan(prompt, mode):
    tier = classify(prompt)
    reads, calls, seconds, effort = OVERRIDE.get(mode, TIERS[tier])
    return {"tier": tier, "limit": [reads, calls, seconds], "effort": effort}


def normalize_read(found, cwd):
    name = os.path.normcase(os.path.normpath(found["file"].replace("\\", "/")))
    info = safe(cwd, name)
    signature = stamp(info[1]) if info else None
    # Different encodings can yield different text even for the same file.
    encoding = "utf8" if re.search(r"(?i)\s-encoding\s", found[0]) else "default"
    return digest(cwd, name, encoding, signature)


def cycle(history, key):
    """Identical outputs are required across two complete cycles before any denial."""
    for span in (1, 2, 3):
        if len(history) < span * 2:
            continue
        seq = [entry[:2] for entry in history[-2*span:]]
        if seq[:span] == seq[span:] and seq[0][0] == key:
            return span
    return 0


def is_check(cmd):
    # Allow a quoted regular expression such as ctest -R '^(A|B)$', never a pipeline.
    if len(cmd) > 4096 or re.search(r"[;&>\r\n]", cmd):
        return False
    if "|" in cmd and "|" in re.sub(r"'[^']*'|\"[^\"]*\"", "", cmd):
        return False
    return bool(CHECK.match(cmd) or diagnostics.TOOL.match(cmd)) and not diagnostics.preview(cmd)


def problem(scan):
    line = diagnostics.DIAGNOSTIC.search(scan) or ERROR.search(scan)
    if not line:
        return None
    message = scan[scan.rfind("\n", 0, line.start())+1:].splitlines()[0].lower()[:320]
    return digest(re.sub(r"\b(?:\d+(?:\.\d+)?(?:ms|s)?|0x[\da-f]+)\b", "#", message.strip()))


def assess(state, key, cmd, scan, code, failed, repeated, read, check, count, ran):
    """Track evidence, recurring failures, comparable test counts and progress after edits."""
    query = QUERY.match(cmd)
    same_query = False
    if query:
        term = digest(query[1].lower())
        same_query = state["queries"].count(term) >= 2
        state["queries"] = (state["queries"] + [term])[-6:]
    verified = False
    improved = False
    if check:
        previous = state["checks"].get(key)
        if count is not None and previous is not None and count < previous:
            improved = True
            state["improved"] += 1
        if count is not None:
            if len(state["checks"]) >= 12 and key not in state["checks"]:
                state["checks"].pop(next(iter(state["checks"])))
            state["checks"][key] = count
        empty = not ran and (diagnostics.EMPTY.search(scan) or re.search(r"(?i)tests run:\s*\d+,\s*failures:", scan))
        verified = (not failed and not count and not empty
                    and (code == 0 or SUCCESS.search(scan) or diagnostics.SUCCESS.search(scan)))
        state["verification"] = "检查失败" if failed or count else ("检查通过" if verified else "检查结果未知")
    elif not read:
        state["verification"] = "待复核"
    error = problem(scan) if failed else None
    repeat_failure = False
    if failed:
        signature = digest(key, error if error else digest(scan[:300]))
        repeat_failure = signature in state["errors"]
        state["errors"] = (state["errors"] + [signature])[-5:]
        if repeat_failure and not improved:
            state["stalled"] += 1
        state["last_error"] = signature
        if not repeat_failure:
            state["stalled"] = 0
    elif verified:
        state["errors"] = []
        state["last_error"] = None
    if improved or verified:
        state["stalled"] = 0
        state["idle"] = 0
        if state["tier"] == "复杂" and not repeated and state["mode"] == "默认":
            state["limit"][1] = min(60, state["limit"][1] + 5)
    elif (repeated or same_query or repeat_failure) and not improved:
        state["idle"] += 1
    else:
        state["idle"] = 0
    return [
        (improved, "improved", "同一检查的失败数下降。保留有效改动，只定位剩余失败，再复跑原用例。"),
        (repeat_failure and not improved, "again", "相同操作重复出现相同错误。核对修改是否命中执行路径，换一个可区分原因的实验。"),
        (same_query, "query", "已反复搜索同一目标。根据命中点检查定义和直接调用关系，避免换命令重复搜索。"),
        (state["idle"] >= 3, "idle", "最近多次操作没有新增证据。明确已排除的假设，先复现或检查最小验收条件。")
    ]
