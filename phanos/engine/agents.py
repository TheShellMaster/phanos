"""Agents personnalisés : fichiers Markdown décrivant un agent (prompt, outils, mode).

Emplacements lus (le premier trouvé l'emporte) :
`.phanos/agents/`, `.claude/agents/`, `.opencode/agent/` dans le projet, puis
`~/.config/phanos/agents/`. En-tête YAML facultatif :

    ---
    description: Relit le code et signale les défauts
    mode: subagent            # primary | subagent | all (subagent par défaut)
    tools: read, grep, glob   # ou liste YAML, ou dict opencode `read: true`
    max_steps: 20
    temperature: 0.2
    model: groq/openai/gpt-oss-120b   # facultatif ; « inherit » ou absent : modèle de la session
    ---
    Vous êtes un relecteur exigeant…

Le corps devient les instructions de l'agent. Les agents intégrés (build, plan, general,
explore) ne peuvent pas être remplacés.
"""

from __future__ import annotations

import re
from pathlib import Path

from phanos.engine.config import config_dir
from phanos.engine.prompt import AGENTS, ALL_TOOLS, AgentSpec

PROJECT_DIRS = (".phanos/agents", ".claude/agents", ".opencode/agent", ".opencode/agents")
WRITE_TOOLS = frozenset({"write", "edit", "multiedit"})

# Noms Claude Code → noms Phanos.
_TOOL_ALIASES = {"ls": "list", "todo": "todowrite", "fetch": "webfetch", "agent": "task", "notebookedit": "edit"}


def _scalar(header: str, *keys: str) -> str | None:
    for key in keys:
        m = re.search(rf"^{key}:[ \t]*(.*)$", header, re.M)
        if m:
            return m.group(1).strip().strip("\"'")
    return None


def _tools(header: str) -> tuple[str, ...]:
    m = re.search(r"^tools:[ \t]*(.*)$", header, re.M)
    if not m:
        return ALL_TOOLS
    inline = m.group(1).strip()
    names: list[str] = []
    disabled: set[str] = set()
    mapping = False  # dict opencode : `outil: true|false`, les outils absents restent actifs
    if inline and inline not in ("|", ">"):
        # `tools: Read, Grep` ou `tools: [read, grep]`. Claude Code accepte `Bash(git status:*)` :
        # la restriction entre parenthèses relève des permissions, l'outil reste `bash`.
        inline = re.sub(r"\([^)]*\)", "", inline)
        names = [t for t in re.split(r"[,\s\[\]]+", inline) if t]
    else:
        # Bloc YAML indenté : `- read` (liste) ou `read: true` (dict opencode).
        for line in header[m.end() :].splitlines()[1:]:
            if not line.strip():
                continue
            if not line[:1].isspace():
                break
            item = line.strip()
            if item.startswith("-"):
                names.append(re.sub(r"\([^)]*\)", "", item[1:]).strip().strip("\"'"))
            elif ":" in item:
                mapping = True
                k, v = item.split(":", 1)
                key = k.strip().strip("\"'")
                if v.strip().lower() in ("true", "yes", "on", "1"):
                    names.append(key)
                else:
                    disabled.add(_TOOL_ALIASES.get(key.lower(), key.lower()))

    def canon(raw: str) -> str:
        n = raw.lower()
        return _TOOL_ALIASES.get(n, n)

    if mapping:
        if "edit" in disabled:
            disabled.add("multiedit")  # variante d'edit : désactiver edit vaut pour les deux
        return tuple(t for t in ALL_TOOLS if t not in disabled)
    picked: list[str] = []
    for raw in names:
        n = canon(raw)
        if n in ALL_TOOLS and n not in picked:
            picked.append(n)
    return tuple(picked)


def _number(value: str | None, cast: type, low: float, high: float) -> float | int | None:
    if value is None:
        return None
    try:
        n = cast(value)
    except ValueError:
        return None
    return n if low <= n <= high else None


def _parse(path: Path, name: str) -> AgentSpec | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    header, body = "", raw
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", raw, re.S)
    if m:
        header, body = m.group(1), raw[m.end() :]
    name = (_scalar(header, "name") or name).strip()
    if not re.fullmatch(r"[\w.-]+", name):
        return None
    description = _scalar(header, "description") or ""
    if not description:
        description = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")[:80]
    mode = (_scalar(header, "mode") or "subagent").lower()
    if mode not in ("primary", "subagent", "all"):
        mode = "subagent"
    if (_scalar(header, "disable") or "").lower() in ("true", "yes", "1"):
        return None  # opencode : agent désactivé
    steps = _number(_scalar(header, "max_steps", "maxSteps", "steps"), int, 1, 500)
    model = _scalar(header, "model")
    # Alias Claude Code (sonnet, opus, haiku, inherit) : sans fournisseur, on garde le modèle de la session.
    model = model if model and "/" in model else None
    temperature = _number(_scalar(header, "temperature"), float, 0.0, 2.0)
    return AgentSpec(
        name=name,
        description=description,
        mode=mode,
        tools=_tools(header),
        max_steps=int(steps) if steps is not None else 50,
        extra=body.strip()[:20_000],
        temperature=float(temperature) if temperature is not None else None,
        model=model,
    )


def load_agents(project_dir: str | Path) -> dict[str, AgentSpec]:
    """Agents intégrés puis agents personnalisés du projet et de l'utilisateur."""
    root = Path(project_dir)
    found: dict[str, AgentSpec] = dict(AGENTS)
    for d in [root / p for p in PROJECT_DIRS] + [config_dir() / "agents"]:
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*.md")):
            spec = _parse(f, f.stem)
            if spec and spec.name not in found:
                found[spec.name] = spec
    return found


def is_primary(spec: AgentSpec) -> bool:
    return spec.mode in ("primary", "all")


def is_subagent(spec: AgentSpec) -> bool:
    return spec.mode in ("subagent", "all")


def is_read_only(spec: AgentSpec) -> bool:
    return not (WRITE_TOOLS & set(spec.tools))
