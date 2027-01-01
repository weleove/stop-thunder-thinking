"""Conservative build/test classification for simple commands and bounded output samples."""
import re

ANSI = re.compile(r"\x1b\[[0-9;]*m")
TOOL = re.compile(
    r"^(?:\.[\\/])?(?:(?:mvnw?|gradlew?)(?:\.bat|\.cmd|\.exe)?\s+"
    r"(?:\S+\s+)*(?:[\w.:-]+:)?(?:test|check|build|assemble|compile(?:Java|Kotlin)?|test-compile|package|verify|integrationTest|test\w*UnitTest)"
    r"|cmake(?:\.exe)?\s+--build\s+\S+|(?:ctest|g?make|ninja|msbuild)(?:\.exe)?"
    r"|(?:javac|gcc|g\+\+|clang(?:\+\+)?|cl|link)(?:\.exe)?\s+\S+"
    r"|(?:\S+\.exe|\.[\\/]\S+|[\w.-]*tests?)\s+(?:\S+\s+)*--gtest_filter=\S+)(?=\s|$)", re.I)
NOT_CHECK = re.compile(
    r"(?:^|\s)(?:--?(?:version|help|dry-run)|-h|/\?|--show-only(?:=\S+)?|--gtest_list_tests|"
    r"--what-if|--list-tests|--collect-only|/t:Clean)(?=\s|$)|\s+clean\s*$", re.I)
SKIP_TESTS = re.compile(r"""(?:^|\s)['"]?(?:-D(?:skipTests|maven\.test\.skip)(?:=true)?|(?:-x|--exclude-task)\s+(?:[\w:-]+:)?test)['"]?(?=\s|$)""", re.I)


def preview(cmd):
    """Flags with different meanings across tools must stay scoped to the executable."""
    if NOT_CHECK.search(cmd):
        return True
    tool = cmd.split(maxsplit=1)[0].lower().replace("\\", "/").split("/")[-1].split(".")[0]
    if tool in ("mvn", "mvnw", "gradle", "gradlew"):
        return bool(SKIP_TESTS.search(cmd))
    if tool == "ctest":
        return "-N" in cmd.split()
    if tool in ("make", "gmake", "ninja"):
        return "-n" in cmd.split() or (tool == "ninja" and "-t" in cmd.split())
    return False


DIAGNOSTIC = re.compile(
    r"(?im)(?:\b(?:error TS\d{3,5}|error\[E\d{4}\])|^FAIL[ \t]+\S|^test result: FAILED\.)|"
    r"(?:\.(?:java|kt|kts|c|cc|cpp|cxx|h|hh|hpp|hxx)(?::(?:\d+(?::\d+)?:\s*(?:fatal )?(?:error|错误)|\[\d+,\d+\])"
    r"|\(\d+(?:,\d+)?\)\s*:\s*(?:fatal )?(?:error|错误))"
    r"|\b(?:fatal )?(?:error|错误)\s+(?:C|LNK|MSB)\d{4,5}\b|\bLNK(?:1|2)\d{3}\b|undefined reference to|"
    r"unresolved external symbol|duplicate symbol|multiple definition of|ld(?:\.lld)?: (?:error:|cannot find)|"
    r"^(?:[ \t]*(?:Caused by:|Exception in thread |CMake Error|ninja: (?:error:|build stopped:)|(?:g?make)(?:\[\d+\])?: \*\*\*)"
    r"|[ \t]*(?:[\w.$]+(?:Error|Exception))(?::|$)|[ \t]*\[\s*FAILED\s*\]\s+\w+\.|.{1,240} > \S+.{0,200} FAILED\s*$)"
    r"|(?:AssertionFailedError|ComparisonFailure|AssertionError):|<<< (?:FAILURE|ERROR)!|"
    r"\b(?:BUILD FAILED|BUILD FAILURE)\b|\b[1-9]\d* tests? failed out of \d+|"
    r"\bTests run:\s*\d+,\s*(?:Failures:\s*[1-9]|Failures:\s*0,\s*Errors:\s*[1-9])|"
    r"(?:\*\*\*Failed|\*\*\*Exception))")
# Summary patterns are separate because "0 tests failed" is CTest's normal success message.
SUMMARY = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)(?:,\s*Skipped:\s*(\d+))?"
    r"|(\d+) tests? failed out of (\d+)|(\d+) tests? completed,\s*(\d+) failed(?:,\s*(\d+) skipped)?"
    r"|\[\s*FAILED\s*\]\s+(\d+) tests?\b|Failures:\s*(\d+)\b", re.I)
SUCCESS = re.compile(r"(?im)^\s*(?:\[INFO\]\s+)?BUILD SUCCESS(?:FUL)?\b|^\s*\[\s*PASSED\s*\]\s*[1-9]\d* tests?\b"
                     r"|^\s*OK \([1-9]\d* tests?\)|^100% tests passed,\s*0 tests failed out of [1-9]\d*\b")
EMPTY = re.compile(r"(?i)no tests?\b|no matching tests|ran 0 tests|(?<!\d)0 tests? (?:collected|completed|from|ran|found)"
                   r"|tests run:\s*0\b|failed out of 0\b|tests are skipped|:test (?:NO-SOURCE|SKIPPED)\b|"
                   r"\[\s*PASSED\s*\]\s*0 tests?\b")


def counts(scan):
    """Return a comparable failure count and whether any real tests are evidenced."""
    count, ran = None, False
    skipped = ctest_skips(scan) if "failed out of" in scan.lower() else 0
    for m in SUMMARY.finditer(scan):
        if m[1]:
            count = max(count or 0, int(m[2]) + int(m[3]))
            ran |= int(m[1]) > int(m[4] or 0)
        elif m[5]:
            count = int(m[5])
            ran |= int(m[6]) > skipped
        elif m[7]:
            count = int(m[8])
            ran |= int(m[7]) > int(m[9] or 0)
        else:
            count = int(m[10] or m[11])
    return count, ran


CACHED = re.compile(r"(?im)^\s*(?:> Task\s+)?(?:[\w.:-]*:)?(?:test\w*|integrationTest)\s+(?:UP-TO-DATE|FROM-CACHE)\b")
PY_SUMMARY = re.compile(r"(?im)^Ran (\d+) tests?\b[^\n]*\n\s*OK(?: \(skipped=(\d+)[^)]*\))?")
PASSED = re.compile(r"(?i)\b[1-9]\d* passed\b|\[\s*PASSED\s*\]\s*[1-9]\d* tests?\b|OK \([1-9]\d* tests?\)")


PY_ERRORS = re.compile(r"(?im)^(?:[=\s]+)?(?:\d+\s+\w+,\s*)*\b[1-9]\d* errors?\b(?=,| in |$)")
GO_CACHE = re.compile(r"(?m)^ok\s+\S+\s+\(cached\)")
GO_RAN = re.compile(r"(?m)^ok\s+\S+\s+\d+(?:\.\d+)?s\s*$")
CARGO_SUMMARY = re.compile(r"(?m)^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed;")
JS_SUMMARY = re.compile(r"(?im)^[ \t]*Tests(?:[ \t]*:|[ \t]+)[ \t]*(\d+ (?:passed|failed|skipped|todo|pending)\b[^\r\n]*)")
TEST_COMMAND = re.compile(
    r"(?i)(?:^|[\s\\/:])(?:pytest|unittest|ctest|vitest|jest|test[\w:-]*|integrationTest|verify)"
    r"(?:\.exe)?(?=\s|$)|--gtest_filter=")


def ctest_skips(scan):
    listed = len(re.findall(r"(?im)^\s*\d+\s*-\s*.+\((?:skipped|disabled|not run)\)\s*$", scan))
    inline = len(re.findall(r"(?im)^.*Test\s+#\d+:.*\*\*\*(?:Skipped|Not Run)", scan))
    return max(listed, inline)


def executed_count(scan):
    """Best available test total for a single report, without adding suite subtotals twice."""
    cargo = CARGO_SUMMARY.findall(scan)
    if cargo:
        return sum(int(passed) + int(failed) for passed, failed in cargo)
    js = JS_SUMMARY.search(scan)
    if js:
        return sum(int(n) for n in re.findall(r"(\d+) (?:passed|failed)\b", js[1], re.I))
    summary = PY_SUMMARY.search(scan)
    if summary:
        return max(0, int(summary[1]) - int(summary[2] or 0))
    summary = re.search(r"(?im)^(?:[= \t]*)?((?:\d+ (?:failed|passed|errors?|skipped|xfailed|xpassed)"
                        r"(?:, )?)+)(?: in |$)", scan)
    if summary:
        return sum(int(n) for n in re.findall(r"(\d+) (?:passed|failed|xpassed|xfailed)", summary[1]))
    totals = []
    skipped = ctest_skips(scan)
    for m in SUMMARY.finditer(scan):
        if m[1]:
            totals.append(int(m[1]) - int(m[4] or 0))
        elif m[5]:
            totals.append(int(m[6]) - skipped)
        elif m[7]:
            totals.append(int(m[7]) - int(m[9] or 0))
    if totals:
        return max(0, max(totals))
    match = re.search(r"(?i)\b(\d+) passed\b|\[\s*PASSED\s*\]\s*(\d+) tests?\b|OK \((\d+) tests?\)", scan)
    if match:
        return int(next(n for n in match.groups() if n is not None))
    return None


def execution(scan, ran):
    """Separate command success from evidence that a test actually ran."""
    if CARGO_SUMMARY.search(scan):
        return "ran" if executed_count(scan) else "empty"
    js = JS_SUMMARY.search(scan)
    if js:
        return "ran" if executed_count(scan) else "empty"
    summary = PY_SUMMARY.search(scan)
    if summary:
        return "ran" if int(summary[1]) > int(summary[2] or 0) else "empty"
    if (ctest_skips(scan) or re.search(r"(?i)\d+ tests? completed, \d+ failed, \d+ skipped", scan)) and not ran:
        return "empty"
    if re.search(r"(?im)^.*\[(?:no test files|no tests to run)\]", scan) and not GO_RAN.search(scan):
        return "empty"
    if GO_CACHE.search(scan):
        return "cached"
    if ran or PASSED.search(scan) or GO_RAN.search(scan):
        return "ran"
    if CACHED.search(scan):
        return "cached"
    if (EMPTY.search(scan) or re.search(r"(?i)tests run:\s*\d+,\s*failures:|\b\d+ skipped\b|"
                                       r"\b\d+ deselected\b|\b\d+ pending\b", scan)):
        return "empty"
    return "unknown"
