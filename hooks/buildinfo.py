"""Bounded reads of existing CMake and compiler metadata. Never evaluate build commands."""
import json
import os
import re
import stat
from pathlib import Path

TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")
OBJECT = re.compile(r'(?:^|[\s"/])((?:[\w.+-]+/)*CMakeFiles/([\w.+-]+)\.dir/[^"\s]+?\.(?:o|obj))(?=["\s]|$)')


def augment(docs, build_dir, targets, linked, origins, reverse, report):
    root = Path(docs.root)
    base = root / build_dir.replace("\\", "/")
    seen, sources = set(), {os.path.normcase(os.path.normpath(root / p)): p for p in docs.facts}
    left, count = 4_000_000, 200
    used = set()

    def within(path):
        try:
            relative = path.relative_to(root)
        except ValueError:
            return False
        file = root
        for part in relative.parts:
            if part in ("..", ".") or ":" in part or part.endswith((" ", ".")):
                return False
            file /= part
            meta = file.lstat()
            if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 1024:
                return False
        return True

    def read(file):
        nonlocal count, left
        if file in seen:
            return ""
        seen.add(file)
        if not count or left <= 0:
            report["partial"] = True
            return ""
        count -= 1
        try:
            if not within(file) or not file.is_file():
                return ""
            with file.open("rb") as stream:
                raw = stream.read(left + 1)
            left -= len(raw)
            if left < 0:
                report["partial"] = True
                return ""
            return raw.decode("utf-8-sig")
        except (OSError, UnicodeError, ValueError):
            return ""

    def data(file):
        raw = read(file)
        if raw:
            try:
                return json.loads(raw)
            except (ValueError, RecursionError):
                report["partial"] = True
        return {}

    def source(name, folder=root):
        if isinstance(name, str):
            return sources.get(os.path.normcase(os.path.normpath(folder / name)))

    def cmake_reply():
        reply = base / ".cmake/api/v1/reply"
        if not within(reply):
            return
        indexes = []
        for i, path in enumerate(reply.iterdir()):
            if i >= 2000:
                report["partial"] = True
                break
            if re.fullmatch(r"index-[\w.-]+\.json", path.name):
                indexes.append(path)
        if not indexes:
            return

        def load(item):
            name = item.get("jsonFile", "")
            return data(reply / name) if re.fullmatch(r"[\w+-][\w.+-]*\.json", name) else {}

        for item in data(max(indexes)).get("objects", []):
            if item.get("kind") != "codemodel":
                continue
            model = load(item)
            if os.path.normcase(os.path.normpath(model.get("paths", {}).get("source", str(root)))) != os.path.normcase(str(root)):
                report["partial"] = True
                continue
            for config in model.get("configurations", []):
                items = config.get("targets", [])
                names = {t["id"]: t["name"] for t in items if TARGET.fullmatch(t["name"])}
                for t in items:
                    if t["id"] not in names:
                        continue
                    name, obj = names[t["id"]], load(t)
                    if not obj:
                        report["partial"] = True
                        continue
                    used.add("CMake File API")
                    origins["CMake"].add(name)
                    for entry in obj.get("sources", []):
                        path = source(entry.get("path"))
                        if path:
                            targets[name].add(path)
                    for dep in obj.get("dependencies", []):
                        if dep.get("id") in names:
                            linked[names[dep["id"]]].add(name)

    def compilation_database():
        records = data(base / "compile_commands.json") or data(root / "compile_commands.json")
        if not records:
            return
        if len(records) > 3000:
            report["partial"] = True
        for entry in records[:3000]:
            folder = base / entry.get("directory", ".")
            path = source(entry.get("file"), folder)
            if not path:
                continue
            command = entry.get("command") or " ".join(entry.get("arguments", []))
            output = entry.get("output") or ""
            obj = OBJECT.search((output + " " + command).replace("\\", "/"))
            if obj and TARGET.fullmatch(obj[2]):
                origins["CMake"].add(obj[2])
                targets[obj[2]].add(path)
                used.add("compile_commands.json")
            output = output or (obj[1] if obj else "")
            flag = re.search(r'(?:^|\s)-MF\s*("[^"]+"|\S+)', command)
            if not output and not flag:
                continue
            name = flag[1].strip('"') if flag else output + ".d"
            file = Path(os.path.normpath(folder / name))
            if not file.is_relative_to(base) or file.suffix != ".d":
                continue
            raw = read(file)
            if raw:
                used.add("depfile")
                body = re.sub(r"\\\r?\n", " ", raw).split(": ", 1)[-1]
                for part in re.split(r"(?<!\\)\s+", body):
                    header = source(part.replace("\\ ", " "), folder)
                    if header and header != path:
                        reverse[header].add(path)
            if count == 0:
                report["partial"] = True
                break

    for scan in (cmake_reply, compilation_database):
        try:
            scan()
        except FileNotFoundError:
            continue
        except (AttributeError, KeyError, ValueError, TypeError, OSError):
            report["partial"] = True
    report["metadata"] = sorted(used)
