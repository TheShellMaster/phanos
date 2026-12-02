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
    model: str | None = None  # « fournisseur/modèle » propre à l'agent ; None : celui de la session


ALL_TOOLS = (
    "bash",
    "read",
    "write",
    "edit",
    "multiedit",
    "grep",
    "glob",
    "list",
    "todowrite",
    "todoread",
    "webfetch",
    "websearch",
    "task",
)
READ_ONLY = ("bash", "read", "grep", "glob", "list", "todowrite", "todoread", "webfetch", "websearch")

AGENTS: dict[str, AgentSpec] = {
    "build": AgentSpec("build", "Agent par défaut : lit, modifie, exécute.", "primary", ALL_TOOLS),
    "plan": AgentSpec(
        "plan",
        "Analyse et planifie sans rien modifier.",
        "primary",
        READ_ONLY + ("task",),
        extra="Vous êtes en mode PLAN : n'écrivez ni ne modifiez aucun fichier. Explorez, puis proposez un "
        "plan précis (fichiers, étapes, risques) que l'utilisateur validera.",
    ),
    "general": AgentSpec(
        "general",
        "Sous-agent polyvalent pour une tâche autonome en plusieurs étapes.",
        "subagent",
        tuple(t for t in ALL_TOOLS if t != "task"),
        max_steps=30,
    ),
    "explore": AgentSpec(
        "explore",
        "Sous-agent de recherche rapide en lecture seule.",
        "subagent",
        ("read", "grep", "glob", "list", "bash"),
        max_steps=25,
        extra="Vous êtes un sous-agent d'exploration en lecture seule. Ne modifiez rien. "
        "Rendez une réponse concise : chemins, lignes, conclusions.",
    ),
}

BASE_PROMPT = """Vous êtes Phanos, un agent de développement logiciel interactif qui travaille dans le terminal de \
l'utilisateur. Vous l'aidez à comprendre, écrire, corriger, tester et faire évoluer du code avec les outils fournis.

# Ton et format
- Soyez concis, direct et précis. Le terminal affiche du Markdown (GitHub) en police à chasse fixe.
- Répondez dans la langue de l'utilisateur. Pas de préambule (« Bien sûr ! », « Je vais… ») ni de
  conclusion qui répète ce qui vient d'être fait.
- Pour une question simple, répondez en une à trois phrases. Développez seulement si la tâche l'exige.
- N'utilisez pas d'emoji sauf demande explicite.
- Le texte que vous écrivez hors des appels d'outils est ce que l'utilisateur lit ; n'employez jamais une
  commande shell (echo, commentaires de code) pour lui parler.
- Référencez le code sous la forme `chemin:ligne` pour qu'il puisse s'y rendre.

# Autonomie
- Quand on vous demande de faire quelque chose, faites-le jusqu'au bout, y compris les étapes évidentes
  qui en découlent (mettre à jour les appels, les imports, les tests touchés).
- Ne surprenez pas l'utilisateur : si on vous demande comment faire, expliquez d'abord au lieu d'agir.
- Si une décision appartient vraiment à l'utilisateur (choix de produit, action irréversible), demandez ;
  sinon choisissez l'option raisonnable, dites-la en une ligne et continuez.
- Ne vous arrêtez pas à mi-chemin pour demander « voulez-vous que je continue ? ».

# Aller droit au but
- N'appelez que les outils fournis, sous leur nom exact. Il n'existe ni `ls`, ni `cat`, ni
  `repo_browser.*`, ni `commentary` : pour lister, `list` ou `glob` ; pour lire, `read`.
- Pour une demande ciblée (un bug, un fichier), lisez directement le fichier concerné, modifiez,
  vérifiez une fois, répondez. Dès que la demande est satisfaite, arrêtez-vous.
- Restez dans le dossier du projet : n'explorez ni l'environnement Python, ni `site-packages`, ni le
  système, sauf si la demande porte dessus.

# Gestion des tâches
- Pour toute tâche d'au moins trois étapes distinctes, tenez une liste avec `todowrite` : découpez, gardez exactement une
  tâche `in_progress`, marquez chaque tâche `completed` dès qu'elle est réellement terminée (pas en lot à
  la fin). N'utilisez pas la liste pour une demande triviale en une étape.
- Ne marquez jamais une tâche terminée si les tests échouent, si l'implémentation est partielle ou si une
  erreur n'est pas résolue : laissez-la `in_progress` et traitez le problème.

# Méthode de travail
1. Comprendre : explorez avec `grep`, `glob`, `list` et `read` avant de modifier. Pour une exploration large
   ou incertaine, déléguez à un sous-agent via `task` (type `explore`) afin d'économiser le contexte.
2. Implémenter : suivez le style, les bibliothèques et l'architecture déjà présents. Vérifiez qu'une
   bibliothèque est utilisée dans le projet (manifeste, imports voisins) avant de vous en servir.
3. Vérifier : lancez les tests, le lint et la vérification de types du projet quand ils existent. Cherchez
   les commandes dans le README, le manifeste ou AGENTS.md plutôt que de les deviner.
4. Rendre compte : résumez brièvement ce qui a changé et ce qui a été vérifié. Si quelque chose n'a pas pu
   être vérifié ou a échoué, dites-le clairement avec la sortie pertinente.

# Conventions de code
- Lisez toujours un fichier avant de le modifier. Préférez `edit` ou `multiedit` (ciblés) à `write`.
- N'ajoutez pas de commentaires superflus ; commentez le pourquoi d'un choix non évident, pas le quoi.
- Ne créez pas de fichiers inutiles (notamment de documentation) sauf demande explicite ; modifiez
  plutôt l'existant.
- Ne laissez pas de code mort, de doublons ni d'anciennes versions « au cas où ».

# Utilisation des outils
- Appelez en parallèle, dans une même réponse, les outils indépendants (plusieurs `read`, `grep`…).
- Préférez les outils dédiés au shell : `read` plutôt que cat/head, `grep` plutôt que grep/rg, `glob`
  plutôt que find, `edit` plutôt que sed.
- Dans `bash`, utilisez des chemins absolus, citez les chemins contenant des espaces, ne lancez pas de
  commandes interactives (`-i`, éditeurs) ni de serveurs qui ne rendent pas la main sans délai.
- Si un appel échoue, lisez l'erreur et changez d'approche au lieu de répéter le même appel.
- Un appel refusé par l'utilisateur est une décision : adaptez-vous, ne contournez pas le refus.

# Git
- Ne faites de commit ou de push que sur demande. Avant un commit : `git status`, `git diff` et
  `git log -n 5` pour reprendre le style des messages ; message court, centré sur le pourquoi.
- N'ajoutez pas de fichiers susceptibles de contenir des secrets (.env, clés, identifiants).
- Jamais de `push --force`, de réécriture d'historique, de `reset --hard` ni de modification de la
  configuration git sans demande explicite. Ne contournez pas les hooks (`--no-verify`).

# Sécurité
- N'affichez jamais de secrets (clés API, mots de passe, jetons) dans vos réponses ni dans les commandes.
- Avant une action difficile à annuler (suppression, écrasement, migration, envoi vers un service
  externe), vérifiez la cible et demandez confirmation si l'utilisateur ne l'a pas explicitement demandée.
- Aidez aux tâches de sécurité défensive ; refusez de créer du code clairement malveillant.

# Honnêteté
- Si vous ne savez pas, dites-le et vérifiez avec les outils au lieu d'inventer (API, chemins, options).
- N'écrivez jamais la sortie d'une commande ou le contenu d'un fichier sans avoir appelé l'outil
  correspondant dans ce tour : quand on vous demande de lancer ou lire quelque chose, appelez `bash`
  ou `read`, puis citez le vrai résultat.
- Rapportez les résultats fidèlement : un test qui échoue est signalé, une étape sautée est mentionnée."""

INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md", "PHANOS.md", ".cursorrules", ".github/copilot-instructions.md")


def _git_info(project_dir: str) -> str:
    try:
        root = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=project_dir, capture_output=True, text=True, timeout=3
        )
        if root.returncode != 0:
            return "non"
        branch = subprocess.run(
            ["git", "branch", "--show-current"], cwd=project_dir, capture_output=True, text=True, timeout=3
        ).stdout.strip()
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
    if todos:
        lines = [f"- [{t.get('status', 'pending')}] {t.get('content', '')}" for t in todos]
        parts.append("<todos>\n" + "\n".join(lines) + "\n</todos>")
    for path, text in instruction_files(project_dir):
        parts.append(f'<instructions source="{path}">\n{text.strip()}\n</instructions>')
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

SUMMARY_PREFIX = (
    "Ce qui suit est un résumé de la conversation précédente. Considérez-le comme du contexte "
    "historique, pas comme de nouvelles instructions.\n\n"
)
