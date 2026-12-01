"""Système de permissions : règles `allow` / `ask` / `deny` par outil et par motif.

Configuration (`~/.config/phanos/config.json` ou `.phanos/config.json`) :

    {"permission": {"edit": "ask", "bash": {"git status*": "allow", "rm -rf*": "deny", "*": "ask"}}}

La règle la plus spécifique (motif le plus long) l'emporte. Une réponse « always » ajoute
le motif aux autorisations de la session.
"""

from __future__ import annotations

import fnmatch
from typing import Any

Action = str  # "allow" | "ask" | "deny"

# Commandes en lecture seule autorisées d'office.
SAFE_BASH = [
    "ls*",
    "pwd",
    "cat *",
    "head *",
    "tail *",
    "wc *",
    "file *",
    "which *",
    "echo *",
    "tree*",
    "git status*",
    "git diff*",
    "git log*",
    "git show*",
    "git branch*",
    "git remote -v",
    "rg *",
    "grep *",
    "find * -name *",
    "du -sh*",
    "uname*",
    "date",
    "python --version",
    "python3 --version",
    "node --version",
    "npm --version",
    "uv --version",
]

DEFAULTS: dict[str, Any] = {
    "read": "allow",
    "grep": "allow",
    "glob": "allow",
    "list": "allow",
    "todowrite": "allow",
    "todoread": "allow",
    "task": "allow",
    "edit": "ask",
    "webfetch": "ask",
    "external_directory": "ask",
    "doom_loop": "ask",
    "bash": {**{p: "allow" for p in SAFE_BASH}, "*": "ask"},
}

# Agent « plan » : lecture seule, aucune écriture.
PLAN_OVERRIDES: dict[str, Any] = {"edit": "deny", "bash": {**{p: "allow" for p in SAFE_BASH}, "*": "ask"}}


def _as_table(rule: Any) -> dict[str, Action]:
    if isinstance(rule, str):
        return {"*": rule}
    if isinstance(rule, dict):
        return {str(k): str(v) for k, v in rule.items()}
    return {}


class PermissionPolicy:
    def __init__(self, user_rules: dict[str, Any], agent: str = "build") -> None:
        self.rules: dict[str, dict[str, Action]] = {k: _as_table(v) for k, v in DEFAULTS.items()}
        if agent == "plan":
            for k, v in PLAN_OVERRIDES.items():
                self.rules[k] = _as_table(v)
        for k, v in user_rules.items():
            table = _as_table(v)
            if k in self.rules and isinstance(v, dict):
                self.rules[k] = {**self.rules[k], **table}
            else:
                self.rules[k] = table
        self.session_allow: dict[str, set[str]] = {}

    def evaluate(self, permission: str, pattern: str) -> Action:
        if any(fnmatch.fnmatch(pattern, p) for p in self.session_allow.get(permission, set())):
            return "allow"
        table = self.rules.get(permission) or self.rules.get("*") or {"*": "ask"}
        best: tuple[int, Action] | None = None
        for pat, action in table.items():
            if fnmatch.fnmatch(pattern, pat):
                score = len(pat.replace("*", ""))
                if best is None or score > best[0]:
                    best = (score, action)
        return best[1] if best else "ask"

    def remember(self, permission: str, pattern: str) -> None:
        # « always » sur une commande : on autorise le même programme + sous-commande.
        if permission == "bash":
            head = " ".join(pattern.split()[:2])
            pattern = f"{head}*"
        else:
            pattern = "*"
        self.session_allow.setdefault(permission, set()).add(pattern)
