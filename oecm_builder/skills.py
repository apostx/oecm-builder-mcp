from pathlib import Path
from hashlib import sha256
from urllib.parse import quote
import re
import yaml


class Skills:
    """Immutable snapshots of operator-approved local Markdown skills. No scripts executed."""

    def __init__(self, guard_dir=None):
        self.entries = {}
        self.files = {}
        self.add(Path(__file__).parent / "SKILL.md", single=True)
        if guard_dir:
            self.add(Path(guard_dir).expanduser().resolve() / "SKILL.md")
        else:
            self.add(Path(__file__).parent / "vendor/explanation-planning/SKILL.md")

    def add(self, entry, single=False):
        if entry.is_symlink() or not entry.is_file():
            raise ValueError("Configured skill must have a regular SKILL.md")
        root = entry.parent.resolve()
        raw = entry.read_bytes()
        text = raw.decode("utf-8")
        match = re.match(r"\A---\s*\n(.*?)\n---\s*\n", text, re.S)
        if not match:
            raise ValueError("Skill requires YAML frontmatter")
        fm = yaml.safe_load(match.group(1))
        name = fm["name"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
            or len(name) > 64
            or not isinstance(fm.get("description"), str)
        ):
            raise ValueError("Invalid skill metadata")
        base = "skill://oecm-builder/" + name + "/"
        uri = base + "SKILL.md"
        if uri in self.entries:
            raise ValueError("Duplicate skill name")
        paths = [entry] if single else sorted(root.rglob("*"))
        manifest = []
        for p in paths:
            if p.is_symlink():
                raise ValueError("Symlinks not allowed in configured skill")
            if any(
                part in (".DS_Store", "Thumbs.db", "Desktop.ini")
                for part in p.relative_to(root).parts
            ):
                continue
            if not p.is_file():
                continue
            if not p.resolve().is_relative_to(root):
                raise ValueError("Invalid skill path")
            if p.suffix.lower() not in (".md", ".txt"):
                raise ValueError(
                    "Only text skill files supported; review skill directory"
                )
            data = p.read_bytes()
            if len(data) > 1_000_000:
                raise ValueError("Skill file too large")
            u = base + quote(p.relative_to(root).as_posix(), safe="/")
            self.files[u] = {
                "uri": u,
                "mimeType": "text/markdown" if p.suffix == ".md" else "text/plain",
                "text": data.decode("utf-8"),
            }
            manifest.append(
                {
                    "uri": u,
                    "digest": "sha256:" + sha256(data).hexdigest(),
                    "size": len(data),
                }
            )
        self.entries[uri] = {"uri": uri, "frontmatter": fm, "resources": manifest}

    def list_resources(self):
        return [
            {
                "uri": u,
                "name": self.entries[u]["frontmatter"]["name"]
                if u in self.entries
                else u.rsplit("/", 1)[1],
                "mimeType": f["mimeType"],
                **(
                    {"description": self.entries[u]["frontmatter"]["description"]}
                    if u in self.entries
                    else {}
                ),
            }
            for u, f in self.files.items()
        ]
