import httpx
import pytest

from phanos.core import providers as prov_mod
from phanos.engine.engine import PhanosEngine


@pytest.mark.asyncio
async def test_custom_provider_is_discovered_saved_and_listed(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers.get("authorization") == "Bearer cle-test"
        return httpx.Response(200, json={"data": [{"id": "mon-modele"}, {"id": "whisper-1"}]})

    real = httpx.AsyncClient

    def fake_client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)

    models = await prov_mod.discover_openai_compatible_models("http://local.test/v1", "cle-test")
    assert "mon-modele" in models

    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("monlocal", "MONLOCAL", "http://local.test/v1", "cle-test", models)
    ids = [m.id for m in engine.registry.models.get("monlocal", [])]
    assert ids == ["mon-modele"]  # whisper exclu, modèle personnalisé présent


@pytest.mark.asyncio
async def test_model_without_tools_falls_back_to_plain_chat(tmp_path, monkeypatch):
    import json

    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "sans-outils"}]})
        body = json.loads(request.content)
        bodies.append(body)
        if "tools" in body:
            return httpx.Response(400, json={"error": {"message": "`tool calling` is not supported with this model"}})
        sse = 'data: {"choices":[{"delta":{"content":"bonjour"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient

    def fake_client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("loc", "LOC", "http://local.test/v1", "k", ["sans-outils"])
    tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    msgs = [{"role": "user", "content": "salut"}]
    for _ in range(2):
        out = [e async for e in engine.registry.stream_chat("loc", "sans-outils", msgs, tools=tools)]
        assert ("text", "bonjour") in out
    # 1er tour : refus puis repli ; 2e tour : plus de tentative avec outils.
    assert ["tools" in b for b in bodies] == [True, False, False]
