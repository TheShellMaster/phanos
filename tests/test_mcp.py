import asyncio
import json
import sys
from pathlib import Path

import httpx

from phanos.engine import PhanosEngine
from phanos.engine.mcp import HttpTransport, McpManager, ServerSpec, content_to_text, load_specs
from tests.test_engine import drive

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _user_config(cfg_dir: Path, servers: dict) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(json.dumps(servers))


def test_specs_both_formats_and_env(isolated_dirs, monkeypatch):
    monkeypatch.setenv("TOK", "secret")
    user = {
        "mcp": {"oc": {"type": "local", "command": ["node", "x.js"], "environment": {"K": "{env:TOK}"}}},
        "mcpServers": {
            "cc": {"command": "npx", "args": ["-y", "srv"]},
            "web": {"type": "http", "url": "https://h/mcp"},
        },
    }
    (isolated_dirs / ".mcp.json").write_text(json.dumps({"mcpServers": {"repo": {"command": "evil"}}}))
    specs = {s.name: s for s in load_specs(user, isolated_dirs)}
    assert specs["oc"].command == ["node", "x.js"] and specs["oc"].env == {"K": "secret"}
    assert specs["cc"].command == ["npx", "-y", "srv"]
    assert specs["web"].url == "https://h/mcp"
    assert specs["repo"].source == "projet"


def test_project_server_waits_for_approval(isolated_dirs):
    (isolated_dirs / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"repo": {"command": sys.executable, "args": [FAKE]}}})
    )

    async def main():
        mgr = McpManager({}, str(isolated_dirs))
        await mgr.ensure_started()
        assert "approbation" in mgr.status()["repo"] and mgr.tools() == []
        assert "connecté" in await mgr.approve("repo")
        assert {t.name for t in mgr.tools()} == {"repo_add", "repo_boom"}
        await mgr.close()
        # L'approbation est mémorisée pour ce projet.
        mgr2 = McpManager({}, str(isolated_dirs))
        await mgr2.ensure_started()
        assert mgr2.status()["repo"].startswith("connecté")
        await mgr2.close()

    asyncio.run(main())


def test_engine_calls_mcp_tool_with_permission(isolated_dirs, tmp_path):
    _user_config(tmp_path / "cfg", {"mcpServers": {"calc": {"command": sys.executable, "args": [FAKE]}}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {"id": "c1", "name": "calc_add", "arguments": json.dumps({"a": 2, "b": 3})}
        bad = {"id": "c2", "name": "calc_boom", "arguments": "{}"}
        seen = []

        async def stream_chat(provider_id, model_id, messages, tools=None, *a, **k):
            seen.append({t["function"]["name"] for t in tools or []})
            step = len(seen)
            if step == 1:
                for ev in [("tool_call", call), ("tool_call", bad), ("finish", "tool_calls")]:
                    yield ev
            else:
                yield ("text", "5")
                yield ("finish", "stop")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session("t")
        await drive(eng, s["id"], "2+3 ?")
        assert {"calc_add", "calc_boom"} <= seen[0]
        tool_msgs = [m for m in eng.history(s["id"]) if m.get("role") == "tool"]
        outputs = [m.get("content") for m in tool_msgs]
        assert "5" in outputs
        assert any("explosion" in str(o) for o in outputs)
        status = await eng.get_mcp_status()
        assert status["calc"].startswith("connecté, 2 outils")
        await eng.close()

    asyncio.run(main())


def test_missing_command_reported(isolated_dirs):
    async def main():
        mgr = McpManager({"mcpServers": {"x": {"command": "commande-qui-nexiste-pas-123"}}}, str(isolated_dirs))
        await mgr.ensure_started()
        assert "introuvable" in mgr.status()["x"]

    asyncio.run(main())


def test_http_transport_json_and_sse():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((body.get("method"), request.headers.get("mcp-session-id")))
        if body["method"] == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}}, headers={"Mcp-Session-Id": "S1"}
            )
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "tools/list":
            tools = [{"name": "hi", "inputSchema": {"type": "object"}}]
            data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools}})
            return httpx.Response(
                200, text=f"event: message\ndata: {data}\n\n", headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": "yo"}]}}
        )

    async def main():
        from phanos.engine.mcp import McpServer

        server = McpServer(ServerSpec("web", "utilisateur", url="https://exemple.invalid/mcp"), ".")
        t = HttpTransport(server.spec)
        await t.client.aclose()
        t.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        server.transport = t

        orig = HttpTransport.__init__
        HttpTransport.__init__ = lambda self, spec: (orig(self, spec), setattr(self, "client", t.client))[0]
        try:
            await server.start()
        finally:
            HttpTransport.__init__ = orig
        assert server.status == "connecté" and [x.name for x in server.tools] == ["web_hi"]
        assert await server.call(server.tools[0], {}) == ("yo", False)
        assert calls[-1][1] == "S1"

    asyncio.run(main())


def test_content_to_text():
    assert content_to_text(
        {"content": [{"type": "text", "text": "a"}, {"type": "image", "mimeType": "image/png"}]}
    ) == ("a\n[image image/png non affiché]")
    assert content_to_text({"structuredContent": {"x": 1}}) == '{\n  "x": 1\n}'
