"""Replay Codex event payloads using temporary, isolated plugin state."""
import concurrent.futures
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/stop-thunder-thinking"
spec = importlib.util.spec_from_file_location("guard", PLUGIN / "hooks/guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

READ = "Get-Content -LiteralPath 'src/组件.tsx' -Raw"
SECRET = "private-sentinel-771!"


class GuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.ids = dict(session_id="session", turn_id="turn", cwd=self.home)
        self.clock = 1000
        self.start()

    def emit(self, kind, **fields):
        return guard.handle(dict(self.ids, hook_event_name=kind, **fields), self.home, self.clock)

    def start(self, prompt="[统计] 修复登录报错"):
        return self.emit("UserPromptSubmit", prompt=prompt)

    def pre(self, cmd=READ):
        return self.emit("PreToolUse", tool_name="Bash", tool_input={"command": cmd})

    def post(self, cmd=READ, response="source"):
        return self.emit("PostToolUse", tool_name="Bash", tool_input={"command": cmd}, tool_response=response)

    def run_cmd(self, cmd=READ, response="source"):
        self.assertIsNone(self.pre(cmd))
        return self.post(cmd, response)

    def stop(self):
        return (self.emit("Stop") or {}).get("systemMessage", "")

    def test_third_identical_read_denied_only_once(self):
        self.run_cmd()
        self.assertIn("相同查询", str(self.run_cmd()))
        self.assertEqual(self.pre()["hookSpecificOutput"]["permissionDecision"], "deny")
        for _ in range(4):
            self.run_cmd()
        self.assertIn("跳过 1", self.stop())

    def test_changed_output(self):
        self.run_cmd()
        self.run_cmd(response="changed")
        self.assertIsNone(self.pre())

    def test_reset_after_patch(self):
        self.run_cmd()
        self.run_cmd()
        self.emit("PostToolUse", tool_name="apply_patch", tool_input={"command": "patch"})
        self.assertIsNone(self.pre())
        self.assertIn("补丁调用 1", self.stop())

    def test_timeout_and_cwd(self):
        self.run_cmd()
        self.run_cmd()
        self.ids["cwd"] += "/other"
        self.assertIsNone(self.pre())
        self.run_cmd()
        self.run_cmd()
        self.clock += 46
        self.assertIsNone(self.pre())

    def test_only_simple_reads(self):
        for cmd in ["git status", "rg foo", "Get-Content run.log", "cat ../src/a.py", "cat /tmp/a.py",
                    "python -m pytest", "npm test", "pnpm build", "Get-Content foo.py | Set-Content bar.py",
                    "cat a.py; echo done", "Get-Content $path", "cat release.md > notes.md",
                    "Get-Content a.py -Wait", "cat generated/a.py", "cat .env", "cat a.py && echo ok"]:
            self.assertFalse(guard.static_read(cmd), cmd)
            for _ in range(3):
                self.run_cmd(cmd, "ok")
        for cmd in ["cat src/main.py", "Get-Content -Raw src\\app.ts", READ, "type README.md"]:
            self.assertTrue(guard.static_read(cmd))

    def test_failed_and_empty_output_do_not_block(self):
        for response in ["", {"exit_code": 1, "output": "no"}, "Cannot find path demo.py"]:
            for _ in range(3):
                self.run_cmd(response=response)

    def test_failure_signal_not_swallowed(self):
        err = {"output": "test failed", "metadata": {"exit_code": 1}}
        self.run_cmd("npm test", err)
        out = self.run_cmd("npm test", err)
        self.assertIn("相同错误", str(out))
        self.assertNotIn("decision", out)
        self.assertIn("疑似失败 2", self.stop())

    def test_missing_command(self):
        tip = self.run_cmd("rg test", "rg: command not found")
        text = tip["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Select-String" if os.name == "nt" else "等价命令", text)

    def test_rg_no_match(self):
        self.run_cmd("rg missing", {"exit_code": 1, "output": ""})
        self.assertIn("疑似失败 0", self.stop())

    def test_observe_and_off(self):
        self.assertIsNone(self.start("【观察】修复测试"))
        for _ in range(4):
            self.assertIsNone(self.run_cmd())
        self.assertIn("提醒 0 · 跳过 0", self.stop())
        self.assertIsNone(self.start("[统计][关闭提速] 修复代码"))
        for _ in range(4):
            self.assertIsNone(self.run_cmd())
        self.assertEqual(self.stop(), "")

    def test_deep_mode_does_not_block(self):
        self.start("[深查] 修复问题")
        for _ in range(4):
            self.run_cmd()
        self.assertEqual(self.stop(), "")

    def test_explore_trigger(self):
        self.start("[快修] 修复测试")
        for i in range(3):
            self.assertIsNone(self.run_cmd("rg key" + str(i)))
        self.assertIn("连续查询", str(self.run_cmd("rg fourth")))

    def test_time_and_budget(self):
        self.start("[统计] 实现一个新功能")
        self.clock += 300
        self.assertIn("5 分钟", str(self.run_cmd("npm test")))
        for _ in range(14):
            self.run_cmd("npm test")
        self.assertIn("16 次命令", str(self.run_cmd("npm test")))
        self.assertIn("首次命令前 300秒", self.stop())

    def test_large_output_and_no_data_injection(self):
        note = self.run_cmd("cat src/source.py", SECRET * 900)
        self.assertIn("输出过长", str(note))
        self.assertNotIn(SECRET, str(note))
        self.assertNotIn(SECRET, str(self.run_cmd("cat src/source.py", SECRET * 900)))

    def test_privacy(self):
        self.start("[快修] 修复 " + SECRET)
        self.run_cmd("echo " + SECRET, SECRET)
        self.assertNotIn(SECRET.encode(), Path(self.home, "turns.sqlite3").read_bytes())
        self.assertNotIn(SECRET, self.stop())

    def test_session_and_turn_isolation(self):
        self.run_cmd()
        self.run_cmd()
        self.ids["turn_id"] = "second"
        self.assertIsNone(self.pre())
        self.start()
        self.assertIsNone(self.pre())
        self.ids.update(session_id="different", turn_id="turn")
        self.assertIsNone(self.pre())
        self.ids["session_id"] = "session"
        self.assertIsNotNone(self.pre())

    def test_stop_never_creates_another_turn(self):
        self.assertEqual(set(self.emit("Stop")), {"systemMessage"})
        self.assertIsNone(self.post())
        self.assertIsNone(self.emit("Stop"))

    def test_parallel_updates(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: self.post(f"rg item{i}"), range(12)))
        self.assertIn("命令 12 ·", self.stop())

    def test_project_markers_only(self):
        Path(self.home, "pnpm-lock.yaml").write_text(SECRET)
        body = str(self.start())
        self.assertIn("pnpm", body)
        self.assertNotIn(SECRET, body)
        self.assertIsNone(self.start("你好"))

    def test_malformed_hook_does_not_block(self):
        for payload in [b"{bad", b"null", b"[]", b"{}"]:
            out = subprocess.run([sys.executable, "-I", "-S", guard.__file__], input=payload,
                                 capture_output=True, check=True)
            self.assertFalse(out.stdout or out.stderr)

    def test_compatible_result_formats(self):
        for data in [{"exitCode": 2, "stdout": "bad"}, {"metadata": {"exit_code": 2}, "output": "bad"},
                     "Exit code: 2\nWall time: 0.1 seconds\nOutput:\nbad"]:
            self.assertEqual(guard.result(data), ("bad", 2))

    def test_data_root_unavailable(self):
        event = dict(self.ids, hook_event_name="UserPromptSubmit", prompt="修复")
        self.assertIn("additionalContext", str(guard.handle(event, None, self.clock)))
        self.assertIsNone(guard.handle(dict(self.ids, hook_event_name="PreToolUse"), None, self.clock))


if __name__ == "__main__":
    unittest.main()
