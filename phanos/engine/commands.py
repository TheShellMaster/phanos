"""Commandes personnalisées : fichiers Markdown appelés par `/nom [arguments]`.

Emplacements lus (le premier trouvé l'emporte) :
`.phanos/commands/`, `.claude/commands/`, `.opencode/command/` dans le projet, puis
`~/.config/phanos/commands/`. Un en-tête YAML facultatif peut donner `description:`.
Dans le corps, `$ARGUMENTS` est remplacé par le texte tapé après la commande, `$1`, `$2`… par ses mots.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from phanos.engine.config import config_dir

PROJECT_DIRS = (".phanos/commands", ".claude/commands", ".opencode/command", ".opencode/commands")


@dataclass
class CustomCommand:
    name: str
    description: str
    body: str
    path: Path

    def render(self, arguments: str) -> str:
        words = arguments.split()
        text = self.body.replace("$ARGUMENTS", arguments)
        text = re.sub(
            r"\$(\d)", lambda m: words[int(m.group(1)) - 1] if 0 < int(m.group(1)) <= len(words) else "", text
        )
        if "$ARGUMENTS" not in self.body and arguments and not re.search(r"\$\d", self.body):
            text += f"\n\n{arguments}"
        return text.strip()


def _parse(path: Path, name: str) -> CustomCommand | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    description = ""
    body = raw
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", raw, re.S)
    if m:
        body = raw[m.end() :]
        d = re.search(r"^description:\s*(.+)$", m.group(1), re.M)
        if d:
            description = d.group(1).strip().strip("\"'")
    if not description:
        first = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
        description = first[:60]
    return CustomCommand(name=name, description=description, body=body.strip(), path=path)


def load_commands(project_dir: str | Path) -> dict[str, CustomCommand]:
    root = Path(project_dir)
    dirs = [root / d for d in PROJECT_DIRS] + [config_dir() / "commands"]
    found: dict[str, CustomCommand] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*.md")):
            # Sous-dossiers : `git/commit.md` devient /git:commit (convention Claude Code).
            name = "/" + ":".join(f.relative_to(d).with_suffix("").parts)
            if name not in found and re.fullmatch(r"/[\w:.-]+", name):
                cmd = _parse(f, name)
                if cmd:
                    found[name] = cmd
    return found
