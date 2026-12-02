"""Diagnostics LSP : après une écriture, le serveur de langage du fichier signale ses erreurs.

Client minimal du Language Server Protocol (JSON-RPC sur stdio) : initialize, didOpen/didChange,
réception de publishDiagnostics. Les serveurs sont cherchés dans le PATH ; aucun n'est installé
par Phanos. Désactivable avec `"lsp": false` dans la configuration ou PHANOS_NO_LSP=1.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FIRST_WAIT = 12.0  # premier fichier : le serveur indexe le projet
WAIT = 4.0
SETTLE = 0.4  # un serveur publie parfois en plusieurs fois (syntaxe puis types)
MAX_SHOWN = 20


@dataclass(frozen=True)
class ServerSpec:
    id: str
    extensions: tuple[str, ...]
    command: tuple[str, ...]
    roots: tuple[str, ...]
    language: str
    first_wait: float = 0.0  # 0 : délais par défaut (FIRST_WAIT, WAIT)
    wait: float = 0.0
    settle: float = 0.0  # après une publication vide, attente d'une seconde passe (0 : SETTLE)


# Ordre = préférence : pour Python, pyright (types) avant ruff (lint et syntaxe).
SERVERS = (
    ServerSpec("pyright", (".py", ".pyi"), ("pyright-langserver", "--stdio"), ("pyproject.toml", "setup.py", ".git"), "python"),
    ServerSpec("basedpyright", (".py", ".pyi"), ("basedpyright-langserver", "--stdio"), ("pyproject.toml", ".git"), "python"),
    ServerSpec("ruff", (".py", ".pyi"), ("ruff", "server"), ("pyproject.toml", "ruff.toml", ".git"), "python"),
    ServerSpec(
        "typescript",
        (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"),
        ("typescript-language-server", "--stdio"),
        ("tsconfig.json", "package.json", ".git"),
        "typescript",
    ),
    ServerSpec("gopls", (".go",), ("gopls",), ("go.mod", ".git"), "go"),
    # Diagnostics de cargo check : ~30 s à froid, quelques secondes ensuite.
    ServerSpec("rust-analyzer", (".rs",), ("rust-analyzer",), ("Cargo.toml",), "rust", first_wait=60.0, wait=20.0, settle=8.0),
    ServerSpec("clangd", (".c", ".h", ".cc", ".cpp", ".hpp"), ("clangd",), ("compile_commands.json", ".git"), "cpp"),
)  # fmt: skip

_LANG_IDS = {".tsx": "typescriptreact", ".jsx": "javascriptreact", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".c": "c", ".h": "c"}  # fmt: skip


def _which(cmd: str) -> str | None:
    found = shutil.which(cmd)
    if found:
        return found
    for extra in (Path.home() / "go" / "bin", Path.home() / ".cargo" / "bin", Path.home() / ".local" / "bin"):
        if (extra / cmd).is_file() and os.access(extra / cmd, os.X_OK):
            return str(extra / cmd)
    return None


def server_for(path: Path) -> tuple[ServerSpec, str] | None:
    for spec in SERVERS:
        if path.suffix.lower() in spec.extensions and (exe := _which(spec.command[0])):
            return spec, exe
    return None


def _root(spec: ServerSpec, path: Path, project: Path) -> Path:
    for d in [path.parent, *path.parent.parents]:
        if any((d / m).exists() for m in spec.roots):
            return d
        if d == project:
            break
    return project


class LspClient:
    def __init__(self, spec: ServerSpec, exe: str, root: Path) -> None:
        self.spec, self.exe, self.root = spec, exe, root
        self.proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._versions: dict[str, int] = {}
        self.diagnostics: dict[str, list[dict[str, Any]]] = {}
        self._published: dict[str, asyncio.Event] = {}
        self._reader: asyncio.Task[None] | None = None
        self.dead = False
        self.capabilities: dict[str, Any] = {}
        self._pub_seq: dict[str, int] = {}
        self._quiescent = asyncio.Event()  # serveur au repos (rust-analyzer)
        self._reports_status = False
        self._refresh = asyncio.Event()  # `workspace/diagnostic/refresh` : nouveaux résultats disponibles

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            self.exe,
            *self.spec.command[1:],
            cwd=str(self.root),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        self._reader = asyncio.create_task(self._read_loop())
        uri = self.root.as_uri()
        init = await asyncio.wait_for(
            self.request(
                "initialize",
                {
                    "processId": os.getpid(),
                    "rootUri": uri,
                    "workspaceFolders": [{"uri": uri, "name": self.root.name}],
                    "capabilities": {
                        "textDocument": {
                            "synchronization": {"didSave": True},
                            "publishDiagnostics": {"relatedInformation": False},
                            "diagnostic": {"dynamicRegistration": False},
                        },
                        "workspace": {"configuration": True, "workspaceFolders": True},
                        # rust-analyzer : signale la fin de l'indexation (`quiescent`).
                        "experimental": {"serverStatusNotification": True},
                    },
                },
            ),
            timeout=30,
        )
        self.capabilities = (init or {}).get("capabilities") or {}
        await self.notify("initialized", {})

    async def _send(self, msg: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None or self.dead:
            raise ConnectionError("serveur LSP arrêté")
        body = json.dumps({"jsonrpc": "2.0", **msg}).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        await self.proc.stdin.drain()

    async def request(self, method: str, params: Any) -> Any:
        self._id += 1
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[self._id] = fut
        await self._send({"id": self._id, "method": method, "params": params})
        return await fut

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"method": method, "params": params})

    async def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        out = self.proc.stdout
        try:
            while True:
                length = 0
                while True:
                    line = await out.readline()
                    if not line:
                        raise EOFError
                    line = line.strip()
                    if not line:
                        break
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                msg = json.loads(await out.readexactly(length))
                await self._dispatch(msg)
        except (EOFError, asyncio.IncompleteReadError, ValueError, ConnectionError, OSError):
            pass
        finally:
            self.dead = True
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("serveur LSP arrêté"))

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        if "id" in msg and "method" not in msg:  # réponse
            fut = self._pending.pop(msg["id"], None)
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(RuntimeError(str(msg["error"].get("message"))))
                else:
                    fut.set_result(msg.get("result"))
            return
        method = msg.get("method")
        if "id" in msg:  # requête du serveur : réponses neutres
            result: Any = None
            if method == "workspace/configuration":
                result = [None] * len((msg.get("params") or {}).get("items") or [])
            elif method == "workspace/diagnostic/refresh":
                self._refresh.set()
            elif method == "workspace/workspaceFolders":
                result = [{"uri": self.root.as_uri(), "name": self.root.name}]
            with contextlib.suppress(ConnectionError, OSError):
                await self._send({"id": msg["id"], "result": result})
            return
        if method == "experimental/serverStatus":
            self._reports_status = True
            if (msg.get("params") or {}).get("quiescent"):
                self._quiescent.set()
            else:
                self._quiescent.clear()
            return
        if method == "textDocument/publishDiagnostics":
            params = msg.get("params") or {}
            uri = str(params.get("uri") or "")
            self.diagnostics[uri] = list(params.get("diagnostics") or [])
            self._pub_seq[uri] = self._pub_seq.get(uri, 0) + 1
            self._published.setdefault(uri, asyncio.Event()).set()

    async def open(self, path: Path, text: str) -> None:
        """Ouvre le document sans attendre de diagnostic (préchauffage)."""
        uri = path.as_uri()
        if uri in self._versions:
            return
        self._versions[uri] = 1
        lang = _LANG_IDS.get(path.suffix.lower(), self.spec.language)
        doc = {"uri": uri, "languageId": lang, "version": 1, "text": text}
        await self.notify("textDocument/didOpen", {"textDocument": doc})

    async def check(self, path: Path, text: str) -> list[dict[str, Any]]:
        uri = path.as_uri()
        first = uri not in self._versions
        event = self._published.setdefault(uri, asyncio.Event())
        event.clear()
        start = self._pub_seq.get(uri, 0)
        version = self._versions.get(uri, 0) + 1
        self._versions[uri] = version
        if first:
            lang = _LANG_IDS.get(path.suffix.lower(), self.spec.language)
            doc = {"uri": uri, "languageId": lang, "version": version, "text": text}
            await self.notify("textDocument/didOpen", {"textDocument": doc})
        else:
            await self.notify(
                "textDocument/didChange",
                {"textDocument": {"uri": uri, "version": version}, "contentChanges": [{"text": text}]},
            )
        await self.notify("textDocument/didSave", {"textDocument": {"uri": uri}, "text": text})
        pull = bool(self.capabilities.get("diagnosticProvider"))
        pulled: list[dict[str, Any]] = []
        if pull:
            # Réponse directe du serveur ; les publications spontanées (ex. cargo check) ne sont
            # attendues que brièvement.
            self._refresh.clear()
            limit = (self.spec.first_wait or FIRST_WAIT) if first else (self.spec.wait or WAIT)
            if first:
                # Document jamais ouvert : laisser le serveur indexer avant de demander (sinon : vide).
                await asyncio.sleep(0.2)
                if self._reports_status:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._quiescent.wait(), timeout=limit)
            pulled = await self._pull(uri, limit)
            if not pulled:
                # Réponse vide : peut-être une analyse pas encore prête. Le serveur signale la fin par
                # un refresh (ou une publication) ; on redemande alors une fois.
                wait = limit if first else (self.spec.settle or SETTLE)
                waiters = [asyncio.ensure_future(self._refresh.wait()), asyncio.ensure_future(event.wait())]
                done, pending = await asyncio.wait(waiters, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                for w in pending:
                    w.cancel()
                if done:
                    pulled = await self._pull(uri, limit)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), timeout=SETTLE)
        else:
            with contextlib.suppress(TimeoutError):
                limit = (self.spec.first_wait or FIRST_WAIT) if first else (self.spec.wait or WAIT)
                await asyncio.wait_for(event.wait(), timeout=limit)
                # Laisser arriver une éventuelle seconde publication (ex. types après la syntaxe).
                event.clear()
                empty = not self.diagnostics.get(uri)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout=(self.spec.settle or SETTLE) if empty else SETTLE)
        # Une publication antérieure à la modification décrit l'ancien contenu : ignorée.
        pushed = self.diagnostics.get(uri, []) if self._pub_seq.get(uri, 0) > start else []
        seen, merged = set(), []
        for d in [*pulled, *pushed]:
            key = ((d.get("range") or {}).get("start", {}).get("line"), str(d.get("message")))
            if key not in seen:
                seen.add(key)
                merged.append(d)
        return merged

    async def _pull(self, uri: str, timeout: float) -> list[dict[str, Any]]:
        """Diagnostics à la demande (LSP 3.17) : immédiats, sans attendre une publication."""
        try:
            res = await asyncio.wait_for(
                self.request("textDocument/diagnostic", {"textDocument": {"uri": uri}}), timeout=timeout
            )
        except (TimeoutError, RuntimeError, ConnectionError):
            return []
        return list((res or {}).get("items") or []) if isinstance(res, dict) else []

    async def close(self) -> None:
        if self.proc is None:
            return
        if not self.dead:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.request("shutdown", None), timeout=2)
                await self.notify("exit", None)
        with contextlib.suppress(ProcessLookupError):
            if self.proc.returncode is None:
                os.killpg(self.proc.pid, 9)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.proc.wait(), timeout=2)
        if self._reader:
            self._reader.cancel()


def format_diagnostics(path_label: str, diags: list[dict[str, Any]], server: str) -> str:
    """Erreurs (et avertissements s'il n'y a pas d'erreur) en texte compact pour le modèle."""
    errors = [d for d in diags if d.get("severity", 1) == 1]
    shown = errors or [d for d in diags if d.get("severity") == 2]
    if not shown:
        return ""
    kind = "erreur(s)" if errors else "avertissement(s)"
    lines = [f"Diagnostics {server} : {len(shown)} {kind} dans {path_label}"]
    for d in shown[:MAX_SHOWN]:
        start = (d.get("range") or {}).get("start") or {}
        code = f" [{d['code']}]" if d.get("code") not in (None, "") else ""
        msg = " ".join(str(d.get("message") or "").split())
        lines.append(f"  ligne {int(start.get('line', 0)) + 1}, col {int(start.get('character', 0)) + 1}{code} : {msg}")
    if len(shown) > MAX_SHOWN:
        lines.append(f"  … {len(shown) - MAX_SHOWN} de plus")
    return "\n".join(lines)


class LspManager:
    def __init__(self, project_dir: str, enabled: bool = True) -> None:
        self.project = Path(project_dir).resolve()
        self.enabled = enabled and not os.environ.get("PHANOS_NO_LSP")
        self._clients: dict[tuple[str, str], LspClient] = {}
        self._broken: set[tuple[str, str]] = set()
        self._lock = asyncio.Lock()
        self._warming: set[asyncio.Future[None]] = set()

    async def _client(self, path: Path) -> LspClient | None:
        found = server_for(path)
        if found is None:
            return None
        spec, exe = found
        root = _root(spec, path, self.project)
        key = (spec.id, str(root))
        async with self._lock:
            client = self._clients.get(key)
            if client is not None and not client.dead:
                return client
            if key in self._broken:
                return None
            client = LspClient(spec, exe, root)
            try:
                await client.start()
            except (OSError, TimeoutError, ConnectionError, RuntimeError):
                await client.close()
                self._broken.add(key)
                return None
            self._clients[key] = client
            return client

    async def diagnose(self, path: Path) -> str:
        """Diagnostics du fichier tel qu'il est sur le disque ; chaîne vide si rien à signaler."""
        if not self.enabled:
            return ""
        try:
            client = await self._client(path)
            if client is None:
                return ""
            text = path.read_text(encoding="utf-8", errors="replace")
            diags = await client.check(path, text)
        except (OSError, ConnectionError, RuntimeError):
            return ""
        try:
            label = str(path.relative_to(self.project))
        except ValueError:
            label = str(path)
        return format_diagnostics(label, diags, client.spec.id)

    def warm(self, path: Path) -> None:
        """Démarre en arrière-plan le serveur du fichier (lu par l'agent, donc sans doute bientôt
        modifié) : l'indexation à froid ne retardera pas la première écriture."""
        if not self.enabled or server_for(path) is None:
            return

        async def run() -> None:
            with contextlib.suppress(Exception):
                client = await self._client(path)
                if client is not None:
                    await client.open(path, path.read_text(encoding="utf-8", errors="replace"))

        task = asyncio.ensure_future(run())
        self._warming.add(task)
        task.add_done_callback(self._warming.discard)

    def active(self) -> list[str]:
        return [f"{c.spec.id} ({c.root})" for c in self._clients.values() if not c.dead]

    async def close(self) -> None:
        for task in list(self._warming):
            task.cancel()
        clients, self._clients = list(self._clients.values()), {}
        await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
