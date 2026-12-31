"""Offline replay and paired real-workload evaluation. No provider is called."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import statistics
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import time

PLUGIN = Path(__file__).resolve().parent / "plugins/stop-thunder-thinking"
sys.path.insert(0, str(PLUGIN))
import thunder
import guard
import project
import impact


def reductions(before, after):
    return round(100 * (before - after) / before, 1) if before else None


def compare(path):
    """Paired trials require explicit acceptance and regression results, never infer them from a shell exit."""
    pairs = {}
    fields = ("waste", "reads", "tokens", "seconds", "accepted", "regression")
    with open(path, encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            group = pairs.setdefault(row["pair"], {})
            label = row["variant"]
            if label in group or label not in ("baseline", "v2") or not row["pair"]:
                raise ValueError("每个 pair 须有且仅有一条 baseline 和一条 v2")
            parsed = {k: float(row[k]) for k in fields}
            if any(not math.isfinite(n) or n < 0 for n in parsed.values()) or parsed["seconds"] == 0:
                raise ValueError("指标须为非负有限数值，耗时须大于 0")
            if any(parsed[k] not in (0, 1) for k in ("accepted", "regression")):
                raise ValueError("验收和回归标记只能是 0 或 1")
            group[label] = parsed
    if not pairs or any(len(v) != 2 for v in pairs.values()):
        raise ValueError("缺少配对任务")
    wins = {}
    for variant in ("baseline", "v2"):
        wins[variant] = sum(p[variant]["accepted"] and not p[variant]["regression"] for p in pairs.values())
    matched = [p for p in pairs.values() if all(r["accepted"] and not r["regression"] for r in p.values())]
    savings = {}
    for name in fields[:4]:
        fn = statistics.median if name == "seconds" else sum
        savings[name] = reductions(*(fn(p[v][name] for p in matched) for v in ("baseline", "v2"))) if matched else None
    lost = [k for k, p in pairs.items() if (p["baseline"]["accepted"] and not p["baseline"]["regression"]
            and not p["v2"]["accepted"]) or p["v2"]["regression"]]
    return dict(pairs=len(pairs), comparable=len(matched), passed=wins, lost_or_regressed=lost,
                acceptance_pct={v: round(100*n/len(pairs), 1) for v, n in wins.items()},
                input_tokens_saved=sum(p["baseline"]["tokens"] - p["v2"]["tokens"] for p in matched) if matched else None,
                reductions_pct=savings, reached={k: savings[k] is not None and savings[k] >= target
                                                 for k, target in dict(waste=60, reads=80, tokens=40, seconds=30).items()},
                quality_improved=not lost and wins["v2"] > wins["baseline"])


def summary(numbers):
    return {"n": len(numbers), "median_ms": round(statistics.median(numbers), 2),
            "p95_ms": round(sorted(numbers)[math.ceil(len(numbers)*.95)-1], 2)}


def replay(folder, measure_tokens):
    source = Path(folder, "src")
    source.mkdir()
    db = str(Path(folder, "db"))
    for c in "abc":
        (source / (c + ".py")).write_text("def " + c + "():\n    return 42\n", encoding="utf8")
    def event(kind, turn, **kw):
        return dict(hook_event_name=kind, turn_id=turn, session_id="offline", cwd=folder, **kw)
    def handle(e):
        return guard.handle(e, db, time.time())
    # Each letter is an intended file read. A digit denotes a necessary validation.
    # Continue the prescribed sequence even if a check suggests changing tactics.
    traces = ["aa1", "ab ab1", "abc abc1", "aa aa1", "ab ab ab1", "abc1", "a1a1"]
    table = {}
    for mode in ("观察", "默认", "快修", "深查"):
        executed = blocked = duplicates = validations = 0
        for i, trace in enumerate(traces):
            turn = mode + str(i)
            prefix = "" if mode == "默认" else "[" + mode + "]"
            handle(event("UserPromptSubmit", turn, prompt=prefix+"修复测试"))
            seen = set()
            for ch in trace.replace(" ", ""):
                is_read = ch != "1"
                cmd = f"Get-Content src/{ch}.py" if is_read else "pytest"
                args = dict(tool_name="Bash", tool_input={"command": cmd})
                pre = handle(event("PreToolUse", turn, **args)) or {}
                if pre.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
                    assert is_read and ch in seen
                    blocked += 1
                    continue
                if is_read:
                    output = (source / (ch + ".py")).read_text(encoding="utf8")
                    duplicates += int(ch in seen)
                    seen.add(ch)
                else:
                    validations += 1
                    output = "1 passed"
                executed += 1
                handle(event("PostToolUse", turn, tool_response={"exit_code": 0, "output": output}, **args))
            handle(event("Stop", turn))
        table[mode] = dict(executed=executed, reads_repeated=duplicates, skipped=blocked, checks=validations)
    baseline = table["观察"]["reads_repeated"]
    for values in table.values():
        values["repeat_reduction_pct"] = reductions(baseline, values["reads_repeated"])
    turn = "perf"
    handle(event("UserPromptSubmit", turn, prompt="[统计] 修复测试"))
    pre = event("PreToolUse", turn, tool_name="Bash", tool_input={"command": "Get-Content src/a.py"})
    post = event("PostToolUse", turn, tool_name="Bash", tool_input={"command": "pytest"}, tool_response="1 passed")
    inner, direct, worker = [], [], []
    env = dict(os.environ, PLUGIN_DATA=db, PLUGIN_ROOT=str(PLUGIN))
    for i in range(60):
        mark = time.perf_counter()
        handle(pre if i % 2 == 0 else post)
        inner.append(1000*(time.perf_counter()-mark))
    for _ in range(10):
        mark = time.perf_counter()
        subprocess.run([sys.executable, "-I", "-S", "-B", str(PLUGIN/"hooks/guard.py")], env=env,
                       input=json.dumps(pre).encode(), check=True, capture_output=True)
        direct.append(1000*(time.perf_counter()-mark))
    proc = subprocess.Popen([sys.executable, "-I", "-S", "-B", str(PLUGIN/"hooks/worker.py")], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8")
    def call(method, params):
        pkt = dict(jsonrpc="2.0", id=1, method=method, params=params)
        proc.stdin.write(json.dumps(pkt)+"\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())["result"]
    try:
        call("initialize", {"protocolVersion": "2025-06-18"})
        assert call("tools/list", {})["tools"][0]["name"] == "on_event"
        for i in range(60):
            mark = time.perf_counter()
            call("tools/call", dict(name="on_event", arguments=pre if i % 2 == 0 else post))
            worker.append(1000*(time.perf_counter()-mark))
        assert "命令 60 " in handle(event("Stop", turn))["systemMessage"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
        proc.stdout.close()
    output = {"replay": table, "core": summary(inner), "python_cold": summary(direct),
              "stdio_warm": summary(worker), "context": {}}
    if measure_tokens:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        for path, term in [("hooks/guard.py", "def before("), ("hooks/project.py", "def excerpt("),
                           ("hooks/policy.py", "def classify("), ("thunder.py", "def distill(")]:
            lines = project.read_source(str(PLUGIN), path)
            line = next(i+1 for i, text in enumerate(lines) if text.startswith(term))
            short = project.excerpt(lines, line)
            assert term in short
            before, after = len(enc.encode("\n".join(lines))), len(enc.encode(short))
            output["context"][path] = [before, after, reductions(before, after)]
    return output


def impact_replay(folder):
    """Paired full parse and incremental queries on the same synthetic tree."""
    root = Path(folder, "java")
    src = root / "core/src/main/java/example"
    src.mkdir(parents=True)
    (root / "pom.xml").write_text("<project/>", encoding="utf8")
    (root / "core/pom.xml").write_text("<artifactId>core</artifactId>", encoding="utf8")
    methods = "".join(f"public int get{j}() {{return {j};}}\n" for j in range(20))
    for i in range(300):
        (src / f"Item{i}.java").write_text("package example;\nclass Item%d {\n%s}\n" % (i, methods), encoding="utf8")
    file = "core/src/main/java/example/Item1.java"
    def measure(db):
        start = time.perf_counter()
        result = impact.analyze(str(root), file, db=db)
        elapsed = (time.perf_counter() - start) * 1000
        assert not result["partial"] and result["commands"] == [["mvn", "-pl", "core", "test"]]
        return elapsed, result["cache"]
    plain, cached = [], []
    with closing(sqlite3.connect(Path(folder, "edges.sqlite3"))) as db:
        first, _ = measure(db)
        for i in range(5):
            for conn in ((db, None) if i % 2 else (None, db)):
                ms, facts = measure(conn)
                (plain if conn is None else cached).append(ms)
                if conn is not None:
                    assert facts["reused"] == 300
        (src / "Item2.java").write_text("package example;\nclass Item2 { Item1 value; }", encoding="utf8")
        changed, counts = measure(db)
        assert counts == {"changed": 1, "reused": 299}
<<<<<<< HEAD
        log = file + ":3: error: synthetic failure"
        expected = thunder.diagnose(str(root), log, db)
        assert expected["file"] == file and expected["commands"] == [["mvn", "-pl", "core", "test"]]
        queries = []
        for _ in range(5):
            start = time.perf_counter()
            result = thunder.diagnose(str(root), log, db)
            queries.append(1000*(time.perf_counter()-start))
            assert result == expected
    return dict(files=300, diagnose_cached=summary(queries), initial_ms=round(first, 2), uncached=summary(plain), cached=summary(cached),
=======
    return dict(files=300, initial_ms=round(first, 2), uncached=summary(plain), cached=summary(cached),
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
                median_reduction_pct=reductions(statistics.median(plain), statistics.median(cached)),
                one_change_ms=round(changed, 2), **counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tokens", action="store_true", help="使用 cl100k_base 统计示例源码节选")
    parser.add_argument("--impact", action="store_true", help="对比 300 文件的依赖分析耗时")
    parser.add_argument("--compare", help="读取配对实验 CSV，不发起模型调用")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        outcome = compare(args.compare) if args.compare else replay(temp, args.tokens)
        if args.impact and not args.compare:
            outcome["impact"] = impact_replay(temp)
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
