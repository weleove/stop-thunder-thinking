"""On-demand, bounded dependency analysis. Results are data, never shell input to this plugin."""
from collections import defaultdict, deque
import os
import posixpath as pp
import re

import buildinfo
import dependency
import imports
import project
import toolchains

NAME = r"[A-Za-z0-9_][A-Za-z0-9_.+-]*"
MODULE = re.compile(NAME + r"(?:/" + NAME + r")*")
JAVA_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
CONFIG = ("pom.xml", "build.gradle", "build.gradle.kts")
INCLUDE = dependency.INCLUDE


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


def java(root, paths, docs, report, configs, reverse):
    module = owner(paths[0], configs)
    affected = reachable(paths, reverse)
    tests = defaultdict(set)
    names = {(dependency.stem(p), docs.facts[p]["package"]) for p in paths}
    for p, info in docs.facts.items():
        if "symbol" not in info:
            continue
        name, mod = dependency.stem(p), owner(p, configs)
        named = mod == module and any(info["package"] == pkg and name in
            (base+"Test", base+"Tests", "Test"+base, base+"Spec") for base, pkg in names)
        if named or p in affected and ("/src/test/" in "/"+p or name.endswith(("Test", "Tests", "Spec"))):
            pkg = dependency.package(docs[p])
            full = (pkg + "." if pkg else "") + name
            if JAVA_NAME.fullmatch(full):
                tests[mod].add(full)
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
    downstream = defaultdict(set)
    for src, values in graph.items():
        for dest in values:
            downstream[dest].add(src)
    clients.update(reachable([module], downstream) - {module})
    clients.update(owner(p, configs) for p in affected if owner(p, configs) != module)
    imports = sorted({i for p in paths for i in dependency.IMPORT.findall(docs[p])})
    report.update(module=module or ".", package=dependency.package(docs[paths[0]]), imports=imports[:40],
                  dependencies=sorted(requires)[:40], dependents=sorted(clients)[:40],
                  affected=sorted(affected-set(paths))[:40], test_classes=sorted(tests[module])[:20],
                  downstream_tests={m or ".": sorted(tests[m])[:20] for m in sorted(clients)[:40] if tests[m]})
    if max(len(clients), len(requires), len(affected-set(paths)), len(imports)) > 40:
        report["partial"] = True
    for mod in [module] + sorted(clients)[:40]:
        selected = sorted(tests[mod])
        if len(selected) > 20:
            report["partial"] = True
            report.setdefault("unlisted_tests", {})[mod or "."] = len(selected) - 20
        # Keep each selector short, and keep the limit explicit for pathological trees.
        batches = [selected[i:i+8] for i in range(0, min(160, len(selected)), 8)] or [[]]
        if len(selected) > 160:
            report["notes"].append(f"模块 {mod or '.'} 尚有 {len(selected)-160} 个测试类未列入命令。")
        for batch in batches:
            command = java_command(root, mod, configs, graph.get(mod), batch, report)
            if not command:
                break
            group = "commands" if mod == module or selected else "regression_commands"
            if command not in report[group]:
                report[group].append(command)
            if "-am" in command:
                break


def java_command(root, module, configs, requires, tests, report):
    config = configs.get(module, "")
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
    return cmd


def native(paths, docs, report, build_dir, reverse):
    by_name, linked = defaultdict(set), defaultdict(set)
    targets, cases, discovery = defaultdict(set), {}, set()
    origins = defaultdict(set)
    rules = defaultdict(lambda: (defaultdict(set), defaultdict(set)))
    for p in docs:
        by_name[pp.basename(p)].add(p)

    def resolve(file, item):
        item = item.replace("\\", "/")
        local = pp.normpath(pp.join(pp.dirname(file), item))
        if local in docs:
            return {local}
        return {s for s in by_name.get(pp.basename(item), ()) if ("/"+s).endswith("/"+item)}

    for p, text in docs.items():
        if p.lower().endswith(("cmakelists.txt", ".cmake")):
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
            # Make/Ninja names are local to their build file and may collide with CMake.
            sources_for, links_for = rules[(tool, pp.dirname(p))]
            for target, inputs in re.findall(r"(?m)^(?:build\s+)?([\w.+/-]+):[ \t]*([^\n]*)", text):
                if not pp.dirname(p):
                    origins[tool].add(target)
                for item in inputs.split():
                    sources_for[target].update(resolve(p, item))
                    links_for[item].add(target)
    buildinfo.augment(docs, build_dir, targets, linked, origins, reverse, report)
    affected = reachable(paths, reverse)
    direct = {name for name, sources in targets.items() if affected & sources}
    impacted = reachable(direct, linked)
    candidates = {}
    for (tool, folder), (sources_for, _) in rules.items():
        if folder:
            continue
        candidates[tool] = {name: affected & sources for name, sources in sources_for.items()
                            if affected & sources}
    test_targets = (set(cases.values()) | discovery) & impacted
    tests = {name for name, target in cases.items() if target in impacted and re.fullmatch(NAME, name)}
    # Only suggest test names present in impacted sources or linked test targets.
    sources = affected | {p for t in impacted for p in targets[t]}
    filters = {a+"."+b for p in sources if docs.facts.get(p, {}).get("gtest")
               for a, b in dependency.GTEST.findall(docs[p])}
    if discovery & impacted:
        tests.update(filters)
    includes = sorted({h for p in paths for h in INCLUDE.findall(docs[p])})
    links = sorted(k for k, v in linked.items() if v & direct)
    report.update(includes=includes[:40], affected=sorted(affected-set(paths))[:40],
                  targets=sorted(direct)[:40], linked_targets=sorted(impacted-direct)[:40],
                  links=links[:40], ctest=sorted(tests)[:20],
                  gtest_filter=":".join(sorted(filters)[:8]))
    commands = report["commands"]
    active = direct | test_targets
    if (len(active) > 12 or len(tests) > 20 or len(filters) > 8
            or max(len(affected-set(paths)), len(links), len(includes), len(impacted-direct)) > 40):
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
    covered = {p for t in active if t in usable for p in targets[t]}
    for tool in ("Ninja", "Make"):
        available = candidates.get(tool, {})
        hits = {t for t, sources in available.items() if sources - covered and MODULE.fullmatch(t)
                and t.lower() not in {"clean", "install", "uninstall", "rebuild", "distclean"}}
        if hits:
            commands.append([tool.lower(), *sorted(hits)[:12]])
            covered.update(p for t in hits for p in available[t])
            extra = reachable(hits, rules[tool, ""][1]) - hits
            report["targets"] = sorted(set(report["targets"]) | hits)[:40]
            report["linked_targets"] = sorted(set(report["linked_targets"]) | extra)[:40]
            report["partial"] |= len(hits) > 12 or len(extra) > 40
    if filters:
        report["notes"].append("核对测试二进制后使用 --gtest_filter。参数化用例先列出实际名称。")


def modules(family, paths, docs, report, reverse):
    focus = set(paths)
    affected = reachable(paths, reverse)
    dependencies = {src for src, clients in reverse.items() if clients & focus} - focus
    tests = sorted(p for p in affected if imports.TEST.search("/"+p))
    report.update(dependencies=sorted(dependencies)[:40], affected=sorted(affected-focus)[:40],
                  test_files=tests[:40], partial=max(len(dependencies), len(affected-focus), len(tests)) > 40)
    manifests = {pp.dirname(p): p for p in docs if pp.basename(p) in imports.MANIFESTS[family]}
    commands = report["commands"]
    # Paths become individual argv items only. Never interpolate script contents.
    valid = [p for p in tests[:40] if MODULE.fullmatch(p)]
    if len(valid) != len(tests):
        report["partial"] = True
    if family == "Python":
        labels = {label for p in valid for label in docs.facts[p].get("frameworks", [])}
        runner = "unittest" if labels == {"unittest"} else "pytest"
        if valid:
            commands.append(["python", "-m", runner, *valid])
        if runner == "pytest" and valid and "pytest" not in labels:
            report["notes"].append("按 pytest 文件命名推测，请确认测试工具和导入路径。")
    elif family == "JS/TS":
        batches = defaultdict(list)
        for p in valid:
            manifest = manifests.get(owner(p, manifests))
            labels = set(docs.facts[p].get("frameworks", []))
            if not labels and manifest:
                labels = {label for label in ("Vitest", "Jest") if toolchains.FRAMEWORKS[label].search(docs[manifest])}
            if "Vitest" in labels:
                batches["vitest", "run"].append(p)
            elif "Jest" in labels:
                batches["jest", "--runTestsByPath"].append(p)
            else:
                report["notes"] = ["未确定 JS 测试工具，请用项目已有测试入口筛选候选文件。"]
        commands.extend([*runner, *batch] for runner, batch in batches.items())
    elif family == "Go":
        folders = sorted({pp.dirname(p) for p in affected})
        for folder in folders[:40]:
            if folder and not MODULE.fullmatch(folder):
                report["partial"] = True
                continue
            module = owner(pp.join(folder, "file"), manifests)
            if module:
                rel = pp.relpath(folder, module)
                commands.append(["go", "-C", module, "test", "-count=1", "./"+rel if rel != "." else "."])
                continue
            commands.append(["go", "test", "-count=1", "./"+folder if folder else "."])
        report["partial"] |= len(folders) > 40
    elif family == "Rust":
        for folder in sorted({owner(p, manifests) for p in affected}):
            if folder not in manifests or (folder and not MODULE.fullmatch(folder)):
                continue
            manifest = ["--manifest-path", manifests[folder]] if folder else []
            commands.append(["cargo", "test", *manifest])


def analyze(root, file=None, build_dir="build", db=None, snapshot=None):
    if not file:
        paths, _, complete = project.inspect(root, limit=6000, seconds=2)
        return dict(project.profile(root, paths), partial=not complete)
    files = [file] if isinstance(file, str) else list(file)
    if len(files) > 64 or not MODULE.fullmatch(build_dir.replace("\\", "/")):
        raise ValueError("请选择至多 64 个文件和相对构建目录")
    focus = {}
    for item in files:
        hit = project.safe(root, item)
        if not hit or not toolchains.family(item):
            raise ValueError("请选择项目内 Java、Kotlin、C/C++、Python、JS/TS、Go 或 Rust 源文件")
        focus[pp.normpath(item.replace("\\", "/"))] = project.stamp(hit[1])
    if snapshot is None:
        snapshot = project.inspect(root, limit=6000, seconds=2, focus=focus)
    paths, _, complete = snapshot
    entries = dict(paths)
    if os.name == "nt":
        canonical = {os.path.normcase(name): name for name in entries}
        focus = {canonical.get(os.path.normcase(name), name): stamp for name, stamp in focus.items()}
    if not complete:
        # Pinned files and their module manifests survive an unrelated scan limit.
        for path in focus:
            parent = pp.dirname(path)
            for _ in range(48):
                for name in CONFIG + ("CMakeLists.txt",) + imports.MANIFESTS.get(toolchains.family(path), ()):
                    candidate = pp.join(parent, name)
                    if candidate not in entries:
                        hit = project.safe(root, candidate)
                        if hit:
                            entries[candidate] = project.stamp(hit[1])
                if not parent:
                    break
                parent = pp.dirname(parent)
    # Windows DirEntry.stat and lstat can supply different file IDs. Keep the
    # enumerated stamp stable when an existing file moves in or out of focus.
    for name, stamp in focus.items():
        entries.setdefault(name, stamp)
    docs = dependency.Documents(root, entries.items(), focus, db, complete)
    if not focus.keys() <= docs.facts.keys():
        raise ValueError("指定文件超出读取预算或不可读，请缩小 --root")
    configs = {pp.dirname(p): p for p in docs if pp.basename(p) in CONFIG}
    reverse = dependency.reverse_edges(docs.facts, lambda path: owner(path, configs))
    imports.connect(docs, reverse)
    groups = defaultdict(list)
    for path in focus:
        family = toolchains.family(path)
        groups[family, owner(path, configs) if family == "JVM" else None].append(path)
    reports = []
    for (family, _), selected in groups.items():
        item = dict(family=family, files=selected, commands=[], regression_commands=[], notes=[], partial=False)
        if family == "C/C++":
            native(selected, docs, item, build_dir, reverse)
        elif family == "JVM":
            java(root, selected, docs, item, configs, reverse)
        else:
            modules(family, selected, docs, item, reverse)
        reports.append(item)
    if len(reports) == 1:
        report = reports[0]
    else:
        report = dict(files=list(focus), groups=reports, partial=any(r["partial"] for r in reports))
        for key in ("commands", "regression_commands", "notes"):
            report[key] = []
            for item in reports:
                for value in item[key]:
                    if value not in report[key]:
                        report[key].append(value)
    if len(focus) == 1:
        report["file"] = next(iter(focus))
    report.update(toolchains.detect(entries, lambda p: (docs.get(p) or "")[:24576],
                                    lambda p: docs.facts.get(p, {}).get("frameworks")))
    report["cache"] = dict(changed=docs.changed, reused=docs.reused)
    report["partial"] |= docs.partial
    if report["partial"] or not report["commands"]:
        report["notes"].append("证据不完整，请核对项目配置和目标，扩大必要的回归范围。")
    return report
