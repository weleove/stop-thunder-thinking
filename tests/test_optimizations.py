"""2.2 regressions. No providers, active Codex configuration or project executables."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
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
import policy
import project


class Optimizations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = str(self.home / "测试 repo")
        os.mkdir(self.root)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.now = 100

    def write(self, name, value):
        path = Path(self.root, name)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(value, encoding="utf8")
        return name

    def analyze(self, *paths):
        return impact.analyze(self.root, paths, db=self.db)

    def event(self, kind, cmd="", text="", code=0, tool="Bash", prompt="[统计] 修复测试"):
        self.now += 1
        return guard.handle(dict(hook_event_name=kind, session_id="s", turn_id="t", cwd=self.root,
                                 tool_name=tool, tool_input=dict(command=cmd), prompt=prompt,
                                 tool_response=dict(output=text, exit_code=code)), str(self.home), self.now)

    def post(self, cmd, text, code=0):
        return self.event("PostToolUse", cmd, text, code)

    def state(self):
        with closing(sqlite3.connect(self.home / "turns.sqlite3")) as db:
            return json.loads(db.execute("SELECT body FROM turns").fetchone()[0])

    def test_skipped_and_cached(self):
        for cmd, log, label in [
                ("python -B -X utf8 -m unittest discover -s tests", "Ran 2 tests in 0.01s\n\nOK (skipped=2)", "未执行"),
                ("pytest -q", "2 skipped in 0.02s", "未执行"),
                ("gradlew :app:test", "> Task :app:test UP-TO-DATE\nBUILD SUCCESSFUL", "复用已有结果"),
                ("gradle test", "> Task :test FROM-CACHE\nBUILD SUCCESSFUL", "复用已有结果")]:
            self.event("UserPromptSubmit")
            self.post(cmd, log)
            self.assertIn(label, self.state()["verification"])
            self.assertNotIn("通过", self.event("Stop")["systemMessage"])

    def test_partial_skips(self):
        for cmd, log in [("python -B -m unittest", "Ran 3 tests in 1s\n\nOK (skipped=1)"),
                         ("pytest", "2 passed, 1 skipped in 0.2s")]:
            self.event("UserPromptSubmit")
            self.post(cmd, log)
            self.assertTrue(self.state()["ran_tests"])

    def test_failure_survives_build_and_skips(self):
        self.event("UserPromptSubmit")
        for _ in range(2):
            self.post("ctest -R Calc", "1 tests failed out of 1", 8)
        self.post("cmake --build build", "Done")
        self.assertIn("原失败待复测", self.state()["verification"])
        self.event("Stop")
        self.event("UserPromptSubmit")
        self.assertEqual(len(self.state()["pending"]), 1)
        self.event("PostToolUse", tool="apply_patch")
        self.post("ctest -R Calc", "No tests were found")
        self.post("ctest -R Other", "0 tests failed out of 1")
        self.assertEqual(len(self.state()["pending"]), 1)
        self.post("ctest -R Calc", "100% tests passed, 0 tests failed out of 1")
        self.assertFalse(self.state()["pending"])
        self.assertEqual(self.state()["phase"], "收尾")
        summary = self.event("Stop")["systemMessage"]
        for expected in ("首次线索", "首次实测通过", "首次补丁", "钩子处理约"):
            self.assertIn(expected, summary)

    def test_environment_success_expiry_and_observe(self):
        self.event("UserPromptSubmit")
        self.post("rg words", "rg: command not found", 1)
        self.assertIn("近期未找到 rg", str(self.event("UserPromptSubmit")))
        self.post("rg words", "words")
        self.assertNotIn("近期未找到", str(self.event("UserPromptSubmit")))
        self.post("rg words", "rg: command not found", 1)
        self.now += 3601
        self.assertNotIn("近期未找到", str(self.event("UserPromptSubmit")))
        self.event("UserPromptSubmit", prompt="[观察] 修复")
        self.post("rg words", "command not found", 1)
        self.assertNotIn("近期未找到", str(self.event("UserPromptSubmit")))

    def test_adaptive_queries_and_stats(self):
        self.assertEqual(policy.query_key("rg -n -g '*.py' login src"), policy.query_key("grep -r login lib"))
        self.event("UserPromptSubmit")
        for _ in range(3):
            self.post("rg -n login src", "result")
        self.assertLess(self.state()["limit"][0], 5)
        self.assertIn("重复查询 2/3", self.event("Stop")["systemMessage"])
        self.event("UserPromptSubmit")
        self.post("pytest", "3 failed", 1)
        self.post("pytest", "1 failed", 1)
        self.assertGreater(self.state()["limit"][0], 5)

    def test_tool_sharing_is_opt_in_and_environment_scoped(self):
        for enabled in ("0", "1"):
            with patch.dict(os.environ, THUNDER_SHARE_TOOLS=enabled):
                self.root = str(self.home / ("source" + enabled))
                os.mkdir(self.root)
                self.event("UserPromptSubmit")
                self.post("rg foo", "rg: command not found", 1)
                self.root = str(self.home / ("target" + enabled))
                os.mkdir(self.root)
                self.assertEqual("近期未找到 rg" in str(self.event("UserPromptSubmit")), enabled == "1")
                with patch.dict(os.environ, VIRTUAL_ENV="different"):
                    self.assertNotIn("近期未找到 rg", str(self.event("UserPromptSubmit")))

    def test_java_downstream_batch_and_cache_invalidation(self):
        self.write("pom.xml", "<modules/>")
        self.write("lib/pom.xml", "<artifactId>lib</artifactId>")
        self.write("client/pom.xml", "<artifactId>client</artifactId><dependency><artifactId>lib</artifactId></dependency>")
        a = self.write("lib/src/main/java/org/Calc.java", "package org;\nclass Calc {}")
        b = self.write("lib/src/main/java/org/B.java", "package org;\nclass B {}")
        other = self.write("lib/src/main/java/org/Unrelated.java", "class Unrelated {}")
        t = self.write("client/src/test/java/test/UseTest.java", "package test;\nimport org.Calc;\nclass UseTest {}")
        cold = self.analyze(a, b, b)
        self.assertEqual(cold["downstream_tests"], {"client": ["test.UseTest"]})
        self.assertEqual(cold["commands"], [["mvn", "-pl", "lib", "test"], ["mvn", "-pl", "client", "-am", "test"]])
        with patch("project.sample_text", wraps=project.sample_text) as sample:
            hot = self.analyze(a, b)
            self.assertNotIn(other, [call.args[1] for call in sample.call_args_list])
        self.assertEqual(hot["cache"], {"changed": 0, "reused": 4})
        self.assertEqual(cold["commands"], hot["commands"])
        self.write(t, "package test;\nclass UseTest {}")
        result = self.analyze(a)
        self.assertEqual(result["cache"]["changed"], 1)
        self.assertFalse(result["downstream_tests"])
        self.assertIn("client", result["regression_commands"][0])
        Path(self.root, other).unlink()
        self.analyze(a)
        rows = self.db.execute("SELECT * FROM edges").fetchall()
        self.assertEqual(len(rows), 3)
        self.assertNotIn("Unrelated", str(rows))
        self.assertNotIn("Calc", str(rows))

    def test_gradle_batches(self):
        self.write("settings.gradle.kts", "")
        self.write("lib/build.gradle", "")
        self.write("client/build.gradle", "implementation project(':lib')")
        paths = [self.write(f"lib/{name}.java", f"package p;\nclass {name} {{}}") for name in ("A", "B")]
        for name in ("A", "B"):
            self.write(f"client/src/test/{name}Test.java", f"import p.{name};")
        self.assertIn(["gradle", ":client:test", "--tests", "ATest", "--tests", "BTest"],
                      self.analyze(*paths)["commands"])

    def test_deep_target_and_unrelated_scan_limit(self):
        src = self.write("mod/src/main/java/a/b/c/d/e/f/g/h/i/j/K.java", "class K {}")
        self.write("mod/pom.xml", "")
        self.assertEqual(self.analyze(src)["module"], "mod")
        with patch("project.inspect", return_value=([], None, False)):
            result = self.analyze(src)
            self.assertEqual(result["module"], "mod")
            self.assertTrue(result["partial"])

    def test_truncation_survives_index_reuse(self):
        self.write("a.py", "\n".join(f"def f{i}(): pass" for i in range(501)))
        for _ in range(2):
            self.assertTrue(project.index(self.root, self.db, "f500")["partial"])

    def test_index_output_limit(self):
        for i in range(21):
            self.write(f"f{i}.py", "def duplicate(): pass")
        result = project.index(self.root, self.db, "duplicate")
        self.assertEqual(len(result["matches"]), 20)
        self.assertTrue(result["partial"])

    def test_mixed_batch_and_distinct_projects(self):
        a = self.write("src/A.java", "class A {}")
        b = self.write("src/B.cpp", "int main() {}")
        self.write("pom.xml", "")
        self.write("CMakeLists.txt", "add_executable(app src/B.cpp)")
        result = self.analyze(a, b)
        self.assertEqual(result["commands"], [["mvn", "test"], ["cmake", "--build", "build", "--target", "app"]])
        self.assertEqual(len(result["groups"]), 2)
        self.root = str(self.home / "another")
        self.write(a, "class B {}")
        self.assertEqual(self.analyze(a)["cache"]["reused"], 0)

    def test_cache_missing_table_and_bad_json(self):
        a = self.write("src/A.java", "class A {}")
        self.analyze(a)
        self.db.execute("UPDATE edges SET facts='not-json'")
        self.assertEqual(self.analyze(a)["cache"]["changed"], 1)
        self.db.execute("DROP TABLE edges")
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.analyze(a)["cache"]["changed"], 1)

    def test_native_cache_and_batch(self):
        a = self.write("a.hpp", "")
        b = self.write("b.cpp", '#include "a.hpp"')
        c = self.write("c.cpp", "")
        self.write("CMakeLists.txt", "add_library(b b.cpp)\nadd_library(c c.cpp)")
        for _ in range(2):
            result = self.analyze(a, c)
            self.assertEqual(result["commands"], [["cmake", "--build", "build", "--target", "b", "c"]])
        self.write(b, "int value;")
        self.assertFalse(self.analyze(a)["targets"])

    def test_compile_commands_and_depfile(self):
        hdr = self.write("inc/api.h", "")
        self.write("src/a.cc", "#include HEADER")
        obj = "CMakeFiles/calc.dir/a.cc.o"
        self.write("build/compile_commands.json", json.dumps([dict(file="../src/a.cc", output=obj,
            directory=str(Path(self.root, "build")), command="never-run -o "+obj)]))
        self.write("build/"+obj+".d", obj+": ../src/a.cc \\\n ../inc/api.h\n")
        with patch("subprocess.run", side_effect=AssertionError):
            report = self.analyze(hdr)
        self.assertEqual(report["metadata"], ["compile_commands.json", "depfile"])
        self.assertEqual(report["targets"], ["calc"])

    def test_cmake_file_api(self):
        p = self.write("src/a.cpp", "")
        folder = "build/.cmake/api/v1/reply/"
        self.write(folder+"index-1.json", json.dumps({"objects": [{"kind": "codemodel", "jsonFile": "model.json"}]}))
        self.write(folder+"model.json", json.dumps({"configurations": [{"targets": [
            {"id": "a", "name": "lib", "jsonFile": "a.json"}, {"id": "b", "name": "app", "jsonFile": "b.json"}]}]}))
        self.write(folder+"a.json", json.dumps({"sources": [{"path": p}]}))
        self.write(folder+"b.json", json.dumps({"dependencies": [{"id": "a"}]}))
        result = self.analyze(p)
        self.assertEqual(result["linked_targets"], ["app"])
        self.assertIn("CMake File API", result["metadata"])
        self.write(folder+"index-2.json", "{")
        self.assertTrue(self.analyze(p)["partial"])

    def test_delta_only_persists_hashes(self):
        def delta(value):
            return thunder.delta(self.db, self.root, "a.py", 1, 2, 512, value)
        first = "head\n1 | original-secret\n2 | keep"
        self.assertEqual(delta(first), first)
        self.assertIn("无变化", delta(first))
        change = delta(first.replace("original-secret", "changed"))
        self.assertNotIn("keep", change)
        self.assertIn("changed", change)
        self.assertNotIn("original-secret", str(self.db.execute("SELECT * FROM excerpts").fetchall()))

    def test_diagnose_cpp_and_python(self):
        self.write("CMakeLists.txt", "add_executable(calc src/main.cpp)")
        self.write("src/main.cpp", "int main() { return sum(); }")
        self.write("src/lib.hpp", "int sum();")
        report = thunder.diagnose(self.root, "src/main.cpp:1:12: error: missing sum", self.db)
        self.assertEqual(report["targets"], ["calc"])
        self.assertIn("sum()", report["context"])
        self.assertIn(["src/lib.hpp", 1], report["definitions"]["sum"])
        self.write("one.py", "x = 1")
        self.assertEqual(thunder.locate(self.root, '  File "one.py", line 1'), ("one.py", 1))
        self.assertFalse(thunder.locate(self.root, "../one.py:1: error"))

    def test_diagnose_cli(self):
        self.write("pom.xml", "")
        self.write("src/Foo.java", "class Foo {}")
        self.write("build.log", "[ERROR] src/Foo.java:[1,3] cannot find symbol")
        proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(PLUGIN/"thunder.py"),
                              "diagnose", "build.log"], env=dict(os.environ, CODEX_HOME=str(self.home)),
                              cwd=self.root, capture_output=True, check=True)
        self.assertEqual(json.loads(proc.stdout)["commands"], [["mvn", "test"]])

    def test_prefer_actionable_location(self):
        self.write("old.cpp", "int a;")
        self.write("src/b.cpp", "int b;")
        log = "old.cpp:1: warning: ignore\nsrc/b.cpp(1,2): error C1234: missing"
        self.assertEqual(thunder.locate(self.root, log), ("src/b.cpp", 1))
        self.write("test.py", "test()")
        self.write("main.py", "oops()")
        trace = ' File "test.py", line 1\n File "main.py", line 1'
        self.assertEqual(thunder.locate(self.root, trace), ("main.py", 1))

    def test_no_improvement_for_skipped_or_cache_hits(self):
        self.event("UserPromptSubmit")
        self.post("mvn test", "Tests run: 2, Failures: 2, Errors: 0", 1)
        self.post("mvn test", "Tests run: 0, Failures: 0, Errors: 0")
        self.assertEqual(self.state()["improved"], 0)
        self.assertTrue(self.state()["pending"])
        self.assertNotIn("passed_at", self.state())

    def test_worker_read_only_pre_path(self):
        self.event("UserPromptSubmit")
        self.event("PreToolUse", "pytest")
        with closing(guard.connect(str(self.home))) as db:
            history = []
            db.set_trace_callback(history.append)
            guard.handle(dict(session_id="s", turn_id="t", cwd=self.root, hook_event_name="PreToolUse",
                              tool_name="Bash", tool_input={"command": "cmake --build build"}, _worker=True),
                         str(self.home), self.now, db)
        self.assertTrue(history)
        self.assertTrue(all(sql.startswith("SELECT") for sql in history))

    def test_auto_engine_and_failed_probe(self):
        with patch("subprocess.run"), patch("install.connected", return_value=True):
            self.assertEqual(install.auto_engine("codex", self.home), "mcp")
        with patch("subprocess.run", side_effect=OSError):
            self.assertEqual(install.auto_engine("codex", self.home), "lite")
        for ok in (True, False):
            packet = {"id": 2, "result": {"data": [{"name": install.MARKET, "tools": {"on_event": {}} if ok else {}}]}}
            with patch("subprocess.Popen") as ctor:
                proc = ctor.return_value
                proc.stdout = io.StringIO(json.dumps(packet)+"\n")
                proc.stdin = io.StringIO()
                self.assertEqual(install.connected("codex", {}, self.home), ok)
