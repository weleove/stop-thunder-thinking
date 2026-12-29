"""Bounded local project discovery. Never execute or import workspace code."""
import hashlib
import json
import os
import re
import stat
import time

SOURCE = re.compile(r"\.(?:[cm]?[jt]sx?|vue|svelte|py|go|rs|java|kt|cpp|c|h|cs|rb|php|swift|dart|css|scss|html|sql|md|toml|yaml|yml)$", re.I)
SKIP = {"dist", "build", "out", "coverage", "vendor", "node_modules", "__pycache__",
        "venv", "target", "logs", "tmp", "generated", "secrets", "credentials", "private"}
MARKERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "Yarn"), ("bun.lock", "Bun"),
           ("bun.lockb", "Bun"), ("package-lock.json", "npm"), ("package.json", "Node"),
           ("uv.lock", "uv"), ("pytest.ini", "pytest"), ("pyproject.toml", "Python"),
           ("Cargo.toml", "Cargo"), ("go.mod", "Go"), ("pom.xml", "Maven"),
           ("gradlew.bat", "Gradle"), ("requirements.txt", "pip"))
ENTRIES = ("main.py", "app.py", "manage.py", "index.js", "src/index.ts", "src/main.ts",
           "src/main.tsx", "src/main.rs", "main.go", "src/app.py", "src/main.py")
MODULES = ("src", "lib", "tests", "test", "app", "packages", "backend", "frontend", "server", "client")
SYMBOL = re.compile(r"(?:^|\s)(?:def|class|function|interface|enum|fn|struct|func|const|let|type)\s+([a-zA-Z_]\w*)")


def digest(*parts):
    return hashlib.blake2s(json.dumps(parts, ensure_ascii=True).encode(), digest_size=16).hexdigest()


def local(root):
    return bool(root and isinstance(root, str) and os.path.isabs(root) and
                not root.startswith(("\\\\", "//")) and os.path.isdir(root))


def safe(root, name, directory=False):
    """Only regular relative files in the workspace. Reject Windows reparse points too."""
    if not root or not name or not isinstance(name, str) or not os.path.isabs(root) or root.startswith(("//", "\\\\")):
        return
    path = root
    parts = name.replace("\\", "/").split("/")
    for part in parts:
        if part == ".":
            continue
        if (not part or part.startswith(".") or part.endswith((" ", ".")) or ":" in part
                or part.lower() in SKIP or re.search(r"(?i)^(?:secrets?|credentials?|id_rsa|private[-_]key)(?:\.|$)", part)):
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


def inspect(root, limit=400, seconds=.045):
    """Build a bounded revision from metadata, not contents. Partial revisions cannot revive memory."""
    if not local(root):
        return [], None, False
    deadline = time.monotonic() + seconds
    paths, pending, visited = [], [("", 0)], 0
    while pending:
        prefix, depth = pending.pop(0)
        try:
            with os.scandir(os.path.join(root, prefix)) as entries:
                for item in entries:
                    visited += 1
                    if visited > limit or time.monotonic() >= deadline:
                        return paths, None, False
                    if item.name.startswith(".") or item.name.lower() in SKIP:
                        continue
                    name = prefix + item.name
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= 10:
                            return paths, None, False
                        pending.append((name + "/", depth + 1))
                    elif stat.S_ISREG(info.st_mode) and (SOURCE.search(name) or item.name.endswith((".json", ".lock"))):
                        paths.append((name, stamp(info)))
        except OSError:
            return paths, None, False
    return paths, digest(sorted(paths)), True


def hints(cwd, db=None, project=None):
    """Cache derived, fixed-vocabulary hints. Invalidate when relevant markers change."""
    if not local(cwd):
        return ""
    marks = {}
    for name in list(dict(MARKERS)) + list(ENTRIES) + list(MODULES):
        hit = safe(cwd, name, name in MODULES)
        if hit:
            marks[name] = stamp(hit[1])
    version = digest(marks)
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


def index(root, db, term=None):
    """On demand only. The index stores digests and line numbers, never names or code."""
    db.execute("CREATE TABLE IF NOT EXISTS symbols (project TEXT, file TEXT, stamp TEXT, refs TEXT, PRIMARY KEY(project,file))")
    project = digest(os.path.normcase(os.path.abspath(root)))
    files, _, complete = inspect(root, limit=6000, seconds=2)
    current, matches = set(), []
    refreshed = reused = skipped = size = 0
    for path, meta in files:
        if not SOURCE.search(path) or not safe(root, path):
            continue
        key, version = digest(path), digest(meta)
        current.add(key)
        row = db.execute("SELECT stamp,refs FROM symbols WHERE project=? AND file=?", (project, key)).fetchone()
        if row and row[0] == version:
            refs = json.loads(row[1])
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
            refs = {}
            for n, line in enumerate(lines, 1):
                found = SYMBOL.search(line[:400])
                if found:
                    refs.setdefault(digest(found[1]), n)
                if len(refs) >= 500:
                    break
            db.execute("INSERT OR REPLACE INTO symbols VALUES(?,?,?,?)", (project, key, version, json.dumps(refs)))
            refreshed += 1
        if term and digest(term) in refs and len(matches) < 20:
            matches.append([path, refs[digest(term)]])
    if complete:
        obsolete = [r[0] for r in db.execute("SELECT file FROM symbols WHERE project=?", (project,)) if r[0] not in current]
        db.executemany("DELETE FROM symbols WHERE project=? AND file=?", [(project, k) for k in obsolete])
    db.commit()
    return {"changed": refreshed, "reused": reused, "partial": not complete or bool(skipped), "skipped": skipped,
            "matches": matches, "markers": hints(root)}


def excerpt(lines, line, radius=8, budget=4200):
    """Prioritize the failing line, neighbors, enclosing declaration, imports and local references."""
    if not 1 <= line <= len(lines) or not 1 <= radius <= 50 or not 256 <= budget <= 16000:
        raise ValueError("行号越界，半径须为 1–50，字符上限须为 256–16000")
    center = line - 1
    window = sorted(range(max(0, center-radius), min(len(lines), center+radius+1)), key=lambda i: abs(i-center))
    candidates = [i for i, text in enumerate(lines[:center+1]) if SYMBOL.search(text[:300])]
    related = candidates[-1:] + [i for i, s in enumerate(lines[:100]) if re.match(r"^\s*(?:from |import |use |#include )", s)][:5]
    anchor = SYMBOL.search(lines[candidates[-1]][:300])[1] if candidates else None
    names = set(re.findall(r"\b([a-zA-Z_]\w*)\(", lines[center][:512]))
    for i, text in enumerate(lines):
        m = SYMBOL.search(text[:300])
        if (m and m[1] in names) or (anchor and anchor + "(" in text[:500]):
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
