"""`phanos serve` : API HTTP locale (JSON + SSE) au-dessus du moteur embarqué.

Permet de piloter Phanos depuis un éditeur, un script ou une autre interface. Aucune dépendance
supplémentaire : serveur HTTP/1.1 minimal sur asyncio. Écoute sur 127.0.0.1 par défaut. Un jeton est
toujours exigé : ``--token``, ``PHANOS_SERVER_TOKEN``, sinon un jeton tiré au démarrage.

Routes :
  GET    /health                         état et version
  GET    /models                         modèles découverts
  GET    /sessions                       sessions du dossier
  POST   /sessions                       {"title"?} → crée une session
  GET    /sessions/{id}                  infos + messages
  DELETE /sessions/{id}                  supprime
  POST   /sessions/{id}/prompt           {"text", "model"?: "provider/modele", "agent"?} → 202
  POST   /sessions/{id}/abort            interrompt la génération
  GET    /sessions/{id}/export?format=md export Markdown ou JSON
  POST   /permissions/{id}               {"reply": "once" | "always" | "reject"}
  GET    /events                         flux SSE de tous les événements du moteur
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
from typing import Any
from urllib.parse import parse_qs, urlsplit

from phanos import __version__
from phanos.core.providers import ProviderCatalog
from phanos.engine import PhanosEngine

MAX_BODY = 2 * 1024 * 1024
REASONS = {
    200: "OK",
    201: "Created",
    202: "Accepted",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    500: "Internal Server Error",
}


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class PhanosServer:
    def __init__(self, project_dir: str, token: str | None = None) -> None:
        self.engine = PhanosEngine(project_dir=project_dir)
        self.catalog = ProviderCatalog()
        self.token = token

    # ------------------------------------------------------------------ transport
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)}
            length = int(headers.get("content-length") or 0)
            if length > MAX_BODY:
                raise HttpError(413, "Corps de requête trop volumineux.")
            if length < 0:
                raise HttpError(400, "Content-Length invalide.")
            raw = await asyncio.wait_for(reader.readexactly(length), timeout=30) if length else b""
            self._authorize(headers)
            url = urlsplit(target)
            body = json.loads(raw) if raw else {}
            if url.path == "/events" and method == "GET":
                await self._sse(reader, writer)
                return
            status, payload = await self.route(method, url.path, parse_qs(url.query), body)
            await self._send(writer, status, payload)
        except HttpError as exc:
            await self._send(writer, exc.status, {"error": str(exc)})
        except (json.JSONDecodeError, ValueError) as exc:
            await self._send(writer, 400, {"error": f"Requête invalide : {exc}"})
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:  # erreur interne : on répond quand même
            await self._send(writer, 500, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _authorize(self, headers: dict[str, str]) -> None:
        # Un navigateur envoie toujours `Origin` sur une requête cross-origin : une page web
        # ne doit jamais piloter l'agent (CSRF vers localhost).
        if headers.get("origin"):
            raise HttpError(403, "Requêtes depuis un navigateur refusées.")
        if not self.token:
            # Sans jeton, seul un Host local est accepté (protection contre le DNS rebinding).
            host = headers.get("host", "")
            name = host.rsplit("]", 1)[0].lstrip("[") if host.startswith("[") else host.split(":", 1)[0]
            if name not in ("127.0.0.1", "localhost", "::1"):
                raise HttpError(403, "Hôte non local refusé (utilisez un jeton).")
            return
        given = headers.get("authorization", "").removeprefix("Bearer ").strip()
        # Comparaison en octets : compare_digest refuse les chaînes non ASCII (sinon erreur 500).
        if not hmac.compare_digest(given.encode("utf-8", "surrogateescape"), self.token.encode("utf-8")):
            raise HttpError(401, "Jeton manquant ou invalide (en-tête Authorization: Bearer …).")

    async def _send(self, writer: asyncio.StreamWriter, status: int, payload: Any) -> None:
        if isinstance(payload, str):
            data, ctype = payload.encode(), "text/markdown; charset=utf-8"
        else:
            data, ctype = json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8"
        writer.write(
            f"HTTP/1.1 {status} {REASONS.get(status, '')}\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()

    async def _sse(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\n"
            b"Connection: keep-alive\r\n\r\n: connecte\n\n"
        )
        await writer.drain()
        # Client parti sans qu'aucun évènement ne soit envoyé : on le détecte (EOF) pour
        # libérer son abonnement, sinon sa file d'évènements grossirait indéfiniment.
        me = asyncio.current_task()

        async def watch() -> None:
            await reader.read()
            if me:
                me.cancel()

        watcher = asyncio.create_task(watch())
        try:
            await self._sse_loop(writer)
        except asyncio.CancelledError:
            if not watcher.done():
                raise
        finally:
            watcher.cancel()

    async def _sse_loop(self, writer: asyncio.StreamWriter) -> None:
        async for event in self.engine.stream_events():
            payload = event.get("payload") or {}
            writer.write(
                f"event: {payload.get('type', 'message')}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
            )
            await writer.drain()

    # ------------------------------------------------------------------ routes
    async def route(self, method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, Any]:
        parts = [p for p in path.split("/") if p]
        eng = self.engine
        if parts == ["health"]:
            return 200, {"ok": True, "version": __version__, "project": eng.project_dir}
        if parts == ["models"]:
            return 200, [{"id": m.full_id, "free": m.is_promo_free} for m in self.catalog.list_models()]
        if parts == ["sessions"]:
            if method == "GET":
                return 200, await eng.list_sessions()
            if method == "POST":
                return 201, await eng.create_session(body.get("title"))
        if len(parts) >= 2 and parts[0] == "sessions":
            sid = parts[1]
            if eng.store.load(sid) is None and sid not in eng.sessions:
                raise HttpError(404, f"Session introuvable : {sid}")
            action = parts[2] if len(parts) > 2 else ""
            if not action and method == "GET":
                return 200, {**eng.session_info(sid), "messages": eng.history(sid)}
            if not action and method == "DELETE":
                eng.delete_session(sid)
                return 200, {"deleted": sid}
            if action == "prompt" and method == "POST":
                text = str(body.get("text") or "").strip()
                if not text:
                    raise HttpError(400, "Le champ `text` est requis.")
                provider, model = self._model(body.get("model"))
                try:
                    await eng.send_prompt_async(sid, text, provider, model, agent=body.get("agent"))
                except RuntimeError as exc:
                    raise HttpError(409, str(exc)) from exc
                return 202, {"accepted": True, "session": sid, "model": f"{provider}/{model}"}
            if action == "abort" and method == "POST":
                return 200, {"aborted": await eng.abort_session(sid)}
            if action == "export" and method == "GET":
                fmt = (query.get("format") or ["md"])[0]
                text = eng.export_session(sid, "json" if fmt == "json" else "md")
                return 200, json.loads(text) if fmt == "json" else text
        if len(parts) == 2 and parts[0] == "permissions" and method == "POST":
            reply = str(body.get("reply") or "once")
            if reply not in ("once", "always", "reject"):
                raise HttpError(400, "`reply` doit valoir once, always ou reject.")
            return 200, {"ok": await eng.reply_permission(parts[1], reply)}
        raise HttpError(404 if method in ("GET", "POST", "DELETE") else 405, f"Route inconnue : {method} {path}")

    def _model(self, requested: Any) -> tuple[str, str]:
        if requested:
            found = self.catalog.find_model(str(requested))
            if found:
                return found.effective_backend_provider_id, found.model_id
            if "/" in str(requested):
                pid, mid = str(requested).split("/", 1)
                return pid, mid
            raise HttpError(400, f"Modèle inconnu : {requested}")
        m = self.catalog.get_default_model()
        return m.effective_backend_provider_id, m.model_id


async def serve(project_dir: str, host: str, port: int, token: str | None) -> None:
    token = token or os.environ.get("PHANOS_SERVER_TOKEN") or None
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        raise SystemExit("Refusé : écouter hors de la machine locale exige un jeton (--token ou PHANOS_SERVER_TOKEN).")
    # Sans jeton, tout programme local (dont une commande lancée par l'agent) pourrait approuver
    # les permissions. Le jeton tiré ici n'est écrit nulle part, seulement affiché.
    generated = None if token else secrets.token_urlsafe(24)
    token = token or generated
    app = PhanosServer(project_dir, token)
    await app.engine.ensure_server()
    await app.catalog.refresh(app.engine)
    server = await asyncio.start_server(app.handle, host, port)
    print(f"Phanos {__version__} — API sur http://{host}:{port}  (projet {app.engine.project_dir})")
    print(f"   Jeton de cette session : {generated}" if generated else "   Jeton requis.")
    print("   En-tête : Authorization: Bearer <jeton>. Ctrl+C pour arrêter.", flush=True)
    async with server:
        await server.serve_forever()
