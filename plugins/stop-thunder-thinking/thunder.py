"""Portable local utilities. No command from a project or tool event is evaluated."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "hooks"))
sys.path.insert(0, str(HERE))
import guard
import diagnostics
import install
import policy
import project
import toolchains


def choose(prompt, supported):
    mode, _, _ = guard.options(prompt)
    profile = policy.plan(prompt, mode)
    allowed = [v.strip() for v in supported.split(",") if v.strip()]
    levels = ["low", "medium", "high"]
    if any(v not in levels for v in allowed):
        raise ValueError("支持档位只能包含 low、medium、high")
    actual = None
    if allowed and mode not in ("关闭提速", "观察"):
        target = levels.index(profile["effort"])
        actual = min(allowed, key=lambda v: (abs(levels.index(v)-target), -levels.index(v)))
    return dict(profile, selected=actual)


def run_prompt(prompt, supported, exe, dry_run):
    if not prompt.strip():
        raise ValueError("请输入任务")
    plan = choose(prompt, supported)
    argv = ["exec"]
    if plan["selected"]:
        argv += ["--effort", plan["selected"]]
    argv += ["-"]
    if dry_run:
        print(json.dumps(dict(plan, args=argv), ensure_ascii=False))
        return 0
    program = exe or install.find_codex()
    if plan["selected"]:
        help_text = subprocess.check_output([program, "exec", "--help"], timeout=10).decode("utf8", "replace")
        if "--effort" not in help_text:
            raise RuntimeError("当前 Codex 不提供 --effort。去掉 --supported 可沿用模型默认配置。")
    # Use stdin even for prompts beginning with option-like text. No shell, no config changes.
    return subprocess.run([program, *argv], input=prompt.encode("utf8")).returncode


def distill(log, limit):
    if not 256 <= limit <= 16000:
        raise ValueError("字符上限须为 256–16000")
    lines = diagnostics.ANSI.sub("", log).splitlines()
    primary, hits = [], []
    for i, text in enumerate(lines):
        sample = text[:800]
        if diagnostics.DIAGNOSTIC.search(sample):
            if len(primary) < 8:
                primary.append(i)
        elif len(hits) < 8 and (policy.ERROR.search(sample) or guard.FAILED.search(sample)):
            hits.append(i)
    hits = primary + hits
    sequence = hits[:2] + list(range(max(0, len(lines)-2), len(lines)))
    for n in hits[:8]:
        sequence.extend(range(max(0, n-2), min(len(lines), n+3)))
    sequence += list(range(min(4, len(lines))))
    kept, seen, left = {}, set(), limit-40
    for i in sequence:
        line = lines[i].strip()
        if not line or line in seen or left < 12:
            continue
        seen.add(line)
        kept[i] = (f"{i+1} | " + line)[:min(500, left-1)]
        left -= len(kept[i])+1
    return f"日志节选 {len(kept)}/{len(lines)} 行\n" + "\n".join(kept[k] for k in sorted(kept))


@contextmanager
def cache():
    folder = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "stop-thunder-index"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / "symbols.sqlite3", timeout=.35)
    except (OSError, sqlite3.Error):
        db = sqlite3.connect(":memory:")
        print("缓存不可用，仅在本次运行中复用。", file=sys.stderr)
    with closing(db):
        yield db


def delta(db, root, path, line, radius, limit, text):
    """Compare only the excerpt shown to the caller. No previous source text is stored."""
    key = project.digest(os.path.normcase(root), path, line, radius, limit)
    db.execute("CREATE TABLE IF NOT EXISTS excerpts (id TEXT PRIMARY KEY, hashes TEXT)")
    old = db.execute("SELECT hashes FROM excerpts WHERE id=?", (key,)).fetchone()
    lines = {s.split("|", 1)[0].strip(): s for s in text.splitlines()[1:] if "|" in s}
    hashes = {i: project.digest(s) for i, s in lines.items()}
    with db:
        db.execute("INSERT OR REPLACE INTO excerpts VALUES(?,?)", (key, json.dumps(hashes)))
        db.execute("DELETE FROM excerpts WHERE rowid IN (SELECT rowid FROM excerpts ORDER BY rowid DESC LIMIT -1 OFFSET 128)")
    if not old:
        return text
    before = json.loads(old[0])
    changed = [s for i, s in lines.items() if hashes[i] != before.get(i)]
    dropped = len(before.keys() - hashes.keys())
    if not changed and not dropped:
        return "本次节选无变化"
    return f"节选变化 {len(changed)} 行，移出 {dropped} 行\n" + "\n".join(changed)


LOCATION = re.compile(
    r"""(?:(?:File\s+)?["']?((?:[a-zA-Z]:)?[\w./\\ -]+?\.(?:""" + project.EXTENSIONS +
    r"""))(?:["'],\s*line\s+|:\[?|\()(\d{1,8}))""", re.I)


def locate(root, log):
    fallback = None
    for raw in diagnostics.ANSI.sub("", log).splitlines():
        text = re.sub(r"^(?:\[[^\]]{1,32}\]\s*)+", "", raw[:1024].lstrip())
        match = LOCATION.search(text)
        if not match:
            continue
        name = match[1].strip()
        if os.path.isabs(name):
            try:
                name = str(Path(name).relative_to(root))
            except ValueError:
                continue
        name = name.replace("\\", "/")
        if project.safe(root, name):
            location = (name, int(match[2]))
            if diagnostics.DIAGNOSTIC.search(text) or policy.ERROR.search(text):
                return location
            if fallback is None or text.startswith("File "):
                fallback = location
    return fallback


def diagnose(root, log, db, limit=2400, build_dir="build"):
    import impact
    report = dict(errors=distill(log, limit), notes=[])
    hit = locate(root, log)
    if not hit:
        report["notes"].append("未匹配到项目内源码位置，请核对路径和首个报错。")
        return report
    path, line = hit
    report.update(file=path, line=line)
    try:
        lines = project.read_source(root, path)
        report["context"] = project.excerpt(lines, line, budget=limit, path=path)
    except (ValueError, OSError):
        report["notes"].append("源码不可读或行号已变化，请核对日志版本。")
        return report
    terms = list(dict.fromkeys(re.findall(r"\b([a-zA-Z_]\w*)\s*\(", lines[line-1][:512])))
<<<<<<< HEAD
    snapshot = None
    if terms:
        snapshot = project.inspect(root, limit=6000, seconds=2, focus=[path])
        refs = project.index(root, db, terms, snapshot=snapshot)
=======
    if terms:
        refs = project.index(root, db, terms)
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
        report["definitions"] = refs["symbols"]
        if refs["partial"]:
            report["notes"].append("符号查找不完整。")
    if path.lower().endswith((".java", ".kt") + toolchains.NATIVE):
        try:
<<<<<<< HEAD
            analysis = impact.analyze(root, path, build_dir, db, snapshot=snapshot)
=======
            analysis = impact.analyze(root, path, build_dir, db)
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
            for key in ("module", "affected", "dependents", "targets", "linked_targets", "commands",
                        "regression_commands", "gtest_filter", "partial"):
                if key in analysis:
                    report[key] = analysis[key]
            report["notes"].extend(analysis["notes"])
        except ValueError as exc:
            report["notes"].append(str(exc))
    if not report.get("commands"):
        report["notes"].append("未能确定局部验证命令，请复跑原失败用例。")
    return report


def main():
    ap = argparse.ArgumentParser(description="止雷提速 · 本地工作助手")
    sub = ap.add_subparsers(dest="op", required=True)
    p = sub.add_parser("doctor", help="检查安装、近 24 小时钩子记录和常驻服务，隔离回放不调用模型")
    p.add_argument("--codex", help="本机 Codex 可执行文件路径")
    p.add_argument("--offline", action="store_true", help="仅回放本地钩子，不调用 Codex")
    for name in ("plan", "run"):
        p = sub.add_parser(name, help="预览推理档位" if name == "plan" else "使用当前 Codex 执行任务")
        p.add_argument("prompt", nargs="?", help="省略时从标准输入读任务")
        p.add_argument("--supported", default="", help="指定供应商明确支持的档位，如 low,medium,high")
        p.add_argument("--codex", help="Codex 可执行文件路径")
    for name in ("index", "find"):
        p = sub.add_parser(name, help="增量符号索引" if name == "index" else "查找定义")
        if name == "find":
            p.add_argument("symbol")
        p.add_argument("--root", default=".")
    p = sub.add_parser("context", help="按行提取上下文")
    p.add_argument("file")
    p.add_argument("line", type=int)
    p.add_argument("--root", default=".")
    p.add_argument("--radius", type=int, default=8)
    p.add_argument("--limit", type=int, default=4200)
    p.add_argument("--delta", action="store_true", help="只返回与上次同范围节选相比的变化")
    p = sub.add_parser("errors", help="从标准输入提取首个错误和相邻记录")
    p.add_argument("--limit", type=int, default=2400)
    for name, help_text in (("profile", "检测项目工具"), ("impact", "批量分析影响范围"),
                            ("diagnose", "从日志提取错误、源码、定义和验证建议")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--root", default=".")
        if name == "impact":
            p.add_argument("file", nargs="+")
        if name == "diagnose":
            p.add_argument("log", nargs="?", default="-", help="项目内 .log 或 .txt 文件，省略时读取标准输入")
            p.add_argument("--limit", type=int, default=2400, help="日志和源码节选各自的字符上限")
        if name != "profile":
            p.add_argument("--build-dir", default="build", help="已配置的 CMake 构建目录，相对项目根目录")
    args = ap.parse_args()
    if args.op == "doctor":
        import runtime_probe
        print(json.dumps(runtime_probe.doctor(args.codex, args.offline), ensure_ascii=False, indent=2))
        return 0
    if args.op in ("plan", "run"):
        text = args.prompt if args.prompt is not None else (input("任务 > ") if sys.stdin.isatty() else sys.stdin.read())
        return run_prompt(text, args.supported, args.codex, args.op == "plan")
    if args.op == "errors":
        data = sys.stdin.read(4_194_305)
        if len(data) > 4_194_304:
            raise ValueError("日志超过 4 Mi 字符，请先截取相关范围")
        print(distill(data, args.limit))
        return 0
    root = os.path.abspath(args.root)
    if not project.local(root):
        raise ValueError("请选择本地项目目录")
    if args.op == "profile":
        import impact
        print(json.dumps(impact.analyze(root), ensure_ascii=False, indent=2))
        return 0
    if args.op == "context":
        text = project.excerpt(project.read_source(root, args.file), args.line, args.radius, args.limit, args.file)
        if args.delta:
            with cache() as db:
                text = delta(db, root, args.file, args.line, args.radius, args.limit, text)
        print(text)
        return 0
    with cache() as db:
        if args.op == "impact":
            import impact
            report = impact.analyze(root, args.file, args.build_dir, db)
        elif args.op == "diagnose":
            if args.log == "-":
                log = sys.stdin.read(4_194_305)
            else:
                hit = project.safe(root, args.log)
                if not hit or not args.log.lower().endswith((".log", ".txt")):
                    raise ValueError("请使用项目内普通日志文件或标准输入")
                with open(hit[0], encoding="utf-8-sig") as stream:
                    log = stream.read(4_194_305)
            if len(log) > 4_194_304:
                raise ValueError("日志超过 4 Mi 字符，请先截取相关范围")
            report = diagnose(root, log, db, args.limit, args.build_dir)
        else:
            report = project.index(root, db, getattr(args, "symbol", None))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as err:
        print("未完成。", err, file=sys.stderr)
        sys.exit(1)
