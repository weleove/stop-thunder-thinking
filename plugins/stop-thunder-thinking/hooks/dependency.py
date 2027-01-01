"""Incremental, project-scoped source facts. Persist hashes, not source or symbol names."""
import json
import os
import posixpath as pp
import re
import sqlite3
import time
from collections import defaultdict

import project
import imports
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
    family = toolchains.family(path)
    if family in imports.MANIFESTS:
        return imports.extract(family, path, text)
    if path.lower().endswith((".java", ".kt")):
        pkg = package(text)
        direct, wildcard = set(), []
        items = IMPORT.findall(text)
        for item in items[:512]:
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
                    or len(wildcard) > 16 or len(items) > 512 or any(s.count(".") >= 64 for s in items))
    inc = [s.replace("\\", "/") for s in INCLUDE.findall(text)]
    return dict(headers=[[digest(pp.normpath(pp.join(pp.dirname(path), s))), digest(s)] for s in inc[:512]],
                gtest=bool(GTEST.search(text)), partial=len(inc) > 512)


def reverse_edges(facts, module):
    reverse = defaultdict(set)
    classes, suffixes, exact = defaultdict(set), defaultdict(set), {}
    for path, info in facts.items():
        if "symbol" in info:
            classes[info["symbol"]].add(path)
        elif "headers" in info:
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
    def __init__(self, root, paths, focus, db, complete, deadline=None):
        super().__init__()
        self.root, self.facts, self.partial = root, {}, not complete
        self.left, self.changed, self.reused = 8_000_000 if deadline is None else 196608, 0, 0
        self.file_limit = 512000 if deadline is None else 32768
        self.meta = dict(paths)
        self.focus = set(focus)
        families = {toolchains.family(p) for p in focus}
        manifests = {name for family in families for name in imports.MANIFESTS.get(family, ())}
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
            if deadline is not None and time.monotonic() >= deadline:
                self.partial = True
                break
            key = digest(path)
            keep.add(key)
            source = toolchains.family(path) in families
            if not source and not toolchains.build_file(path) and pp.basename(path) not in manifests:
                continue
            if not source:
                self.read(path)
                continue
            stamp = digest("3.0", self.meta[path])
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
                info["frameworks"] = toolchains.frameworks(path, text[:24576])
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
        if size <= min(self.left, self.file_limit):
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
