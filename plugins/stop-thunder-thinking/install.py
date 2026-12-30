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
FILES = ("plugin.json", ".codex-plugin/plugin.json", "assets/bolt.svg",
         "hooks/hooks.json", "hooks/guard.py", "hooks/policy.py", "hooks/project.py",
         "hooks/toolchains.py", "hooks/impact.py", "hooks/diagnostics.py",
         "hooks/dependency.py", "hooks/buildinfo.py",
         "hooks/worker.py", "thunder.py", "install.py", "skills/fast-fix/SKILL.md")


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
        fields = ["session_id", "turn_id", "cwd", "tool_name", "tool_input"]
        if kind == "PostToolUse":
            fields.append("tool_response")
        args = {name: "$" + "{" + name + "}" for name in fields}
        args["hook_event_name"] = kind
        definition["hooks"][kind][0]["hooks"] = [
            dict(type="mcp_tool", server="stop-thunder-local", tool="on_event", input=args, timeout=3)]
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


def stage(root, engine="command"):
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
    table = catalog(engine)
    manifest.write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")


def connected(exe, env, folder):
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

    def receive():
        for line in proc.stdout:
            try:
                message = json.loads(line)
                if message.get("id") == 2:
                    for server in message.get("result", {}).get("data", []):
                        if (server.get("name") == MARKET and not server.get("toolsError")
                                and "on_event" in server.get("tools", {})):
                            ready.set()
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


def auto_engine(exe, home):
    """Probe with only this plugin installed. Do not start other configured servers."""
    try:
        home.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            root = Path(tmp) / "source"
            stage(root, "mcp")
            env = dict(os.environ, CODEX_HOME=tmp)
            for args in (["marketplace", "add", str(root)], ["add", SELECTOR]):
                subprocess.run([exe, "plugin", *args], env=env, cwd=tmp, check=True, timeout=25,
                               stdin=subprocess.DEVNULL, capture_output=True)
            if connected(exe, env, tmp):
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
    if args.engine == "auto":
        args.engine = auto_engine(exe, home)
        print("隔离检测已连接常驻服务。" if args.engine == "mcp" else "未确认常驻工具可用，自动切换为轻量模式。")
    stage(root, args.engine)
    run("marketplace", "add", str(root))
    run("add", SELECTOR)
    print("安装完成。重启 Codex，在设置 → Hooks 中审阅止雷提速的钩子，再开新对话。")
    if args.engine == "mcp":
        print("请确认 stop-thunder-local 服务可连接。若连接失败，请重新运行默认安装器恢复命令模式。")
    print("可试用 [快修][统计] 定位一个失败用例并验证修复。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print("操作未完成。", exc, file=sys.stderr)
        sys.exit(1)
