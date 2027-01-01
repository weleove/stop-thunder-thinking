"""Bounded automatic context. Neither file names nor source lines enter hook text."""
import os
import re
import time

import project
import toolchains

REFERENCE = re.compile(
    r"""(?<![\w./\\:-])((?:(?<=["'])(?:[A-Za-z]:)?[\w./\\ -]{1,300}|(?:[A-Za-z]:)?[\w./\\-]{1,300})\.(?:""" + project.EXTENSIONS +
    r"""))(?![\w./\\-])(?:(?:["'],\s*line\s+|:\[?|\(|#L)(\d{1,8}))?""", re.I)


def identity(path):
    return project.digest(os.path.normcase(os.path.normpath(path)))


def references(root, cwd, text):
    # Lexical checks only. MCP callbacks cannot request filesystem probes.
    if not root or not os.path.isabs(root) or root.startswith(("\\\\", "//")):
        return
    for match in REFERENCE.finditer(text[:8192]):
        path = match[1].replace("\\", "/")
        if not toolchains.family(path) or path.startswith("//") or ".." in path.split("/"):
            continue
        try:
            relative = os.path.relpath(os.path.join(cwd or root, path), root).replace("\\", "/")
        except ValueError:
            continue
        if not any(project.excluded(p) for p in relative.split("/")):
            yield relative, int(match[2] or 0)


def remember_failure(state, key, root, cwd, scan):
    found = None
    for path, line in references(root, cwd, scan):
        if line:
            found = [identity(path), line, key]
            if not path.endswith(".py"):
                break
    if found:
        state["anchor"] = found
        return "检查失败位置在第 %d 行。先核对附近声明和直接调用方，再复测原用例。" % found[1]
    if state.get("anchor", [None])[-1] == key:
        state.pop("anchor")


def describe(root, prompt, anchor=None, current=False):
    if not project.local(root):
        return ""
    hit = None
    if not anchor:
        for n, (path, line) in enumerate(references(root, root, prompt)):
            if n == 8:
                break
            if project.safe(root, path):
                hit = (path, line)
                break
        if not hit:
            return ""
    import dependency
    import imports
    import impact
    deadline = time.monotonic() + .055
    snapshot, _, complete = project.inspect(root, limit=200, seconds=.018, focus=[hit[0]] if hit else [])
    target = anchor[0] if anchor else identity(hit[0])
    path = next((p for p, _ in snapshot if identity(p) == target), None)
    if not path:
        return ""
    family = toolchains.family(path)
    line = anchor[1] if anchor else hit[1]
    subset = [(p, meta) for p, meta in snapshot if toolchains.family(p) == family or
              p.rsplit("/", 1)[-1] in imports.MANIFESTS.get(family, impact.CONFIG)]
    docs = dependency.Documents(root, subset, [path], None, complete, deadline=deadline)
    if path not in docs.facts:
        return ""
    lines = docs[path].splitlines()
    location = ("本次报错" if current else "前轮报错") if anchor else "指定文件"
    if line:
        if line > len(lines):
            return " 报告行号已超出当前文件，请核对源码版本。"
        location += f"第 {line} 行"
        preceding = [n for n, _ in project.declarations(lines[:line], path)]
        if preceding:
            location += f"，邻近声明在第 {preceding[-1]} 行"
    configs = {p.rpartition("/")[0] for p in docs if p.rsplit("/", 1)[-1] in impact.CONFIG}
    reverse = dependency.reverse_edges(docs.facts, lambda p: impact.owner(p, configs))
    imports.connect(docs, reverse)
    affected = impact.reachable([path], reverse) - {path}
    count = sum(bool(imports.TEST.search("/"+p) or toolchains.TEST_FILE.search(p)) for p in affected)
    scope = "局部扫描" if docs.partial else "静态扫描"
    action = "优先核对关联测试。" if count else "先验证原用例，按需用 impact 补查。"
    return f" 自动上下文（{family}）{location}。{scope}发现 {len(affected)} 个受影响文件，含 {count} 个候选测试文件。{action}"
