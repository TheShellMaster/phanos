"""Client MCP (Model Context Protocol) : serveurs locaux (stdio) et distants (HTTP « streamable »).

Configuration lue :
- `~/.config/phanos/config.json`, clé `mcp` (format opencode) ou `mcpServers` (format Claude Code) ;
- `.mcp.json` du projet (format Claude Code). Lancer un serveur déclaré par un dépôt revient à exécuter
  son code : ces serveurs restent inactifs tant que `/mcp approve <nom>` ne les a pas approuvés.

Formats acceptés pour un serveur :
    {"type": "local", "command": ["npx", "-y", "srv"], "environment": {...}, "enabled": true}   # opencode
    {"command": "npx", "args": ["-y", "srv"], "env": {...}}                                      # Claude Code
    {"type": "remote" | "http", "url": "https://…/mcp", "headers": {...}}

Chaque outil est exposé au modèle sous le nom `<serveur>_<outil>`. Les prompts du serveur deviennent
des commandes `/<serveur>:<prompt>` ; ses ressources sont lisibles par l'agent (`list_mcp_resources`,
`read_mcp_resource`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from phanos.engine.config import _read_json, _write_json, config_dir

PROTOCOL_VERSION = "2025-06-18"
START_TIMEOUT = 30.0
CALL_TIMEOUT = 300.0


class McpError(Exception):
    pass


@dataclass
class ServerSpec:
    name: str
    source: str  # "utilisateur" | "projet"
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    definition: str = ""  # définition brute (avant expansion des variables)

    @property
    def fingerprint(self) -> str:
        # Toute la définition compte : une valeur d'environnement (`NODE_OPTIONS=--require …`) ou
        # un en-tête ajouté après approbation doit redemander l'accord.
        raw = self.definition or json.dumps([self.command, self.url, self.env, self.headers], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _expand(value: str) -> str:
    """`${VAR}` et `{env:VAR}` (opencode) sont remplacés par la variable d'environnement."""
    value = re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)
    return re.sub(r"\{env:(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)


def _parse_server(name: str, raw: Any, source: str) -> ServerSpec | None:
    if not isinstance(raw, dict):
        return None
    env = {str(k): _expand(str(v)) for k, v in (raw.get("environment") or raw.get("env") or {}).items()}
    headers = {str(k): _expand(str(v)) for k, v in (raw.get("headers") or {}).items()}
    enabled = raw.get("enabled", not raw.get("disabled", False)) is not False
    # `enabled`/`disabled` n'entrent pas dans l'empreinte : (dés)activer ne change pas le code lancé.
    definition = json.dumps(
        {k: v for k, v in raw.items() if k not in ("enabled", "disabled")}, sort_keys=True, default=str
    )
    url = str(raw.get("url") or "")
    cmd = raw.get("command")
    if url and raw.get("type", "http") in ("remote", "http", "streamable-http", "sse"):
        return ServerSpec(name, source, url=_expand(url), headers=headers, enabled=enabled, definition=definition)
    if isinstance(cmd, str):
        command = [cmd, *[str(a) for a in raw.get("args") or []]]
    elif isinstance(cmd, list) and cmd:
        command = [str(c) for c in cmd] + [str(a) for a in raw.get("args") or []]
    else:
        return None
    return ServerSpec(
        name, source, command=[_expand(c) for c in command], env=env, enabled=enabled, definition=definition
    )


def load_specs(user_cfg: dict[str, Any], project_dir: str | Path) -> list[ServerSpec]:
    specs: dict[str, ServerSpec] = {}
    for key in ("mcp", "mcpServers"):
        for name, raw in (user_cfg.get(key) or {}).items():
            spec = _parse_server(str(name), raw, "utilisateur")
            if spec:
                specs[spec.name] = spec
    project = _read_json(Path(project_dir) / ".mcp.json")
    for name, raw in (project.get("mcpServers") or {}).items():
        spec = _parse_server(str(name), raw, "projet")
        if spec and spec.name not in specs:
            specs[spec.name] = spec
    return list(specs.values())


def _approvals_path() -> Path:
    return config_dir() / "mcp-approvals.json"


def _approval_key(project_dir: str | Path, spec: ServerSpec) -> str:
    return f"{Path(project_dir).resolve()}::{spec.name}::{spec.fingerprint}"


def is_approved(project_dir: str | Path, spec: ServerSpec) -> bool:
    if spec.source != "projet":
        return True
    return _approval_key(project_dir, spec) in (_read_json(_approvals_path()).get("approved") or [])


def approve(project_dir: str | Path, spec: ServerSpec) -> None:
    data = _read_json(_approvals_path())
    approved = list(data.get("approved") or [])
    key = _approval_key(project_dir, spec)
    if key not in approved:
        approved.append(key)
    _write_json(_approvals_path(), {**data, "approved": approved})


def tool_name(server: str, tool: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}_{tool}")
    return name[:64]


def content_to_text(result: dict[str, Any]) -> str:
    parts: list[str] = []
    for item in result.get("content") or []:
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource":
            res = item.get("resource") or {}
            parts.append(str(res.get("text") or f"[ressource {res.get('uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[lien {item.get('uri', '')}] {item.get('name', '')}")
        elif kind in ("image", "audio"):
            parts.append(f"[{kind} {item.get('mimeType', '')} non affiché]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False, indent=2))
    return "\n".join(parts).strip() or "(aucun contenu)"


class _Transport:
    async def start(self) -> None: ...
    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]: ...
    async def notify(self, method: str, params: dict[str, Any]) -> None: ...
    async def close(self) -> None: ...


class StdioTransport(_Transport):
    def __init__(self, spec: ServerSpec, cwd: str) -> None:
        self.spec = spec
        self.cwd = cwd
        self.proc: asyncio.subprocess.Process | None = None
        self._next = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader: asyncio.Task[None] | None = None
        self.stderr_tail: list[str] = []

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.spec.command,
            cwd=self.cwd,
            env={**os.environ, **self.spec.env},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        self._reader = asyncio.create_task(self._read_loop())
        asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        async for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.decode(errors="replace").rstrip()])[-20:]

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        async for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg):
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    fut.set_result(msg)
            elif isinstance(msg, dict) and "id" in msg and "method" in msg:
                # Requête du serveur (ping, roots/list…) : réponse minimale pour ne pas le bloquer.
                reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg["method"] == "roots/list":
                    reply["result"] = {"roots": [{"uri": Path(self.cwd).resolve().as_uri(), "name": "projet"}]}
                elif msg["method"] == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "Méthode non prise en charge"}
                await self._send(reply)
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(McpError(self._exit_message()))
        self._pending.clear()

    def _exit_message(self) -> str:
        tail = " | ".join(self.stderr_tail[-3:])
        return "le serveur s'est arrêté" + (f" : {tail}" if tail else "")

    async def _send(self, msg: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin or self.proc.returncode is not None:
            raise McpError(self._exit_message())
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._next += 1
        rid = self._next
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError as exc:
            self._pending.pop(rid, None)
            raise McpError(f"pas de réponse à {method} après {int(timeout)} s") from exc

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.proc and self.proc.returncode is None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
                await asyncio.wait_for(self.proc.wait(), 2)
            except (TimeoutError, OSError):
                self.proc.kill()


class HttpTransport(_Transport):
    def __init__(self, spec: ServerSpec) -> None:
        self.spec = spec
        self.session_id = ""
        self._next = 0
        self.client = httpx.AsyncClient(timeout=CALL_TIMEOUT, follow_redirects=True)

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
            **self.spec.headers,
        }
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    async def _post(self, body: dict[str, Any], timeout: float) -> httpx.Response:
        try:
            resp = await self.client.post(self.spec.url, json=body, headers=self._headers(), timeout=timeout)
        except httpx.HTTPError as exc:
            raise McpError(f"connexion impossible : {exc}") from exc
        if resp.status_code in (401, 403):
            raise McpError(f"accès refusé ({resp.status_code}) : vérifiez les en-têtes d'authentification")
        if resp.status_code >= 400:
            raise McpError(f"HTTP {resp.status_code} : {resp.text[:200]}")
        if sid := resp.headers.get("mcp-session-id"):
            self.session_id = sid
        return resp

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._next += 1
        rid = self._next
        resp = await self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, timeout)
        if "text/event-stream" in resp.headers.get("content-type", ""):
            for block in resp.text.split("\n\n"):
                data = "\n".join(ln[5:].strip() for ln in block.splitlines() if ln.startswith("data:"))
                if not data:
                    continue
                try:
                    msg = json.loads(data)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == rid:
                    return msg
            raise McpError(f"aucune réponse à {method} dans le flux du serveur")
        try:
            return resp.json()
        except ValueError as exc:
            raise McpError(f"réponse illisible à {method}") from exc

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._post({"jsonrpc": "2.0", "method": method, "params": params}, 30)

    async def close(self) -> None:
        await self.client.aclose()


@dataclass
class McpPrompt:
    server: str
    name: str
    description: str
    arguments: list[dict[str, Any]]


@dataclass
class McpResource:
    server: str
    uri: str
    name: str
    description: str
    mime: str


def prompt_command(prompt: McpPrompt) -> str:
    return f"/{prompt.server}:{prompt.name}"


def prompt_arguments(prompt: McpPrompt, text: str) -> dict[str, str]:
    """Arguments positionnels : un mot par argument déclaré, le dernier reçoit le reste du texte."""
    names = [str(a["name"]) for a in prompt.arguments]
    words = text.split()
    values: dict[str, str] = {}
    for i, name in enumerate(names):
        if i >= len(words):
            break
        values[name] = " ".join(words[i:]) if i == len(names) - 1 else words[i]
    missing = [str(a["name"]) for a in prompt.arguments if a.get("required") and str(a["name"]) not in values]
    if missing:
        usage = " ".join(
            f"<{n}>" if a.get("required") else f"[{n}]" for n, a in zip(names, prompt.arguments, strict=True)
        )
        raise McpError(f"argument manquant : {', '.join(missing)}. Utilisation : {prompt_command(prompt)} {usage}")
    return values


def _check(resp: dict[str, Any]) -> dict[str, Any]:
    if "error" in resp:
        err = resp["error"]
        raise McpError(str(err.get("message", err)) if isinstance(err, dict) else str(err))
    return resp.get("result") or {}


@dataclass
class McpTool:
    server: str
    name: str  # nom exposé au modèle
    remote_name: str
    description: str
    schema: dict[str, Any]


class McpServer:
    def __init__(self, spec: ServerSpec, project_dir: str) -> None:
        self.spec = spec
        self.project_dir = project_dir
        self.status = "arrêté"
        self.tools: list[McpTool] = []
        self.prompts: list[McpPrompt] = []
        self.resources: list[McpResource] = []
        self.capabilities: dict[str, Any] = {}
        self.transport: _Transport | None = None

    async def _list_all(self, method: str, key: str) -> list[dict[str, Any]]:
        """Liste paginée (`nextCursor`) d'une méthode `*/list`."""
        assert self.transport is not None
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(100):  # garde-fou contre un serveur qui boucle sur le même curseur
            result = _check(await self.transport.request(method, {"cursor": cursor} if cursor else {}, START_TIMEOUT))
            items += [i for i in result.get(key) or [] if isinstance(i, dict)]
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return items

    async def start(self) -> None:
        self.transport = HttpTransport(self.spec) if self.spec.url else StdioTransport(self.spec, self.project_dir)
        try:
            await self.transport.start()
            init = await self.transport.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"roots": {"listChanged": False}},
                    "clientInfo": {"name": "phanos", "version": "1"},
                },
                START_TIMEOUT,
            )
            self.capabilities = _check(init).get("capabilities") or {}
            await self.transport.notify("notifications/initialized", {})
            self.tools = [
                McpTool(
                    server=self.spec.name,
                    name=tool_name(self.spec.name, str(t["name"])),
                    remote_name=str(t["name"]),
                    description=str(t.get("description") or t.get("title") or t["name"])[:1024],
                    schema=t.get("inputSchema") or {"type": "object", "properties": {}},
                )
                for t in await self._list_all("tools/list", "tools")
                if t.get("name")
            ]
            # Prompts et ressources sont facultatifs : un échec ne rend pas le serveur inutilisable.
            self.prompts, self.resources = [], []
            if "prompts" in self.capabilities:
                with contextlib.suppress(McpError):
                    self.prompts = [
                        McpPrompt(
                            self.spec.name,
                            str(p["name"]),
                            str(p.get("description") or p.get("title") or ""),
                            [a for a in p.get("arguments") or [] if isinstance(a, dict) and a.get("name")],
                        )
                        for p in await self._list_all("prompts/list", "prompts")
                        if p.get("name")
                    ]
            if "resources" in self.capabilities:
                with contextlib.suppress(McpError):
                    self.resources = [
                        McpResource(
                            self.spec.name,
                            str(r["uri"]),
                            str(r.get("name") or r["uri"]),
                            str(r.get("description") or ""),
                            str(r.get("mimeType") or ""),
                        )
                        for r in await self._list_all("resources/list", "resources")
                        if r.get("uri")
                    ]
            self.status = "connecté"
        except FileNotFoundError:
            self.status = f"échec : commande introuvable ({self.spec.command[0]})"
            await self.close()
        except (McpError, OSError, KeyError) as exc:
            self.status = f"échec : {exc}"
            await self.close()

    def _ready(self) -> _Transport:
        if not self.transport or self.status != "connecté":
            raise McpError(f"serveur {self.spec.name} indisponible ({self.status})")
        return self.transport

    async def call(self, tool: McpTool, args: dict[str, Any]) -> tuple[str, bool]:
        resp = await self._ready().request("tools/call", {"name": tool.remote_name, "arguments": args}, CALL_TIMEOUT)
        result = _check(resp)
        return content_to_text(result), bool(result.get("isError"))

    async def get_prompt(self, name: str, arguments: dict[str, str]) -> str:
        """Texte du prompt rendu par le serveur (messages concaténés)."""
        result = _check(
            await self._ready().request("prompts/get", {"name": name, "arguments": arguments}, CALL_TIMEOUT)
        )
        parts: list[str] = []
        for m in result.get("messages") or []:
            content = m.get("content") if isinstance(m, dict) else None
            if isinstance(content, dict):
                parts.append(content_to_text({"content": [content]}))
            elif isinstance(content, str):
                parts.append(content)
        return "\n\n".join(p for p in parts if p and p != "(aucun contenu)")

    async def read_resource(self, uri: str) -> str:
        result = _check(await self._ready().request("resources/read", {"uri": uri}, CALL_TIMEOUT))
        parts: list[str] = []
        for c in result.get("contents") or []:
            if not isinstance(c, dict):
                continue
            if "text" in c:
                parts.append(str(c["text"]))
            else:
                parts.append(f"[contenu binaire {c.get('mimeType', '')} de {c.get('uri', uri)} non affiché]")
        return "\n".join(parts).strip() or "(ressource vide)"

    async def close(self) -> None:
        if self.transport:
            await self.transport.close()
        if self.status == "connecté":
            self.status = "arrêté"


class McpManager:
    def __init__(self, user_cfg: dict[str, Any], project_dir: str) -> None:
        self.user_cfg = user_cfg
        self.project_dir = project_dir
        self.servers: dict[str, McpServer] = {}
        self._started = False
        self._lock = asyncio.Lock()

    def specs(self) -> list[ServerSpec]:
        return load_specs(self.user_cfg, self.project_dir)

    async def ensure_started(self) -> None:
        async with self._lock:
            if self._started:
                return
            self._started = True
            pending = []
            for spec in self.specs():
                server = McpServer(spec, self.project_dir)
                self.servers[spec.name] = server
                if not spec.enabled:
                    server.status = "désactivé"
                elif not is_approved(self.project_dir, spec):
                    server.status = "en attente d'approbation (/mcp approve " + spec.name + ")"
                else:
                    pending.append(server.start())
            if pending:
                await asyncio.gather(*pending)

    async def approve(self, name: str) -> str:
        await self.ensure_started()
        server = self.servers.get(name)
        if server is None:
            return f"Serveur MCP inconnu : {name}"
        approve(self.project_dir, server.spec)
        if server.status != "connecté" and server.spec.enabled:
            await server.start()
        return f"{name} : {server.status}"

    async def restart(self) -> None:
        await self.close()
        self.servers.clear()
        self._started = False
        await self.ensure_started()

    def tools(self) -> list[McpTool]:
        return [t for s in self.servers.values() if s.status == "connecté" for t in s.tools]

    def connected(self) -> list[McpServer]:
        return [s for s in self.servers.values() if s.status == "connecté"]

    def prompts(self) -> list[McpPrompt]:
        return [p for s in self.connected() for p in s.prompts]

    def resources(self) -> list[McpResource]:
        return [r for s in self.connected() for r in s.resources]

    def server(self, name: str) -> McpServer | None:
        s = self.servers.get(name)
        return s if s is not None and s.status == "connecté" else None

    def find(self, name: str) -> tuple[McpServer, McpTool] | None:
        for s in self.servers.values():
            for t in s.tools:
                if t.name == name and s.status == "connecté":
                    return s, t
        return None

    def status(self) -> dict[str, str]:
        return {
            name: f"{s.status}" + (f", {len(s.tools)} outils" if s.status == "connecté" else "")
            for name, s in self.servers.items()
        }

    async def close(self) -> None:
        await asyncio.gather(*(s.close() for s in self.servers.values()), return_exceptions=True)
