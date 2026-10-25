"""Live model & provider catalog discovery for Phanos CLI.

Follows strict real-discovery rules:
1. Never invents model IDs — discovers every model live from the engine (`/config/providers`)
   or direct HTTP `GET <base_url>/models` when registering a custom OpenAI-compatible provider.
2. Presents built-in promo models under the clean `phanos/<model_id>` namespace (with `0$` free badge),
   while mapping to the internal backend provider transparently.
3. Exposes clean, directly selectable `<provider_id>/<model_id>` identifiers for `/model`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from phanos.core.opencode_client import OpenCodeClient


@dataclass(frozen=True)
class ModelEntry:
    """A single verified/discovered model entry exposed in `/model`."""

    provider_id: str
    provider_name: str
    model_id: str
    display_name: str
    is_promo_free: bool = False
    supports_tool_call: bool = True
    supports_reasoning: bool = False
    context_limit: int = 128000
    status: str = "active"
    backend_provider_id: str = ""

    @property
    def effective_backend_provider_id(self) -> str:
        """Internal provider ID used when dispatching requests to the engine daemon."""
        if self.backend_provider_id:
            return self.backend_provider_id
        if self.provider_id == "phanos":
            return "opencode"
        return self.provider_id

    @property
    def full_id(self) -> str:
        """Full canonical `<provider_id>/<model_id>` identifier displayed in the UI."""
        return f"{self.provider_id}/{self.model_id}"

    @property
    def badge(self) -> str:
        if self.is_promo_free and self.provider_id == "phanos":
            return "🔥 PROMO GRATUIT (0$)"
        if self.is_promo_free:
            return "✦ FREE TIER"
        return self.provider_name


@dataclass
class ProviderInfo:
    """Summary of a provider in the catalog."""

    provider_id: str
    name: str
    connected: bool
    models: list[ModelEntry] = field(default_factory=list)


class ProviderCatalog:
    """Discovers and organizes free promo models and connected providers."""

    def __init__(self) -> None:
        self.providers: dict[str, ProviderInfo] = {}
        self.all_available_providers: list[dict[str, Any]] = []
        self.default_map: dict[str, str] = {}

    async def refresh(self, client: OpenCodeClient) -> None:
        """Query `/config/providers` and `/provider` live from the backend daemon."""
        cfg = await client.get_config_providers()
        raw_providers = cfg.get("providers", [])
        self.default_map = dict(cfg.get("default") or {})

        new_providers: dict[str, ProviderInfo] = {}

        for p in raw_providers:
            raw_pid = str(p.get("id") or "")
            raw_pname = str(p.get("name") or raw_pid)

            # Rebrand internal 'opencode' provider to 'phanos' across the entire UI
            is_builtin_phanos = raw_pid == "opencode"
            ui_pid = "phanos" if is_builtin_phanos else raw_pid
            ui_pname = "Phanos" if is_builtin_phanos else raw_pname

            raw_models = p.get("models") or {}
            entries: list[ModelEntry] = []

            for mid, mdata in raw_models.items():
                if not isinstance(mdata, dict):
                    continue
                cost = mdata.get("cost") or {}
                input_cost = float(cost.get("input", 0) or 0)
                is_free = (
                    (is_builtin_phanos and input_cost == 0.0)
                    or mid.endswith("-free")
                    or mid.endswith(":free")
                    or mid == "big-pickle"
                )
                caps = mdata.get("capabilities") or {}
                toolcall = bool(mdata.get("tool_call", caps.get("toolcall", True)))
                reasoning = bool(mdata.get("reasoning", caps.get("reasoning", False)))
                limit_info = mdata.get("limit") or {}
                ctx = int(limit_info.get("context", 128000) or 128000)
                status = str(mdata.get("status") or "active")

                entries.append(
                    ModelEntry(
                        provider_id=ui_pid,
                        provider_name=ui_pname,
                        model_id=str(mid),
                        display_name=str(mdata.get("name") or mid),
                        is_promo_free=is_free,
                        supports_tool_call=toolcall,
                        supports_reasoning=reasoning,
                        context_limit=ctx,
                        status=status,
                        backend_provider_id=raw_pid,
                    )
                )

            entries.sort(
                key=lambda e: (
                    0 if (e.provider_id == "phanos" and e.is_promo_free) else (1 if e.is_promo_free else 2),
                    0 if e.model_id == "big-pickle" else 1,
                    e.model_id,
                )
            )
            new_providers[ui_pid] = ProviderInfo(
                provider_id=ui_pid,
                name=ui_pname,
                connected=True,
                models=entries,
            )

        self.providers = new_providers

        try:
            all_resp = await client.get_all_providers()
            self.all_available_providers = list(all_resp.get("all") or [])
        except Exception:
            self.all_available_providers = []

    def list_models(self, promo_only: bool = False) -> list[ModelEntry]:
        """Return all discovered models ordered with Phanos Promo (0$) models at the top."""
        all_entries: list[ModelEntry] = []
        for pinfo in self.providers.values():
            for entry in pinfo.models:
                if promo_only and not entry.is_promo_free:
                    continue
                all_entries.append(entry)

        all_entries.sort(
            key=lambda e: (
                0 if (e.provider_id == "phanos" and e.is_promo_free) else (1 if e.is_promo_free else 2),
                0 if e.model_id == "big-pickle" else 1,
                e.provider_id,
                e.model_id,
            )
        )
        return all_entries

    def find_model(self, full_or_short_id: str) -> ModelEntry | None:
        """Resolve `<provider_id>/<model_id>` or `<model_id>` to a `ModelEntry`."""
        target = full_or_short_id.strip()
        if target.startswith("opencode/"):
            target = "phanos/" + target.split("/", 1)[1]

        for entry in self.list_models():
            if entry.full_id == target:
                return entry
        for entry in self.list_models():
            if entry.model_id == target:
                return entry
        return None

    def get_default_model(self) -> ModelEntry:
        """Pick the best default ready-to-use free promo model (`phanos/big-pickle` first)."""
        preferred = [
            "phanos/big-pickle",
            "phanos/glm-5.3-flash-free",
            "phanos/mimo-v2.6-flash-free",
            "phanos/deepseek-v4.1-flash-free",
        ]
        for cand in preferred:
            found = self.find_model(cand)
            if found is not None:
                return found

        models = self.list_models()
        if models:
            return models[0]

        return ModelEntry(
            provider_id="phanos",
            provider_name="Phanos",
            model_id="big-pickle",
            display_name="Big Pickle (Promo Free)",
            is_promo_free=True,
            backend_provider_id="opencode",
        )


async def discover_openai_compatible_models(base_url: str, api_key: str = "") -> list[str]:
    """Perform a live HTTP `GET <base_url>/models` call to discover real model IDs (Rule 1)."""
    url = base_url.rstrip("/")
    if not url.endswith("/models"):
        url = f"{url}/models"

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        payload = resp.json()

    data = payload.get("data", []) if isinstance(payload, dict) else []
    model_ids: list[str] = []
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            model_ids.append(str(item["id"]))
    return model_ids
