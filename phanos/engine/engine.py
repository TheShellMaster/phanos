"""Moteur agentique Phanos : sessions, boucle d'outils, permissions, sous-agents, compaction.

Boucle d'une requête utilisateur :

    tant que étape < max_steps :
        compacter le contexte si nécessaire
        appeler le modèle en streaming (texte, raisonnement, appels d'outils)
        s'il n'y a pas d'appel d'outil → fin
        exécuter les outils (en parallèle), renvoyer les résultats au modèle

Chaque changement d'état est publié sur un bus d'événements (`stream_events`) au format
`{"payload": {"type": ..., "properties": {...}}}`, consommé par la TUI.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import json
import os
import re
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from phanos import __version__
from phanos.engine.agents import is_primary, is_read_only, is_subagent, load_agents
from phanos.engine.config import Config, _read_json, config_dir, data_dir
from phanos.engine.hooks import HookOutcome, HookRunner
from phanos.engine.llm import LLMError, ProviderRegistry, usage_cost
from phanos.engine.lsp import LspManager
from phanos.engine.mcp import McpError, McpManager
from phanos.engine.permission import PermissionPolicy
from phanos.engine.prompt import (
    AGENTS,
    COMPACTION_PROMPT,
    SUMMARY_PREFIX,
    AgentSpec,
    build_system_prompt,
)
from phanos.engine.snapshot import Snapshots, prune_orphans
from phanos.engine.tools import (
    TOOLS,
    PermissionDenied,
    ToolContext,
    ToolError,
    ToolResult,
    adapt_arguments,
    resolve_tool_name,
)


def _mcp_allowed(agent: AgentSpec) -> bool:
    """Outils MCP : build, general et agents personnalisés capables d'écrire ; jamais plan ni explore."""
    if agent.name in AGENTS:
        return agent.name in ("build", "general")
    return not is_read_only(agent)


# Outils virtuels donnant accès aux ressources des serveurs MCP connectés.
MCP_RESOURCE_TOOLS: dict[str, dict[str, Any]] = {
    "list_mcp_resources": {
        "type": "function",
        "function": {
            "name": "list_mcp_resources",
            "description": "Liste les ressources (documents, données) exposées par les serveurs MCP connectés.",
            "parameters": {
                "type": "object",
                "properties": {"server": {"type": "string", "description": "Limiter à ce serveur (facultatif)"}},
            },
        },
    },
    "read_mcp_resource": {
        "type": "function",
        "function": {
            "name": "read_mcp_resource",
            "description": "Lit une ressource d'un serveur MCP, désignée par son serveur et son URI.",
            "parameters": {
                "type": "object",
                "properties": {"server": {"type": "string"}, "uri": {"type": "string"}},
                "required": ["server", "uri"],
            },
        },
    },
}

# Images jointes par l'utilisateur (`@capture.png`) : marqueur dans le texte, contenu lu au moment
# de l'envoi au modèle (les sessions restent légères et lisibles).
IMAGE_MARKER = re.compile(r'<image chemin="([^"]+)"\s*/>')
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 8  # images les plus récentes renvoyées au modèle


def visible_user_text(content: str) -> str:
    """Ce que l'utilisateur a tapé, sans pièces jointes, images ni contexte ajouté par un hook."""
    return re.split(r"\n\n<(?:fichier|dossier|image) chemin=|\n\n<contexte-hook>", content, maxsplit=1)[0]


# Message renvoyé au modèle par un hook (Stop, SubagentStop) : ce n'est pas un tour de l'utilisateur.
HOOK_FEEDBACK_PREFIX = "[Retour de hook] "
MAX_HOOK_CONTINUATIONS = 8

DOOM_LOOP_THRESHOLD = 3
MAX_CONSECUTIVE_ERRORS = 6  # appels d'outils en échec d'affilée avant d'arrêter le tour
REPEATED_FAILURE = (
    "Erreur : appel identique à un appel qui vient d'échouer, non exécuté. Changez d'outil ou "
    "d'arguments, ou répondez avec ce que vous savez."
)
COMPACT_RATIO = 0.75
PRUNE_KEEP_RECENT = 6


@dataclasses.dataclass
class _Failures:
    """Échecs d'outils d'une boucle : on coupe les répétitions au lieu de les rejouer."""

    seen: set[str] = dataclasses.field(default_factory=set)  # depuis le dernier succès
    streak: int = 0

    def record(self, signature: str, ok: bool) -> None:
        if ok:
            # Un succès change la situation (fichier lu…) : le même appel peut maintenant aboutir.
            self.seen.clear()
            self.streak = 0
        else:
            self.seen.add(signature)
            self.streak += 1


def _id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000):x}{uuid.uuid4().hex[:8]}"


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    return len(json.dumps(messages, ensure_ascii=False)) // 4


class Session:
    def __init__(self, sid: str, directory: str, title: str = "") -> None:
        self.id = sid
        self.directory = directory
        self.title = title or "Nouvelle session"
        self.created = time.time()
        self.updated = self.created
        self.messages: list[dict[str, Any]] = []
        self.todos: list[dict[str, Any]] = []
        self.read_files: set[str] = set()
        self.agent = "build"
        self.snapshots: list[str | None] = []  # un instantané par demande de l'utilisateur
        self.usage: dict[str, float] = {"input": 0, "output": 0, "cost": 0.0, "context": 0}
        self.modified: list[str] = []  # fichiers modifiés par l'agent dans cette session

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "directory": self.directory,
            "title": self.title,
            "created": self.created,
            "updated": self.updated,
            "messages": self.messages,
            "todos": self.todos,
            "agent": self.agent,
            "snapshots": self.snapshots,
            "usage": self.usage,
            "modified": self.modified,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Session:
        s = cls(data["id"], data.get("directory", ""), data.get("title", ""))
        s.created = float(data.get("created", time.time()))
        s.updated = float(data.get("updated", s.created))
        msgs = data.get("messages") or []
        if not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
            raise ValueError("messages de session invalides")
        s.messages = msgs
        s.todos = list(data.get("todos") or [])
        s.agent = str(data.get("agent") or "build")
        s.snapshots = list(data.get("snapshots") or [])
        s.usage.update(data.get("usage") or {})
        s.modified = list(data.get("modified") or [])
        return s

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "directory": self.directory,
            "time": {"created": self.created, "updated": self.updated},
        }


class SessionStore:
    def __init__(self) -> None:
        self.root = data_dir() / "sessions"

    def path(self, sid: str) -> Path:
        # Identifiant venant de l'utilisateur (`-s`, API) : jamais de `../` ni de `/`.
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid):
            raise ValueError(f"Identifiant de session invalide : {sid!r}")
        return self.root / f"{sid}.json"

    def save(self, s: Session) -> None:
        s.updated = time.time()
        self.root.mkdir(parents=True, exist_ok=True)
        # Les sessions contiennent conversations et extraits de fichiers : privées.
        for d in (self.root.parent, self.root):
            with contextlib.suppress(OSError):
                os.chmod(d, 0o700)
        tmp = self.path(s.id).with_suffix(".json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(s.to_json(), ensure_ascii=False))
        tmp.replace(self.path(s.id))

    def load(self, sid: str) -> Session | None:
        try:
            return Session.from_json(json.loads(self.path(sid).read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def list(self, directory: str | None = None) -> list[Session]:
        out = []
        for p in self.root.glob("*.json"):
            try:
                s = Session.from_json(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if not s.messages:
                if time.time() - s.updated > 60:
                    p.unlink(missing_ok=True)  # session vide abandonnée
                continue
            if directory is None or s.directory == directory:
                out.append(s)
        out.sort(key=lambda s: s.updated, reverse=True)
        return out


class PhanosEngine:
    """Moteur embarqué. Interface compatible avec l'ancien pont HTTP pour la TUI."""

    def __init__(self, project_dir: str | None = None, **_: Any) -> None:
        self.project_dir = str(Path(project_dir or Path.cwd()).resolve())
        self.config = Config(self.project_dir)
        self.registry = ProviderRegistry(self.config)
        self.lsp = LspManager(self.project_dir, enabled=self.config.get("lsp", True) is not False)
        # Seule la configuration utilisateur peut lancer des serveurs MCP ; ceux du projet attendent /mcp approve.
        self.mcp = McpManager(_read_json(config_dir() / "config.json"), str(self.project_dir))
        # Les hooks exécutent des commandes shell : configuration utilisateur uniquement.
        self.hooks = HookRunner(_read_json(config_dir() / "config.json"), str(self.project_dir))
        self.store = SessionStore()
        self.snap = Snapshots(self.project_dir)
        with contextlib.suppress(OSError):
            prune_orphans()
        self.sessions: dict[str, Session] = {}
        self._subscribers: list[asyncio.Queue[dict[str, Any]]] = []
        self._running: dict[str, asyncio.Task[None]] = {}
        self._aborts: dict[str, asyncio.Event] = {}
        self._pending_perms: dict[str, tuple[asyncio.Future[str], str, str, PermissionPolicy]] = {}
        self._policies: dict[str, PermissionPolicy] = {}
        self._hook_started: set[str] = set()  # sessions ayant déclenché SessionStart
        self._hook_stops: dict[str, str] = {}  # `continue: false` demandé par un hook, par session
        self._background: set[asyncio.Task[Any]] = set()
        self.max_steps_override: int | None = None  # `phanos -p --max-turns N`

    # ------------------------------------------------------------------ bus
    def publish(self, etype: str, props: dict[str, Any]) -> None:
        event = {"payload": {"type": etype, "properties": props}}
        for q in list(self._subscribers):
            q.put_nowait(event)

    async def stream_events(self) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers.append(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subscribers.remove(q)

    # ------------------------------------------------------------------ cycle de vie
    async def ensure_server(self) -> dict[str, Any]:
        await self.registry.refresh()
        return {"healthy": True, "version": __version__}

    async def close(self) -> None:
        for task in self._running.values():
            task.cancel()
        if self.hooks.has("SessionEnd"):
            for sid in list(self._hook_started):
                with contextlib.suppress(Exception):
                    await self._hook("SessionEnd", sid, {"reason": "exit"})
        for s in self.sessions.values():
            self.store.save(s)
        await self.mcp.close()
        await self.lsp.close()

    # ------------------------------------------------------------------ providers
    async def get_config_providers(self) -> dict[str, Any]:
        specs = self.registry.specs()
        providers = []
        for pid, models in self.registry.models.items():
            spec = specs.get(pid)
            providers.append(
                {
                    "id": pid,
                    "name": spec.name if spec else pid,
                    "models": {
                        m.id: {
                            "name": m.name,
                            "cost": {"input": 0 if m.free else 1},
                            "tool_call": m.tools,
                            "reasoning": m.reasoning,
                            "limit": {"context": m.context},
                        }
                        for m in models
                    },
                }
            )
        return {"providers": providers, "default": {}}

    async def get_all_providers(self) -> dict[str, Any]:
        connected = {s.id for s in self.registry.connected()}
        return {
            "all": [
                {"id": s.id, "name": s.name, "env": s.env, "api": s.base_url} for s in self.registry.specs().values()
            ],
            "connected": sorted(connected),
        }

    async def set_provider_api_key(self, provider_id: str, api_key: str) -> bool:
        self.config.set_api_key(provider_id, api_key)
        await self.registry.refresh(force=True)
        return True

    async def add_custom_openai_provider(
        self, provider_id: str, display_name: str, base_url: str, api_key: str, model_ids: list[str]
    ) -> bool:
        if api_key:
            self.config.set_api_key(provider_id, api_key)
        self.config.save_custom_provider(
            provider_id,
            {
                "name": display_name or provider_id,
                "options": {"baseURL": base_url},
                "models": {m: {"name": m} for m in model_ids if m.strip()},
            },
        )
        await self.registry.refresh(force=True)
        return True

    async def get_mcp_status(self) -> dict[str, Any]:
        await self.mcp.ensure_started()
        return self.mcp.status()

    def last_model(self) -> str:
        try:
            state = json.loads((data_dir() / "state.json").read_text())
            return str(state.get("model") or "") or str(self.config.get("model") or "")
        except (OSError, ValueError, AttributeError):
            return str(self.config.get("model") or "")

    def remember_model(self, full_id: str) -> None:
        path = data_dir() / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": full_id}), encoding="utf-8")

    # ------------------------------------------------------------------ sessions
    def _session(self, sid: str) -> Session:
        if sid not in self.sessions:
            loaded = self.store.load(sid)
            if loaded is None:
                loaded = Session(sid, self.project_dir)
            self.sessions[sid] = loaded
        return self.sessions[sid]

    async def list_sessions(self) -> list[dict[str, Any]]:
        return [s.info() for s in self.store.list(self.project_dir)]

    async def create_session(self, title: str | None = None) -> dict[str, Any]:
        s = Session(_id("ses"), self.project_dir, title or "")
        self.sessions[s.id] = s
        return s.info()

    async def get_messages(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self._session(session_id).messages[-limit:]

    # ------------------------------------------------------------------ gestion des sessions
    def is_running(self, session_id: str) -> bool:
        task = self._running.get(session_id)
        return bool(task and not task.done())

    def _user_positions(self, s: Session) -> list[int]:
        return [
            i
            for i, m in enumerate(s.messages)
            if m.get("role") == "user"
            and not str(m.get("content") or "").startswith((SUMMARY_PREFIX, HOOK_FEEDBACK_PREFIX))
        ]

    def session_info(self, session_id: str) -> dict[str, Any]:
        s = self._session(session_id)
        return {
            **s.info(),
            "messages": len(s.messages),
            "turns": len(self._user_positions(s)),
            "usage": dict(s.usage),
            "modified": list(s.modified),
            "todos": list(s.todos),
            "agent": s.agent,
        }

    def history(self, session_id: str) -> list[dict[str, Any]]:
        """Messages bruts de la session (pour réafficher une session reprise)."""
        return list(self._session(session_id).messages)

    def truncate_at_turn(
        self, session_id: str, turn: int, restore_files: bool = True
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Supprime le tour `turn` (0 = première demande) et tout ce qui suit, et restaure les fichiers
        dans l'état d'avant cette demande. Renvoie (messages retirés, infos de rétablissement)."""
        if self.is_running(session_id):
            raise RuntimeError("Interrompez la génération en cours d'abord (esc).")
        s = self._session(session_id)
        pos = self._user_positions(s)
        if not 0 <= turn < len(pos):
            raise IndexError("Message introuvable.")
        redo: dict[str, Any] = {"snapshots": s.snapshots[turn:], "tree": None, "files": []}
        tree = s.snapshots[turn] if turn < len(s.snapshots) else None
        if restore_files and tree:
            redo["tree"] = self.snap.take()
            redo["files"] = self.snap.restore(tree)
            redo["unrestored"] = list(self.snap.unrestored)
        removed = s.messages[pos[turn] :]
        del s.messages[pos[turn] :]
        del s.snapshots[turn:]
        self.store.save(s)
        return removed, redo

    def restore_messages(
        self, session_id: str, messages: list[dict[str, Any]], redo: dict[str, Any] | None = None
    ) -> list[str]:
        """Rétablit des messages retirés par undo (et leurs fichiers). Renvoie les fichiers rétablis."""
        s = self._session(session_id)
        files: list[str] = []
        if redo:
            if redo.get("tree"):
                files = self.snap.restore(redo["tree"])
            s.snapshots.extend(redo.get("snapshots") or [])
        s.messages.extend(messages)
        self.store.save(s)
        return files

    def fork_session(self, session_id: str, turn: int | None = None) -> dict[str, Any]:
        """Nouvelle session contenant l'historique jusqu'au tour `turn` exclu (tout si None)."""
        src = self._session(session_id)
        pos = self._user_positions(src)
        cut = len(src.messages) if turn is None or turn >= len(pos) else pos[turn]
        new = Session(_id("ses"), src.directory, f"{src.title} (bifurcation)")
        new.messages = json.loads(json.dumps(src.messages[:cut]))
        new.agent = src.agent
        new.snapshots = list(src.snapshots[: len([p for p in pos if p < cut])])
        self.sessions[new.id] = new
        self.store.save(new)
        return new.info()

    def rename_session(self, session_id: str, title: str) -> None:
        s = self._session(session_id)
        s.title = title.strip() or s.title
        self.store.save(s)

    def delete_session(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)
        self.store.path(session_id).unlink(missing_ok=True)

    async def compact_now(self, session_id: str, provider_id: str, model_id: str) -> bool:
        if self.is_running(session_id):
            raise RuntimeError("Interrompez la génération en cours d'abord (esc).")
        s = self._session(session_id)
        before = len(s.messages)
        last_user = max((i for i, m in enumerate(s.messages) if m.get("role") == "user"), default=0)
        head = s.messages[:last_user] or s.messages[:]
        if len(head) < 2:
            return False
        if self.hooks.has("PreCompact"):
            await self._hook("PreCompact", session_id, {"trigger": "manual", "custom_instructions": ""}, "manual")
        summary = ""
        async for kind, value in self.registry.stream_chat(
            provider_id,
            model_id,
            [
                {"role": "system", "content": "Vous résumez une session de développement."},
                *head,
                {"role": "user", "content": COMPACTION_PROMPT},
            ],
        ):
            if kind == "text":
                summary += value
        if not summary.strip():
            return False
        tail = s.messages[len(head) :]
        s.messages[:] = [
            {"role": "user", "content": SUMMARY_PREFIX + summary.strip()},
            {"role": "assistant", "content": "Compris, je reprends à partir de ce point."},
            *tail,
        ]
        s.snapshots = s.snapshots[-sum(1 for m in tail if m.get("role") == "user") :] if tail else []
        self.store.save(s)
        return len(s.messages) < before

    def export_session(self, session_id: str, fmt: str = "md") -> str:
        s = self._session(session_id)
        if fmt == "json":
            return json.dumps(s.to_json(), ensure_ascii=False, indent=2)
        date = time.strftime("%d/%m/%Y %H:%M", time.localtime(s.created))
        out = [
            f"# {s.title}",
            "",
            f"- Session : `{s.id}`",
            f"- Dossier : `{s.directory}`",
            f"- Créée le : {date}",
            f"- Agent : {s.agent}",
            "",
        ]
        speaker = None
        for m in s.messages:
            role, content = m.get("role"), str(m.get("content") or "")
            if role == "user":
                speaker = "user"
                if content.startswith(SUMMARY_PREFIX):
                    out += ["## Résumé (compaction)", "", content[len(SUMMARY_PREFIX) :].strip(), ""]
                elif content.startswith(HOOK_FEEDBACK_PREFIX):
                    out += ["## Hook", "", content[len(HOOK_FEEDBACK_PREFIX) :].strip(), ""]
                else:
                    out += ["## Vous", "", content, ""]
            elif role == "assistant":
                if speaker != "assistant" and (content.strip() or m.get("tool_calls")):
                    out += ["## Phanos", ""]
                    speaker = "assistant"
                if content.strip():
                    out += [content, ""]
                for c in m.get("tool_calls") or []:
                    fn = c.get("function") or {}
                    out += [
                        f"**Outil** `{fn.get('name', '?')}`",
                        "",
                        "```json",
                        str(fn.get("arguments", "")),
                        "```",
                        "",
                    ]
            elif role == "tool":
                body = content if len(content) < 4000 else content[:4000] + "\n[…tronqué]"
                out += ["<details><summary>Résultat</summary>", "", "```", body, "```", "", "</details>", ""]
        return "\n".join(out)

    def agents(self) -> dict[str, AgentSpec]:
        """Agents intégrés et agents personnalisés (relus à chaque appel : édition à chaud)."""
        return load_agents(self.project_dir)

    def _tool_schema(self, name: str) -> dict[str, Any]:
        """Schéma d'un outil ; pour `task`, l'énumération reflète les sous-agents disponibles."""
        schema = TOOLS[name].schema()
        if name != "task":
            return schema
        subs = {n: s for n, s in self.agents().items() if is_subagent(s)}
        schema = copy.deepcopy(schema)
        fn = schema["function"]
        fn["parameters"]["properties"]["subagent_type"]["enum"] = list(subs)
        fn["description"] += " Sous-agents : " + " ; ".join(f"{n} ({s.description})" for n, s in subs.items())
        return schema

    def _agent_model(self, spec: AgentSpec, provider_id: str, model_id: str, sid: str) -> tuple[str, str]:
        """Modèle propre à l'agent (`model: fournisseur/modèle`), sinon celui de la session."""
        if not spec.model:
            return provider_id, model_id
        prov, _, mid = spec.model.partition("/")
        if prov in self.registry.specs() and mid:
            return prov, mid
        self.publish(
            "session.notice",
            {
                "sessionID": sid,
                "message": f"Agent {spec.name} : fournisseur inconnu dans « {spec.model} », modèle de la session utilisé.",
            },
        )
        return provider_id, model_id

    def set_agent(self, session_id: str, agent: str) -> None:
        spec = self.agents().get(agent)
        if spec is not None and is_primary(spec):
            self._session(session_id).agent = agent
            self._policies.pop(session_id, None)

    # ------------------------------------------------------------------ requêtes
    async def send_prompt_async(
        self, session_id: str, text: str, provider_id: str, model_id: str, agent: str | None = None
    ) -> None:
        if session_id in self._running and not self._running[session_id].done():
            raise RuntimeError("Une génération est déjà en cours dans cette session.")
        session = self._session(session_id)
        if agent:
            self.set_agent(session_id, agent)
        self._aborts[session_id] = asyncio.Event()
        self._running[session_id] = asyncio.create_task(self._run_prompt(session, text, provider_id, model_id))

    async def abort_session(self, session_id: str) -> bool:
        ev = self._aborts.get(session_id)
        if ev:
            ev.set()
        for _pid, (fut, sid, *_rest) in list(self._pending_perms.items()):
            if sid == session_id and not fut.done():
                fut.set_result("reject")
        task = self._running.get(session_id)
        if task and not task.done():
            await asyncio.sleep(0.05)
            if not task.done():
                task.cancel()
        return True

    async def reply_permission(self, request_id: str, reply: str = "once") -> bool:
        entry = self._pending_perms.pop(request_id, None)
        if entry is None:
            return False
        fut = entry[0]
        if not fut.done():
            fut.set_result(reply)
        return True

    # ------------------------------------------------------------------ boucle
    def _policy(self, session: Session) -> PermissionPolicy:
        if session.id not in self._policies:
            spec = self.agents().get(session.agent)
            read_only = session.agent not in AGENTS and spec is not None and is_read_only(spec)
            self._policies[session.id] = PermissionPolicy(self.config.permission_rules(), session.agent, read_only)
        return self._policies[session.id]

    async def _run_prompt(self, session: Session, text: str, provider_id: str, model_id: str) -> None:
        sid = session.id
        self.publish("session.status", {"sessionID": sid, "status": {"type": "busy"}})
        hook_context: list[str] = []
        if sid not in self._hook_started:
            self._hook_started.add(sid)
            if self.hooks.has("SessionStart"):
                source = "resume" if session.messages else "startup"
                started = await self._hook("SessionStart", sid, {"source": source}, target=source)
                if started.context:
                    hook_context.append(started.context)
        if self.hooks.has("UserPromptSubmit"):
            outcome = await self._hook("UserPromptSubmit", sid, {"prompt": text})
            if outcome.blocked or outcome.stop:
                why = outcome.message or outcome.stop_reason or "sans motif"
                self.publish(
                    "session.notice",
                    {"sessionID": sid, "message": f"Demande bloquée par un hook : {why}", "blocked": True},
                )
                self._hook_stops.pop(sid, None)
                self.publish("session.status", {"sessionID": sid, "status": {"type": "idle"}})
                return
            if outcome.context:
                hook_context.append(outcome.context)
        user_id = _id("msg")
        self.publish("message.updated", {"info": {"id": user_id, "sessionID": sid, "role": "user"}})
        turn = len(self._user_positions(session))
        was_enabled = self.snap.enabled
        tree = await asyncio.to_thread(self.snap.take)
        if was_enabled and not self.snap.enabled:
            self.publish(
                "session.notice",
                {
                    "sessionID": sid,
                    "message": f"Instantanés désactivés ({self.snap.disabled_reason}) : /undo ne restaurera pas les fichiers.",
                },
            )
        session.snapshots = (session.snapshots + [None] * turn)[:turn] + [tree]
        stored = text
        if hook_context:
            stored += "\n\n<contexte-hook>\n" + "\n\n".join(hook_context) + "\n</contexte-hook>"
        session.messages.append({"role": "user", "content": stored})
        # fichiers joints avec @ : déjà lus par le modèle, l'outil edit peut les modifier directement
        for rel in re.findall(r'<fichier chemin="([^"]+)">', text):
            session.read_files.add(str((Path(self.project_dir) / rel).resolve()))
        if session.title == "Nouvelle session":
            visible = visible_user_text(text)
            session.title = " ".join(visible.split())[:60] or "Nouvelle session"
        try:
            agent = self.agents().get(session.agent, AGENTS["build"])
            provider_id, model_id = self._agent_model(agent, provider_id, model_id, sid)
            abort = self._aborts[sid]
            await self._loop(session, agent, session.messages, provider_id, model_id, abort, emit=True)
            # Stop : un hook peut refuser la fin du tour (code 2 ou decision block) et renvoyer le
            # modèle au travail avec sa raison. Plafonné pour ne jamais boucler sans fin.
            for continuation in range(MAX_HOOK_CONTINUATIONS):
                if abort.is_set() or not self.hooks.has("Stop") or self._hook_stops.pop(sid, None) is not None:
                    break
                outcome = await self._hook("Stop", sid, {"stop_hook_active": continuation > 0})
                if not outcome.blocked or outcome.stop:
                    break
                session.messages.append({"role": "user", "content": HOOK_FEEDBACK_PREFIX + outcome.message})
                self.publish("session.notice", {"sessionID": sid, "message": f"Hook Stop : {outcome.message}"})
                await self._loop(session, agent, session.messages, provider_id, model_id, abort, emit=True)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # erreur fournisseur ou interne : on l'affiche, la session reste utilisable
            self.publish(
                "message.updated",
                {
                    "info": {
                        "id": _id("msg"),
                        "sessionID": sid,
                        "role": "assistant",
                        "error": {"data": {"message": str(exc)}},
                    }
                },
            )
        finally:
            self._hook_stops.pop(sid, None)
            self.store.save(session)
            self.publish("session.status", {"sessionID": sid, "status": {"type": "idle"}})

    async def _hook(self, event: str, sid: str, payload: dict[str, Any], target: str = "") -> HookOutcome:
        """Lance les hooks d'un événement et affiche à l'utilisateur leurs messages non bloquants."""
        with contextlib.suppress(ValueError):
            payload = {"transcript_path": str(self.store.path(sid)), **payload}
        outcome = await self.hooks.run(event, {"session_id": sid, **payload}, target=target)
        for notice in outcome.notices:
            self.publish("session.notice", {"sessionID": sid, "message": f"Hook {event} : {notice}"})
        if outcome.stop:
            reason = outcome.stop_reason or "arrêt demandé"
            self._hook_stops[sid] = reason
            self.publish("session.notice", {"sessionID": sid, "message": f"Hook {event} : tour arrêté ({reason})"})
        return outcome

    async def _loop(
        self,
        session: Session,
        agent: AgentSpec,
        messages: list[dict[str, Any]],
        provider_id: str,
        model_id: str,
        abort: asyncio.Event,
        emit: bool,
        progress: Any = None,
    ) -> str:
        """Boucle agent. Renvoie le dernier texte de l'assistant (utile aux sous-agents)."""
        sid = session.id
        tools = [self._tool_schema(n) for n in agent.tools if n in TOOLS]
        if _mcp_allowed(agent):
            await self.mcp.ensure_started()
            tools += [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.schema}}
                for t in self.mcp.tools()
            ]
            if self.mcp.resources():
                tools += list(MCP_RESOURCE_TOOLS.values())
        recent_calls: list[str] = []
        failures = _Failures()
        offered = [t["function"]["name"] for t in tools]
        last_text = ""
        model_info = self.registry.find(provider_id, model_id)
        context_limit = model_info.context if model_info else 128_000
        total_out = 0

        max_steps = agent.max_steps
        if self.max_steps_override:
            max_steps = max(1, min(max_steps, self.max_steps_override))
        empty_replies = 0
        for step in range(max_steps):
            if abort.is_set():
                break
            if _estimate_tokens(messages) > context_limit * COMPACT_RATIO:
                await self._compact(session, messages, provider_id, model_id, emit)

            final_step = step == max_steps - 1
            system = build_system_prompt(agent, self.project_dir, session.todos if emit else None)
            if final_step:
                system += (
                    "\n\nNombre maximal d'étapes atteint : n'appelez plus d'outil. Résumez ce qui a été "
                    "fait et ce qu'il reste à faire."
                )
            msg_id = _id("msg")
            text_part, reason_part = "", ""
            text_buf, reason_buf = "", ""
            calls: list[dict[str, Any]] = []
            step_usage: dict[str, Any] | None = None

            async for kind, value in self.registry.stream_chat(
                provider_id,
                model_id,
                [{"role": "system", "content": system}, *self._with_images(messages)],
                tools=None if final_step else tools,
                temperature=agent.temperature,
            ):
                if abort.is_set():
                    break
                if kind == "text":
                    if emit and not text_part:
                        text_part = _id("prt")
                        self._part(sid, msg_id, {"id": text_part, "type": "text", "text": ""})
                    text_buf += value
                    if emit:
                        self.publish(
                            "message.part.delta",
                            {
                                "sessionID": sid,
                                "messageID": msg_id,
                                "partID": text_part,
                                "field": "text",
                                "delta": value,
                            },
                        )
                elif kind == "reasoning":
                    if emit and not reason_part:
                        reason_part = _id("prt")
                        self._part(sid, msg_id, {"id": reason_part, "type": "reasoning", "text": ""})
                    reason_buf += value
                    if emit:
                        self.publish(
                            "message.part.delta",
                            {
                                "sessionID": sid,
                                "messageID": msg_id,
                                "partID": reason_part,
                                "field": "text",
                                "delta": value,
                            },
                        )
                elif kind == "tool_call":
                    calls.append(value)
                elif kind == "notice":
                    if emit:
                        self.publish("session.notice", {"sessionID": sid, "message": str(value)})
                elif kind == "usage":
                    # certains providers renvoient l'usage plusieurs fois : on garde le dernier
                    step_usage = value
                    if emit:
                        self.publish(
                            "message.updated",
                            {
                                "info": {
                                    "id": msg_id,
                                    "sessionID": sid,
                                    "role": "assistant",
                                    "tokens": {
                                        "input": int(value.get("prompt_tokens") or 0),
                                        "output": total_out + int(value.get("completion_tokens") or 0),
                                    },
                                }
                            },
                        )

            if step_usage:
                p_tok = int(step_usage.get("prompt_tokens") or 0)
                c_tok = int(step_usage.get("completion_tokens") or 0)
                total_out += c_tok
                u = session.usage
                u["input"] += p_tok
                u["output"] += c_tok
                u["cost"] += usage_cost(model_info, p_tok, c_tok)
                u["context"] = p_tok + c_tok
                self.publish("session.usage", {"sessionID": sid, "usage": dict(u), "contextLimit": context_limit})

            if not calls and not text_buf.strip() and not abort.is_set():
                # Ni texte ni outil (certains modèles ne produisent que du raisonnement) : on
                # redemande, sans enregistrer ce message vide ; puis on le dit au lieu de se taire.
                empty_replies += 1
                if empty_replies <= 2 and step < max_steps - 1:
                    continue
                if emit:
                    self.publish(
                        "session.notice",
                        {"sessionID": sid, "message": "Le modèle a renvoyé une réponse vide.", "blocked": True},
                    )
                break

            # Nom corrigé avant d'entrer dans l'historique : les fournisseurs le revalident.
            for c in calls:
                c["name"] = resolve_tool_name(c["name"], offered) or c["name"]
            assistant: dict[str, Any] = {"role": "assistant", "content": text_buf or None}
            if calls:
                assistant["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                    }
                    for c in calls
                ]
            messages.append(assistant)
            if text_buf.strip():
                last_text = text_buf
            if emit and text_part:
                self._part(sid, msg_id, {"id": text_part, "type": "text", "text": text_buf})
            if not calls or abort.is_set():
                if calls:  # réponse interrompue : on ferme proprement les appels pour garder un historique valide
                    for c in calls:
                        messages.append({"role": "tool", "tool_call_id": c["id"], "content": "Interrompu."})
                break

            stop_turn = False

            # Les appels sont exécutés en parallèle mais leurs résultats gardent l'ordre des appels.
            results: dict[str, str | None] = {}

            async def collect(call: dict[str, Any]) -> None:
                results[call["id"]] = await self._execute_tool(
                    session,
                    agent,
                    call,
                    msg_id,
                    provider_id,
                    model_id,
                    abort,
                    emit,
                    recent_calls,
                    progress,
                    failures,
                )

            await asyncio.gather(*(collect(c) for c in calls))
            for c in calls:
                res = results.get(c["id"])
                if res is None:
                    stop_turn = True
                    res = "L'utilisateur a refusé cette action. Attendez ses instructions."
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": res})
            if emit:
                self.store.save(session)
            if stop_turn or sid in self._hook_stops:
                break
            if failures.streak >= MAX_CONSECUTIVE_ERRORS:
                if emit:
                    note = f"Arrêt : {failures.streak} appels d'outils en échec d'affilée."
                    self.publish("session.notice", {"sessionID": sid, "message": note, "blocked": True})
                else:
                    last_text = last_text or "Arrêt après des échecs répétés, tâche non terminée."
                break
        return last_text

    async def _mcp_resource_tool(self, name: str, args: dict[str, Any], ask: Any) -> ToolResult:
        if name == "list_mcp_resources":
            only = str(args.get("server") or "")
            items = [r for r in self.mcp.resources() if not only or r.server == only]
            if not items:
                return ToolResult("Aucune ressource MCP" + (f" pour {only}." if only else "."), title="ressources MCP")
            lines = [
                f"- {r.server} · {r.uri} · {r.name}"
                + (f" ({r.mime})" if r.mime else "")
                + (f" : {r.description}" if r.description else "")
                for r in items[:200]
            ]
            return ToolResult("\n".join(lines), title=f"{len(items)} ressource(s) MCP")
        server_name, uri = str(args.get("server") or ""), str(args.get("uri") or "")
        server = self.mcp.server(server_name)
        if server is None:
            known = ", ".join(s.spec.name for s in self.mcp.connected()) or "aucun"
            raise ToolError(f"Serveur MCP inconnu ou déconnecté : {server_name}. Connectés : {known}.")
        if not uri:
            raise ToolError("Le paramètre `uri` est requis (voir list_mcp_resources).")
        await ask("mcp", [f"{server_name}_resource"], {"tool": name, "server": server_name, "input": args})
        try:
            text = await server.read_resource(uri)
        except McpError as exc:
            raise ToolError(f"MCP {server_name} : {exc}") from exc
        return ToolResult(text[:30_000], title=f"{server_name} · {uri}")

    def _with_images(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remplace les marqueurs d'image des messages de l'utilisateur par des images (format OpenAI).

        Seuls les marqueurs écrits hors des fichiers joints comptent : un fichier joint ne doit pas
        pouvoir faire envoyer une image arbitraire du disque."""
        import base64

        out: list[dict[str, Any]] = []
        budget = MAX_IMAGES
        for m in reversed(messages):
            content = m.get("content")
            if (
                m.get("role") != "user"
                or not isinstance(content, str)
                or "<image chemin=" not in content
                or budget <= 0
            ):
                out.append(m)
                continue
            visible = re.sub(r"(?s)<fichier chemin=.*?</fichier>", "", content)
            parts: list[dict[str, Any]] = [{"type": "text", "text": content}]
            for ref in IMAGE_MARKER.findall(visible):
                if budget <= 0:
                    break
                path = Path(ref) if Path(ref).is_absolute() else Path(self.project_dir) / ref
                mime = IMAGE_TYPES.get(path.suffix.lower())
                try:
                    data = path.read_bytes() if mime and path.stat().st_size <= MAX_IMAGE_BYTES else b""
                except OSError:
                    data = b""
                if not data:
                    continue
                parts.append(
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                )
                budget -= 1
            out.append({**m, "content": parts} if len(parts) > 1 else m)
        out.reverse()
        return out

    def _part(self, sid: str, msg_id: str, part: dict[str, Any]) -> None:
        self.publish(
            "message.part.updated", {"sessionID": sid, "part": {**part, "sessionID": sid, "messageID": msg_id}}
        )

    async def _execute_tool(
        self,
        session: Session,
        agent: AgentSpec,
        call: dict[str, Any],
        msg_id: str,
        provider_id: str,
        model_id: str,
        abort: asyncio.Event,
        emit: bool,
        recent_calls: list[str],
        progress: Any,
        failures: _Failures,
    ) -> str | None:
        """Exécute un appel d'outil. Renvoie la sortie, ou `None` si l'utilisateur a refusé."""
        sid = session.id
        name = call["name"]
        part_id = _id("prt")
        try:
            args = json.loads(call["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except (json.JSONDecodeError, ValueError):
            args = {}
            bad_json = True
        else:
            bad_json = False
        args = adapt_arguments(name, args)
        signature = name + (call["arguments"] if bad_json else json.dumps(args, sort_keys=True))

        state: dict[str, Any] = {"status": "running", "input": args, "metadata": {}, "title": ""}

        def push() -> None:
            if emit:
                self._part(
                    sid,
                    msg_id,
                    {"id": part_id, "type": "tool", "tool": name, "callID": call["id"], "state": dict(state)},
                )
            elif progress is not None:
                progress(name, args, state["status"])

        push()
        policy = self._policy(session)
        # Décision d'un hook PreToolUse : « allow » saute la demande d'accord (jamais une règle deny
        # de la configuration), « ask » force la demande même pour une action autorisée d'office.
        hook_decision: str | None = None

        async def ask(permission: str, patterns: list[str], metadata: dict[str, Any]) -> None:
            for pattern in patterns or ["*"]:
                action = policy.evaluate(permission, pattern)
                if hook_decision == "allow" and action == "ask":
                    continue
                if hook_decision == "ask" and action == "allow":
                    action = "ask"
                if action == "allow":
                    continue
                if action == "deny":
                    raise PermissionDenied(f"Action « {permission} » interdite par la configuration ({pattern}).")
                req_id = _id("per")
                fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
                self._pending_perms[req_id] = (fut, sid, permission, policy)
                state["status"] = "pending"
                push()
                if self.hooks.has("Notification"):
                    note = f"Phanos demande l'autorisation : {permission} {pattern}".strip()
                    task = asyncio.create_task(self._hook("Notification", sid, {"message": note}))
                    self._background.add(task)
                    task.add_done_callback(self._background.discard)
                self.publish(
                    "permission.asked",
                    {
                        "id": req_id,
                        "sessionID": sid,
                        "permission": permission,
                        "patterns": patterns,
                        "metadata": metadata,
                        "tool": {"messageID": msg_id, "callID": call["id"]},
                    },
                )
                reply = await fut
                state["status"] = "running"
                push()
                if reply == "always":
                    policy.remember(permission, pattern)
                elif reply == "deny":
                    # Refus automatique (mode -p sans terminal) : le modèle peut retenter autrement.
                    raise PermissionDenied(_auto_denied_message(permission, pattern))
                elif reply != "once":
                    raise _Rejected()

        def update(meta: dict[str, Any]) -> None:
            state["metadata"] = {**state["metadata"], **meta}
            push()

        async def run_subagent(sub: str, description: str, prompt: str) -> str:
            found = self.agents().get(sub)
            spec = found if found is not None and is_subagent(found) else AGENTS["general"]
            # Pas de sous-agent imbriqué : un agent personnalisé ne relance pas `task`.
            spec = dataclasses.replace(spec, tools=tuple(t for t in spec.tools if t != "task"))
            child = Session(_id("ses"), self.project_dir, description)
            child.read_files = set()
            steps: list[str] = []

            def on_progress(tool: str, targs: dict[str, Any], status: str) -> None:
                if status == "running":
                    target = targs.get("filePath") or targs.get("pattern") or targs.get("command") or ""
                    steps.append(f"{tool} {str(target)[:70]}".strip())
                    update({"output": "\n".join(steps[-8:]), "steps": len(steps)})

            child.agent = spec.name
            sub_provider, sub_model = self._agent_model(spec, provider_id, model_id, sid)
            self._policies[child.id] = policy  # le sous-agent hérite des autorisations
            msgs: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
            try:
                text = await self._loop(
                    child, spec, msgs, sub_provider, sub_model, abort, emit=False, progress=on_progress
                )
                for continuation in range(MAX_HOOK_CONTINUATIONS):
                    if abort.is_set() or not self.hooks.has("SubagentStop"):
                        break
                    outcome = await self._hook(
                        "SubagentStop", sid, {"stop_hook_active": continuation > 0, "agent": spec.name}
                    )
                    if not outcome.blocked or outcome.stop:
                        break
                    msgs.append({"role": "user", "content": HOOK_FEEDBACK_PREFIX + outcome.message})
                    text = (
                        await self._loop(
                            child, spec, msgs, sub_provider, sub_model, abort, emit=False, progress=on_progress
                        )
                        or text
                    )
            finally:
                self._policies.pop(child.id, None)
                self._hook_stops.pop(child.id, None)
            return text or "(le sous-agent n'a rien renvoyé)"

        ctx = ToolContext(
            project_dir=self.project_dir,
            session_id=sid,
            call_id=call["id"],
            agent=agent.name,
            abort=abort,
            ask=ask,
            update=update,
            read_files=session.read_files,
            todos=session.todos,
            run_subagent=run_subagent,
            diagnose=self.lsp.diagnose,
        )
        try:
            if signature in failures.seen:
                failures.record(signature, ok=False)
                state.update(status="error", error=REPEATED_FAILURE)
                push()
                return REPEATED_FAILURE
            if bad_json:
                raise ToolError("Arguments JSON invalides : renvoyez un objet JSON valide.")
            remote = self.mcp.find(name) if _mcp_allowed(agent) and name not in TOOLS else None
            resource_tool = name in MCP_RESOURCE_TOOLS and _mcp_allowed(agent) and bool(self.mcp.resources())
            if remote is None and not resource_tool and (name not in agent.tools or name not in TOOLS):
                usable = ", ".join(t for t in agent.tools if t in TOOLS)
                raise ToolError(f"Outil inconnu ou indisponible pour l'agent {agent.name} : {name}. Outils : {usable}.")
            recent_calls.append(signature)
            if recent_calls[-DOOM_LOOP_THRESHOLD:] == [signature] * DOOM_LOOP_THRESHOLD:
                await ask("doom_loop", [name], {"tool": name, "input": args})
            if self.hooks.has("PreToolUse"):
                outcome = await self._hook("PreToolUse", sid, {"tool_name": name, "tool_input": args}, target=name)
                if outcome.stop:
                    raise ToolError(f"Tour arrêté par un hook : {outcome.stop_reason or 'arrêt demandé'}")
                if outcome.blocked:
                    raise ToolError(f"Bloqué par un hook : {outcome.message}")
                hook_decision = outcome.decision
            if resource_tool:
                result = await self._mcp_resource_tool(name, args, ask)
            elif remote is not None:
                server, mtool = remote
                await ask("mcp", [name], {"tool": name, "server": server.spec.name, "input": args})
                try:
                    text, is_error = await server.call(mtool, args)
                except McpError as exc:
                    raise ToolError(f"MCP {server.spec.name} : {exc}") from exc
                if is_error:
                    raise ToolError(text)
                result = ToolResult(output=text[:30_000], title=f"{server.spec.name} · {mtool.remote_name}")
            else:
                normalized = TOOLS[name].normalize(args)
                result = await TOOLS[name].run(normalized, ctx)
                if name == "read" and isinstance(normalized.get("filePath"), str):
                    self.lsp.warm(ctx.resolve(normalized["filePath"]))
            if self.hooks.has("PostToolUse"):
                outcome = await self._hook(
                    "PostToolUse",
                    sid,
                    {"tool_name": name, "tool_input": args, "tool_response": result.output},
                    target=name,
                )
                # L'outil a déjà tourné : un blocage ou un contexte devient un retour pour le modèle.
                feedback = "\n".join(filter(None, [outcome.message if outcome.blocked else "", outcome.context]))
                if feedback:
                    result = ToolResult(
                        output=f"{result.output}\n\n[hook PostToolUse] {feedback}",
                        title=result.title,
                        metadata=result.metadata,
                    )
            state.update(
                status="completed",
                output=result.output,
                title=result.title,
                metadata={**state["metadata"], **result.metadata},
            )
            push()
            failures.record(signature, ok=True)
            if name in ("edit", "multiedit", "write") and result.title and result.title not in session.modified:
                session.modified.append(result.title)
                if emit:
                    self.publish("session.files", {"sessionID": sid, "files": list(session.modified)})
            if name == "todowrite" and emit:
                self.publish("todo.updated", {"sessionID": sid, "todos": list(session.todos)})
            return result.output
        except _Rejected:
            state.update(status="error", error="Action refusée")
            push()
            return None
        except (ToolError, LLMError) as exc:
            failures.record(signature, ok=False)
            state.update(status="error", error=str(exc))
            push()
            return f"Erreur : {exc}"
        except asyncio.CancelledError:
            state.update(status="error", error="Interrompu")
            push()
            raise
        except Exception as exc:  # bug d'outil : remonté au modèle plutôt que de tuer la session
            failures.record(signature, ok=False)
            state.update(status="error", error=f"{type(exc).__name__}: {exc}")
            push()
            return f"Erreur interne de l'outil {name} : {type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------ compaction
    async def _compact(
        self, session: Session, messages: list[dict[str, Any]], provider_id: str, model_id: str, emit: bool
    ) -> None:
        # 1. Élagage : on vide les anciennes sorties d'outils volumineuses.
        tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        for i in tool_idx[:-PRUNE_KEEP_RECENT]:
            content = str(messages[i].get("content") or "")
            if len(content) > 400:
                messages[i]["content"] = content[:200] + "\n[ancienne sortie élaguée pour libérer du contexte]"
        model_info = self.registry.find(provider_id, model_id)
        limit = model_info.context if model_info else 128_000
        if _estimate_tokens(messages) <= limit * COMPACT_RATIO * 0.8:
            return
        # 2. Résumé structuré de tout ce qui précède la dernière demande de l'utilisateur.
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        head, tail = messages[:last_user], messages[last_user:]
        # Une seule demande remplit le contexte (premier tour, sous-agent) : on résume tout,
        # mais la demande elle-même est conservée telle quelle, sinon le modèle perd sa tâche.
        single_turn = not head
        if single_turn:
            head = messages[:]
        if emit and self.hooks.has("PreCompact"):
            await self._hook("PreCompact", session.id, {"trigger": "auto", "custom_instructions": ""}, "auto")
        summary = ""
        async for kind, value in self.registry.stream_chat(
            provider_id,
            model_id,
            [
                {"role": "system", "content": "Vous résumez une session de développement."},
                *head,
                {"role": "user", "content": COMPACTION_PROMPT},
            ],
        ):
            if kind == "text":
                summary += value
        if not summary.strip():
            return
        if single_turn:
            request = messages[last_user] if messages and messages[last_user].get("role") == "user" else None
            messages[:] = [
                *([request] if request else []),
                {
                    "role": "user",
                    "content": SUMMARY_PREFIX
                    + summary.strip()
                    + "\n\nPoursuivez la tâche en cours à partir de ce point, sans recommencer ce qui est fait.",
                },
            ]
        else:
            messages[:] = [
                {"role": "user", "content": SUMMARY_PREFIX + summary.strip()},
                {"role": "assistant", "content": "Compris, je reprends à partir de ce point."},
                *tail,
            ]
        if emit:
            # Un instantané par tour encore présent : sinon /undo restaurerait l'état d'un tour
            # résumé (le tout premier) et effacerait tout le travail fait depuis.
            kept = len(self._user_positions(session))
            session.snapshots = session.snapshots[-kept:] if kept else []
            self.publish("session.compacted", {"sessionID": session.id})


def _auto_denied_message(permission: str, pattern: str) -> str:
    """Refus sans terminal (`phanos -p` sans --yes) : explique au modèle ce qui reste possible."""
    head = f"Action « {permission} » refusée sans accord ({pattern}). "
    if permission == "bash":
        return head + (
            "Seules les commandes de lecture simples passent : df, free, uptime, ps, lsblk, systemctl --failed, "
            "ls, cat…, éventuellement suivies de | sort | head | grep | wc ou d'un awk/sed qui ne fait que "
            "transformer le texte. Pas de system(), $(…), sous-shell, || ni chemin système. Réessayez ainsi, "
            "ou répondez avec ce que vous savez."
        )
    if permission == "edit":
        return head + (
            "Ce mode n'autorise aucune modification de fichier. Ne réessayez pas d'écrire : donnez le contenu "
            "ou la modification proposée dans votre réponse."
        )
    return head + "Ne réessayez pas cette action : répondez avec ce que vous savez."


class _Rejected(Exception):
    pass
