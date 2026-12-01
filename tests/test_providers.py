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
