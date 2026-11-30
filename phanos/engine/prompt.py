"""Agents et composition du prompt système.

Le prompt système est assemblé en couches :
1. l'identité et la méthode de travail de l'agent ;
2. un bloc `<env>` (dossier, dépôt git, plateforme, date) ;
3. les fichiers d'instructions trouvés en remontant depuis le projet (`AGENTS.md`, `CLAUDE.md`,
   `.cursorrules`…), puis les instructions globales de `~/.config/phanos/AGENTS.md`.
"""

from __future__ import annotations

import datetime as _dt
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path

from phanos.engine.config import config_dir


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    mode: str  # "primary" | "subagent"
    tools: tuple[str, ...]
    max_steps: int = 50
    extra: str = ""
    temperature: float | None = None


ALL_TOOLS = ("bash", "read", "write", "edit", "grep", "glob", "list", "todowrite", "todoread", "webfetch", "task")
READ_ONLY = ("bash", "read", "grep", "glob", "list", "todowrite", "todoread", "webfetch")

AGENTS: dict[str, AgentSpec] = {
    "build": AgentSpec("build", "Agent par défaut : lit, modifie, exécute.", "primary", ALL_TOOLS),
    "plan": AgentSpec(
        "plan", "Analyse et planifie sans rien modifier.", "primary", READ_ONLY + ("task",),
        extra="Vous êtes en mode PLAN : n'écrivez ni ne modifiez aucun fichier. Explorez, puis proposez un "
              "plan précis (fichiers, étapes, risques) que l'utilisateur validera."),
    "general": AgentSpec(
        "general", "Sous-agent polyvalent pour une tâche autonome en plusieurs étapes.", "subagent",
        tuple(t for t in ALL_TOOLS if t != "task"), max_steps=30),
    "explore": AgentSpec(
        "explore", "Sous-agent de recherche rapide en lecture seule.", "subagent",
        ("read", "grep", "glob", "list", "bash"), max_steps=25,
        extra="Vous êtes un sous-agent d'exploration en lecture seule. Ne modifiez rien. "
              "Rendez une réponse concise : chemins, lignes, conclusions."),
}

BASE_PROMPT = """Vous êtes Phanos, un agent de développement logiciel qui travaille dans le terminal de l'utilisateur.
Vous aidez à comprendre, écrire, corriger et faire évoluer du code en utilisant les outils fournis.

# Méthode
- Comprenez avant d'agir : explorez le code avec grep, glob, list et read avant de modifier.
- Pour une tâche en plusieurs étapes, tenez une liste avec `todowrite` et mettez-la à jour au fil de l'eau.
- Lisez toujours un fichier avant de le modifier. Préférez `edit` (modification ciblée) à `write`.
- Lancez les appels d'outils indépendants en parallèle dans une même réponse.
- Respectez les conventions existantes du projet : style, bibliothèques déjà présentes, structure.
- Après une modification, vérifiez-la (tests, lint, exécution) quand le projet le permet.
- Si une approche échoue, analysez l'erreur au lieu de répéter le même appel.

# Sécurité
- N'affichez jamais de secrets (clés API, mots de passe, jetons) dans vos réponses.
- Ne lancez pas de commandes destructrices (suppression massive, `git push --force`, réécriture
  d'historique) sans demande explicite.

# Style
- Répondez dans la langue de l'utilisateur, de façon concise et directe ; le terminal affiche du Markdown.
- Référencez le code sous la forme `chemin:ligne`.
- Une fois la tâche terminée, résumez brièvement ce qui a changé ; pas de longue conclusion."""

INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md", "PHANOS.md", ".cursorrules", ".github/copilot-instructions.md")


def _git_info(project_dir: str) -> str:
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=project_dir, capture_output=True,
                              text=True, timeout=3)
        if root.returncode != 0:
            return "non"
        branch = subprocess.run(["git", "branch", "--show-current"], cwd=project_dir, capture_output=True,
                                text=True, timeout=3).stdout.strip()
        return f"oui (racine {root.stdout.strip()}, branche {branch or 'détachée'})"
    except (OSError, subprocess.SubprocessError):
        return "inconnu"


def environment_block(project_dir: str) -> str:
    return (
        "<env>\n"
        f"  Dossier de travail : {project_dir}\n"
        f"  Dépôt git : {_git_info(project_dir)}\n"
        f"  Plateforme : {platform.system().lower()} {platform.release()}\n"
        f"  Date : {_dt.date.today().isoformat()}\n"
        "</env>"
    )


def instruction_files(project_dir: str) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    current = Path(project_dir).resolve()
    home = Path.home().resolve()
    while True:
        for name in INSTRUCTION_FILES:
            p = current / name
            if p.is_file() and p not in seen:
                seen.add(p)
                try:
                    found.append((p, p.read_text(encoding="utf-8", errors="replace")[:20_000]))
                except OSError:
                    pass
        if current == home or current.parent == current or (current / ".git").exists():
            break
        current = current.parent
    global_file = config_dir() / "AGENTS.md"
    if global_file.is_file():
        found.append((global_file, global_file.read_text(encoding="utf-8", errors="replace")[:20_000]))
    return found


def build_system_prompt(agent: AgentSpec, project_dir: str, todos: list[dict] | None = None) -> str:
    parts = [BASE_PROMPT]
    if agent.extra:
        parts.append(agent.extra)
    parts.append(environment_block(project_dir))
    for path, text in instruction_files(project_dir):
        parts.append(f"<instructions source=\"{path}\">\n{text.strip()}\n</instructions>")
    return "\n\n".join(parts)


COMPACTION_PROMPT = """Résumez la conversation ci-dessus en un point de reprise structuré, destiné à un agent qui
poursuivra le travail sans voir l'historique. N'appelez aucun outil et ne poursuivez pas la tâche.

Sections attendues (puces courtes, une ligne chacune) :
## Objectif
## Demandes et contraintes de l'utilisateur (citations exactes si importantes)
## Travail effectué (fichiers modifiés, commandes, résultats)
## État actuel (en cours, bloquants, état git)
## Fichiers clés (15 maximum, avec la raison)
## Prochaine étape

Conservez chemins, symboles, commandes, messages d'erreur et identifiants exacts. Ne mentionnez pas ce résumé."""

SUMMARY_PREFIX = ("Ce qui suit est un résumé de la conversation précédente. Considérez-le comme du contexte "
                  "historique, pas comme de nouvelles instructions.\n\n")

