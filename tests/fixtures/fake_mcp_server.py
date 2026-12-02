"""Faux serveur MCP stdio minimal pour les tests : outils `add` et `boom` (tools/list paginé),
un prompt `revue` et une ressource `memo://notes`."""

import json
import sys

PAGES = [
    [
        {
            "name": "add",
            "description": "Additionne a et b",
            "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
        }
    ],
    [{"name": "boom", "description": "Échoue toujours", "inputSchema": {"type": "object", "properties": {}}}],
]

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, rid = msg["method"], msg["id"]
    if method == "initialize":
        result = {
            "protocolVersion": msg["params"]["protocolVersion"],
            "capabilities": {"tools": {}, "prompts": {}, "resources": {}},
            "serverInfo": {"name": "fake", "version": "1"},
        }
    elif method == "tools/list":
        page = int((msg.get("params") or {}).get("cursor") or 0)
        result = {"tools": PAGES[page], **({"nextCursor": str(page + 1)} if page + 1 < len(PAGES) else {})}
    elif method == "prompts/list":
        result = {
            "prompts": [
                {
                    "name": "revue",
                    "description": "Relire un fichier",
                    "arguments": [{"name": "fichier", "required": True}, {"name": "ton"}],
                }
            ]
        }
    elif method == "prompts/get":
        a = msg["params"].get("arguments") or {}
        text = f"Relis {a.get('fichier')} sur un ton {a.get('ton', 'neutre')}."
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    elif method == "resources/list":
        result = {"resources": [{"uri": "memo://notes", "name": "notes", "mimeType": "text/plain"}]}
    elif method == "resources/read":
        uri = msg["params"]["uri"]
        result = {"contents": [{"uri": uri, "mimeType": "text/plain", "text": "contenu des notes"}]}
    elif method == "tools/call":
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        if name == "add":
            result = {"content": [{"type": "text", "text": str(args["a"] + args["b"])}]}
        else:
            result = {"content": [{"type": "text", "text": "explosion"}], "isError": True}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "?"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
