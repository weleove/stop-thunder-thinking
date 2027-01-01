"""Static toolchain detection. Only fixed labels may enter a prompt or the hints cache."""
import re

JAVA = (".java", ".kt", ".kts")
HEADERS = (".h", ".hh", ".hpp", ".hxx", ".ipp", ".inl", ".tpp")
NATIVE = HEADERS + (".c", ".cc", ".cpp", ".cxx", ".c++", ".ixx")
BUILD = {
    "pom.xml": "Maven", "mvnw": "Maven", "mvnw.cmd": "Maven",
    "gradlew": "Gradle", "gradlew.bat": "Gradle", "build.gradle": "Gradle",
    "build.gradle.kts": "Gradle", "settings.gradle": "Gradle", "settings.gradle.kts": "Gradle",
    "cmakelists.txt": "CMake", "cmakepresets.json": "CMake", "makefile": "Make",
    "gnumakefile": "Make", "build.ninja": "Ninja", "ctesttestfile.cmake": "CTest",
}
MSBUILD = (".sln", ".slnx", ".vcxproj", ".csproj")
FRAMEWORKS = {
    "JUnit": re.compile(r"\bjunit(?:\b|\d)|useJUnitPlatform\s*\(", re.I),
    "TestNG": re.compile(r"\btestng\b|useTestNG\s*\(", re.I),
    "CTest": re.compile(r"\b(?:enable_testing|add_test|gtest_discover_tests|gtest_add_tests)\s*\(|include\s*\(\s*CTest\b", re.I),
    "GoogleTest": re.compile(r"\b(?:googletest|gtest\w*|gmock\w*)\b|\bTEST(?:_F|_P)?\s*\(", re.I),
}
TEST_FILE = re.compile(r"(?:^|/)(?:tests?/|test[^/]*\.|[^/]*(?:tests?|spec|_it)\.)", re.I)


def build_file(name):
    name = name.lower().rsplit("/", 1)[-1]
    return name in BUILD or name.endswith(MSBUILD + (".cmake", ".mk", ".gradle"))


def detect(paths, sample, cached=None):
    """sample reads bounded, approved files only. Never interpolate matched text."""
    languages, builds, tests = set(), set(), set()
    for path in paths:
        lower = path.lower()
        name = lower.rsplit("/", 1)[-1]
        tool = BUILD.get(name)
        if name.endswith(MSBUILD):
            tool = "MSBuild"
        if tool == "CTest":
            tests.add(tool)
        elif tool:
            builds.add(tool)
        if lower.endswith(".java"):
            languages.add("Java")
        elif lower.endswith(".kt"):
            languages.add("Kotlin")
        elif lower.endswith(NATIVE) or name.endswith(".vcxproj"):
            languages.add("C/C++")
        elif lower.endswith((".cs", ".csproj")):
            languages.add("C#")
        elif lower.endswith(".py"):
            languages.add("Python")
        elif lower.endswith((".ts", ".tsx", ".mts", ".cts")):
            languages.add("TypeScript")
        elif lower.endswith((".js", ".jsx", ".mjs", ".cjs")):
            languages.add("JavaScript")
        elif lower.endswith(".go"):
            languages.add("Go")
        elif lower.endswith(".rs"):
            languages.add("Rust")
        if name == "cargo.toml":
            builds.add("Cargo")
        elif name == "go.mod":
            builds.add("Go")
        elif name == "package.json":
            builds.add("Node")
        elif name == "pytest.ini":
            tests.add("pytest")
        if build_file(name) or (lower.endswith(JAVA + NATIVE) and TEST_FILE.search(lower)):
            labels = cached(path) if cached else None
            if labels is None:
                body = sample(path)
                labels = [label for label, pattern in FRAMEWORKS.items() if pattern.search(body)]
            tests.update(label for label in labels if label in FRAMEWORKS)
    tips = []
    if "Maven" in builds:
        tips.append("Maven 先选受影响模块 -pl，按需 -am，按测试类 -Dtest 筛选")
    if "Gradle" in builds:
        tips.append("Gradle 优先模块 :test 任务和 --tests 过滤")
    if "CMake" in builds:
        tips.append("复用已配置的构建目录，cmake --build 指定 --target")
    elif builds & {"Make", "Ninja", "MSBuild"}:
        tips.append("优先增量构建相关目标或项目，避免无依据的 clean 或 Rebuild")
    if "CTest" in tests:
        tips.append("CTest 用 -R 筛选并确认命中")
    if "GoogleTest" in tests:
        tips.append("GoogleTest 用 --gtest_filter 选原用例")
    if not tips and languages & {"Java", "Kotlin", "C/C++"}:
        tips.append("先核对所属模块、引用和相关测试，按影响范围验证")
    return dict(languages=sorted(languages), build=sorted(builds), tests=sorted(tests), advice=tips)


def describe(profile):
    parts = ["、".join(profile[key]) for key in ("languages", "build", "tests") if profile[key]]
    if not parts:
        return ""
    return " 检测到 " + " / ".join(parts) + "。" + "".join(t + "。" for t in profile["advice"])
