"""Local module references. Cache only digests, resolve against the current file set."""
from collections import defaultdict
import posixpath as pp
import re

from project import digest
import toolchains


MANIFESTS = {"Python": ("pyproject.toml", "pytest.ini"), "JS/TS": ("package.json",),
             "Go": ("go.mod",), "Rust": ("Cargo.toml",)}
COMMENTS = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""")
JS = re.compile(COMMENTS.pattern + r"""|\x60(?:\\.|[^\x60\\])*\x60"""
                r"""|\b(?:(?:import|export)\b[\w$*,\s{}]{1,800}?\bfrom\b|(?:import|require)\s*\(|import\b)"""
                r"""\s*['"](\.{1,2}/[^'"\n]{1,512})['"]""")
GO = re.compile(r'(?m)^[ \t]*import[ \t]+(?:\(([^)]*)\)|([^\n;]+))')
RUST = re.compile(r"\b(mod|use)\s+((?:\w+::)*\w+)")
TEST = re.compile(r"(?:^|/)(?:test[_\w]*\.py|[\w.-]+_test\.(?:py|go)|"
                  r"[\w.-]+\.(?:spec|test)\.[cm]?[jt]sx?|tests/[^/]+\.rs)$|/__tests__/[^/]+\.[cm]?[jt]sx?$", re.I)


def python_refs(path, text):
    import ast
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name.replace(".", "/")
        elif isinstance(node, ast.ImportFrom):
            base = (node.module or "").replace(".", "/")
            if node.level:
                parent = pp.dirname(path).split("/") if "/" in path else []
                if node.level > len(parent):
                    continue
                base = pp.join("/".join(parent[:len(parent)+1-node.level]), base).rstrip("/")
            if base:
                yield base
            for item in node.names:
                if item.name != "*":
                    yield pp.join(base, item.name)


def references(family, path, text):
    if family == "Python":
        yield from python_refs(path, text)
        return
    directory = pp.dirname(path)
    if family == "JS/TS":
        for match in JS.finditer(text):
            if not match[1]:
                continue
            name = pp.normpath(pp.join(directory, match[1]))
            yield name
            if name.endswith((".js", ".jsx", ".mjs", ".cjs")):
                yield pp.splitext(name)[0]
        return
    text = COMMENTS.sub(lambda m: " " if family == "Rust" or m[0].startswith("/") else m[0], text)
    if family == "Go":
        for match in GO.finditer(text):
            yield from re.findall(r'["\x60]([^"\x60\n]+)["\x60]', match[1] or match[2])
    elif family == "Rust":
        stem = pp.splitext(pp.basename(path))[0]
        local = directory if stem in ("mod", "main", "lib") else pp.join(directory, stem)
        for kind, name in RUST.findall(text):
            parts = name.split("::")
            if len(parts) > 32:
                raise ValueError
            if kind == "mod":
                yield pp.join(local, name)
                continue
            if parts[0] in ("self", "super"):
                base = local
                while parts and parts[0] in ("self", "super"):
                    if parts.pop(0) == "super":
                        base = pp.dirname(base)
            elif parts[0] == "crate":
                folders = path.split("/")
                base = "/".join(folders[:folders.index("src")+1]) if "src" in folders else ""
                parts.pop(0)
            else:
                base = ""
            # Last component may be a function, type or module.
            for i in range(1, len(parts)+1):
                yield pp.join(base, *parts[:i])


def extract(family, path, text):
    refs, partial = set(), False
    try:
        for n, name in enumerate(references(family, path, text)):
            if n >= 512:
                partial = True
                break
            refs.add(digest(family, name))
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        partial = True
    return dict(family=family, imports=sorted(refs), partial=partial)


def aliases(family, path, modules):
    base = pp.splitext(path)[0]
    if family == "Python":
        name = pp.dirname(base) if pp.basename(base) == "__init__" else base
        yield name
        if name.startswith("src/"):
            yield name[4:]
    elif family == "JS/TS":
        yield path
        yield base
        if pp.basename(base) == "index":
            yield pp.dirname(base)
    elif family == "Rust":
        name = pp.dirname(base) if pp.basename(base) == "mod" else base
        yield name
        for folder, crate in modules.items():
            prefix = pp.join(folder, "src") + "/"
            if name.startswith(prefix):
                yield pp.join(crate, name[len(prefix):])


def package_names(docs, family):
    names = {}
    for file in docs:
        if family == "Go" and pp.basename(file) == "go.mod":
            match = re.search(r'(?m)^\s*module\s+"?([^\s"]+)', docs[file])
        elif family == "Rust" and pp.basename(file) == "Cargo.toml":
            match = re.search(r"""(?m)^\s*name\s*=\s*["']([\w-]+)["']""", docs[file])
        else:
            continue
        if match:
            names[pp.dirname(file)] = match[1].replace("-", "_") if family == "Rust" else match[1]
    return names


def connect(docs, reverse):
    providers, packages = defaultdict(set), defaultdict(list)
    scripts = defaultdict(set)
    crates, modules = package_names(docs, "Rust"), package_names(docs, "Go")
    for path, info in docs.facts.items():
        family = info.get("family")
        if family == "Go":
            packages[pp.dirname(path)].append(path)
        elif family:
            for name in aliases(family, path, crates):
                providers[digest(family, name)].add(path)
            if family == "Python" and pp.join(pp.dirname(path), "__init__.py") not in docs.facts:
                scripts[digest(family, pp.splitext(pp.basename(path))[0])].add(path)
    # Standalone scripts can be on sys.path. Do not guess among duplicate stems.
    for key, paths in scripts.items():
        if len(paths) == 1 and key not in providers:
            providers[key] = paths
    # One representative per package keeps same-package links linear. A test
    # file may consume package code but never exports it to production clients.
    for folder, paths in packages.items():
        source = next((p for p in sorted(paths) if not p.endswith("_test.go")), None)
        if not source:
            continue
        parent = folder
        while parent and parent not in modules:
            parent = pp.dirname(parent)
        if parent in modules:
            suffix = pp.relpath(folder or ".", parent or ".")
            name = modules[parent] if suffix == "." else pp.join(modules[parent], suffix)
            providers[digest("Go", name)].add(source)
        for p in paths:
            if p != source:
                reverse[source].add(p)
                if not p.endswith("_test.go"):
                    reverse[p].add(source)
    for path, info in docs.facts.items():
        for key in info.get("imports", ()):
            for source in providers.get(key, ()):
                if source != path:
                    reverse[source].add(path)
