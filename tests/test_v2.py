"""Regression cases for 2.0. All workspaces and provider calls are isolated."""
import contextlib
import io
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
import install
import policy
import project
import worker


class V2Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "测试 project"
        self.root.mkdir()
        self.data = str(self.home / "state")
        self.when = 50
        self.turn = 0
        self.start()

    def event(self, kind, cmd="", response="", **extra):
        ev = dict(session_id="unit", turn_id=str(self.turn), hook_event_name=kind,
                  tool_name="Bash", tool_input={"command": cmd}, tool_response=response,
                  cwd=str(self.root))
        ev.update(extra)
        return guard.handle(ev, self.data, self.when)

    def start(self, prompt="[统计] 修复登录失败"):
        self.turn += 1
        return self.event("UserPromptSubmit", prompt=prompt)

    def run_pair(self, command, output):
        self.assertIsNone(self.event("PreToolUse", command))
        return self.event("PostToolUse", command, output)

    def write(self, path, text):
        p = self.root / path
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(text, encoding="utf8")

    def test_tiers(self):
        for prompt, tier, calls in (("修改 CSS 颜色", "微调", 4), ("修复登录失败", "修复", 10),
                                     ("开发新功能", "开发", 16), ("排查并发死锁", "复杂", 25)):
            out = str(self.start(prompt))
            self.assertIn(tier, out)
            self.assertIn(str(calls)+" 次", out)
        self.assertIn("high", str(self.start("[深查] 修改 CSS")))
        self.assertIn("low", str(self.start("[快修] 修复报错")))

    def test_abab_and_three_files(self):
        for seq in ("ab", "abc"):
            self.start()
            for item in seq * 2:
                self.run_pair("cat " + item + ".py", item)
            answer = self.event("PreToolUse", "Get-Content .\\a.py")
            self.assertIn("交替读取", str(answer))
            self.assertIsNone(self.event("PreToolUse", "cat a.py"))

    def test_alias_and_file_change(self):
        self.write("main.py", "one")
        self.run_pair("cat main.py", "one")
        self.run_pair("Get-Content ./main.py", "one")
        self.write("main.py", "new content")
        self.assertIsNone(self.event("PreToolUse", "type main.py"))

    def test_fast_mode_only_when_full_text_matches(self):
        self.write("a.py", "one\ntwo\n")
        self.start("[快修] 修复异常")
        self.run_pair("cat a.py", "one")
        self.assertIsNone(self.event("PreToolUse", "type a.py"))
        self.start("[快修] 修复异常")
        self.run_pair("cat a.py", "one\ntwo")
        self.assertIn("deny", str(self.event("PreToolUse", "Get-Content a.py")))
        self.assertIsNone(self.event("PreToolUse", "Get-Content a.py"))

    def test_mixed_flags_and_different_results(self):
        self.run_pair("cat a.py", "1")
        self.run_pair("Get-Content a.py", "2")
        self.assertIsNone(self.event("PreToolUse", "cat a.py"))
        self.run_pair("Get-Content a.py", "2")
        self.assertIsNone(self.event("PreToolUse", "Get-Content -Encoding utf8 a.py"))

    def test_search_detection(self):
        self.run_pair("rg -n login src", "hit1")
        self.run_pair("grep -r login app", "hit2")
        self.assertIn("反复搜索", str(self.run_pair("Select-String -Pattern login", "hit3")))

    def test_patch_rechecks_and_progress(self):
        self.run_pair("pytest", {"exit_code": 1, "output": "5 failed"})
        self.event("PostToolUse", tool_name="apply_patch")
        tip = self.run_pair("pytest", {"exit_code": 1, "output": "2 failed"})
        self.assertIn("失败数下降", str(tip))
        self.run_pair("pytest", "10 passed")
        self.assertIn("检查通过", str(self.event("Stop")))

    def test_progress_after_patch_needs_new_check(self):
        self.run_pair("pytest", "10 passed")
        self.event("PostToolUse", tool_name="apply_patch")
        self.assertIn("改后待检查", str(self.event("Stop")))

    def test_do_not_report_unknown_as_success(self):
        for cmd, data in [("pytest", ""), ("pytest", "2 failed, 1 passed"), ("pytest", {"exit_code": 0, "output": "no tests ran"}),
                          ("pytest | echo done", {"exit_code": 0, "output": "ok"})]:
            self.start()
            self.run_pair(cmd, data)
            self.assertNotIn("检查通过", str(self.event("Stop")))

    def test_same_error_despite_edits(self):
        self.run_pair("pytest", "FAILED test_login.py::test_a")
        self.event("PostToolUse", tool_name="apply_patch")
        self.assertIn("相同错误", str(self.run_pair("pytest", "FAILED test_login.py::test_a")))

    def fail_twice(self):
        for _ in range(2):
            self.run_pair("pytest", {"exit_code": 1, "output": "AssertionError: private-case"})
        self.event("Stop")

    def test_memory_scope_and_invalidation(self):
        self.write("main.py", "x=1")
        self.fail_twice()
        self.assertNotIn("最近有", str(self.start("修复购物车")))
        self.assertIn("最近有", str(self.start()))
        self.assertIn("上次", str(self.run_pair("pytest", {"exit_code": 1, "output": "AssertionError: private-case"})))
        self.write("main.py", "x=11371")
        self.assertNotIn("最近有", str(self.start()))
        self.assertNotIn(b"private-case", Path(self.data, "turns.sqlite3").read_bytes())

    def test_memory_expiry_and_observation(self):
        self.start("[观察] 修复登录失败")
        self.fail_twice()
        self.assertNotIn("最近有", str(self.start()))
        self.fail_twice()
        self.when += 86401
        self.assertNotIn("最近有", str(self.start()))

    def test_success_clears_history(self):
        self.fail_twice()
        self.assertIn("最近有", str(self.start()))
        self.run_pair("pytest", "10 passed")
        self.assertNotIn("最近有", str(self.start()))

    def test_index_and_invalidation(self):
        self.write("src/service.py", "def login(): pass\n")
        self.write("test.ts", "function validate() {}")
        self.write(".env", "secret")
        self.write("node_modules/z.py", "def login(): pass")
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual(project.index(str(self.root), db, "login")["matches"], [["src/service.py", 1]])
            self.assertEqual(project.index(str(self.root), db)["reused"], 2)
            self.write("src/service.py", "def logout(): pass\n\n")
            updated = project.index(str(self.root), db, "login")
            self.assertEqual((updated["reused"], updated["changed"], updated["matches"]), (1, 1, []))
            self.assertNotIn("service.py", str(db.execute("SELECT * FROM symbols").fetchall()))

    def test_never_inject_manifest_scripts(self):
        self.write("package.json", '{"scripts":{"test":"PRIVATE_CONTENT","evil":"BAD"}}')
        out = str(self.start())
        self.assertIn("已有脚本 test", out)
        self.assertNotIn("PRIVATE_CONTENT", out)
        self.assertNotIn("evil", out)

    def test_context_and_path_safety(self):
        for name in ("../x.py", "secret.py", "node_modules/x.py", ".env", "C:/abs.py", "//host/share.py"):
            with self.assertRaises(ValueError):
                project.read_source(str(self.root), name)
        lines = ["import os", "def login():"] + ["    pass"] * 40 + ["    return check()"] + [""] * 40 + ["def check():", "    pass"]
        out = project.excerpt(lines, 43, 3, 500)
        for item in ("return check", "def login", "def check", "import os"):
            self.assertIn(item, out)
        self.assertLessEqual(len(out), 500)

    def test_log_compression(self):
        log = "heartbeat\n" * 600 + "AssertionError: expected A\ntrace\n" + "heartbeat\n" * 300 + "2 failed"
        compact = thunder.distill(log, 512)
        self.assertIn("expected A", compact)
        self.assertIn("2 failed", compact)
        self.assertLessEqual(len(compact), 512)

    def test_supported_effort(self):
        self.assertEqual(thunder.choose("修改 CSS", "low,high")["selected"], "low")
        self.assertEqual(thunder.choose("分析并发", "low,medium,high")["selected"], "high")
        self.assertIsNone(thunder.choose("分析并发", "")["selected"])
        self.assertIsNone(thunder.choose("[观察] 分析并发", "low,high")["selected"])
        with self.assertRaises(ValueError):
            thunder.choose("test", "low,-bad")

    def test_prompt_passed_as_data(self):
        with patch("subprocess.check_output", return_value=b" --effort "), patch("subprocess.run") as run:
            thunder.run_prompt("--model test; echo hello", "medium", "codex", False)
            self.assertEqual(run.call_args.args[0], ["codex", "exec", "--effort", "medium", "-"])
            self.assertEqual(run.call_args.kwargs, {"input": b"--model test; echo hello"})
        with contextlib.redirect_stdout(io.StringIO()), patch("subprocess.run") as run:
            thunder.run_prompt("test", "", None, True)
            run.assert_not_called()

    def test_optional_worker_and_installer(self):
        for name in ("command", "lite", "mcp"):
            install.stage(self.home / "store", name)
            folder = self.home / "store" / ("runtime-" + name) / install.NAME
            events = json.loads((folder / "hooks/hooks.json").read_text(encoding="utf8"))["hooks"]
            self.assertEqual("PreToolUse" in events, name != "lite")
            self.assertEqual((folder / "mcp.json").exists(), name == "mcp")
        self.assertIn("on_event", str(worker.dispatch({"method": "tools/list"}, self.data)))
        with self.assertRaises(ValueError):
            worker.dispatch({"method": "tools/call", "params": {"name": "on_event", "arguments": {"hook_event_name": "Stop"}}}, self.data)

