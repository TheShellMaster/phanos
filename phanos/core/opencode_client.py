"""Async HTTP + SSE client bridging Phanos TUI to `opencode serve` (`v1.19+`).

By driving `opencode serve` directly, Phanos inherits OpenCode's entire battle-tested tool
suite (`bash`, `read`, `write`, `edit`, `apply_patch`, `grep`, `glob`, `todowrite`, `task`,
`webfetch`, LSP, MCP) AND OpenCode Zen's `x-opencode-*` request signing for 0$ promo models.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import os
import socket
import subprocess
from typing import Any

import httpx


def load_user_dotenv_files(project_dir: str) -> dict[str, str]:
    """Load environment variables from `~/.env` and `<project_dir>/.env` into a copy of `os.environ`."""
    env = os.environ.copy()
    candidates = [
        os.path.expanduser("~/.env"),
        os.path.join(project_dir, ".env"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    if line.startswith("export "):
                        line = line[7:].strip()
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and key not in env:
                        env[key] = val
        except OSError:
            pass
    return env


def find_free_port(preferred: int = 14096) -> int:
    """Return `preferred` if available or already running `opencode serve`, else an ephemeral free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class OpenCodeClient:
    """Manages the `opencode serve` daemon lifecycle and exposes async HTTP + SSE methods."""

    def __init__(
        self,
        project_dir: str | None = None,
        port: int | None = None,
        hostname: str = "127.0.0.1",
        opencode_bin: str = "opencode",
    ) -> None:
        self.project_dir = os.path.abspath(project_dir or os.getcwd())
        self.hostname = hostname
        self.port = port or find_free_port(14096)
        self.opencode_bin = opencode_bin
        self.base_url = f"http://{self.hostname}:{self.port}"
        self._proc: subprocess.Popen[bytes] | None = None
        self._client: httpx.AsyncClient | None = None
        self._owns_server: bool = False

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(45.0, connect=10.0),
            )
        return self._client

    async def ensure_server(self) -> dict[str, Any]:
        """Connect to an existing `opencode serve` on `self.port` or spawn a new daemon."""
        try:
            r = await self.client.get("/global/health", timeout=1.5)
            if r.status_code == 200:
                return dict(r.json())
        except Exception:
            pass

        env = load_user_dotenv_files(self.project_dir)
        self._proc = subprocess.Popen(
            [
                self.opencode_bin,
                "serve",
                "--hostname",
                self.hostname,
                "--port",
                str(self.port),
            ],
            cwd=self.project_dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._owns_server = True

        for _ in range(50):
            try:
                r = await self.client.get("/global/health", timeout=2.0)
                if r.status_code == 200:
                    return dict(r.json())
            except Exception:
                await asyncio.sleep(0.2)

        raise RuntimeError(f"Failed to start `opencode serve` on {self.base_url}")

    async def close(self) -> None:
        """Close the HTTP client and terminate the child `opencode serve` daemon if owned."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._owns_server and self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    async def get_config_providers(self) -> dict[str, Any]:
        """Return connected providers and their models via `GET /config/providers`."""
        r = await self.client.get(
            "/config/providers",
            params={"directory": self.project_dir},
        )
        r.raise_for_status()
        return dict(r.json())

    async def get_all_providers(self) -> dict[str, Any]:
        """Return full provider registry (`all`, `connected`, `default`) via `GET /provider`."""
        r = await self.client.get(
            "/provider",
            params={"directory": self.project_dir},
        )
        r.raise_for_status()
        return dict(r.json())

    async def list_sessions(self) -> list[dict[str, Any]]:
        """List sessions for `self.project_dir`."""
        r = await self.client.get(
            "/session",
            params={"directory": self.project_dir},
        )
        r.raise_for_status()
        data = r.json()
        return list(data) if isinstance(data, list) else []

    async def create_session(self, title: str | None = None) -> dict[str, Any]:
        """Create a new OpenCode session in `self.project_dir`."""
        payload: dict[str, Any] = {}
        if title:
            payload["title"] = title
        r = await self.client.post(
            "/session",
            params={"directory": self.project_dir},
            json=payload,
        )
        r.raise_for_status()
        return dict(r.json())

    async def get_messages(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch messages and parts for a session."""
        r = await self.client.get(
            f"/session/{session_id}/message",
            params={"directory": self.project_dir, "limit": limit},
        )
        r.raise_for_status()
        data = r.json()
        return list(data) if isinstance(data, list) else []

    async def send_prompt_async(
        self,
        session_id: str,
        text: str,
        provider_id: str,
        model_id: str,
        agent: str = "build",
    ) -> None:
        """Dispatch an asynchronous user prompt to `session_id` (`POST /session/{id}/prompt_async`)."""
        body: dict[str, Any] = {
            "model": {
                "providerID": provider_id,
                "modelID": model_id,
            },
            "agent": agent,
            "parts": [
                {
                    "type": "text",
                    "text": text,
                }
            ],
        }
        r = await self.client.post(
            f"/session/{session_id}/prompt_async",
            params={"directory": self.project_dir},
            json=body,
        )
        r.raise_for_status()

    async def abort_session(self, session_id: str) -> bool:
        """Abort the currently running generation/tool loop in `session_id`."""
        try:
            r = await self.client.post(
                f"/session/{session_id}/abort",
                params={"directory": self.project_dir},
                json={},
            )
            return r.status_code == 200
        except Exception:
            return False

    async def reply_permission(self, request_id: str, reply: str = "once") -> bool:
        """Reply to a `permission.asked` event (`once`, `always`, `reject`)."""
        try:
            r = await self.client.post(
                f"/permission/{request_id}/reply",
                params={"directory": self.project_dir},
                json={"reply": reply},
            )
            return r.status_code == 200
        except Exception:
            return False

    async def set_provider_api_key(self, provider_id: str, api_key: str) -> bool:
        """Save an API key for `provider_id` in OpenCode's auth store (`PUT /auth/{providerID}`) and reload."""
        r = await self.client.put(
            f"/auth/{provider_id}",
            params={"directory": self.project_dir},
            json={"type": "api", "key": api_key},
        )
        r.raise_for_status()
        await self.client.post("/instance/dispose", params={"directory": self.project_dir})
        return True

    async def add_custom_openai_provider(
        self,
        provider_id: str,
        display_name: str,
        base_url: str,
        api_key: str,
        model_ids: list[str],
    ) -> bool:
        """Register or update an OpenAI-compatible provider in OpenCode config and store its API key."""
        if api_key:
            await self.set_provider_api_key(provider_id, api_key)

        models_map = {mid: {"name": mid} for mid in model_ids if mid.strip()}
        patch_body = {
            "provider": {
                provider_id: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": display_name or provider_id,
                    "options": {
                        "baseURL": base_url,
                        **({"apiKey": api_key} if api_key else {}),
                    },
                    "models": models_map,
                }
            }
        }
        r = await self.client.patch(
            "/config",
            params={"directory": self.project_dir},
            json=patch_body,
        )
        r.raise_for_status()
        await self.client.post("/instance/dispose", params={"directory": self.project_dir})
        return True

    async def get_mcp_status(self) -> dict[str, Any]:
        """Return MCP servers status via `GET /mcp`."""
        try:
            r = await self.client.get("/mcp", params={"directory": self.project_dir})
            if r.status_code == 200:
                return dict(r.json())
        except Exception:
            pass
        return {}

    async def stream_events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed SSE events from `GET /global/event` with automatic reconnect."""
        timeout = httpx.Timeout(None, connect=10.0)
        async with httpx.AsyncClient(base_url=self.base_url, timeout=timeout) as sse_client:
            while True:
                try:
                    async with sse_client.stream("GET", "/global/event") as response:
                        async for line in response.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw_json = line[5:].strip()
                            if not raw_json:
                                continue
                            try:
                                event = json.loads(raw_json)
                                if isinstance(event, dict):
                                    yield event
                            except json.JSONDecodeError:
                                continue
                except asyncio.CancelledError:
                    break
                except Exception:
                    await asyncio.sleep(0.5)
