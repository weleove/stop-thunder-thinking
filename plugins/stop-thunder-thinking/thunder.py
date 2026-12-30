"""Portable local utilities. No command from a project or tool event is evaluated."""
import argparse
from contextlib import closing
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


def main():
    ap = argparse.ArgumentParser(description="止雷提速 · 本地工作助手")
    sub = ap.add_subparsers(dest="op", required=True)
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
    p = sub.add_parser("errors", help="从标准输入提取首个错误和相邻记录")
    p.add_argument("--limit", type=int, default=2400)
    for name in ("profile", "impact"):
        p = sub.add_parser(name, help="检测项目构建和测试工具" if name == "profile" else "按文件分析影响范围，预览验证命令")
        p.add_argument("--root", default=".")
        if name == "impact":
            p.add_argument("file")
            p.add_argument("--build-dir", default="build", help="已配置的 CMake 构建目录，相对项目根目录")
    args = ap.parse_args()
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
    if args.op in ("profile", "impact"):
        import impact
        report = impact.analyze(root, getattr(args, "file", None), getattr(args, "build_dir", "build"))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.op == "context":
        print(project.excerpt(project.read_source(root, args.file), args.line, args.radius, args.limit, args.file))
        return 0
    folder = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "stop-thunder-index"
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "symbols.sqlite3")) as db:
        report = project.index(root, db, getattr(args, "symbol", None))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as err:
        print("未完成。", err, file=sys.stderr)
        sys.exit(1)
