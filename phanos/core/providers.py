"""Catalogue des modèles pour la TUI Phanos.

Aucun identifiant de modèle n'est inventé : tout vient de la découverte `GET /models` faite
par le moteur, ou d'un appel direct lors de l'ajout d'un provider compatible OpenAI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from phanos.engine import PhanosEngine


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
        return self.provider_id

    @property
    def full_id(self) -> str:
        """Full canonical `<provider_id>/<model_id>` identifier displayed in the UI."""
        return f"{self.provider_id}/{self.model_id}"

    @property
    def badge(self) -> str:
        if self.is_promo_free:
            return "✦ GRATUIT"
        return self.provider_name


@dataclass
class ProviderInfo:
    """Summary of a provider in the catalog."""

    provider_id: str
    name: str
    connected: bool
    models: list[ModelEntry] = field(default_factory=list)


class ProviderCatalog:
    """Catalogue des modèles découverts en direct par le moteur Phanos."""

    def __init__(self) -> None:
        self.providers: dict[str, ProviderInfo] = {}
        self.all_available_providers: list[dict[str, Any]] = []
        self.preferred: str = ""

    async def refresh(self, client: PhanosEngine) -> None:
        cfg = await client.get_config_providers()
        new_providers: dict[str, ProviderInfo] = {}
        for p in cfg.get("providers", []):
            pid = str(p.get("id") or "")
            pname = str(p.get("name") or pid)
            entries: list[ModelEntry] = []
            for mid, mdata in (p.get("models") or {}).items():
                if not isinstance(mdata, dict):
                    continue
                cost = mdata.get("cost") or {}
                entries.append(
                    ModelEntry(
                        provider_id=pid,
                        provider_name=pname,
                        model_id=str(mid),
                        display_name=str(mdata.get("name") or mid),
                        is_promo_free=float(cost.get("input", 1) or 0) == 0.0,
                        supports_tool_call=bool(mdata.get("tool_call", True)),
                        supports_reasoning=bool(mdata.get("reasoning", False)),
                        context_limit=int((mdata.get("limit") or {}).get("context", 128000) or 128000),
                    )
                )
            entries.sort(key=lambda e: (not e.is_promo_free, e.model_id))
            new_providers[pid] = ProviderInfo(provider_id=pid, name=pname, connected=True, models=entries)
        self.providers = new_providers
        self.preferred = client.last_model() if hasattr(client, "last_model") else ""
        try:
            self.all_available_providers = list((await client.get_all_providers()).get("all") or [])
        except Exception:
            self.all_available_providers = []

    def list_models(self, promo_only: bool = False) -> list[ModelEntry]:
        """Tous les modèles, gratuits en tête."""
        out = [e for p in self.providers.values() for e in p.models if not promo_only or e.is_promo_free]
        out.sort(key=lambda e: (not e.is_promo_free, e.provider_id, e.model_id))
        return out

    def find_model(self, full_or_short_id: str) -> ModelEntry | None:
        target = full_or_short_id.strip()
        models = self.list_models()
        for entry in models:
            if entry.full_id == target:
                return entry
        for entry in models:
            if entry.model_id == target:
                return entry
        return None

    def get_default_model(self) -> ModelEntry:
        """Dernier modèle utilisé, sinon un modèle gratuit capable d'appeler des outils."""
        if self.preferred:
            found = self.find_model(self.preferred)
            if found is not None:
                return found
        models = self.list_models()
        # Modèles connus pour bien gérer les appels d'outils, par ordre de préférence.
        for wanted in PREFERRED_DEFAULTS:
            found = self.find_model(wanted)
            if found is not None:
                return found
        for provider in ("groq", "openrouter", "ollama-cloud", "ollama"):
            for e in models:
                if e.provider_id == provider and e.is_promo_free and e.supports_tool_call:
                    return e
        for e in models:
            if e.supports_tool_call:
                return e
        if models:
            return models[0]
        return ModelEntry(
            provider_id="aucun",
            provider_name="Aucun provider",
            model_id="connectez-un-provider",
            display_name="Aucun modèle : tapez /provider",
        )


PREFERRED_DEFAULTS = (
    "groq/openai/gpt-oss-120b",
    "groq/moonshotai/kimi-k2-instruct-0905",
    "groq/llama-3.3-70b-versatile",
    "openrouter/qwen/qwen3-coder:free",
    "openrouter/openai/gpt-oss-120b:free",
    "ollama-cloud/gpt-oss:120b",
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
