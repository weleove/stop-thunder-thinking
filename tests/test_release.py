"""2.3 and 2.4 regression replays, isolated from the user's Codex home."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/stop-thunder-thinking"
sys.path.insert(0, str(PLUGIN))
import thunder
import guard
import impact
import install
import project
import worker
import lifecycle
import runtime_probe
import threading


class Release(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.data = str(self.home / "data")
        self.root = self.home / "项目 repo"
        for sub in ("a", "b"):
            (self.root / sub).mkdir(parents=True)
        self.now = 100
        self.ids = dict(session_id="s", turn_id="t", cwd=str(self.root))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def event(self, kind, **kw):
        return guard.handle(dict(self.ids, hook_event_name=kind, **kw), self.data, self.now)

    def start(self, prompt="[统计] 修复测试", turn="t", **kw):
        self.ids["turn_id"] = turn
        return self.event("UserPromptSubmit", prompt=prompt, **kw)

    def post(self, cmd="pytest", log="1 failed", code=1, sub="a", via=False, **kw):
        args = dict(tool_name="Bash", tool_input=dict(command=cmd, workdir=str(self.root/sub)),
                    tool_response=dict(output=log, exit_code=code), **kw)
        if via:
            args.update(self.ids, hook_event_name="PostToolUse")
            return worker.dispatch(dict(method="tools/call", params=dict(name="on_event", arguments=args)), self.data)
        return self.event("PostToolUse", **args)

    def state(self):
        with closing(guard.connect(self.data)) as db:
            key = project.digest(self.ids["session_id"], self.ids["turn_id"], self.ids.get("agent_id"))
            return json.loads(db.execute("SELECT body FROM turns WHERE id=?", (key,)).fetchone()[0])

    def write(self, path, text):
        p = self.root / path
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(text, encoding="utf8")
        return path

    def test_uncertain_or_empty_cannot_clear_failed_test(self):
        for cmd, log, expected in [
            ("ctest", "1/1 Test #1: A ... ***Skipped 0.01 sec\n100% tests passed, 0 tests failed out of 1", "未执行"),
            ("gradle test", "BUILD SUCCESSFUL in 2s", "待复测"),
            ("go test ./...", "ok   example.org/lib   (cached)", "复用"),
            ("pytest", "1 passed, 1 error in 0.2s", "失败"),
            ("pytest", "1 passed, 2 errors in 1s", "失败"),
            ("gradle test", "1 test completed, 0 failed, 1 skipped\nBUILD SUCCESSFUL", "未执行")]:
            with self.subTest(log=log):
                self.start()
                self.post(cmd)
                self.event("PostToolUse", tool_name="apply_patch")
                self.post(cmd, log, None if cmd == "pytest" else 0)
                s = self.state()
                self.assertIn(expected, s["verification"])
                self.assertEqual(len(s["pending"]), 1)
                self.assertFalse(s["ran_tests"])
                self.assertNotEqual(s["phase"], "收尾")

    def test_ctest_partial_skips_and_real_build(self):
        self.start()
        self.post("cmake --build out")
        self.post("cmake --build out", "ok", 0)
        self.assertFalse(self.state()["pending"])
        self.post("ctest", "1/2 Test #1: A ... ***Skipped 0.01 sec\n2/2 Test #2: B ... Passed 0.01 sec\n"
                  "100% tests passed, 0 tests failed out of 2", 0)
        self.assertTrue(self.state()["ran_tests"])
        self.assertIn("实测用例 1", self.event("Stop")["systemMessage"])

    def test_worker_workdir_and_agent(self):
        self.ids["agent_id"] = "child"
        self.start()
        self.post(via=True)
        self.post(log="1 passed", code=0, via=True, sub="b")
        self.assertEqual(len(self.state()["pending"]), 1)
        self.post(log="1 passed", code=0, via=True)
        self.assertFalse(self.state()["pending"])
        self.assertEqual(self.state()["shells"], 3)

    def test_continuation_scope_and_override(self):
        self.start("[快修][统计] 修复登录 SECRET")
        self.post()
        self.event("Stop")
        self.assertIn("快修", str(self.start("继续", "t2")))
        self.assertEqual(len(self.state()["pending"]), 1)
        self.event("Stop")
        self.assertIn("深查", str(self.start("[深查] 按照刚才的方案修改", "t3")))
        self.assertIn("修复", str(self.start("还是报错", "t4")))
        self.assertNotIn(b"SECRET", Path(self.data, "turns.sqlite3").read_bytes())
        self.start("[关闭提速] 继续", "t5")
        self.assertIsNone(self.start("继续", "t6"))

    def test_continuation_expires_and_is_isolated(self):
        self.start("[深查] 找出死锁原因")
        self.event("Stop")
        for field in ("agent_id", "session_id", "cwd"):
            old = self.ids.copy()
            self.ids[field] = "other"
            self.assertIsNone(self.start("继续", "new"))
            self.ids = old
        self.now += 3601
        self.assertIsNone(self.start("继续", "next"))

    def test_non_code_is_passive_and_tiers_trigger(self):
        self.assertIn("微调", str(self.start("调整标题字体")))
        self.assertIn("复杂", str(self.start("找出死锁原因")))
        self.assertIsNone(self.start("帮我总结这份周报"))
        for _ in range(3):
            self.assertIsNone(self.post("cat a.py", "x", 0, sub=""))
            self.assertIsNone(self.event("PreToolUse", tool_name="Bash", tool_input={"command":"cat a.py"}))
        self.assertIsNone(self.event("Stop"))

    def test_late_failure_is_reported_once_without_reopening(self):
        self.start()
        self.event("Stop")
        self.assertIsNone(self.post(tool_use_id="late"))
        self.assertIsNone(self.post(tool_use_id="late"))
        self.assertIsNone(self.event("Stop"))
        out = self.start("继续", "t2")
        self.assertIn("迟到", str(out))
        self.assertEqual(len(self.state()["pending"]), 1)
        self.assertNotIn("迟到", str(self.start("继续", "t3")))

    def test_out_of_order_success_and_duplicate_events(self):
        self.start()
        for uid in ("old", "new"):
            self.event("PreToolUse", tool_name="Bash", tool_use_id=uid,
                       tool_input=dict(command="pytest",workdir=str(self.root/"a")))
        self.post(tool_use_id="new")
        self.post(log="1 passed", code=0, tool_use_id="old")
        self.post(tool_use_id="new")
        self.assertEqual(len(self.state()["pending"]), 1)
        self.assertEqual(self.state()["failures"], 1)

    def test_stop_drains_an_async_post_without_holding_writer_lock(self):
        self.start()
        self.event("PreToolUse", tool_name="Bash", tool_use_id="async", tool_input={"command":"pytest"})
        thread = threading.Timer(.02, self.post, kwargs={"tool_use_id": "async"})
        thread.start()
        try:
            message = self.event("Stop")["systemMessage"]
        finally:
            thread.join()
        self.assertIn("检查失败", message)
        self.assertNotIn("统计不完整", message)

    def test_late_failure_during_followup(self):
        self.start()
        self.event("Stop")
        self.start("[统计] 继续", "next")
        self.ids["turn_id"] = "t"
        self.post(tool_use_id="late")
        self.ids["turn_id"] = "next"
        self.assertEqual(len(self.state()["pending"]), 1)
        message = self.event("Stop")["systemMessage"]
        self.assertIn("前轮迟到 1条", message)

    def test_late_expiry(self):
        self.start()
        self.event("Stop")
        self.now += lifecycle.LATE_TTL + 1
        self.post()
        self.assertNotIn("迟到", str(self.start("继续", "next")))
        self.assertFalse(self.state()["pending"])

    def test_hybrid_mode_disconnect_and_recovery(self):
        self.start(_engine="mcp")
        self.post(tool_use_id="one", via=True)
        self.post(tool_use_id="one")
        self.assertEqual(self.state()["shells"], 1)
        self.assertEqual(self.state()["engine"], "mcp")
        self.post(tool_use_id="two")
        self.post(tool_use_id="two", via=True)
        self.assertEqual(self.state()["engine"], "lite-fallback")
        self.post(log="1 passed", code=0, tool_use_id="three", via=True)
        self.assertEqual(self.state()["engine"], "mcp")
        msg = self.event("Stop")["systemMessage"]
        self.assertIn("轻量接管 1次", msg)
        self.assertIn("命令 3", msg)

    def test_untagged_duplicate_commands_are_distinct(self):
        self.start(_engine="mcp")
        with patch.object(lifecycle, "RUNTIME", {"engine":"mcp"}), patch.object(lifecycle, "heartbeat"):
            for _ in range(2):
                self.post(via=True)
                self.post()
        self.assertEqual(self.state()["shells"], 2)

    def test_estimate_and_prior_timing(self):
        with patch.object(lifecycle, "RUNTIME", {"engine":"command", "latency":{"python_ms":20}}), \
                patch.object(lifecycle, "heartbeat"):
            self.start()
            self.event("PreToolUse", tool_name="Bash", tool_use_id="p", tool_input={"command":"pytest"})
            self.post(tool_use_id="p")
            self.now += 12
            self.assertIn("同步等待估计 60ms", self.event("Stop")["systemMessage"])
            self.start(turn="next")
            self.assertIn("上次同任务 12秒", self.event("Stop")["systemMessage"])

    def test_default_tag_and_non_code_stats(self):
        self.start("[快修] 修复代码")
        self.event("Stop")
        self.start("[统计][默认] 继续", "next")
        self.assertEqual(self.state()["mode"], "默认")
        self.start("[统计] 请总结这份周报", "report")
        for _ in range(4):
            self.assertIsNone(self.post("cat x.py", "x", 0))
        self.assertIn("提醒 0", self.event("Stop")["systemMessage"])

    def test_installed_mcp_has_async_companion_and_identifiers(self):
        root = self.home / "store"
        install.stage(root, "mcp")
        folder = root/"runtime-mcp"/install.NAME/"hooks"
        hooks = json.loads((folder/"hooks.json").read_bytes())["hooks"]
        mcp, backup = hooks["PostToolUse"][0]["hooks"]
        self.assertTrue(backup["async"])
        for name in ("agent_id", "tool_use_id"):
            self.assertEqual(mcp["input"][name], "$"+"{"+name+"}")
        self.assertEqual(len(hooks["PreToolUse"][0]["hooks"]), 1)
        self.assertEqual(json.loads((folder/"runtime.json").read_bytes())["engine"], "mcp")

    def test_auto_rejects_slow_or_broken_worker(self):
        metrics = dict(worker_ok=True, python_ms=160, stdio_ms=4)
        with patch("subprocess.run"), patch("install.connected", return_value=True):
            self.assertEqual(install.auto_engine("codex", self.home, metrics), "mcp")
            for changes in [dict(stdio_ms=80), dict(stdio_ms=170), dict(worker_ok=False)]:
                self.assertEqual(install.auto_engine("codex", self.home, dict(metrics, **changes)), "lite")

    def test_doctor_recognizes_repository_marketplace(self):
        items = [{"pluginId": install.SELECTOR, "enabled": False},
                 {"pluginId": "stop-thunder-thinking@stop-thunder", "enabled": True, "version": "3.0.0"}]
        with patch.dict(os.environ, CODEX_HOME=str(self.home)), \
                patch("runtime_probe.measurements", return_value={"worker_ok": True}), \
                patch("install.auto_engine"), patch("subprocess.check_output") as listing:
            listing.return_value = json.dumps({"installed": items})
            report = runtime_probe.doctor(exe="codex")
            self.assertTrue(report["installed"] and report["enabled"])
            self.assertEqual(report["engine"], "command")
            self.assertEqual(report["version"], "3.0.0")
            self.assertFalse(any("未检测到" in note for note in report["notes"]))
            items[0]["enabled"] = True
            listing.return_value = json.dumps({"installed": items})
            self.assertIn("重复执行", str(runtime_probe.doctor(exe="codex")["notes"]))

    def test_doctor_offline_and_heartbeat(self):
        source = self.home/"stop-thunder-thinking-source"
        install.stage(source, "lite")
        with patch.dict(os.environ, CODEX_HOME=str(self.home)), \
                patch.object(lifecycle, "RUNTIME", {"engine":"lite", "latency":{}}), \
                patch("runtime_probe.measurements", return_value={"worker_ok":True}), \
                patch("subprocess.check_output", side_effect=AssertionError):
            self.start()
            self.post()
            self.event("Stop")
            report = runtime_probe.doctor(offline=True)
            self.assertIsNone(report["enabled"])
            self.assertEqual(set(report["recent_events"]), {"submit", "post", "stop"})
            self.assertNotIn("pytest", str(report))
            for path in (source/"health").iterdir():
                os.utime(path, (100, 100))
            self.assertFalse(runtime_probe.doctor(offline=True)["recent_events"])

    def test_shared_scan_and_batched_index(self):
        self.write("pom.xml", "<project/>")
        for i in range(30):
            self.write(f"src/main/java/pkg/A{i}.java", f"class A{i} {{ int go() {{return 1;}} }}")
        def diagnose():
            return thunder.diagnose(str(self.root), "src/main/java/pkg/A2.java:1: error: invalid", self.db)
        first = diagnose()
        sql = []
        self.db.set_trace_callback(sql.append)
        with patch("project.inspect", wraps=project.inspect) as scan:
            self.assertEqual(first, diagnose())
        self.assertEqual(scan.call_count, 1)
        self.assertLessEqual(sum("FROM symbols" in s for s in sql), 2)

    def test_native_target_collision(self):
        self.write("CMakeLists.txt", "add_executable(app main.cpp)\nadd_test(NAME App COMMAND app)")
        self.write("Makefile", "app: legacy.cpp")
        self.write("main.cpp", "int main(){}")
        path = self.write("legacy.cpp", "int main(){}")
        self.assertEqual(impact.analyze(str(self.root), path)["commands"], [["make", "app"]])

    def test_batch_all_java_tests(self):
        self.write("pom.xml", "<project/>")
        path = self.write("src/main/java/a/Calc.java", "package a;\nclass Calc{}")
        for i in range(11):
            self.write(f"src/test/java/a/C{i}Test.java", f"package a;\nclass C{i}Test {{ Calc c; }}")
        result = impact.analyze(str(self.root), path)
        self.assertEqual(len(result["commands"]), 2)
        self.assertFalse(result["partial"])
        self.assertEqual(sum(cmd[1].count("Test") for cmd in result["commands"]), 11)

    @unittest.skipUnless(os.name == "nt", "Windows case folding")
    def test_windows_case(self):
        self.write("core/pom.xml","<project/>")
        path = self.write("core/src/main/java/a/Calc.java","package a;\nclass Calc{}")
        for name in (path, path.upper()):
            self.assertEqual(impact.analyze(str(self.root), name)["module"], "core")
