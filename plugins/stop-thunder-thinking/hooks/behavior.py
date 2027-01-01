"""Turn-local evidence for advisory checkpoints. Never grant or deny a tool call."""

TIPS = {
    "连续空搜": "连续搜索没有命中。先核对工作目录、忽略规则和一个已知文件，再调整关键词。",
    "无效复测": "多次检查只命中缓存或未执行用例。核对筛选条件和实测数量，再复跑原失败。",
    "连续修改": "连续多次提交补丁，尚无有效检查。先验证最早的改动，再扩大修改范围。",
    "修改后同错": "修改后仍出现相同错误。确认实际加载的版本和调用路径，再用最小输入区分原因。",
    "重复探索": "重复探索未得到新证据。复用命中点，优先做能区分原因的检查。",
    "重复失败": "相同操作重复出现相同错误。先核对环境和执行路径，再换验证方法。",
}


def activate(state, reason):
    if state.get("signal") == reason:
        return
    state["signal"] = reason
    counts = state.setdefault("patterns", {})
    counts[reason] = counts.get(reason, 0) + 1
    if state["mode"] != "默认" or state.get("passive"):
        return
    # Compare to the last productive plan, never compound penalties.
    reads, calls, seconds = state.setdefault("productive", state["limit"][:])
    state["limit"] = [max(2, reads - 2), min(calls, state["shells"] + 3),
                      max(60, seconds * 3 // 4)]


def recover(state):
    state.pop("signal", None)
    if "productive" in state:
        state["limit"] = state.pop("productive")
        state["recoveries"] = state.get("recoveries", 0) + 1


def patch(state):
    state["misses"] = 0
    state["unchecked"] = state.get("unchecked", 0) + 1
    if state["unchecked"] == 3:
        activate(state, "连续修改")
        return suggestion(state)


def suggestion(state):
    name = state.get("signal")
    if name and state["mode"] == "默认" and not state.get("passive"):
        return True, name, TIPS[name]


def assess(state, key, no_match, read, check, failed, execution, improved, repeat_failure, test):
    previous = None
    state["misses"] = state.get("misses", 0) + 1 if no_match else 0
    verified = state["verified"] and (not test or execution == "ran")
    if check:
        empty = execution in ("empty", "cached") and not failed
        state["empty_runs"] = state.get("empty_runs", 0) + 1 if empty else 0
        if failed or verified:
            state["unchecked"] = 0
        if verified:
            state.get("failed_edits", {}).pop(key, None)
        if failed and key in state.get("pending", {}):
            edits = state.setdefault("failed_edits", {})
            previous = edits.get(key)
            edits[key] = state["patches"]
    if improved or verified:
        if improved or not state.get("pending") or state.get("signal") not in ("修改后同错", "重复失败", "无效复测"):
            recover(state)
        return
    if state["misses"] >= 3:
        activate(state, "连续空搜")
    elif check and state["empty_runs"] >= 2:
        activate(state, "无效复测")
    elif repeat_failure and check and key in state.get("pending", {}):
        if previous is not None and previous < state["patches"]:
            activate(state, "修改后同错")
        elif state["stalled"] >= 2:
            activate(state, "重复失败")
    elif read and state["idle"] >= 2:
        activate(state, "重复探索")
    elif read and not failed and not no_match and not state["idle"] and state.get("signal") in ("连续空搜", "重复探索"):
        recover(state)
    return suggestion(state)


def summary(state):
    counts = state.get("patterns")
    if not counts:
        return ""
    text = " · 行为 " + "、".join(f"{name}×{n}" for name, n in counts.items())
    if state["mode"] == "默认" and not state.get("passive"):
        text += " · 策略 " + ("提前核对" if state.get("signal") else "已恢复")
        text += "（查询 %d 次，命令 %d 次，%d 秒）" % tuple(state["limit"])
    return text
