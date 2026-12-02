"""Images jointes (`@capture.png`) : envoi aux modèles avec vision, repli sans vision, sécurité."""

import asyncio
import base64
import json

import httpx
import pytest

from phanos.engine import PhanosEngine
from tests.test_engine import drive

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def test_image_marker_becomes_image_part(isolated_dirs):
    (isolated_dirs / "cap.png").write_bytes(PNG)

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        seen = []

        async def stream_chat(provider_id, model_id, messages, *a, **k):
            seen.append(messages)
            yield ("text", "Je vois un pixel.")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session()
        await drive(eng, s["id"], 'que montre cette image ?\n\n<image chemin="cap.png"/>')
        user = seen[0][-1]
        assert isinstance(user["content"], list)
        image = [p for p in user["content"] if p["type"] == "image_url"]
        assert image and image[0]["image_url"]["url"].startswith("data:image/png;base64,")
        # La session reste légère : le marqueur est stocké, pas les octets.
        stored = eng.history(s["id"])[0]["content"]
        assert isinstance(stored, str) and "base64" not in stored
        assert eng.session_info(s["id"])["title"] == "que montre cette image ?"

    asyncio.run(main())


def test_marker_inside_attached_file_is_ignored(isolated_dirs, tmp_path):
    secret = tmp_path / "prive.png"
    secret.write_bytes(PNG)
    text = f'résume\n\n<fichier chemin="notes.md">\n<image chemin="{secret}"/>\n</fichier>'

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        assert eng._with_images([{"role": "user", "content": text}])[0]["content"] == text

    asyncio.run(main())


@pytest.mark.asyncio
async def test_model_without_vision_falls_back_to_text(tmp_path, monkeypatch):
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "texte"}]})
        body = json.loads(request.content)
        bodies.append(body)
        if any(isinstance(m["content"], list) for m in body["messages"]):
            return httpx.Response(400, json={"error": {"message": "Image input is not supported for this model"}})
        sse = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient

    def fake_client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    engine = PhanosEngine(project_dir=str(tmp_path))
    await engine.add_custom_openai_provider("loc", "LOC", "http://local.test/v1", "k", ["texte"])
    msgs = [
        {
            "role": "user",
            "content": [{"type": "text", "text": "décris"}, {"type": "image_url", "image_url": {"url": "data:x"}}],
        }
    ]
    for _ in range(2):
        out = [e async for e in engine.registry.stream_chat("loc", "texte", msgs)]
        assert ("text", "ok") in out and any(k == "notice" for k, _ in out)
    # 1er appel : refus puis repli ; 2e appel : images retirées d'emblée.
    assert [isinstance(b["messages"][0]["content"], list) for b in bodies] == [True, False, False]
    assert "non transmise" in bodies[-1]["messages"][0]["content"]


def test_ui_mentions_image_binary_and_dropped_path(isolated_dirs, tmp_path):
    from phanos.ui.app import PhanosApp

    (isolated_dirs / "cap.png").write_bytes(PNG)
    (isolated_dirs / "archive.bin").write_bytes(b"\x00\x01\x02" * 100)
    dropped = tmp_path / "Capture d'écran.png"
    dropped.write_bytes(PNG)
    plain = tmp_path / "glisse.png"
    plain.write_bytes(PNG)
    app = PhanosApp(project_dir=str(isolated_dirs))
    app._append_system_notice = lambda *a, **k: None  # type: ignore[method-assign]
    out = app._expand_mentions(f"regarde @cap.png et @archive.bin puis {plain}")
    assert '<image chemin="cap.png"/>' in out
    assert "(fichier binaire non joint : archive.bin)" in out and "\x00" not in out
    assert f'<image chemin="{plain}"/>' in out
    quoted = app._expand_mentions(f"et ça '{tmp_path}/glisse.png'")
    assert f'<image chemin="{plain}"/>' in quoted
