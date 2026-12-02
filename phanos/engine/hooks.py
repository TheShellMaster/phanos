"""Hooks : commandes shell déclenchées par les événements du moteur (format et sémantique de Claude Code).

Configuration (`~/.config/phanos/config.json` uniquement : un dépôt cloné ne doit pas
pouvoir exécuter de commande à l'ouverture) :

    {"hooks": {
        "PreToolUse": [{"matcher": "bash|edit", "hooks": [{"type": "command", "command": "./verif.sh"}]}],
        "PostToolUse": [{"matcher": "edit|write", "hooks": [{"type": "command", "command": "ruff format -q ."}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "journal.sh"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "notify-send Phanos 'Tour terminé'"}]}]
    }}

Événements : PreToolUse, PostToolUse (matcher = nom d'outil), UserPromptSubmit, Stop, SubagentStop,
Notification, PreCompact (matcher `manual` | `auto`), SessionStart (matcher `startup` | `resume`),
SessionEnd. Les hooks d'un même événement s'exécutent en parallèle ; une commande en double n'est
lancée qu'une fois.

Entrée standard : un objet JSON (session_id, transcript_path, cwd, hook_event_name, puis selon
l'événement tool_name, tool_input, tool_response, prompt, stop_hook_active, trigger, source,
message, reason). Variables d'environnement : PHANOS_PROJECT_DIR et CLAUDE_PROJECT_DIR.

Résultat :
- code 0 : sortie standard lue. Un objet JSON peut contenir `continue` (false arrête le tour,
  `stopReason`), `systemMessage` (affiché à l'utilisateur), `decision: "block"` + `reason`, et
  `hookSpecificOutput` : `permissionDecision` (`allow` | `deny` | `ask`) + `permissionDecisionReason`
  pour PreToolUse, `additionalContext` pour UserPromptSubmit, SessionStart et PostToolUse. Un texte
  brut sur la sortie standard de UserPromptSubmit ou SessionStart est ajouté au contexte du modèle.
- code 2 : blocage ; la sortie d'erreur est transmise au modèle (PreToolUse, PostToolUse, Stop,
  SubagentStop) ou à l'utilisateur (UserPromptSubmit).
- autre code : erreur non bloquante, signalée à l'utilisateur seulement.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "UserPromptSubmit",
    "Stop",
    "SubagentStop",
    "Notification",
    "PreCompact",
    "SessionStart",
    "SessionEnd",
)
# Événements dont la sortie standard en texte brut devient du contexte pour le modèle.
CONTEXT_EVENTS = ("UserPromptSubmit", "SessionStart")
DEFAULT_TIMEOUT = 60.0
MAX_OUTPUT = 10_000


@dataclass
class HookOutcome:
    blocked: bool = False
    message: str = ""  # raison du blocage (pour le modèle, ou l'utilisateur selon l'événement)
    context: str = ""  # contexte ajouté pour le modèle
    decision: str | None = None  # PreToolUse : "allow" | "ask" (un "deny" est un blocage)
    stop: bool = False  # `continue: false` : arrêter le tour
    stop_reason: str = ""
    notices: list[str] = field(default_factory=list)  # messages pour l'utilisateur seulement


def _entries(config: dict[str, Any], event: str) -> list[tuple[str, list[dict[str, Any]]]]:
    raw = config.get("hooks")
    groups = raw.get(event) if isinstance(raw, dict) else None
    if not isinstance(groups, list):
        return []
    out: list[tuple[str, list[dict[str, Any]]]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        hooks = [
            h
            for h in group.get("hooks") or []
            if isinstance(h, dict) and h.get("type", "command") == "command" and isinstance(h.get("command"), str)
        ]
        if hooks:
            out.append((str(group.get("matcher") or ""), hooks))
    return out


def _matches(matcher: str, target: str) -> bool:
    if matcher in ("", "*"):
        return True
    try:
        return re.fullmatch(matcher, target, re.I) is not None
    except re.error:
        return False


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _apply(event: str, outcome: HookOutcome, command: str, code: int | None, out: str, err: str) -> None:
    """Interprète le résultat d'une commande et l'ajoute au bilan de l'événement."""
    if code == 2:
        outcome.blocked = True
        outcome.message = "\n".join(filter(None, [outcome.message, err or f"Bloqué par le hook « {command} »"]))
        return
    if code != 0:
        detail = f" : {err}" if err else ""
        outcome.notices.append(f"hook « {command} » (code {code}){detail}")
        return
    data: Any = None
    if out.startswith("{"):
        with contextlib.suppress(ValueError):
            data = json.loads(out)
    if not isinstance(data, dict):
        if out and event in CONTEXT_EVENTS:
            outcome.context = "\n".join(filter(None, [outcome.context, out]))
        return
    if data.get("continue") is False:
        outcome.stop = True
        outcome.stop_reason = outcome.stop_reason or _text(data.get("stopReason"))
    if msg := _text(data.get("systemMessage")):
        outcome.notices.append(msg)
    specific = data.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    reason = _text(data.get("reason"))
    decision = _text(data.get("decision")).lower()
    permission = _text(specific.get("permissionDecision")).lower()
    if event == "PreToolUse" and not permission:
        permission = {"approve": "allow", "block": "deny"}.get(decision, "")  # ancien format
        decision = ""
    if decision == "block" or permission == "deny":
        why = _text(specific.get("permissionDecisionReason")) or reason or f"Bloqué par le hook « {command} »"
        outcome.blocked = True
        outcome.message = "\n".join(filter(None, [outcome.message, why]))
    elif permission in ("allow", "ask"):
        # « ask » l'emporte sur « allow » si deux hooks se contredisent.
        if outcome.decision != "ask":
            outcome.decision = permission
    if ctx := _text(specific.get("additionalContext")):
        outcome.context = "\n".join(filter(None, [outcome.context, ctx]))


class HookRunner:
    def __init__(self, config: dict[str, Any], cwd: str) -> None:
        self.cwd = cwd
        self._table = {event: _entries(config, event) for event in EVENTS}

    def has(self, event: str) -> bool:
        return bool(self._table.get(event))

    def count(self) -> int:
        return sum(len(hooks) for groups in self._table.values() for _, hooks in groups)

    def describe(self) -> list[tuple[str, str, str]]:
        """Liste (événement, matcher, commande) de tous les hooks configurés."""
        return [
            (event, matcher or "*", str(hook["command"]))
            for event in EVENTS
            for matcher, hooks in self._table.get(event, [])
            for hook in hooks
        ]

    async def run(self, event: str, payload: dict[str, Any], target: str = "") -> HookOutcome:
        """Exécute en parallèle les hooks de l'événement dont le matcher couvre `target`."""
        outcome = HookOutcome()
        selected: dict[str, dict[str, Any]] = {}
        for matcher, hooks in self._table.get(event, []):
            if _matches(matcher, target):
                for hook in hooks:
                    selected.setdefault(hook["command"], hook)  # même commande : lancée une fois
        if not selected:
            return outcome
        data = json.dumps({"hook_event_name": event, "cwd": self.cwd, **payload}, default=str).encode()
        results = await asyncio.gather(*(self._exec(hook, data) for hook in selected.values()))
        for command, (code, out, err) in zip(selected, results, strict=True):
            _apply(event, outcome, command, code, out, err)
        return outcome

    async def _exec(self, hook: dict[str, Any], data: bytes) -> tuple[int | None, str, str]:
        try:
            timeout = float(hook.get("timeout", DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        env = {**os.environ, "PHANOS_PROJECT_DIR": self.cwd, "CLAUDE_PROJECT_DIR": self.cwd}
        try:
            proc = await asyncio.create_subprocess_shell(
                hook["command"],
                cwd=self.cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return 1, "", f"lancement impossible : {exc}"
        try:
            out, err = await asyncio.wait_for(proc.communicate(data), timeout=max(timeout, 0.1))
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            return 1, "", f"délai de {timeout:g} s dépassé"
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise
        decode = lambda b: b.decode("utf-8", "replace").strip()[:MAX_OUTPUT]  # noqa: E731
        return proc.returncode, decode(out), decode(err)
