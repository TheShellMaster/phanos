"""Hooks : commandes shell déclenchées par les événements du moteur (format Claude Code).

Configuration (`~/.config/phanos/config.json` uniquement : un dépôt cloné ne doit pas
pouvoir exécuter de commande à l'ouverture) :

    {"hooks": {
        "PreToolUse": [{"matcher": "bash|edit", "hooks": [{"type": "command", "command": "./verif.sh"}]}],
        "PostToolUse": [{"matcher": "edit", "hooks": [{"type": "command", "command": "ruff format -q ."}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "journal.sh"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "notify-send Phanos 'Tour terminé'"}]}]
    }}

La commande reçoit un objet JSON sur l'entrée standard (session_id, cwd, hook_event_name,
tool_name, tool_input, tool_response, prompt). Code de sortie 2 : l'action est bloquée et
la sortie d'erreur est transmise au modèle. Tout autre code est informatif.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from typing import Any

EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
DEFAULT_TIMEOUT = 60.0
MAX_OUTPUT = 4_000


@dataclass(frozen=True)
class HookOutcome:
    blocked: bool = False
    message: str = ""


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
        """Exécute les hooks de l'événement dont le matcher couvre `target` (nom d'outil)."""
        messages: list[str] = []
        data = json.dumps({"hook_event_name": event, "cwd": self.cwd, **payload}, default=str).encode()
        for matcher, hooks in self._table.get(event, []):
            if not _matches(matcher, target):
                continue
            for hook in hooks:
                code, err = await self._exec(hook, data)
                if code == 2:
                    return HookOutcome(True, err or f"Bloqué par le hook « {hook['command']} »")
                if code not in (0, None) and err:
                    messages.append(f"hook « {hook['command']} » (code {code}) : {err}")
        return HookOutcome(False, "\n".join(messages))

    async def _exec(self, hook: dict[str, Any], data: bytes) -> tuple[int | None, str]:
        try:
            timeout = float(hook.get("timeout", DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        try:
            proc = await asyncio.create_subprocess_shell(
                hook["command"],
                cwd=self.cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return 1, f"lancement impossible : {exc}"
        try:
            _, err = await asyncio.wait_for(proc.communicate(data), timeout=max(timeout, 0.1))
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            return 1, f"délai de {timeout:g} s dépassé"
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise
        return proc.returncode, err.decode("utf-8", "replace").strip()[:MAX_OUTPUT]
