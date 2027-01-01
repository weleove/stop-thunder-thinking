"""Offline diagnostics. Only the bundled worker and an isolated Codex home are probed."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time


HERE = Path(__file__).resolve().parent
BASE = [sys.executable, "-I", "-S", "-B", "-X", "utf8"]
HOOK = BASE + [str(HERE / "hooks/guard.py")]
WORKER = BASE + [str(HERE / "hooks/worker.py")]


def measurements():
    """Measure a command launch and warm stdio handling. Never run the example command."""
    result = {"python_ms": None, "stdio_ms": None, "worker_ok": False}
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, PLUGIN_DATA=tmp, PLUGIN_ROOT=str(HERE), CODEX_HOME=tmp)
        common = dict(session_id="probe", turn_id="probe", cwd=tmp)
        post = dict(common, hook_event_name="PostToolUse", tool_name="Bash",
                    tool_input={"command": "pytest"}, tool_response={"output": "1 passed", "exit_code": 0})
        def hook(event):
            proc = subprocess.run(HOOK, env=env, cwd=tmp, capture_output=True, check=True, timeout=4,
                                  input=json.dumps(event).encode())
            return json.loads(proc.stdout or b"{}")
        try:
            hook(dict(common, hook_event_name="UserPromptSubmit", prompt="[统计] 修复测试"))
            times = []
            for n in range(3):
                start = time.perf_counter()
                hook(dict(common, hook_event_name="PreToolUse", tool_name="Bash",
                          tool_input={"command": "pytest"}))
                times.append((time.perf_counter()-start)*1000)
            result["python_ms"] = round(statistics.median(times), 2)
            proc = subprocess.Popen(WORKER, env=env, cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            timer = threading.Timer(5, proc.kill)
            timer.start()
            try:
                def call(method, params, number):
                    message = dict(jsonrpc="2.0", method=method, id=number, params=params)
                    proc.stdin.write(json.dumps(message).encode()+b"\n")
                    proc.stdin.flush()
                    return json.loads(proc.stdout.readline())["result"]
                call("initialize", {"protocolVersion": "2025-06-18"}, 1)
                if call("tools/list", {}, 2)["tools"][0]["name"] != "on_event":
                    return result
                times = []
                for n in range(6):
                    post["tool_use_id"] = str(n)
                    start = time.perf_counter()
                    call("tools/call", dict(name="on_event", arguments=post), 3+n)
                    times.append(1000*(time.perf_counter()-start))
            finally:
                timer.cancel()
                proc.stdin.close()
                proc.stdout.close()
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            summary = hook(dict(common, hook_event_name="Stop")).get("systemMessage", "")
            if "命令 6 " in summary:
                result.update(worker_ok=True, stdio_ms=round(statistics.median(times[1:]), 2))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
            pass
    return result


def fast_enough(metrics):
    warm, cold = metrics.get("stdio_ms"), metrics.get("python_ms")
    return bool(metrics.get("worker_ok") and warm is not None and cold is not None and warm <= 50 and warm < cold)


def doctor(exe=None, offline=False):
    import install
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").resolve()
    report = dict(python=sys.version.split()[0], installed=None, enabled=None, version=None, engine=None,
                  recent_events={}, host_probe=None, **measurements())
    notes = []
    repo_install = False
    if not offline:
        try:
            exe = exe or install.find_codex()
            raw = subprocess.check_output([exe, "plugin", "list", "--json"], timeout=12, stderr=subprocess.DEVNULL)
            items = json.loads(raw)["installed"]
            matches = [p for p in items if p.get("pluginId") in (install.SELECTOR, install.REPO_SELECTOR)]
            enabled = [p for p in matches if p.get("enabled")]
            if len(enabled) > 1:
                notes.append("两个来源的止雷提速都已启用。请停用其中一个，避免钩子重复执行。")
            entry = next(iter(enabled or matches), {})
            report.update(installed=bool(entry), enabled=entry.get("enabled", False), version=entry.get("version"))
            repo_install = entry.get("pluginId") == install.REPO_SELECTOR
            if repo_install:
                report["engine"] = "command"
            elif entry:
                for engine in ("command", "lite", "mcp"):
                    root = home / (install.NAME+"-source") / ("runtime-"+engine) / install.NAME
                    if Path(entry.get("source", {}).get("path", "")).resolve() == root:
                        report["engine"] = engine
                        break
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, KeyError):
            notes.append("无法确认本机插件状态。请检查 Codex 路径或使用 --codex。")
        if exe:
            with tempfile.TemporaryDirectory() as tmp:
                details = {}
                install.auto_engine(exe, Path(tmp), report, details)
                report["host_probe"] = details.get("status", "unavailable")
    if repo_install:
        notes.append("仓库市场版不记录安装器的钩子时间。请在新会话中使用 [统计] 检查运行结果。")
    else:
        check_events(home / (install.NAME+"-source") / "health", report, notes)
    if report["installed"] is False:
        notes.append("未检测到止雷提速。请在 Codex 插件市场安装，或运行 Install-Auto.cmd。")
    elif report["enabled"] is False:
        notes.append("本地插件已安装，尚未启用。")
    if not report["worker_ok"]:
        notes.append("本地常驻回放未通过，请检查 Python 和插件文件。")
    if report["host_probe"] == "access_denied":
        notes.append("Codex 主机启动服务时拒绝访问，可使用轻量模式。")
    report["recommended"] = None if offline else (
        "mcp" if report["host_probe"] == "connected" and fast_enough(report) else "lite")
    report["notes"] = notes
    return report


def check_events(health, report, notes):
    try:
        installed_at = (health.parent / ".stop-thunder-source").stat().st_mtime
    except OSError:
        installed_at = 0
    for name in ("submit", "pre", "post", "stop", "mcp", "fallback"):
        try:
            timestamp = (health / name).stat().st_mtime
            age = int(time.time() - timestamp)
            if installed_at <= timestamp and 0 <= age <= 86400:
                report["recent_events"][name] = age
        except OSError:
            continue
    recent = report["recent_events"]
    if not recent or not {"submit", "post", "stop"} <= recent.keys():
        notes.append("近 24 小时未见完整钩子记录。确认插件已启用、已审阅 Hooks，并在本地新会话运行一次编程任务。")
    if report["engine"] == "mcp" and "fallback" in recent and recent["fallback"] < recent.get("mcp", 86401):
        notes.append("最近一次命令后检查由轻量模式接管。")
