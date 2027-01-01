"""3.0 replay and dependency fixtures. No installed state or external runtimes."""
import json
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
import policy
import project


class V3(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = str(Path(temp.name, "工程"))
        Path(self.root).mkdir()
        self.data = str(Path(temp.name, "data"))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.turn = 0

    def write(self, path, text=""):
        p = Path(self.root, path)
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(text, encoding="utf8")
        return path

    def analyze(self, *paths):
        return impact.analyze(self.root, paths, db=self.db)

    def send(self, kind, **values):
        return guard.handle(dict(session_id="s", turn_id=str(self.turn), hook_event_name=kind,
                                 cwd=self.root, **values), self.data, 100+self.turn, self.db)

    def start(self, prompt="[统计] 修复测试"):
        self.turn += 1
        return str(self.send("UserPromptSubmit", prompt=prompt))

    def post(self, cmd="pytest", log="1 failed", code=1, **extra):
        return self.send("PostToolUse", tool_name="Bash", tool_input={"command": cmd},
                         tool_response={"exit_code": code, "output": log}, **extra)

    def state(self):
        return json.loads(self.db.execute("SELECT body FROM turns WHERE id=?",
                          (project.digest("s", str(self.turn), None),)).fetchone()[0])

    def edit(self):
        return self.send("PostToolUse", tool_name="apply_patch")

    def test_python_src_relative_reexport_cache_and_privacy(self):
        a = self.write("src/pkg/alpha.py", "VALUE = 'sentinel'")
        b = self.write("src/pkg/__init__.py", "from .alpha import VALUE")
        c = self.write("tests/test_pkg.py", "from pkg import VALUE\nimport unittest")
        self.write("tests/test_unused.py", "# from pkg.alpha import VALUE")
        cold = self.analyze(a)
        self.assertEqual(cold["affected"], [b, c])
        self.assertEqual(cold["commands"], [["python", "-m", "unittest", c]])
        self.assertEqual(self.analyze(c)["dependencies"], [b])
        self.assertEqual(self.analyze(a)["cache"], dict(changed=0, reused=4))
        self.write(b, "VALUE = 2")
        changed = self.analyze(a)
        self.assertEqual(changed["cache"]["changed"], 1)
        self.assertEqual(changed["affected"], [])
        Path(self.root, b).unlink()
        self.assertEqual(self.analyze(c)["dependencies"], [])
        data = str(self.db.execute("SELECT * FROM edges").fetchall())
        for token in ("alpha", "pkg", "VALUE", "sentinel"):
            self.assertNotIn(token, data)

    def test_python_syntax_error_still_has_importers(self):
        path = self.write("src/engine.py", "def broken(")
        test = self.write("tests/test_engine.py", "import engine")
        out = thunder.diagnose(self.root, ' File "src/engine.py", line 1\nSyntaxError: bad', self.db)
        self.assertEqual(out["file"], path)
        self.assertEqual(out["test_files"], [test])
        self.assertTrue(out["partial"])

    def test_javascript_typescript_cycles_and_runner(self):
        self.write("package.json", '{"devDependencies":{"vitest":"1"},"scripts":{"test":"DO_NOT_RUN"}}')
        a = self.write("src/widget.tsx", "import './lib';")
        b = self.write("src/lib/index.ts", "export { Widget } from '../widget.js';")
        c = self.write("src/page.js", "const w = require('./lib')")
        d = self.write("tests/ui.test.jsx", "import('../src/page')")
        self.write("src/other.ts", "// import './lib'\n/* require('./lib') */\n"
                   "const placeholder = \"import './lib'\";")
        out = self.analyze(a)
        self.assertEqual(out["dependencies"], [b])
        self.assertEqual(out["affected"], [b, c, d])
        self.assertEqual(out["commands"], [["vitest", "run", d]])
        self.assertNotIn("DO_NOT_RUN", str(out))
        self.write("package.json", '{"dependencies":{"jest":"1"}}')
        self.assertEqual(self.analyze(a)["commands"], [["jest", "--runTestsByPath", d]])

    def test_go_package_and_manifest_invalidation(self):
        self.write("go.mod", "module example.org/team\n")
        a = self.write("lib/a.go", "package lib")
        b = self.write("lib/b.go", "package lib")
        c = self.write("service/main.go", 'package service\nimport (\n local "example.org/team/lib"\n)')
        d = self.write("service/main_test.go", "package service")
        out = self.analyze(b)
        self.assertEqual(out["affected"], [a, c, d])
        self.assertEqual(out["test_files"], [d])
        self.assertIn(["go", "test", "-count=1", "./service"], out["commands"])
        self.assertEqual(self.analyze(d)["affected"], [])
        self.write("go.mod", "module example.org/other")
        self.assertEqual(self.analyze(a)["affected"], [b])
        self.assertTrue(policy.is_check("go -C services/api test -count=1 ."))

    def test_rust_crate_mod_and_integration_tests(self):
        self.write("Cargo.toml", '[package]\nname = "my-lib"')
        a = self.write("src/math/mod.rs", "pub fn add() {}")
        b = self.write("src/lib.rs", "pub mod math;")
        c = self.write("src/main.rs", "use crate::math::add;")
        d = self.write("tests/add.rs", "use my_lib::math::add;")
        out = self.analyze(a)
        self.assertEqual(out["affected"], [b, c, d])
        self.assertEqual(out["commands"], [["cargo", "test"]])
        self.assertEqual(out["test_files"], [d])

    def test_mixed_batch_and_limits(self):
        p = self.write("maths.py")
        for n in range(41):
            self.write(f"tests/test_{n}.py", "import maths")
        j = self.write("Main.java")
        h = self.write("api.h")
        t = self.write("page.ts")
        out = self.analyze(p, j, h, t)
        self.assertTrue(out["partial"])
        self.assertEqual([g["family"] for g in out["groups"]], ["Python", "JVM", "C/C++", "JS/TS"])
        self.assertEqual(len(out["groups"][0]["test_files"]), 40)
        for bad in ("../maths.py", self.write("secret.py"), self.write("node_modules/page.ts")):
            with self.assertRaises(ValueError):
                self.analyze(bad)

    def test_start_automatic_context_is_derived_and_bounded(self):
        self.write("src/marker.py", "def password_marker():\n    return 'PRIVATE_PAYLOAD'\n")
        self.write("tests/test_auth.py", "from marker import password_marker")
        out = self.start("修复 src/marker.py:2 的错误")
        self.assertIn("自动上下文", out)
        self.assertIn("邻近声明在第 1 行", out)
        self.assertIn("1 个候选测试文件", out)
        for private in ("marker", "PRIVATE_PAYLOAD", "test_auth"):
            self.assertNotIn(private, out)
            self.assertNotIn(private, str(list(self.db.iterdump())))
        self.assertNotIn("自动上下文", self.start("修复 ../src/marker.py:1"))
        self.assertIn("自动上下文", self.start("src/marker.py:2"))
        self.assertIn("行号已超出", self.start("修复 src/marker.py:99"))
        with patch("briefing.describe", side_effect=AssertionError):
            self.start("[观察] 修复 src/marker.py:2")
            self.start("[关闭提速] 修复 src/marker.py:2")

    def test_worker_anchor_rebuilt_only_on_followup_and_cleared(self):
        self.write("hidden_name.py", "def f():\n    pass\n")
        self.start()
        with patch("project.sample_text", side_effect=AssertionError):
            out = self.post(log='File "hidden_name.py", line 2\nAssertionError: payload', _worker=True)
        self.assertIn("第 2 行", str(out))
        self.send("Stop")
        self.assertNotIn("hidden_name", str(list(self.db.iterdump())))
        self.assertIn("前轮报错第 2 行", self.start("继续"))
        self.post(log="1 passed", code=0)
        self.send("Stop")
        self.assertNotIn("前轮报错", self.start("继续"))

    def test_no_match_is_not_failure_and_plan_recovers(self):
        self.start()
        for term in ("a", "b", "c"):
            tip = self.post("rg "+term, "")
        self.assertIn("没有命中", str(tip))
        self.assertEqual(self.state()["failures"], 0)
        self.assertEqual(self.state()["limit"], [3, 6, 180])
        self.post("rg valid", "hit", 0)
        self.assertEqual(self.state()["limit"], [5, 10, 240])
        out = str(self.send("Stop"))
        self.assertIn("连续空搜", out)
        self.assertIn("已恢复", out)

    def test_edit_loop_and_followup_overrides(self):
        self.start()
        self.post()
        self.edit()
        self.assertIn("相同错误", str(self.post()))
        self.assertEqual(self.state()["signal"], "修改后同错")
        self.send("Stop")
        self.assertIn("前轮出现修改后同错", self.start("继续"))
        self.assertEqual(self.state()["limit"][0], 3)
        self.send("Stop")
        self.assertNotIn("前轮出现", self.start("[默认] 继续"))
        self.assertEqual(self.state()["limit"], [5, 10, 240])

    def test_empty_checks_and_unrelated_build_do_not_resolve_error(self):
        self.start()
        self.post()
        self.edit()
        self.post()
        self.post("npm run build", "done", 0)
        self.assertEqual(self.state()["signal"], "修改后同错")
        for _ in range(2):
            self.post(log="1 skipped", code=0)
        self.assertEqual(self.state()["signal"], "无效复测")
        self.assertTrue(self.state()["pending"])
        self.post(log="1 passed", code=0)
        self.assertEqual(self.state()["phase"], "收尾")
        self.assertNotIn("signal", self.state())

    def test_many_patches_manual_modes_and_observation(self):
        for mode in ("默认", "观察", "深查", "快修"):
            self.start(f"[{mode}][统计] 修复测试")
            for _ in range(3):
                tip = self.edit()
            self.assertEqual(bool(tip), mode == "默认")
            if mode != "默认":
                self.assertEqual(self.state()["limit"], policy.tier_plan("修复", mode)["limit"])
            self.assertIn("连续修改", str(self.send("Stop")))

    def test_failure_in_subdirectory_and_quoted_path(self):
        self.write("src/my module.py", "def calc():\n    raise ValueError('secret_value')")
        self.start()
        out = self.send("PostToolUse", tool_name="Bash", tool_input=dict(command="pytest", workdir="src"),
                        tool_response=dict(output='File "my module.py", line 2\nValueError: bad', exit_code=1))
        self.assertIn("本次报错第 2 行", str(out))
        self.assertIn("邻近声明在第 1 行", str(out))
        self.assertNotIn("secret_value", str(out))
        self.send("Stop")
        self.assertNotIn("前轮报错", self.start("修复另一处问题"))

    def test_new_runner_empty_and_real_results(self):
        for cmd, empty, passed in (
            ("cargo test", "test result: ok. 0 passed; 0 failed; 1 ignored;",
             "test result: ok. 1 passed; 0 failed; 0 ignored;"),
            ("jest", "Test Suites: 1 passed\nTests: 2 skipped, 2 total", "Test Suites: 1 passed\nTests: 2 passed, 2 total"),
            ("go -C demo test .", "ok  example/foo  (cached)", "ok  example/foo  0.012s"),
        ):
            with self.subTest(cmd=cmd):
                self.start()
                self.post(cmd)
                self.edit()
                self.post(cmd, empty, 0)
                self.assertTrue(self.state()["pending"])
                self.post(cmd, passed, 0)
                self.assertFalse(self.state()["pending"])
                self.assertEqual(self.state()["phase"], "收尾")
                if cmd == "jest":
                    self.assertEqual(self.state()["executed"], 3)

    def test_ts_errors_without_exit_code_and_out_of_order_results(self):
        self.write("src/calc.ts", "export const x = 1;")
        self.start()
        for _ in range(2):
            self.post("npm run typecheck", "src/calc.ts(1,7): error TS2322: mismatch", None, tool_use_id="one")
        self.assertEqual(self.state()["failures"], 1)
        self.assertEqual(self.state()["anchor"][1], 1)
        self.assertNotIn("patterns", self.state())
