"""Bounded local project discovery. Never execute or import workspace code."""
import hashlib
import json
import os
import re
import stat
import time
from collections import deque
import toolchains

EXTENSIONS = r"[cm]?[jt]sx?|vue|svelte|py|go|rs|java|kt|kts|cpp|cc|cxx|c\+\+|c|h|hh|hpp|hxx|ipp|inl|tpp|ixx|cs|rb|php|swift|dart|css|scss|html|sql|md|toml|yaml|yml"
SOURCE = re.compile(r"\.(?:" + EXTENSIONS + r")$", re.I)
SKIP = {"dist", "build", "out", "coverage", "vendor", "node_modules", "__pycache__",
        "venv", "target", "logs", "tmp", "generated", "secrets", "credentials", "private"}
MARKERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "Yarn"), ("bun.lock", "Bun"),
           ("bun.lockb", "Bun"), ("package-lock.json", "npm"), ("package.json", "Node"),
           ("uv.lock", "uv"), ("pytest.ini", "pytest"), ("pyproject.toml", "Python"),
           ("Cargo.toml", "Cargo"), ("go.mod", "Go"), ("requirements.txt", "pip"))
ENTRIES = ("main.py", "app.py", "manage.py", "index.js", "src/index.ts", "src/main.ts",
           "src/main.tsx", "src/main.rs", "main.go", "src/app.py", "src/main.py")
MODULES = ("src", "lib", "tests", "test", "app", "packages", "backend", "frontend", "server", "client")
SYMBOL = re.compile(r"(?:^|\s)(?:def|class|function|interface|enum|fn|struct|func|const|let|type)\s+([a-zA-Z_]\w*)")


def digest(*parts):
    return hashlib.blake2s(json.dumps(parts, ensure_ascii=True).encode(), digest_size=16).hexdigest()


def local(root):
    return bool(root and isinstance(root, str) and os.path.isabs(root) and
                not root.startswith(("\\\\", "//")) and os.path.isdir(root))


def excluded(part):
    return (not part or part.startswith(".") or part.endswith((" ", ".")) or ":" in part
            or part.lower() in SKIP or re.search(r"(?i)^(?:secrets?|credentials?|id_rsa|private[-_]key)(?:\.|$)", part))


def safe(root, name, directory=False):
    """Only regular relative files in the workspace. Reject Windows reparse points too."""
    if not root or not name or not isinstance(name, str) or not os.path.isabs(root) or root.startswith(("//", "\\\\")):
        return
    path = root
    parts = name.replace("\\", "/").split("/")
    for part in parts:
        if part == ".":
            continue
        if excluded(part):
            return
        path = os.path.join(path, part)
        try:
            meta = os.lstat(path)
        except OSError:
            return
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 1024:
            return
    if path == root or not (stat.S_ISDIR if directory else stat.S_ISREG)(meta.st_mode):
        return
    return path, meta


def stamp(info):
    return (info.st_size, info.st_mtime_ns, info.st_ino)


def inspect(root, limit=400, seconds=.045, focus=()):
    """Build a bounded revision from metadata, not contents. Partial revisions cannot revive memory."""
    if not local(root):
        return [], None, False
    deadline = time.monotonic() + seconds
    paths, pending, visited = [], deque([("", 0)]), 0
    complete = True
    priority = {"/".join(p.split("/")[:n]) + "/" for p in focus for n in range(1, len(p.split("/")))}
    while pending:
        prefix, depth = pending.popleft()
        try:
            with os.scandir(os.path.join(root, prefix)) as entries:
                for item in entries:
                    visited += 1
                    if visited > limit or time.monotonic() >= deadline:
                        return paths, None, False
                    if excluded(item.name):
                        continue
                    name = prefix + item.name
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= 48:
                            complete = False
                            continue
                        add = pending.appendleft if name + "/" in priority else pending.append
                        add((name + "/", depth + 1))
                    elif stat.S_ISREG(info.st_mode) and (SOURCE.search(name) or toolchains.build_file(item.name)
                                                        or item.name in ("go.mod", "pytest.ini")
                                                        or item.name.endswith((".json", ".lock"))):
                        paths.append((name, stamp(info)))
        except OSError:
            complete = False
    return paths, digest(sorted(paths)) if complete else None, complete


def sample_text(root, name, limit):
    hit = safe(root, name)
    if not hit:
        return ""
    try:
        with open(hit[0], "rb") as stream:
            data = stream.read(limit)
        return "" if b"\0" in data else data.decode("utf-8-sig", "replace")
    except OSError:
        return ""


def profile(root, files, samples=64):
    paths = sorted((name for name, _ in files), key=lambda p: (not toolchains.build_file(p), p.count("/"), p))
    def sample(name):
        nonlocal samples
        if samples <= 0:
            return ""
        samples -= 1
        return sample_text(root, name, 24576)
    return toolchains.detect(paths, sample)


def hints(cwd, db=None, project=None, files=None):
    """Cache derived, fixed-vocabulary hints. Invalidate when relevant markers change."""
    if not local(cwd):
        return ""
    marks = {}
    for name in list(dict(MARKERS)) + list(ENTRIES) + list(MODULES):
        hit = safe(cwd, name, name in MODULES)
        if hit:
            marks[name] = stamp(hit[1])
    if files is None:
        files, _, _ = inspect(cwd, limit=200, seconds=.018)
    # Root markers still count when a large unrelated directory exhausts the sample.
    relevant = [(p, s) for p, s in files if toolchains.build_file(p) or
                p.lower().endswith(toolchains.JAVA + toolchains.NATIVE + (".cs",))]
    seen = {p.lower() for p, _ in relevant}
    for marker in ("pom.xml", "build.gradle", "build.gradle.kts", "gradlew.bat", "CMakeLists.txt", "Makefile", "build.ninja"):
        if marker.lower() not in seen:
            hit = safe(cwd, marker)
            if hit:
                relevant.append((marker, stamp(hit[1])))
    version = digest("2.1", marks, relevant)
    if db is not None:
        row = db.execute("SELECT version,hints FROM projects WHERE id=?", (project,)).fetchone()
        if row and row[0] == version:
            return row[1]
    kinds = [label for name, label in MARKERS if name in marks]
    entry = [name for name in ENTRIES if name in marks]
    modules = [name for name in MODULES if name in marks]
    tasks = []
    if "package.json" in marks and marks["package.json"][0] <= 131072:
        try:
            with open(os.path.join(cwd, "package.json"), encoding="utf-8-sig") as stream:
                scripts = json.load(stream).get("scripts", {})
            if isinstance(scripts, dict):
                tasks = [k for k in ("test", "test:unit", "lint", "typecheck", "build") if k in scripts]
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    parts = [tag + "、".join(items[:4]) for tag, items in
             (("工程 ", kinds), ("入口候选 ", entry), ("目录 ", modules), ("已有脚本 ", tasks)) if items]
    note = " " + "。".join(parts) + "。" if parts else ""
    if relevant:
        note += toolchains.describe(profile(cwd, relevant, samples=10))
    if db is not None:
        db.execute("INSERT OR REPLACE INTO projects VALUES(?,?,?)", (project, version, note))
        db.execute("DELETE FROM projects WHERE rowid IN (SELECT rowid FROM projects ORDER BY rowid DESC LIMIT -1 OFFSET 64)")
    return note


def read_source(root, name):
    hit = safe(root, name)
    if not hit or not SOURCE.search(name) or hit[1].st_size > 2_000_000:
        raise ValueError("只接受当前目录内、非隐藏且不超过 2 MB 的普通源码文件")
    with open(hit[0], "rb") as stream:
        raw = stream.read(2_000_001)
    if b"\0" in raw or len(raw) > 2_000_000:
        raise ValueError("跳过二进制或超大文件")
    return raw.decode("utf-8-sig").splitlines()


NAMED = re.compile(r"\b(?:package|namespace|class|struct|interface|enum(?:\s+class)?|record|union|fun)\s+(\w+(?:(?:\.|::)\w+)*)")
FUNCTION = re.compile(r"(?:^|[\s*&])((?:\w+::)*~?[a-zA-Z_]\w*)\s*\([^;{}]*\)\s*(?:const\b|noexcept\b|throws\b|override\b|final\b|->|[;{: ]|$)")


def declarations(lines, path):
    """Lexical definitions only. Prefer missing an ambiguous call over indexing every call."""
    native = path.lower().endswith(toolchains.NATIVE)
    specialised = native or path.lower().endswith(toolchains.JAVA)
    if native and path.lower().endswith(toolchains.HEADERS):
        yield 1, path.rsplit("/", 1)[-1]
    in_comment = False
    for number, raw in enumerate(lines, 1):
        line = raw[:512]
        if not specialised:
            found = SYMBOL.search(line)
            if found:
                yield number, found[1]
            continue
        if in_comment:
            if "*/" not in line:
                continue
            line = line.split("*/", 1)[1]
            in_comment = False
        line = re.sub(r"/\*.*?\*/", " ", line.split("//", 1)[0])
        if "/*" in line:
            line, in_comment = line.split("/*", 1)[0], True
        if line.lstrip().startswith("#"):
            continue
        for match in NAMED.finditer(line):
            yield number, match[1]
            if "::" in match[1]:
                yield number, match[1].split("::")[-1]
        for segment in re.split(r"[;{}]", line):
            found = FUNCTION.search(segment)
            if not found:
                continue
            prefix = segment[:found.start(1)].strip()
            if (not prefix or re.search(r"[=()]|\b(?:return|new|throw|if|else|for|while|switch|catch|case|delete|co_return)\b", prefix)
                    or found[1] in {"if", "for", "while", "switch", "catch"}):
                continue
            if "::" in found[1]:
                yield number, found[1]
            yield number, found[1].split("::")[-1]


def index(root, db, term=None, snapshot=None):
    """On demand only. The index stores digests and line numbers, never names or code."""
    db.execute("CREATE TABLE IF NOT EXISTS symbols (project TEXT, file TEXT, stamp TEXT, refs TEXT, PRIMARY KEY(project,file))")
    project = digest(os.path.normcase(os.path.abspath(root)))
    files, _, complete = snapshot if snapshot is not None else inspect(root, limit=6000, seconds=2)
    current, matches = set(), []
    terms = term if isinstance(term, list) else ([term] if term else [])
    wanted = {digest(t): t for t in terms[:6]}
    found = {}
    refreshed = reused = skipped = size = 0
    # inspect has walked every component without following links. Cached rows only
    # contain hashes. read_source still validates every component before opening.
    saved = {key: (stamp, refs) for key, stamp, refs in db.execute(
        "SELECT file,stamp,refs FROM symbols WHERE project=?", (project,))}
    updates = []
    for path, meta in files:
        if not SOURCE.search(path):
            continue
        key, version = digest(path), digest("2.2", meta)
        current.add(key)
        row = saved.get(key)
        if row and row[0] == version:
<<<<<<< HEAD
            try:
                refs, truncated = json.loads(row[1])
                if not isinstance(refs, dict) or not isinstance(truncated, bool):
                    raise ValueError
            except (ValueError, TypeError):
                row = None
        if row and row[0] == version:
=======
            refs, truncated = json.loads(row[1])
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
            skipped += int(truncated)
            reused += 1
        else:
            if meta[0] > 512000 or size + meta[0] > 8000000:
                skipped += 1
                continue
            try:
                lines = read_source(root, path)
            except (ValueError, OSError):
                skipped += 1
                continue
            size += meta[0]
            refs, truncated = {}, False
            for n, name in declarations(lines, path):
                refs.setdefault(digest(name), n)
                if len(refs) >= 500:
                    skipped += 1
                    truncated = True
                    break
<<<<<<< HEAD
            updates.append((project, key, version, json.dumps([refs, truncated])))
=======
            db.execute("INSERT OR REPLACE INTO symbols VALUES(?,?,?,?)", (project, key, version, json.dumps([refs, truncated])))
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
            refreshed += 1
        for symbol in wanted:
            if symbol not in refs:
                continue
            if len(matches) < 20:
                matches.append([path, refs[symbol]])
                found.setdefault(wanted[symbol], []).append([path, refs[symbol]])
            else:
                skipped += 1
<<<<<<< HEAD
    if updates:
        db.executemany("INSERT OR REPLACE INTO symbols VALUES(?,?,?,?)", updates)
=======
>>>>>>> 015f5f0ed79ddd4abc4cf4da82371d2470b016eb
    if complete:
        obsolete = saved.keys() - current
        db.executemany("DELETE FROM symbols WHERE project=? AND file=?", [(project, k) for k in obsolete])
    db.commit()
    return {"changed": refreshed, "reused": reused, "partial": not complete or bool(skipped), "skipped": skipped,
            "matches": matches, "markers": hints(root, files=files), **({"symbols": found} if isinstance(term, list) else {})}


def excerpt(lines, line, radius=8, budget=4200, path=""):
    """Prioritize the failing line, neighbors, enclosing declaration, imports and local references."""
    if not 1 <= line <= len(lines) or not 1 <= radius <= 50 or not 256 <= budget <= 16000:
        raise ValueError("行号越界，半径须为 1–50，字符上限须为 256–16000")
    center = line - 1
    window = sorted(range(max(0, center-radius), min(len(lines), center+radius+1)), key=lambda i: abs(i-center))
    defined = {n-1: name for n, name in declarations(lines, path)}
    candidates = [i for i in defined if i <= center]
    related = candidates[-1:] + [i for i, s in enumerate(lines[:100]) if re.match(r"^\s*(?:from |import |package |use |#\s*include\b)", s)][:5]
    anchor = defined[candidates[-1]] if candidates else None
    names = set(re.findall(r"\b([a-zA-Z_]\w*)\(", lines[center][:512]))
    for i, text in enumerate(lines):
        if defined.get(i) in names or (anchor and anchor + "(" in text[:500]):
            related.append(i)
            if len(related) >= 13:
                break
    kept, remaining = {}, budget - 48
    for i in window[:5] + related + window[5:]:
        if i in kept or remaining < 20:
            continue
        raw = f"{i+1:>5} | {lines[i]}"
        cap = min(remaining - 1, 480)
        kept[i] = raw if len(raw) <= cap else raw[:cap-1] + "…"
        remaining -= len(kept[i]) + 1
    return f"节选 {len(kept)}/{len(lines)} 行，目标行 {line}\n" + "\n".join(kept[i] for i in sorted(kept))
