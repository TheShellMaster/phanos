"""Couche LLM : registre de providers + client de streaming « chat completions » compatible OpenAI.

Tous les providers intégrés parlent le dialecte OpenAI (`/models`, `/chat/completions` avec
`tools` et SSE). Les modèles ne sont jamais inventés : ils sont découverts en direct via
`GET /models` puis mis en cache quelques heures.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from phanos import __version__
from phanos.engine.config import Config, data_dir
from phanos.engine.tools import resolve_tool_name


@dataclass
class ProviderSpec:
    id: str
    name: str
    base_url: str
    env: list[str] = field(default_factory=list)
    key_optional: bool = False
    free_all: bool = False  # offre gratuite pour tous les modèles (ex. Groq)
    model_filter: tuple[str, ...] = ()  # préfixes retenus lors de la découverte
    headers: dict[str, str] = field(default_factory=dict)
    static_models: list[str] = field(default_factory=list)


BUILTIN_PROVIDERS: list[ProviderSpec] = [
    ProviderSpec(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        ["OPENROUTER_API_KEY"],
        headers={"HTTP-Referer": "https://github.com/TheShellMaster/phanos", "X-Title": "Phanos"},
    ),
    ProviderSpec("groq", "Groq", "https://api.groq.com/openai/v1", ["GROQ_API_KEY"], free_all=True),
    ProviderSpec(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        ["OPENAI_API_KEY"],
        model_filter=("gpt-", "o1", "o3", "o4", "chatgpt-", "codex"),
    ),
    ProviderSpec("anthropic", "Anthropic", "https://api.anthropic.com/v1", ["ANTHROPIC_API_KEY"]),
    ProviderSpec("mistral", "Mistral", "https://api.mistral.ai/v1", ["MISTRAL_API_KEY"]),
    ProviderSpec("deepseek", "DeepSeek", "https://api.deepseek.com/v1", ["DEEPSEEK_API_KEY"]),
    ProviderSpec(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    ),
    ProviderSpec("nvidia", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1", ["NVIDIA_API_KEY"]),
    ProviderSpec("ollama-cloud", "Ollama Cloud", "https://ollama.com/v1", ["OLLAMA_API_KEY"]),
    ProviderSpec(
        "ollama", "Ollama (local)", "http://127.0.0.1:11434/v1", ["OLLAMA_LOCAL_KEY"], key_optional=True, free_all=True
    ),
]

CACHE_TTL = 6 * 3600
# Modèles qui ne savent pas converser (audio, voix, image, embeddings, filtres de sécurité).
_NON_CHAT = re.compile(
    r"whisper|tts|orpheus|playai|guard|safeguard|embed|moderation|lyria|dall-e|gpt-image|"
    r"transcribe|realtime|audio|imagen|veo|rerank|distil-whisper",
    re.I,
)


@dataclass
class ModelInfo:
    provider_id: str
    id: str
    name: str
    free: bool = False
    context: int = 128000
    tools: bool = True
    reasoning: bool = False
    price_in: float = 0.0  # dollars par token d'entrée (0 si inconnu ou gratuit)
    price_out: float = 0.0  # dollars par token de sortie


class LLMError(RuntimeError):
    pass


class ProviderRegistry:
    """Résout les providers actifs (clé disponible) et leurs modèles."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.models: dict[str, list[ModelInfo]] = {}

    # --- providers --------------------------------------------------------
    def specs(self) -> dict[str, ProviderSpec]:
        out = {p.id: p for p in BUILTIN_PROVIDERS}
        for pid, raw in self.config.custom_providers().items():
            opts = raw.get("options") or {}
            out[pid] = ProviderSpec(
                id=pid,
                name=str(raw.get("name") or pid),
                base_url=str(opts.get("baseURL") or raw.get("baseURL") or "").rstrip("/"),
                env=list(raw.get("env") or []),
                key_optional=True,
                static_models=list((raw.get("models") or {}).keys()),
            )
        return out

    def key_for(self, spec: ProviderSpec) -> str:
        return self.config.api_key(spec.id, spec.env)

    def connected(self) -> list[ProviderSpec]:
        return [s for s in self.specs().values() if s.base_url and (self.key_for(s) or s.key_optional)]

    # --- découverte -------------------------------------------------------
    def _cache_path(self):
        return data_dir() / "models-cache.json"

    def _load_cache(self) -> dict[str, Any]:
        try:
            return json.loads(self._cache_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    async def refresh(self, force: bool = False) -> None:
        cache = {} if force else self._load_cache()
        now = time.time()
        results: dict[str, list[ModelInfo]] = {}

        async def one(spec: ProviderSpec) -> None:
            hit = cache.get(spec.id)
            if hit and now - float(hit.get("at", 0)) < CACHE_TTL:
                results[spec.id] = [ModelInfo(**m) for m in hit["models"]]
                return
            try:
                results[spec.id] = await self._discover(spec)
            except Exception:
                if hit:  # cache périmé mieux que rien
                    results[spec.id] = [ModelInfo(**m) for m in hit["models"]]
                elif spec.static_models:
                    results[spec.id] = [ModelInfo(spec.id, m, m) for m in spec.static_models]

        await asyncio.gather(*(one(s) for s in self.connected()))
        results = {k: [m for m in v if not _NON_CHAT.search(m.id)] for k, v in results.items()}
        self.models = {k: v for k, v in results.items() if v}
        try:
            payload = {
                pid: {
                    "at": cache.get(pid, {}).get("at", now) if pid in cache else now,
                    "models": [m.__dict__ for m in ms],
                }
                for pid, ms in self.models.items()
            }
            self._cache_path().parent.mkdir(parents=True, exist_ok=True)
            self._cache_path().write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass

    async def _discover(self, spec: ProviderSpec) -> list[ModelInfo]:
        headers = self._headers(spec)
        async with httpx.AsyncClient(timeout=8.0) as http:
            resp = await http.get(f"{spec.base_url}/models", headers=headers)
            resp.raise_for_status()
            payload = resp.json()
        items = payload.get("data") if isinstance(payload, dict) else payload
        out: list[ModelInfo] = []
        for item in items or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            mid = str(item["id"])
            if _NON_CHAT.search(mid) or "text" not in (
                (item.get("architecture") or {}).get("output_modalities") or ["text"]
            ):
                continue
            if spec.model_filter and not mid.startswith(spec.model_filter):
                continue
            pricing = item.get("pricing") or {}
            free = (
                spec.free_all
                or mid.endswith(":free")
                or (str(pricing.get("prompt", "x")) == "0" and str(pricing.get("completion", "x")) == "0")
            )
            params = item.get("supported_parameters")
            tools = ("tools" in params) if isinstance(params, list) else True
            reasoning = ("reasoning" in params) if isinstance(params, list) else False
            ctx = int(item.get("context_length") or item.get("context_window") or 128000)

            def _price(key: str) -> float:
                try:
                    return max(0.0, float(pricing.get(key) or 0))  # noqa: B023
                except (TypeError, ValueError):
                    return 0.0

            out.append(
                ModelInfo(
                    spec.id,
                    mid,
                    str(item.get("name") or mid),
                    free,
                    ctx,
                    tools,
                    reasoning,
                    0.0 if free else _price("prompt"),
                    0.0 if free else _price("completion"),
                )
            )
        out.sort(key=lambda m: (not m.free, m.id))
        return out

    def _headers(self, spec: ProviderSpec) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": f"phanos/{__version__}", **spec.headers}
        key = self.key_for(spec)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if spec.id == "anthropic" and key:
            headers["x-api-key"] = key
            headers["anthropic-version"] = "2023-06-01"
        return headers

    def find(self, provider_id: str, model_id: str) -> ModelInfo | None:
        for m in self.models.get(provider_id, []):
            if m.id == model_id:
                return m
        return None

    # --- génération -------------------------------------------------------
    async def stream_chat(
        self,
        provider_id: str,
        model_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """Produit `("text", str)`, `("reasoning", str)`, `("tool_call", dict)`, `("usage", dict)`, `("finish", str)`."""
        spec = self.specs().get(provider_id)
        if spec is None:
            raise LLMError(f"Provider inconnu : {provider_id}")
        if not self.key_for(spec) and not spec.key_optional:
            raise LLMError(f"Aucune clé API pour {spec.name}. Utilisez /provider.")

        body: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        no_images: set[tuple[str, str]] = self.__dict__.setdefault("_no_images", set())
        if (provider_id, model_id) in no_images and _has_images(messages):
            body["messages"] = _strip_images(messages)
            yield ("notice", NO_VISION_NOTICE)
        no_tools: set[tuple[str, str]] = self.__dict__.setdefault("_no_tools", set())
        if tools and (provider_id, model_id) not in no_tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = temperature

        calls: dict[int, dict[str, Any]] = {}
        slot_of: dict[int, int] = {}  # index annoncé -> emplacement réel
        finish = "stop"
        timeout = httpx.Timeout(300.0, connect=15.0)
        async with httpx.AsyncClient(timeout=timeout) as http:
            waits = 0  # attentes de quota annoncées par le fournisseur : hors budget d'essais
            for attempt in range(MAX_ATTEMPTS + MAX_RATE_WAITS):
                spent = attempt - waits
                received = False
                try:
                    async with http.stream(
                        "POST", f"{spec.base_url}/chat/completions", headers=self._headers(spec), json=body
                    ) as resp:
                        if resp.status_code >= 400:
                            full = (await resp.aread()).decode("utf-8", "ignore")
                            detail = full[:600]
                            if resp.status_code == 400 and _malformed_tool_call(detail):
                                # Nom inventé sans ambiguïté : on exécute l'appel au lieu de tout redemander.
                                if call := _salvage_call(full, body.get("tools")):
                                    calls[0] = call
                                    break
                            if resp.status_code == 400 and "tools" in body and _tools_unsupported(detail):
                                # Modèle sans appels d'outils : on le retient et on continue en simple chat.
                                no_tools.add((provider_id, model_id))
                                body.pop("tools")
                                body.pop("tool_choice", None)
                                continue
                            if resp.status_code in (400, 404, 415, 422) and _has_images(body["messages"]):
                                # Modèle sans vision : les messages d'erreur varient (« content must be a
                                # string », « image input not supported »…). On renvoie la demande sans les
                                # images ; une erreur d'une autre nature réapparaîtra telle quelle.
                                no_images.add((provider_id, model_id))
                                body["messages"] = _strip_images(body["messages"])
                                yield ("notice", NO_VISION_NOTICE)
                                continue
                            if resp.status_code == 400 and _malformed_tool_call(detail) and spent < MAX_ATTEMPTS - 1:
                                # Appel d'outil mal formé par le modèle (outil inventé, JSON cassé) : le
                                # fournisseur rejette la réponse entière. Renvoyer la même requête redonne
                                # souvent la même erreur : on dit au modèle ce qui a été refusé.
                                body["messages"] = _with_tool_correction(body["messages"], body.get("tools"), detail)
                                yield ("notice", _rejected_notice(detail))
                                continue
                            if resp.status_code == 400 and "stream_options" in body:
                                body.pop("stream_options")
                                continue
                            if resp.status_code == 429 and waits < MAX_RATE_WAITS and _announced(resp.headers):
                                # Quota par minute (Groq gratuit) : le délai annoncé suffit à repartir.
                                waits += 1
                                delay = _announced(resp.headers)
                                yield ("notice", _wait_notice(spec.name, 429, delay))
                                await asyncio.sleep(delay)
                                continue
                            if resp.status_code in RETRY_STATUS and spent < MAX_ATTEMPTS - 1:
                                delay = _retry_delay(resp.headers, attempt)
                                yield ("notice", _wait_notice(spec.name, resp.status_code, delay))
                                await asyncio.sleep(delay)
                                continue
                            raise LLMError(f"{spec.name} HTTP {resp.status_code} : {_error_message(detail)}")
                        said_text = retry = False
                        async for line in resp.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if not raw or raw == "[DONE]":
                                continue
                            try:
                                chunk = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if chunk.get("error"):
                                detail = json.dumps(chunk["error"])
                                if _malformed_tool_call(detail) and not said_text:
                                    if call := _salvage_call(detail, body.get("tools")):
                                        calls.clear()
                                        calls[0] = call
                                        break
                                if _malformed_tool_call(detail) and not said_text and spent < MAX_ATTEMPTS - 1:
                                    # Même rejet, mais annoncé en cours de flux : correction et relance.
                                    body["messages"] = _with_tool_correction(
                                        body["messages"], body.get("tools"), detail
                                    )
                                    calls.clear()
                                    slot_of.clear()
                                    retry = True
                                    yield ("notice", _rejected_notice(detail))
                                    break
                                raise LLMError(_error_message(detail))
                            received = True
                            if chunk.get("usage"):
                                yield ("usage", chunk["usage"])
                            for choice in chunk.get("choices") or []:
                                delta = choice.get("delta") or {}
                                reason = delta.get("reasoning") or delta.get("reasoning_content")
                                if reason:
                                    yield ("reasoning", str(reason))
                                if delta.get("content"):
                                    said_text = True
                                    yield ("text", str(delta["content"]))
                                for tc in delta.get("tool_calls") or []:
                                    try:
                                        idx = int(tc.get("index", 0))
                                    except (TypeError, ValueError):
                                        idx = 0
                                    idx = slot_of.get(idx, idx)
                                    slot = calls.get(idx)
                                    if slot is not None and tc.get("id") and slot["id"] and tc["id"] != slot["id"]:
                                        # Nouvel appel envoyé sous le même index (Gemini) : nouvel emplacement.
                                        new_idx = max(calls) + 1
                                        slot_of[int(tc.get("index", 0) or 0)] = new_idx
                                        idx, slot = new_idx, None
                                    if slot is None:
                                        slot = calls[idx] = {"id": "", "name": "", "arguments": ""}
                                    if tc.get("id"):
                                        slot["id"] = tc["id"]
                                    fn = tc.get("function") or {}
                                    name = fn.get("name")
                                    if name and name != slot["name"]:
                                        # Nom renvoyé entier à chaque fragment chez certains fournisseurs.
                                        slot["name"] += name
                                    if fn.get("arguments"):
                                        slot["arguments"] += fn["arguments"]
                                if choice.get("finish_reason"):
                                    finish = str(choice["finish_reason"])
                    if retry:
                        continue
                    break
                except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ReadError) as exc:
                    # Coupure réseau : on ne relance que si rien n'a encore été transmis à l'appelant.
                    if received or spent >= MAX_ATTEMPTS - 1:
                        raise LLMError(f"{spec.name} : connexion interrompue ({type(exc).__name__}).") from exc
                    await asyncio.sleep(_retry_delay({}, attempt))
        for idx in sorted(calls):
            call = calls[idx]
            if not call["id"]:
                call["id"] = f"call_{idx}_{int(time.time() * 1000)}"
            yield ("tool_call", call)
        yield ("finish", "tool_calls" if calls else finish)


MAX_ATTEMPTS = 5
MAX_RATE_WAITS = 6


_CORRECTION = "Ton dernier appel d'outil a été refusé"


def _with_tool_correction(messages: list[dict[str, Any]], tools: Any, detail: str) -> list[dict[str, Any]]:
    names = ", ".join(t.get("function", {}).get("name", "") for t in tools or [])
    advice = (
        f"Seuls ces outils existent : {names}. Pour lister des fichiers, utilise `list` ou `glob`. "
        "Recommence avec un appel valide."
        if names
        else "Aucun outil n'est disponible maintenant : réponds uniquement en texte."
    )
    note = f"{_CORRECTION} : {_error_message(detail)[:300]}\n{advice}"
    kept = [m for m in messages if not str(m.get("content") or "").startswith(_CORRECTION)]
    return [*kept, {"role": "user", "content": note}]


def _salvage_call(detail: str, tools: Any) -> dict[str, Any] | None:
    """Appel rejeté par le fournisseur, récupéré depuis `failed_generation` si son nom désigne
    clairement un outil proposé. Il passera par les permissions comme tout autre appel."""
    try:
        data = json.loads(detail)
        error = data.get("error", data)
        generation = json.loads(error["failed_generation"])
        name, args = generation["name"], generation["arguments"]
        if isinstance(args, str):
            args = json.loads(args)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    offered = [t.get("function", {}).get("name", "") for t in tools or []]
    resolved = resolve_tool_name(name, offered) if isinstance(name, str) else None
    if resolved is None or not isinstance(args, dict):
        return None
    return {"id": f"call_repare_{int(time.time() * 1000)}", "name": resolved, "arguments": json.dumps(args)}


def _rejected_notice(detail: str) -> str:
    return f"Appel d'outil refusé par le fournisseur, nouvel essai : {_error_message(detail)[:160]}"


def _wait_notice(provider: str, status: int, delay: float) -> str:
    cause = "limite de débit atteinte" if status == 429 else f"erreur HTTP {status}"
    return f"{provider} : {cause}, nouvel essai dans {delay:.0f} s."


def _malformed_tool_call(detail: str) -> bool:
    d = detail.lower()
    markers = (
        "tool_use_failed",
        "tool call validation failed",
        "failed to call a function",
        "output_parse_failed",  # Groq : sortie du modèle illisible (« Parsing failed »)
        "could not be parsed",
    )
    return any(k in d for k in markers)


NO_VISION_NOTICE = (
    "Ce modèle ne lit pas les images : elles n'ont pas été transmises (choisissez un modèle avec vision)."
)


def _has_images(messages: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(m.get("content"), list)
        and any(p.get("type") == "image_url" for p in m["content"] if isinstance(p, dict))
        for m in messages
    )


def _strip_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            texts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            dropped = sum(1 for p in content if isinstance(p, dict) and p.get("type") == "image_url")
            note = f"\n\n[{dropped} image(s) non transmise(s) : le modèle ne lit pas les images]" if dropped else ""
            out.append({**m, "content": "\n".join(texts) + note})
        else:
            out.append(m)
    return out


RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def _tools_unsupported(detail: str) -> bool:
    d = detail.lower()
    return "tool" in d and any(k in d for k in ("not supported", "does not support", "unsupported", "no endpoints"))


def _retry_delay(headers: Any, attempt: int) -> float:
    """Délai avant nouvel essai : respecte Retry-After, sinon backoff exponentiel plafonné (1, 2, 4, 8 s…)."""
    return _announced(headers) or min(20.0, 2.0**attempt)


def _announced(headers: Any) -> float:
    """Délai demandé par le fournisseur (Retry-After d'au plus une minute), sinon 0."""
    try:
        value = float(headers.get("retry-after") or headers.get("Retry-After") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0.0
    return value if 0 < value <= 60 else 0.0


def usage_cost(info: ModelInfo | None, prompt_tokens: int, completion_tokens: int) -> float:
    if info is None:
        return 0.0
    return prompt_tokens * info.price_in + completion_tokens * info.price_out


def _error_message(raw: str) -> str:
    try:
        data = json.loads(raw)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            return str(err.get("message") or err)
        return str(err)
    except (json.JSONDecodeError, AttributeError):
        return raw.strip() or "erreur inconnue"
