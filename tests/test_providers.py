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


def _sse(*chunks):
    import json

    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


async def _stream_with(tmp_path, monkeypatch, sse_text):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return httpx.Response(200, text=sse_text, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient

    def fake_client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("loc", "LOC", "http://local.test/v1", "k", ["m"])
    out = [e async for e in engine.registry.stream_chat("loc", "m", [{"role": "user", "content": "x"}])]
    return [v for k, v in out if k == "tool_call"]


@pytest.mark.asyncio
async def test_parallel_calls_sharing_an_index_stay_separate(tmp_path, monkeypatch):
    # Certains fournisseurs (compatibilité OpenAI de Gemini) envoient chaque appel complet avec index 0.
    def call(cid, name, args):
        return {
            "choices": [
                {"delta": {"tool_calls": [{"index": 0, "id": cid, "function": {"name": name, "arguments": args}}]}}
            ]
        }

    calls = await _stream_with(
        tmp_path, monkeypatch, _sse(call("a", "read", '{"filePath":"x"}'), call("b", "glob", '{"pattern":"*"}'))
    )
    assert [(c["id"], c["name"], c["arguments"]) for c in calls] == [
        ("a", "read", '{"filePath":"x"}'),
        ("b", "glob", '{"pattern":"*"}'),
    ]


@pytest.mark.asyncio
async def test_tool_name_repeated_in_every_chunk_is_not_duplicated(tmp_path, monkeypatch):
    def frag(args, with_id=False):
        tc = {"index": 0, "function": {"name": "read", "arguments": args}}
        if with_id:
            tc["id"] = "c1"
        return {"choices": [{"delta": {"tool_calls": [tc]}}]}

    calls = await _stream_with(tmp_path, monkeypatch, _sse(frag('{"filePath"', True), frag(':"x"}')))
    assert [(c["name"], c["arguments"]) for c in calls] == [("read", '{"filePath":"x"}')]


@pytest.mark.asyncio
async def test_malformed_tool_call_is_retried(tmp_path, monkeypatch):
    import json

    import httpx

    from phanos.engine import PhanosEngine
    from phanos.engine import llm as L

    monkeypatch.setattr(L, "_retry_delay", lambda *a: 0)
    calls = []

    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            err = {
                "error": {
                    "message": "tool call validation failed: attempted to call tool 'commentary'",
                    "code": "tool_use_failed",
                }
            }
            return httpx.Response(400, json=err)
        sse = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)})
    )
    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("loc", "LOC", "http://local.test/v1", "k", ["m"])
    out = [e async for e in engine.registry.stream_chat("loc", "m", [{"role": "user", "content": "x"}])]
    assert ("text", "ok") in out and len(calls) == 2
    # La relance dit au modèle ce qui a été refusé, au lieu de répéter la même requête.
    assert "commentary" in calls[1]["messages"][-1]["content"] and len(calls[0]["messages"]) == 1


@pytest.mark.asyncio
async def test_invented_tool_rejected_mid_stream_is_corrected(tmp_path, monkeypatch):
    import json

    import httpx

    from phanos.engine import PhanosEngine

    calls = []

    def sse(*chunks):
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            think = {"choices": [{"delta": {"reasoning": "hm"}}]}
            return sse(think, {"error": {"message": "tool call validation failed: attempted to call tool 'ls'"}})
        return sse({"choices": [{"delta": {"content": "ok"}}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)})
    )
    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("loc", "LOC", "http://local.test/v1", "k", ["m"])
    out = [e async for e in engine.registry.stream_chat("loc", "m", [{"role": "user", "content": "x"}])]
    assert ("text", "ok") in out and "'ls'" in calls[1]["messages"][-1]["content"]
