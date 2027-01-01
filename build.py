"""Validate the repository marketplace and pack one self-contained local plugin."""
import json
from pathlib import Path
import re
import runpy
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

import yaml


ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "plugins/stop-thunder-thinking"
INSTALL = runpy.run_path(str(PLUGIN / "install.py"))
FILES = (*INSTALL["FILES"], "README.md", "Install.cmd", "Install-Lite.cmd", "Install-Auto.cmd", "Uninstall.cmd")


def verify_marketplace():
    market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
    entry, = market["plugins"]
    assert entry["name"] + "@" + market["name"] == INSTALL["REPO_SELECTOR"]
    assert market["name"] != INSTALL["MARKET"]
    assert entry["source"] == {"source": "local", "path": "./" + PLUGIN.relative_to(ROOT).as_posix()}
    assert entry["policy"]["installation"] == "AVAILABLE"


def verify(read):
    manifest = json.loads(read("plugin.json"))
    legacy = json.loads(read(".codex-plugin/plugin.json"))
    base = manifest["extensions"]["com.openai"]
    assert manifest["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    assert manifest["name"] == legacy["name"] == PLUGIN.name == INSTALL["NAME"]
    assert manifest["version"] == legacy["version"] and re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["description"] == legacy["description"]
    assert legacy["skills"] == "./skills/"
    assert legacy["interface"] == base["interface"]
    interface = base["interface"]
    assert 0 < len(interface["shortDescription"]) <= 30
    assert interface["category"] == "Developer Tools"
    for key in ("logo", "composerIcon"):
        svg = ElementTree.fromstring(read(interface[key][2:]))
        assert svg.get("width") == svg.get("height") and int(svg.get("width")) >= 48
    assert base["hooks"] == legacy["hooks"] == "./hooks/hooks.json"
    events = json.loads(read("hooks/hooks.json"))["hooks"]
    assert set(events) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
    for event, groups in events.items():
        handler, = groups[0]["hooks"]
        assert handler["type"] == "command" and handler["timeout"] == 3
        assert "guard.py" in handler["commandWindows"] and "guard.py" in handler["command"]
        assert handler.get("async", False) == (event == "PostToolUse")
    skill = read("skills/fast-fix/SKILL.md").decode("utf-8").replace("\r\n", "\n")
    front, body = skill[4:].split("\n---", 1)
    meta = yaml.safe_load(front)
    assert meta["name"] == "fast-fix" and isinstance(meta["description"], str) and meta["description"].strip()
    assert body.strip() and skill.startswith("---") and len(skill.encode()) < 1024 * 1024
    for name in FILES:
        assert (PLUGIN / name).resolve().is_relative_to(PLUGIN.resolve())
        data = read(name)
        assert data and data == (PLUGIN / name).read_bytes()
        if name.endswith(".py"):
            compile(data, name, "exec")
    assert INSTALL["catalog"]()["plugins"][0]["source"]["path"] == "./runtime-command/" + PLUGIN.name


if __name__ == "__main__":
    verify_marketplace()
    verify(lambda name: (PLUGIN / name).read_bytes())
    version = json.loads((PLUGIN / "plugin.json").read_bytes())["version"]
    output = ROOT / "dist" / (PLUGIN.name + "-" + version + ".zip")
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as z:
        for name in FILES:
            z.write(PLUGIN / name, PLUGIN.name + "/" + name)
    with ZipFile(output) as z:
        assert z.testzip() is None and z.namelist() == [PLUGIN.name + "/" + name for name in FILES]
        verify(lambda name: z.read(PLUGIN.name + "/" + name))
        print("\n".join(z.namelist()))
    print(output, output.stat().st_size, "bytes")
