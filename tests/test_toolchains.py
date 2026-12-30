"""2.1 fixtures run without a compiler, project scripts, network or persistent user data."""
from contextlib import closing
import os
import json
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


class Toolchains(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.root = self.home / "多语言 repo"
        self.root.mkdir()
        self.db = str(self.home / "db")

    def put(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf8")
        return name

    def analyze(self, path=None, **kw):
        return impact.analyze(str(self.root), path, **kw)

    def event(self, kind, cmd=None, result=None, prompt="[统计] 修复测试"):
        return guard.handle(dict(session_id="s", turn_id="t", cwd=str(self.root), prompt=prompt,
                                 hook_event_name=kind, tool_name="Bash", tool_input={"command": cmd},
                                 tool_response=result), self.db, 100)

    def verify(self, cmd, output):
        self.event("UserPromptSubmit")
        self.assertIsNone(self.event("PreToolUse", cmd))
        self.event("PostToolUse", cmd, output)
        return self.event("Stop")["systemMessage"]

    def test_automatic_detection_cache_and_no_injection(self):
        self.put("a/build.gradle.kts", 'useJUnitPlatform()\nprintln("PRIVATE_ACTION")')
        self.put("a/src/main/java/a/X.java", "class X {}")
        self.put("native/CMakeLists.txt", "enable_testing()\nfind_package(GTest REQUIRED)")
        self.put("native/tests/xxx.cc", "TEST(Suite, One) {}")
        out = str(self.event("UserPromptSubmit"))
        for name in ("Java", "Gradle", "JUnit", "C/C++", "CMake", "CTest", "GoogleTest", "--tests", "--target"):
            self.assertIn(name, out)
        self.assertNotIn("PRIVATE_ACTION", out)
        self.put("a/build.gradle.kts", "useTestNG()")
        self.assertNotIn("JUnit", str(self.event("UserPromptSubmit")))
        self.assertIn("TestNG", str(self.event("UserPromptSubmit")))
        self.assertNotIn(b"PRIVATE_ACTION", Path(self.db, "turns.sqlite3").read_bytes())
        with patch("project.profile", side_effect=AssertionError("must not inspect")):
            self.assertIsNone(self.event("UserPromptSubmit", prompt="[观察] 修复测试"))
            self.assertIsNone(self.event("UserPromptSubmit", prompt="[关闭提速] 修复测试"))

    def test_profile_and_paths(self):
        for item in ("gradlew", "pom.xml", "app.sln", "a.csproj", "Makefile", "build.ninja", "src/X.kt",
                     "main.c", "main.py", "src/app.ts", "src/main.rs", "main.go", "pytest.ini"):
            self.put(item)
        result = self.analyze()
        self.assertEqual(result["build"], ["Gradle", "MSBuild", "Make", "Maven", "Ninja"])
        self.assertEqual(result["languages"], ["C#", "C/C++", "Go", "Kotlin", "Python", "Rust", "TypeScript"])
        self.assertIn("pytest", result["tests"])
        for item in ("../a.java", "secret.java", ".config/a.cpp", "build/a.hpp", "a.py"):
            with self.assertRaises(ValueError):
                self.analyze(item)
        with self.assertRaises(ValueError):
            self.analyze("main.c", build_dir="../out")
        self.put("big.c", "x"*512001)
        self.assertTrue(self.analyze("main.c")["partial"])

    def test_maven_selects_one_module_and_test(self):
        self.put("pom.xml", "<modules><module>lib</module><module>web</module></modules>")
        self.put("mvnw.cmd", "echo DONT EXECUTE")
        self.put("lib/pom.xml", "<artifactId>core-lib</artifactId>")
        self.put("web/pom.xml", "<artifactId>web</artifactId><dependency><groupId>org.test</groupId><artifactId>core-lib</artifactId></dependency>")
        src = self.put("lib/src/main/java/demo/Calc.java", "package demo;\nimport java.util.List;\nclass Calc {}")
        self.put("lib/src/test/java/demo/CalcTest.java", "package demo;\nclass CalcTest {}")
        self.put("web/src/main/java/Run.java", "import demo.Calc;\nclass Run {}")
        self.put("web/src/test/java/demo/CalcTest.java", "package demo;\nclass CalcTest {}")
        with patch("subprocess.run", side_effect=AssertionError("preview only")):
            result = self.analyze(src)
        self.assertEqual(result["commands"], [[r".\mvnw.cmd", "-pl", "lib", "-Dtest=demo.CalcTest", "test"]])
        self.assertEqual(result["dependents"], ["web"])
        self.assertIn("web/src/main/java/Run.java", result["affected"])
        self.assertEqual(result["imports"], ["java.util.List"])
        consumer = self.analyze("web/src/main/java/Run.java")
        self.assertEqual(consumer["dependencies"], ["lib"])
        self.assertIn("-am", consumer["commands"][0])

    def test_gradle_subproject_and_imported_test(self):
        self.put("settings.gradle.kts", 'include(":lib", ":service:app")')
        self.put("gradlew.bat")
        self.put("lib/build.gradle.kts")
        self.put("service/app/build.gradle.kts", 'implementation(project(":lib"))')
        src = self.put("service/app/src/main/java/a/Task.java", "package a;\nclass Task {}")
        self.put("service/app/src/test/java/b/CaseTest.java", "package b;\nimport a.Task;\nclass CaseTest {}")
        result = self.analyze(src)
        self.assertEqual(result["commands"], [[r".\gradlew.bat", ":service:app:test", "--tests", "b.CaseTest"]])
        self.assertEqual(result["dependencies"], ["lib"])

    def test_cmake_header_closure_links_and_tests(self):
        path = self.put("include/model.hpp", "int solve();")
        self.put("include/api.h", '#include "model.hpp"')
        self.put("src/api.cxx", '#include "api.h"')
        self.put("tests/math.cc", "TEST_F(Math, Sum) {}")
        self.put("CMakeLists.txt", """
        add_library(calc STATIC src/api.cxx)
        add_executable(suite tests/math.cc)
        target_link_libraries(suite PRIVATE calc GTest::gtest_main)
        add_test(NAME math.unit COMMAND suite)
        add_test(NAME unrelated COMMAND extra)
        """)
        report = self.analyze(path, build_dir="out/debug")
        self.assertEqual(report["affected"], ["include/api.h", "src/api.cxx"])
        self.assertEqual(report["linked_targets"], ["suite"])
        self.assertEqual(report["commands"][0], ["cmake", "--build", "out/debug", "--target", "calc", "suite"])
        self.assertEqual(report["ctest"], ["math.unit"])
        self.assertIn(r"^(math\.unit)$", report["commands"][1])
        self.assertIn("--no-tests=error", report["commands"][1])
        self.assertEqual(report["gtest_filter"], "Math.Sum")

    def test_gtest_discovery_and_no_build_script_execution(self):
        src = self.put("suite.cpp", "#include <gtest/gtest.h>\nTEST(S, A) {}\nTEST(S, B) {}")
        self.put("CMakeLists.txt", "add_executable(suite suite.cpp)\ngtest_discover_tests(suite)\nexecute_process(COMMAND evil)")
        result = self.analyze(src)
        self.assertEqual(result["ctest"], ["S.A", "S.B"])
        self.assertIn("GoogleTest", result["tests"])
        self.assertNotIn("evil", str(result))
        self.put("CMakeLists.txt", "add_executable(-bad suite.cpp)")
        self.assertFalse(self.analyze(src)["commands"])

    def test_make_ninja_msbuild(self):
        src = self.put("util.cc", "int calc() {return 2;}")
        for filename, body, expected in (
            ("Makefile", "util.o: util.cc\n\tcc -c util.cc", ["make", "util.o"]),
            ("build.ninja", "build util.o: cxx util.cc", ["ninja", "util.o"]),
            ("main.vcxproj", '<ClCompile Include="util.cc" />', ["msbuild", "main.vcxproj", "/t:Build"])):
            self.put(filename, body)
            self.assertEqual(self.analyze(src)["commands"], [expected])
            (self.root / filename).unlink()

    def test_symbol_index_context_and_cache(self):
        j = self.put("src/Main.java", "package org.example;\npublic class Main {\n public static int run(int n) {\n"
                     + "\n"*12 + "  return n;\n }\n}")
        h = self.put("lib/math.hpp", "namespace demo {\nint sum(int x, int y);\n}")
        cpp = self.put("lib/math.cc", '#include "math.hpp"\nint demo::sum(int x, int y) { return x+y; }')
        with closing(sqlite3.connect(":memory:")) as db:
            for name, file, line in (("Main", j, 2), ("org.example", j, 1), ("run", j, 3), ("demo", h, 1),
                                     ("math.hpp", h, 1), ("demo::sum", cpp, 2), ("sum", cpp, 2)):
                self.assertIn([file, line], project.index(str(self.root), db, name)["matches"])
            self.assertEqual(project.index(str(self.root), db)["reused"], 3)
            self.assertNotIn("demo", str(db.execute("SELECT * FROM symbols").fetchall()))
            self.put(h, "namespace renamed {}")
            self.assertEqual(project.index(str(self.root), db, "demo")["matches"], [])
        excerpt = project.excerpt(project.read_source(str(self.root), j), 16, radius=1, path=j)
        self.assertIn("static int run", excerpt)
        self.assertIn("package org.example", excerpt)

    def test_revision_includes_build_config_and_headers(self):
        for f in ("pom.xml", "settings.gradle.kts", "build.gradle", "main.hpp", "CMakeLists.txt", "Makefile", "app.vcxproj"):
            before = project.inspect(str(self.root))[1]
            self.put(f, "data")
            self.assertNotEqual(before, project.inspect(str(self.root))[1])
        self.assertTrue(guard.static_read("Get-Content src/main.hpp"))
        self.assertFalse(guard.static_read("Get-Content build/main.hpp"))

    def test_successes_and_simple_commands(self):
        for cmd, log in ((r".\mvnw.cmd -pl app -Dtest=NameTest test", "[INFO] BUILD SUCCESS"),
                         ("./gradlew :app:test --tests a.B", "BUILD SUCCESSFUL in 1s"),
                         ("ctest --test-dir out -R X", "100% tests passed, 0 tests failed out of 10"),
                         (r".\unit.exe --gtest_filter=Suite.A", "[  PASSED  ] 1 test.")):
            self.assertIn("检查通过", self.verify(cmd, log), cmd)
        for cmd in ("mvn clean verify", "cmake --build out --target sample", "make -j4 main", "ninja -C build test",
                    "MSBuild.exe main.vcxproj /t:Build", "g++ -c main.cpp", "cl.exe /c a.cpp", "javac Foo.java"):
            self.assertIn("检查通过", self.verify(cmd, {"exit_code": 0}), cmd)

    def test_no_success_for_empty_or_dry_run(self):
        for cmd, data in (("ctest", "No tests were found!!!"), ("gradle test", ":test NO-SOURCE\nBUILD SUCCESSFUL"),
                          ("mvn test", "Tests run: 0, Failures: 0, Errors: 0\nBUILD SUCCESS"),
                          ("mvn test", "Tests run: 1, Failures: 0, Errors: 0, Skipped: 1\nBUILD SUCCESS"),
                          ("unit.exe --gtest_filter=A", "[  PASSED  ] 0 tests."), ("echo --gtest_filter=foo", ""),
                          ("gradle tasks", ""), ("ninja -t targets", ""), ("ctest -N", ""),
                          ("make --dry-run", ""), ("cmake --version", ""), ("ctest | echo pass", "")):
            self.assertNotIn("检查通过", self.verify(cmd, dict(output=data, exit_code=0)), cmd)

    def test_cli_flag_meanings_are_tool_specific(self):
        for cmd in ("pytest -n auto", "mvn -T 4 test", "mvn -DskipTests=false test", "cmake --build ."):
            self.assertTrue(policy.is_check(cmd), cmd)
        for cmd in ("./gradlew test -x test", "mvn -DskipTests test", "ctest --show-only=json-v1",
                    "ninja -n build", "cmake --build build --target clean"):
            self.assertFalse(policy.is_check(cmd), cmd)

    def test_raw_failures_and_distillation(self):
        for cmd, message in (("javac X.java", "X.java:45: error: cannot find symbol"),
                             ("mvn -q test", "[ERROR] Foo.java:[40,10] bad type"),
                             ("gradlew.bat test", "org.opentest4j.AssertionFailedError: expected 5"),
                             ("mvn test", "Caused by: java.lang.IllegalStateException: broke"),
                             ("gcc -c a.c", "a.c:3:4: error: invalid conversion"),
                             ("clang++ a.cpp", "ld.lld: error: undefined symbol: foo"),
                             ("cl a.cpp", "a.cpp(3,2): error C2143: syntax error"),
                             ("msbuild demo.sln", "x.obj : error LNK2019: unresolved external symbol"),
                             ("make", "app.o: undefined reference to foo"),
                             ("ctest", "34% tests passed, 2 tests failed out of 3"),
                             ("tests --gtest_filter=Foo.*", "[  FAILED  ] Foo.Case")):
            self.assertIn("检查失败", self.verify(cmd, message), cmd)
            compact = thunder.distill("[ERROR] noisy\n"*30 + "\x1b[31m"+message+"\x1b[0m\n" + "noise\n"*60, 256)
            self.assertIn(message, compact)
            self.assertLessEqual(len(compact), 256)

    def test_decreasing_failure_totals(self):
        self.event("UserPromptSubmit")
        for n in (3, 1):
            out = self.event("PostToolUse", "mvn test", f"Tests run: 6, Failures: 0, Errors: {n}, Skipped: 0")
        self.assertIn("失败数下降", str(out))
        self.assertIn("检查失败", str(self.event("Stop")))

    def test_mixed_builds_do_not_mix_targets(self):
        self.put("CMakeLists.txt", "add_executable(app main.cpp)")
        self.put("Makefile", "main.o: main.cpp\nclean: other.cpp")
        self.put("main.vcxproj", '<ClCompile Include="main.cpp"/>')
        self.put("other.cpp", "int i;")
        self.put("main.cpp", "int main() {}")
        self.assertEqual(self.analyze("main.cpp")["commands"], [["cmake", "--build", "build", "--target", "app"]])
        self.assertFalse(self.analyze("other.cpp")["commands"])
        self.assertTrue(policy.is_check("ctest -R '^(A|B)$'"))
        self.assertFalse(policy.is_check("ctest -R '^(A|B)$' | echo pass"))

    def test_installed_cli_is_self_contained(self):
        self.put("pom.xml", "<project/>")
        self.put("src/Main.java", "class Main {}")
        for mode in ("command", "lite", "mcp"):
            install.stage(self.home / "store", mode)
            src = self.home / "store" / ("runtime-" + mode) / install.NAME
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(src/"thunder.py"),
                                     "impact", "src/Main.java"], check=True, capture_output=True, cwd=self.root,
                                    env=dict(os.environ, CODEX_HOME=str(self.home)))
            self.assertEqual(json.loads(result.stdout)["commands"], [["mvn", "test"]])
