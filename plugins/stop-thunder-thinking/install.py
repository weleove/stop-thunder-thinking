"""Install the local source through Codex's CLI. Hook review stays with the user."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

NAME = "stop-thunder-thinking"
MARKET = "stop-thunder-local"
SELECTOR = NAME + "@" + MARKET
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import runtime_probe
FILES = ("plugin.json", ".codex-plugin/plugin.json", "assets/bolt.svg",
         "hooks/hooks.json", "hooks/guard.py", "hooks/policy.py", "hooks/project.py",
         "hooks/toolchains.py", "hooks/impact.py", "hooks/diagnostics.py",
<<<<<<< HEAD
         "hooks/dependency.py", "hooks/buildinfo.py", "hooks/lifecycle.py",
         "hooks/worker.py", "runtime_probe.py", "thunder.py", "install.py", "skills/fast-fix/SKILL.md")
=======
         "hooks/dependency.py", "hooks/buildinfo.py",
         "hooks/worker.py", "thunder.py", "install.py", "skills/fast-fix/SKILL.md")
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb


def find_codex():
    if os.name == "nt":
        store = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps"
        try:
            options = list(store.glob("OpenAI.Codex_*/app/resources/codex.exe"))
            if options:
                return str(max(options, key=lambda f: f.stat().st_mtime))
        except OSError:
            pass
    exe = shutil.which("codex")
    if not exe:
        raise RuntimeError("找不到 Codex。请更新桌面端，或用 --codex 指定 codex.exe 的完整路径。")
    return exe


def catalog(engine="command"):
    return {"name": MARKET, "interface": {"displayName": "止雷 · 本地插件"},
            "plugins": [{"name": NAME, "source": {"source": "local", "path": "./runtime-" + engine + "/" + NAME},
                         "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                         "category": "Developer Tools"}]}


def configure_engine(target, engine):
    if engine == "command":
        return
    manifest = target / "hooks/hooks.json"
    definition = json.loads(manifest.read_text(encoding="utf8"))
    if engine == "lite":
        del definition["hooks"]["PreToolUse"]
        manifest.write_text(json.dumps(definition, indent=2, ensure_ascii=False), encoding="utf8")
        return
    for kind in ("PreToolUse", "PostToolUse"):
        fields = ["session_id", "turn_id", "cwd", "tool_name", "tool_input", "tool_use_id", "agent_id"]
        if kind == "PostToolUse":
            fields.append("tool_response")
        args = {name: "$" + "{" + name + "}" for name in fields}
        args["hook_event_name"] = kind
        handlers = definition["hooks"][kind][0]["hooks"]
        mcp = dict(type="mcp_tool", server=MARKET, tool="on_event", input=args, timeout=1)
        # A missing server skips MCP callbacks. The asynchronous handler accounts
        # for undelivered posts. A tool_use_id makes the two paths idempotent.
        handlers[:] = [mcp] + (handlers if kind == "PostToolUse" else [])
    manifest.write_text(json.dumps(definition, indent=2, ensure_ascii=False), encoding="utf8")
    server = dict(type="stdio", command="python.exe" if os.name == "nt" else "python3",
                  args=["-I", "-S", "-B", "-X", "utf8", "${PLUGIN_ROOT}/hooks/worker.py"])
    output = {"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
              "mcpServers": {"stop-thunder-local": server}}
    (target / "mcp.json").write_text(json.dumps(output, indent=2), encoding="utf8")
    compat = target / ".codex-plugin/plugin.json"
    data = json.loads(compat.read_text(encoding="utf8"))
    data["mcpServers"] = "./mcp.json"
    compat.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def stage(root, engine="command", metrics=None):
    manifest = root / ".agents/plugins/marketplace.json"
    marker = root / ".stop-thunder-source"
    if root.exists() and (not marker.is_file() or marker.read_text(encoding="utf-8") != MARKET):
        raise RuntimeError(f"目录已被其他文件占用，未覆盖。{root}")
    for relative in FILES:
        if not (HERE / relative).is_file():
            raise RuntimeError("缺少文件，请先完整解压压缩包。" + relative)
    root.mkdir(parents=True, exist_ok=True)
    marker.write_text(MARKET, encoding="utf-8")
    source = root / ("runtime-" + engine) / NAME
    for relative in FILES:
        target = source / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / relative, target)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    configure_engine(source, engine)
    runtime = {"engine": engine, "latency": metrics or {}}
    (source / "hooks/runtime.json").write_text(json.dumps(runtime), encoding="utf8")
    table = catalog(engine)
    manifest.write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")


<<<<<<< HEAD
def connected(exe, env, folder, details=None):
=======
def connected(exe, env, folder):
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    """Ask an isolated Codex host to list actual tools, without starting a turn."""
    packets = [
        dict(id=1, method="initialize", params={"clientInfo": {"name": "thunder_probe", "version": "1"}}),
        dict(method="initialized", params={}),
        dict(id=2, method="mcpServerStatus/list", params={}),
    ]
    proc = subprocess.Popen([exe, "app-server", "--stdio"], cwd=folder, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf8", errors="replace")
    ready = threading.Event()
<<<<<<< HEAD
    if details is None:
        details = {}
    details["status"] = "timeout"
=======
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb

    def receive():
        for line in proc.stdout:
            try:
                message = json.loads(line)
                if message.get("id") == 2:
<<<<<<< HEAD
                    details["status"] = "not_found"
                    for server in message.get("result", {}).get("data", []):
                        if server.get("name") != MARKET:
                            continue
                        error = str(server.get("toolsError") or "").lower()
                        if not error and "on_event" in server.get("tools", {}):
                            details["status"] = "connected"
                            ready.set()
                        elif "os error 5" in error or "access denied" in error or "拒绝访问" in error:
                            details["status"] = "access_denied"
                        else:
                            details["status"] = "unavailable"
=======
                    for server in message.get("result", {}).get("data", []):
                        if (server.get("name") == MARKET and not server.get("toolsError")
                                and "on_event" in server.get("tools", {})):
                            ready.set()
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
                    break
            except (ValueError, TypeError, AttributeError):
                continue

    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    try:
        for packet in packets:
            proc.stdin.write(json.dumps(packet) + "\n")
        proc.stdin.flush()
        reader.join(12)
        return ready.is_set()
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join(1)
        proc.stdout.close()


<<<<<<< HEAD
def auto_engine(exe, home, metrics=None, details=None):
=======
def auto_engine(exe, home):
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    """Probe with only this plugin installed. Do not start other configured servers."""
    try:
        home.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            root = Path(tmp) / "source"
            stage(root, "mcp")
            env = dict(os.environ, CODEX_HOME=tmp)
<<<<<<< HEAD
            # A '#' in a Windows temp path is parsed as a git ref by some hosts.
            for args in (["marketplace", "add", "./source"], ["add", SELECTOR]):
                subprocess.run([exe, "plugin", *args], env=env, cwd=tmp, check=True, timeout=25,
                               stdin=subprocess.DEVNULL, capture_output=True)
            if connected(exe, env, tmp, details) and (metrics is None or runtime_probe.fast_enough(metrics)):
=======
            for args in (["marketplace", "add", str(root)], ["add", SELECTOR]):
                subprocess.run([exe, "plugin", *args], env=env, cwd=tmp, check=True, timeout=25,
                               stdin=subprocess.DEVNULL, capture_output=True)
            if connected(exe, env, tmp):
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
                return "mcp"
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    return "lite"


def main():
    parser = argparse.ArgumentParser(description="止雷提速 · 本地安装与卸载")
    parser.add_argument("--codex", help="codex.exe 路径")
    parser.add_argument("--engine", choices=("command", "lite", "mcp", "auto"), default="command",
                        help="command 完整模式，lite 轻量模式，mcp 常驻模式，auto 实测连接后选择 mcp 或 lite")
    parser.add_argument("--remove", action="store_true", help="卸载插件并取消注册专用本地市场")
    args = parser.parse_args()
    exe = args.codex or find_codex()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    if not args.remove:
        home.mkdir(parents=True, exist_ok=True)
    root = home / (NAME + "-source")
    print("使用 Codex", exe, "\n本地插件源", root, flush=True)

    def run(*parts):
        return subprocess.run([exe, "plugin", *parts], check=True, timeout=60)

    sources = json.loads(subprocess.check_output(
        [exe, "plugin", "marketplace", "list", "--json"], timeout=30, encoding="utf-8"))
    for item in sources["marketplaces"]:
        if item["name"] == MARKET and Path(item["root"]).resolve() != root:
            raise RuntimeError("已有同名市场指向其他目录，本次未改动。")
    if args.remove:
        if not (root / ".stop-thunder-source").is_file():
            raise RuntimeError("当前 Codex 目录下没有本安装器的来源标记，已取消卸载。")
        run("remove", SELECTOR)
        run("marketplace", "remove", MARKET)
        print("已卸载。重启 Codex 后生效。本地源副本仍保留。")
        return
    if sys.version_info < (3, 9):
        raise RuntimeError("请使用 Python 3.9 或更高版本。")
<<<<<<< HEAD
    metrics = runtime_probe.measurements()
    if args.engine == "auto":
        details = {}
        args.engine = auto_engine(exe, home, metrics, details)
        print("常驻检测", details.get("status", "unavailable"), "本地延迟", metrics, "选用", args.engine)
    stage(root, args.engine, metrics)
    subprocess.run([exe, "plugin", "marketplace", "add", "./" + root.name],
                   cwd=home, check=True, timeout=60)
=======
    if args.engine == "auto":
        args.engine = auto_engine(exe, home)
        print("隔离检测已连接常驻服务。" if args.engine == "mcp" else "未确认常驻工具可用，自动切换为轻量模式。")
    stage(root, args.engine)
    run("marketplace", "add", str(root))
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    run("add", SELECTOR)
    print("安装完成。重启 Codex，在设置 → Hooks 中审阅止雷提速的钩子，再开新对话。")
    if args.engine == "mcp":
        print("常驻服务不可用时，异步钩子会接管命令后分析。可运行 thunder.py doctor 查看状态。")
    print("可试用 [快修][统计] 定位一个失败用例并验证修复。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print("操作未完成。", exc, file=sys.stderr)
        sys.exit(1)
