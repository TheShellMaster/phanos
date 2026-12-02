"""Système de permissions : règles `allow` / `ask` / `deny` par outil et par motif.

Configuration (`~/.config/phanos/config.json` ou `.phanos/config.json`) :

    {"permission": {"edit": "ask", "bash": {"git status*": "allow", "rm -rf*": "deny", "*": "ask"}}}

La règle la plus spécifique (motif le plus long) l'emporte. Une réponse « always » ajoute
le motif aux autorisations de la session.
"""

from __future__ import annotations

import fnmatch
import re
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
    "echo",
    "echo *",
    "tree*",
    "git status*",
    "git diff*",
    "git log*",
    "git show*",
    "git branch",
    "git branch -a*",
    "git branch -r*",
    "git branch -v*",
    "git branch --list*",
    "git branch --show-current",
    "git remote -v",
    "rg *",
    "grep *",
    "sort",
    "head",
    "tail",
    "wc",
    "sort *",
    "uniq",
    "uniq *",
    "cut *",
    "tr *",
    "column *",
    "nl *",
    "find * -name *",
    "du -sh*",
    "uname*",
    # Diagnostic système en lecture seule (aucune option de ces outils n'écrit).
    "df",
    "df *",
    "free",
    "free *",
    "uptime",
    "whoami",
    "id",
    "hostname",
    "ps",
    "ps *",
    "lsblk",
    "lsblk *",
    "lscpu",
    "lsusb",
    "lspci",
    "nproc",
    "ip a",
    "ip addr",
    "ip -br a",
    "ip route",
    "systemctl status *",
    "systemctl --failed",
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
    # La requête part vers un service de recherche externe : accord demandé par défaut.
    "websearch": "ask",
    "external_directory": "ask",
    "doom_loop": "ask",
    "bash": {**{p: "allow" for p in SAFE_BASH}, "*": "ask"},
}

# Agent « plan » : lecture seule, aucune écriture.
PLAN_OVERRIDES: dict[str, Any] = {"edit": "deny", "bash": {**{p: "allow" for p in SAFE_BASH}, "*": "ask"}}


def _action(value: Any) -> Action:
    # « Deny », « DENY » → deny ; valeur inconnue (faute de frappe) → ask, jamais allow.
    v = str(value).strip().lower()
    return v if v in ("allow", "ask", "deny") else "ask"


def _as_table(rule: Any) -> dict[str, Action]:
    if isinstance(rule, str):
        return {"*": _action(rule)}
    if isinstance(rule, dict):
        return {str(k): _action(v) for k, v in rule.items()}
    return {}


# `$` : `echo $CLE_API` révélerait un secret de l'environnement.
_SHELL_META = re.compile(r"[;&|`<>\n$]")
_RISKY_ARGS = re.compile(
    r"(^|\s)(-delete|-exec|-execdir|-ok|-okdir|-fprint\S*|-fls)(\s|$)"
    # rg --pre exécute un programme ; --output / tree -o écrivent un fichier.
    r"|(^|\s)(--pre|--pre-glob|--output|--ext-diff|--textconv)(=|\s|$)"
    r"|^tree\b.*\s-o(\s|$)"
    r"|^sort\b.*\s-\w*o"
    # file -C compile et écrit un fichier magic.
    r"|^file\b.*\s-\w*C"
    # sort --compress-program lance le programme indiqué.
    r"|^sort\b.*--compress-prog"
    # Options regroupées : `git branch -vD x` supprime une branche malgré le motif `git branch -v*`.
    r"|^git\s+branch\b.*(\s-\w*[dDmMcCfu]|\s--(delete|move|copy|force|set-upstream|unset-upstream|edit-desc))"
    # ps e / ps auxe : affiche l'environnement des processus, donc les clés API.
    r"|^ps\b.*\s[a-zA-Z]*e[a-zA-Z]*(\s|$)"
)


def _uniq_writes(command: str) -> bool:
    """`uniq entrée sortie` écrase le second fichier : deux opérandes ou plus = écriture possible."""
    words = command.split()
    return bool(words) and words[0] == "uniq" and sum(1 for w in words[1:] if w == "-" or not w.startswith("-")) >= 2


_OUTSIDE = re.compile(r"(^|\s)(~|/|\.\./)|(^|\s)\S*\.\.(/|\s|$)")


# Outils de diagnostic : un chemin en argument (`df -h /`) ne révèle aucun contenu de fichier.
_PATH_HARMLESS = {"df", "free", "ps", "lsblk", "uptime", "systemctl", "ip", "du"}


def _is_compound(command: str) -> bool:
    """Commande chaînée, redirigée, destructrice ou visant un chemin hors du projet."""
    if _SHELL_META.search(command) or _RISKY_ARGS.search(command) or _uniq_writes(command):
        return True
    first = command.split(maxsplit=1)[0] if command.strip() else ""
    return first not in _PATH_HARMLESS and bool(_OUTSIDE.search(command))


# Filtres de texte sans effet de bord, utilisables après un `|`.
_PIPE_FILTERS = re.compile(r"^(sort|head|tail|wc|grep|uniq|cut|tr|column|nl|awk|gawk|mawk|sed)(\s|$)")

# Programme awk qui ne fait que transformer du texte : ni commande, ni fichier, ni environnement.
_AWK_UNSAFE = re.compile(
    r"system|getline|ENVIRON|PROCINFO|@|\bclose\b|\bfflush\b|\bprintf?\b[^;}]*(>|(?<!\|)\|(?!\|))|(?<!\|)\|(?!\|)"
)
# sed : substitutions (sans drapeau w/e) et impressions/suppressions de lignes uniquement.
_SED_CMD = r"(\d+|\$|/[^/]*/)?(,(\d+|\$|/[^/]*/))?\s*(p|d|q|s/[^/]*/[^/]*/[gIip0-9]*)"
_SED_SAFE = re.compile(rf"^\s*{_SED_CMD}(\s*;\s*{_SED_CMD})*\s*;?\s*$")
_PROGRAM = re.compile(r"(?<![\w-])(awk|gawk|mawk|sed)((?:\s+-[A-Za-z](?:\s*[^\s']+)?)*)\s+'([^']*)'")


_RISKY_FILTER_FLAG = re.compile(
    r"^sort\b.*\s-\w*o|^sed\b.*\s(-\w*i|--in-place)|^(g|m)?awk\b.*\s(-\w*[fo]|--(file|pretty|profile|dump))"
)


def _neutralize_programs(command: str) -> str:
    """Remplace les programmes awk/sed inoffensifs entre apostrophes par `P` avant l'analyse."""

    def repl(m: re.Match[str]) -> str:
        tool, opts, prog = m.group(1), m.group(2), m.group(3)
        if tool == "sed":
            ok = re.fullmatch(r"(\s+-[nEr])*", opts) is not None and _SED_SAFE.match(prog) is not None
        else:
            ok = re.fullmatch(r"(\s+-F\s*[^\s']+)*", opts) is not None and not _AWK_UNSAFE.search(prog)
        return f"{tool}{opts} P" if ok else m.group(0)

    return _PROGRAM.sub(repl, command)


def _is_safe_pipeline(command: str) -> bool:
    """`ps aux | sort -k4 -nr | head` : seul `|` comme métacaractère, filtres inoffensifs ensuite."""
    if "|" not in command or "||" in command or _SHELL_META.search(command.replace("|", "")):
        return False
    parts = [p.strip() for p in command.split("|")]
    if not all(parts):
        return False
    # `sort -o` et `sed -i` écrivent un fichier ; `awk -f` exécute un programme lu sur le disque.
    # Un awk/sed dont le programme n'a pas été reconnu inoffensif garde ses guillemets : refusé.
    # Un awk/sed n'est admis que si son programme a été reconnu inoffensif (remplacé par `P`) :
    # `sed e` exécute son entrée comme commande, `sed w f` écrit un fichier, même sans guillemets.
    return all(
        _PIPE_FILTERS.match(p)
        and not _RISKY_FILTER_FLAG.search(p)
        and not _RISKY_ARGS.search(p)
        and not _uniq_writes(p)
        and not (re.match(r"(g|m)?awk\b|sed\b", p) and not _NEUTRAL_PROGRAM.match(p))
        for p in parts[1:]
    )


_NEUTRAL_PROGRAM = re.compile(r"^((g|m)?awk(\s+-F\s*[^\s']+)*|sed(\s+-[nEr])*)\s+P(\s+[^\s'\"]+)*$")


_HARMLESS_REDIRECT = re.compile(r"\s+(2>\s*/dev/null|2>&1|>\s*/dev/null)(?=\s|$)")


class PermissionPolicy:
    def __init__(self, user_rules: dict[str, Any], agent: str = "build", read_only: bool = False) -> None:
        self.rules: dict[str, dict[str, Action]] = {k: _as_table(v) for k, v in DEFAULTS.items()}
        if agent == "plan" or read_only:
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
        if permission == "bash" and " --no-pager" in pattern:
            # Option d'affichage seule : `systemctl --no-pager stop x` reste une demande.
            return self.evaluate("bash", re.sub(r"\s--no-pager(?=\s|$)", "", pattern))
        if permission == "bash" and _HARMLESS_REDIRECT.search(pattern):
            # `2>/dev/null` et `2>&1` ne lisent ni n'écrivent aucun fichier.
            return self.evaluate("bash", _HARMLESS_REDIRECT.sub("", pattern).strip())
        if permission == "bash" and ("&&" in pattern or ";" in pattern):
            chain = [c.strip() for c in re.split(r"&&|;", pattern)]
            if all(chain) and all(self.evaluate("bash", c) == "allow" for c in chain):
                return "allow"
        if permission == "bash" and "|" in pattern:
            neutral = _neutralize_programs(pattern)
            if _is_safe_pipeline(neutral):
                first, *rest = [p.strip() for p in neutral.split("|")]
                # Les filtres lisent l'entrée standard : il suffit qu'ils ne visent aucun chemin extérieur.
                if self.evaluate("bash", first) == "allow" and not any(_OUTSIDE.search(p) for p in rest):
                    return "allow"
        return self._evaluate(permission, pattern)

    def _evaluate(self, permission: str, pattern: str) -> Action:
        compound = permission == "bash" and _is_compound(pattern)
        if not compound and any(fnmatch.fnmatch(pattern, p) for p in self.session_allow.get(permission, set())):
            return "allow"
        table = self.rules.get(permission) or self.rules.get("*") or {"*": "ask"}
        best: tuple[int, str, Action] | None = None
        for pat, action in table.items():
            if fnmatch.fnmatch(pattern, pat):
                score = len(pat.replace("*", ""))
                if best is None or score > best[0]:
                    best = (score, pat, action)
        if best is None:
            return "ask"
        # Une règle « allow » sur un préfixe (`cat *`) ne couvre jamais une commande
        # chaînée, redirigée ou sortant du projet : `cat a; rm -rf /` doit être demandé.
        if compound and best[2] == "allow" and best[1] != "*":
            return "ask"
        return best[2]

    def remember(self, permission: str, pattern: str) -> None:
        # « always » sur une commande : on autorise le même programme + sous-commande.
        if permission == "bash":
            words = pattern.split()
            # Programme destructeur ou 2e mot en option (`rm -rf`, `git push --force`…) :
            # on ne mémorise que la commande exacte, jamais un préfixe généralisable.
            exact = (
                (words and words[0] in _NO_WILDCARD)
                or " ".join(words[:2]) in _NO_WILDCARD
                or (len(words) > 1 and words[1].startswith("-"))
            )
            if not exact:
                pattern = f"{' '.join(words[:2])}*"
        elif permission == "webfetch":
            # « Toujours » vaut pour ce site seulement, pas pour tout le réseau
            # (adresses locales, métadonnées cloud…).
            from urllib.parse import urlsplit

            parts = urlsplit(pattern)
            pattern = f"{parts.scheme}://{parts.netloc}/*" if parts.netloc else pattern
        elif permission != "external_directory":
            pattern = "*"
        self.session_allow.setdefault(permission, set()).add(pattern)


_NO_WILDCARD = {
    "git push",
    "git reset",
    "git clean",
    "git checkout",
    "git rebase",
    "rm",
    "rmdir",
    "sudo",
    "doas",
    "dd",
    "mkfs",
    "chmod",
    "chown",
    "mv",
    "shred",
    "truncate",
    "kill",
    "pkill",
}
