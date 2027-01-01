"""Incremental, project-scoped source facts. Persist hashes, not source or symbol names."""
import json
import os
import posixpath as pp
import re
import sqlite3
from collections import defaultdict

import project
from project import digest
import toolchains

INCLUDE = re.compile(r'^\s*#\s*include\s*["<]([^">\n]+)[">]', re.M)
PACKAGE = re.compile(r"(?m)^\s*package\s+([\w.]+)")
IMPORT = re.compile(r"(?m)^\s*import\s+(?:static\s+)?([\w.*]+)")
GTEST = re.compile(r"^\s*TEST(?:_F)?\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)", re.M)


def package(text):
    match = PACKAGE.search(text)
    return match[1] if match else ""


def stem(path):
    return pp.splitext(pp.basename(path))[0]


def extract(path, text):
    if path.lower().endswith((".java", ".kt")):
        pkg = package(text)
        direct, wildcard = set(), []
        imports = IMPORT.findall(text)
        for item in imports[:512]:
            if item.endswith(".*"):
                wildcard.append(item[:-2])
            else:
                parts = item.split(".")[:64]
                for i in range(1, len(parts)):
                    direct.add(digest(".".join(parts[:i]), parts[i]))
        names = sorted(set(re.findall(r"\b[A-Z]\w*\b", text)))
        local = [digest(pkg, n) for n in names[:512]]
        direct.update(digest(p, n) for p in wildcard[:16] for n in names[:512])
        return dict(symbol=digest(pkg, stem(path)), package=digest(pkg), local=local,
                    refs=sorted(direct)[:1024], partial=len(names) > 512 or len(direct) > 1024
                    or len(wildcard) > 16 or len(imports) > 512 or any(s.count(".") >= 64 for s in imports))
    inc = [s.replace("\\", "/") for s in INCLUDE.findall(text)]
    return dict(headers=[[digest(pp.normpath(pp.join(pp.dirname(path), s))), digest(s)] for s in inc[:512]],
                gtest=bool(GTEST.search(text)), partial=len(inc) > 512)


def reverse_edges(facts, module):
    reverse = defaultdict(set)
    classes, suffixes, exact = defaultdict(set), defaultdict(set), {}
    for path, info in facts.items():
        if "symbol" in info:
            classes[info["symbol"]].add(path)
        else:
            exact[digest(path)] = path
            parts = path.split("/")
            for i in range(len(parts)):
                suffixes[digest("/".join(parts[i:]))].add(path)
    for path, info in facts.items():
        for key in info.get("refs", ()):
            for src in classes.get(key, ()):
                reverse[src].add(path)
        for key in info.get("local", ()):
            for src in classes.get(key, ()):
                if module(src) == module(path):
                    reverse[src].add(path)
        for local, suffix in info.get("headers", ()):
            for src in ([exact[local]] if local in exact else suffixes.get(suffix, ())):
                reverse[src].add(path)
    return reverse


class Documents(dict):
    """Lazy reread for user-facing results. Keep the cache optional and bounded."""
    def __init__(self, root, paths, focus, db, complete):
        super().__init__()
        self.root, self.facts, self.partial = root, {}, not complete
        self.left, self.changed, self.reused = 8_000_000, 0, 0
        self.meta = dict(paths)
        self.focus = set(focus)
        jvm = any(p.lower().endswith((".java", ".kt")) for p in focus)
        cpp = any(p.lower().endswith(toolchains.NATIVE) for p in focus)
        scope = digest(os.path.normcase(os.path.abspath(root)))
        saved, updates, keep = {}, [], set()
        if db is not None:
            try:
                db.execute("CREATE TABLE IF NOT EXISTS edges (project TEXT,file TEXT,stamp TEXT,facts TEXT,"
                           "PRIMARY KEY(project,file))")
                saved = {f: (stamp, data) for f, stamp, data in db.execute(
                    "SELECT file,stamp,facts FROM edges WHERE project=?", (scope,))}
            except sqlite3.Error:
                db = None
        for path in sorted(self.meta, key=lambda p: (p not in self.focus, not toolchains.build_file(p), p)):
            key = digest(path)
            keep.add(key)
            source = (jvm and path.lower().endswith((".java", ".kt")) or
                      cpp and path.lower().endswith(toolchains.NATIVE))
            if not source and not toolchains.build_file(path):
                continue
            if not source:
                self.read(path)
                continue
            stamp = digest("2.2.0", self.meta[path])
            if key in saved and saved[key][0] == stamp:
                try:
                    facts = json.loads(saved[key][1])
                    if not isinstance(facts, dict) or "partial" not in facts:
                        raise ValueError
                except ValueError:
                    pass
                else:
                    self[path] = None
                    self.facts[path] = facts
                    self.partial |= facts["partial"]
                    self.reused += 1
                    continue
            text = self.read(path)
            if path not in self:
                continue
            info = extract(path, text)
            if toolchains.TEST_FILE.search(path.lower()):
                info["frameworks"] = [k for k, regex in toolchains.FRAMEWORKS.items() if regex.search(text[:24576])]
            self.facts[path] = info
            self.partial |= info["partial"]
            self.changed += 1
            if db is not None:
                updates.append((scope, key, stamp, json.dumps(info, separators=(",", ":"))))
        if db is not None:
            try:
                with db:
                    if updates:
                        db.executemany("INSERT OR REPLACE INTO edges VALUES(?,?,?,?)", updates)
                    if complete and saved.keys() - keep:
                        db.executemany("DELETE FROM edges WHERE project=? AND file=?",
                                       [(scope, f) for f in saved.keys() - keep])
            except sqlite3.Error:
                pass

    def read(self, path):
        size = self.meta[path][0]
        if size <= min(self.left, 512000):
            text = project.sample_text(self.root, path, size)
            if text or not size:
                self.left -= size
                self[path] = text
                return text
        self.partial = True
        return ""

    def __getitem__(self, path):
        value = super().__getitem__(path)
        return self.read(path) if value is None else value
