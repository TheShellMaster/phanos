import asyncio
import json

import pytest

from phanos.server import HttpError, PhanosServer


def test_routes(isolated_dirs):
    async def main():
        srv = PhanosServer(str(isolated_dirs))
        st, health = await srv.route("GET", "/health", {}, {})
        assert st == 200 and health["ok"]
        st, s = await srv.route("POST", "/sessions", {}, {"title": "api"})
        assert st == 201
        sid = s["id"]
        st, info = await srv.route("GET", f"/sessions/{sid}", {}, {})
        assert info["title"] == "api" and info["messages"] == []
        with pytest.raises(HttpError) as e:
            await srv.route("POST", f"/sessions/{sid}/prompt", {}, {})
        assert e.value.status == 400
        with pytest.raises(HttpError) as e:
            await srv.route("GET", "/sessions/ses_inconnue", {}, {})
        assert e.value.status == 404
        st, md = await srv.route("GET", f"/sessions/{sid}/export", {"format": ["md"]}, {})
        assert isinstance(md, str) and sid in md
        st, _ = await srv.route("DELETE", f"/sessions/{sid}", {}, {})
        assert st == 200

    asyncio.run(main())


def test_http_and_token(isolated_dirs):
    async def main():
        srv = PhanosServer(str(isolated_dirs), token="secret")
        server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def get(path, auth=None):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            h = f"Authorization: Bearer {auth}\r\n" if auth else ""
            w.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n{h}\r\n".encode())
            await w.drain()
            data = await r.read()
            w.close()
            head, body = data.split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(body)

        assert (await get("/health"))[0] == 401
        assert (await get("/health", "mauvais"))[0] == 401
        st, body = await get("/health", "secret")
        assert st == 200 and body["ok"]
        server.close()

    asyncio.run(main())


def test_browser_and_rebinding_requests_refused(isolated_dirs):
    async def main():
        srv = PhanosServer(str(isolated_dirs))
        server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def get(extra):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(f"GET /health HTTP/1.1\r\n{extra}\r\n".encode())
            await w.drain()
            data = await r.read()
            w.close()
            return int(data.split()[1])

        assert await get(f"Host: 127.0.0.1:{port}\r\n") == 200
        assert await get("Host: localhost\r\n") == 200
        assert await get(f"Host: 127.0.0.1:{port}\r\nOrigin: https://evil.example\r\n") == 403
        assert await get("Host: evil.example\r\n") == 403
        server.close()

    asyncio.run(main())


def test_negative_content_length_rejected(isolated_dirs):
    async def main():
        srv = PhanosServer(str(isolated_dirs))
        server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"POST /session HTTP/1.1\r\nHost: localhost\r\nContent-Length: -5\r\n\r\n")
        await w.drain()
        data = await r.read()
        w.close()
        assert int(data.split()[1]) == 400
        server.close()

    asyncio.run(main())


def test_sse_client_disconnect_frees_subscriber(isolated_dirs):
    async def main():
        srv = PhanosServer(str(isolated_dirs))
        server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"GET /events HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await w.drain()
        await r.readuntil(b"connecte\n\n")
        assert len(srv.engine._subscribers) == 1
        w.close()
        for _ in range(50):
            if not srv.engine._subscribers:
                break
            await asyncio.sleep(0.05)
        assert srv.engine._subscribers == []
        server.close()

    asyncio.run(main())


def test_serve_always_requires_a_token(isolated_dirs, monkeypatch, capsys):
    from phanos import server as module

    monkeypatch.delenv("PHANOS_SERVER_TOKEN", raising=False)
    seen = {}

    async def nothing(self, *a):
        return None

    async def fake_start(handle, host, port):
        seen["app"] = handle.__self__
        raise KeyboardInterrupt

    monkeypatch.setattr(module.ProviderCatalog, "refresh", nothing)
    monkeypatch.setattr(module.asyncio, "start_server", fake_start)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(module.serve(str(isolated_dirs), "127.0.0.1", 0, None))
    assert len(seen["app"].token) >= 24
