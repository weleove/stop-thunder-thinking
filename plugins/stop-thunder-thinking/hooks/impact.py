"""On-demand, bounded dependency analysis. Results are data, never shell input to this plugin."""
from collections import defaultdict, deque
import os
import posixpath as pp
import re

import project
import toolchains

NAME = r"[A-Za-z0-9_][A-Za-z0-9_.+-]*"
MODULE = re.compile(NAME + r"(?:/" + NAME + r")*")
JAVA_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
CONFIG = ("pom.xml", "build.gradle", "build.gradle.kts")
GTEST = re.compile(r"^\s*TEST(?:_F)?\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)", re.M)
INCLUDE = re.compile(r'^\s*#\s*include\s*["<]([^">\n]+)[">]', re.M)


def reachable(start, edges):
    seen, queue = set(start), deque(start)
    while queue:
        for node in edges.get(queue.popleft(), ()):
            if node not in seen:
                seen.add(node)
                queue.append(node)
    return seen


def owner(path, configs):
    directory = pp.dirname(path)
    while True:
        if directory in configs or not directory:
            return directory
        directory = pp.dirname(directory)


def java(root, path, docs, report):
    configs = {pp.dirname(p): p for p in docs if pp.basename(p) in CONFIG}
    module = owner(path, configs)
    config = configs.get(module, "")
    packages, imports, classes, reverse = {}, {}, defaultdict(set), defaultdict(set)
    for p, text in docs.items():
        if not p.lower().endswith((".java", ".kt")):
            continue
        package = re.search(r"(?m)^\s*package\s+([\w.]+)", text)
        packages[p] = package[1] if package else ""
        imports[p] = re.findall(r"(?m)^\s*import\s+(?:static\s+)?([\w.*]+)", text)
        classes[(packages[p], pp.splitext(pp.basename(p))[0])].add(p)
    for p in packages:
        for item in imports[p]:
            parts = item.split(".")
            if item.endswith(".*"):
                continue
            for i in range(len(parts)-1, 0, -1):
                for src in classes.get((".".join(parts[:i]), parts[i]), ()):
                    reverse[src].add(p)
        # Same-package references and wildcard imports need a name match in the body.
        prefixes = [packages[p]] + [item[:-2] for item in imports[p] if item.endswith(".*")]
        words = set(re.findall(r"\b[A-Z]\w*\b", docs[p]))
        for prefix in prefixes[:16]:
            for word in words:
                for src in classes.get((prefix, word), ()):
                    if prefix != packages[p] or owner(src, configs) == owner(p, configs):
                        reverse[src].add(p)
    affected = reachable([path], reverse)
    base = pp.splitext(pp.basename(path))[0]
    tests = []
    for p, package in packages.items():
        name = pp.splitext(pp.basename(p))[0]
        if owner(p, configs) != module:
            continue
        if (name in (base+"Test", base+"Tests", "Test"+base, base+"Spec") and package == packages[path]
                or p in affected and ("/src/test/" in "/"+p or name.endswith(("Test", "Tests", "Spec")))):
            full = (package + "." if package else "") + name
            if JAVA_NAME.fullmatch(full):
                tests.append(full)
    tests.sort()
    requires, clients = set(), set()
    # Resolve literal Maven artifact identifiers and Gradle project dependencies only.
    artifacts, deps = {}, defaultdict(set)
    for mod, file in configs.items():
        doc = re.sub(r"(?s)<!--.*?-->|<parent>.*?</parent>", "", docs[file])
        if file.endswith("pom.xml"):
            artifact = re.search(r"<artifactId>\s*([\w.-]+)\s*</artifactId>", doc.split("<dependencies>")[0])
            if artifact:
                artifacts[artifact[1]] = mod
            deps[mod].update(re.findall(r"<dependency>[^<]*(?:<groupId>[^<]*</groupId>\s*)?<artifactId>\s*([\w.-]+)", doc))
        else:
            deps[mod].update(item.replace(":", "/") for item in re.findall(r"""project\s*\(?\s*['"]:([\w.:-]+)['"]""", doc))
    graph = {m: {artifacts.get(item, item) for item in values} & configs.keys() for m, values in deps.items()}
    requires.update(reachable([module], graph) - {module})
    for src, values in graph.items():
        for dest in values:
            if dest == module:
                clients.add(src)
    clients.update(owner(p, configs) for p in affected if owner(p, configs) != module)
    report.update(module=module or ".", package=packages[path], imports=imports[path][:40],
                  dependencies=sorted(requires)[:40], dependents=sorted(clients)[:40],
                  affected=sorted(affected-{path})[:40], test_classes=tests[:20])
    if len(tests) > 8 or len(affected) > 41 or len(imports[path]) > 40:
        report["partial"] = True
    if not config or (module and not MODULE.fullmatch(module)):
        return
    if config.endswith("pom.xml"):
        cmd = [r".\mvnw.cmd" if project.safe(root, "mvnw.cmd") else "mvn"]
        if module:
            cmd += ["-pl", module] if configs.get("") == "pom.xml" else ["-f", config]
        if requires and "-pl" in cmd:
            cmd += ["-am"]
        # An upstream module may have no tests matching a downstream -Dtest selector.
        if tests and "-am" not in cmd:
            cmd.append("-Dtest=" + ",".join(tests[:8]))
        elif requires and tests:
            report["notes"].append("上游模块也参与构建，先验证模块依赖。上游可用后可去掉 -am 并用 -Dtest 单独复查测试类。")
        cmd.append("test")
    else:
        cmd = [r".\gradlew.bat" if project.safe(root, "gradlew.bat") else "gradle"]
        if module and not any(project.safe(root, s) for s in ("settings.gradle", "settings.gradle.kts")):
            cmd += ["-p", module, "test"]
        else:
            cmd.append(":" + module.replace("/", ":") + ":test" if module else "test")
        for test in tests[:8]:
            cmd += ["--tests", test]
    report["commands"].append(cmd)


def native(path, docs, report, build_dir):
    by_name, reverse, linked = defaultdict(set), defaultdict(set), defaultdict(set)
    targets, cases, discovery = defaultdict(set), {}, set()
    origins = defaultdict(set)
    for p in docs:
        by_name[pp.basename(p)].add(p)

    def resolve(file, item):
        item = item.replace("\\", "/")
        local = pp.normpath(pp.join(pp.dirname(file), item))
        if local in docs:
            return {local}
        return {s for s in by_name.get(pp.basename(item), ()) if ("/"+s).endswith("/"+item)}

    for p, text in docs.items():
        if p.lower().endswith(toolchains.NATIVE):
            for header in INCLUDE.findall(text):
                for origin in resolve(p, header):
                    reverse[origin].add(p)
        elif p.lower().endswith(("cmakelists.txt", ".cmake")):
            doc = re.sub(r"(?m)#.*$", "", text)
            for op, args in re.findall(r"(?i)\b(add_library|add_executable|target_sources|target_link_libraries|add_test|gtest_discover_tests|gtest_add_tests)\s*\(([^()]*)\)", doc):
                words = [item.strip('"') for item in args.split()]
                if not words or not re.fullmatch(NAME, words[0]):
                    continue
                op, target = op.lower(), words[0]
                if op == "target_link_libraries":
                    for lib in words[1:]:
                        if lib not in ("PUBLIC", "PRIVATE", "INTERFACE") and re.fullmatch(NAME + "(?:::" + NAME + ")*", lib):
                            linked[lib].add(target)
                elif op == "add_test":
                    if len(words) >= 4 and target == "NAME" and words[2] == "COMMAND":
                        cases[words[1]] = words[3]
                    elif len(words) >= 2 and target != "NAME":
                        cases[target] = words[1]
                elif op.startswith("gtest_"):
                    discovery.add(words[1] if target == "TARGET" and len(words) > 1 else target)
                else:
                    origins["CMake"].add(target)
                    for item in words[1:]:
                        if item.lower().endswith(toolchains.NATIVE):
                            targets[target].update(resolve(p, item))
        elif p.lower().endswith(".vcxproj"):
            origins["MSBuild"].add(p)
            for item in re.findall(r'<Cl(?:Compile|Include)\s+Include="([^"]+)"', text):
                targets[p].update(resolve(p, item))
        elif pp.basename(p).lower() in ("makefile", "gnumakefile", "build.ninja"):
            tool = "Ninja" if p.lower().endswith("build.ninja") else "Make"
            for target, inputs in re.findall(r"(?m)^(?:build\s+)?([\w.+/-]+):[ \t]*([^\n]*)", text):
                if not pp.dirname(p):
                    origins[tool].add(target)
                for item in inputs.split():
                    targets[target].update(resolve(p, item))
                    linked[item].add(target)
    affected = reachable([path], reverse)
    direct = {name for name, sources in targets.items() if affected & sources}
    impacted = reachable(direct, linked)
    test_targets = (set(cases.values()) | discovery) & impacted
    tests = {name for name, target in cases.items() if target in impacted and re.fullmatch(NAME, name)}
    # Only suggest test names present in impacted sources or linked test targets.
    sources = affected | {p for t in impacted for p in targets[t]}
    filters = {a+"."+b for p in sources for a,b in GTEST.findall(docs[p])}
    if discovery & impacted:
        tests.update(filters)
    report.update(includes=INCLUDE.findall(docs[path])[:40], affected=sorted(affected-{path})[:40],
                  targets=sorted(direct)[:40], linked_targets=sorted(impacted-direct)[:40],
                  links=sorted(k for k, v in linked.items() if v & direct)[:40], ctest=sorted(tests)[:20],
                  gtest_filter=":".join(sorted(filters)[:8]))
    commands = report["commands"]
    active = direct | test_targets
    if len(active) > 12 or len(tests) > 20 or len(filters) > 8 or len(affected) > 41:
        report["partial"] = True
    usable = {t for t in active if MODULE.fullmatch(t)
              and t.lower() not in {"clean", "install", "uninstall", "rebuild", "distclean"}}
    chosen = sorted(usable & origins["CMake"])[:12]
    if chosen:
        commands.append(["cmake", "--build", build_dir, "--target", *chosen])
        report["notes"].append("确认已配置的构建目录及配置名。多配置项目需补充 --config 和 -C。")
        if tests:
            pattern = "^(" + "|".join(re.escape(t) for t in sorted(tests)[:20]) + ")$"
            commands.append(["ctest", "--test-dir", build_dir, "-R", pattern, "--output-on-failure", "--no-tests=error"])
    elif usable & origins["MSBuild"]:
        commands.extend(["msbuild", t, "/t:Build"] for t in sorted(usable & origins["MSBuild"])[:12])
    else:
        for tool in ("Ninja", "Make"):
            if usable & origins[tool]:
                commands.append([tool.lower(), *sorted(usable & origins[tool])[:12]])
                break
    if filters:
        report["notes"].append("核对测试二进制后使用 --gtest_filter。参数化用例先列出实际名称。")


def analyze(root, file=None, build_dir="build"):
    paths, _, complete = project.inspect(root, limit=6000, seconds=2)
    report = dict(project.profile(root, paths), partial=not complete)
    if not file:
        return report
    if not project.safe(root, file) or not MODULE.fullmatch(build_dir.replace("\\", "/")):
        raise ValueError("请选择项目内普通源文件和相对构建目录")
    path = pp.normpath(file.replace("\\", "/"))
    lower = path.lower()
    if not lower.endswith((".java", ".kt") + toolchains.NATIVE):
        raise ValueError("影响分析支持 Java、Kotlin 和 C/C++ 源文件或头文件")
    docs, left = {}, 8_000_000
    jvm = lower.endswith((".java", ".kt"))
    for p, meta in sorted(paths, key=lambda item: (item[0] != path, not toolchains.build_file(item[0]), item[0])):
        if jvm and not (pp.basename(p) in CONFIG or p.lower().endswith((".java", ".kt"))):
            continue
        if not jvm and not (toolchains.build_file(p) or p.lower().endswith(toolchains.NATIVE)):
            continue
        if meta[0] > min(left, 512000) or not project.safe(root, p):
            report["partial"] = True
            continue
        text = project.sample_text(root, p, meta[0])
        if not text and meta[0]:
            report["partial"] = True
            continue
        docs[p] = text
        left -= meta[0]
    if path not in docs:
        raise ValueError("指定文件未进入有限扫描，请检查大小、编码、大小写，或缩小 --root")
    report.update(file=path, commands=[], notes=[])
    if jvm:
        java(root, path, docs, report)
    else:
        native(path, docs, report, build_dir)
    if report["partial"] or not report["commands"]:
        report["notes"].append("证据不完整，请核对项目配置和目标，扩大必要的回归范围。")
    return report
