"""Faux serveur MCP stdio minimal pour les tests : outils `add` et `boom`, pagination de tools/list."""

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
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1"},
        }
    elif method == "tools/list":
        page = int((msg.get("params") or {}).get("cursor") or 0)
        result = {"tools": PAGES[page], **({"nextCursor": str(page + 1)} if page + 1 < len(PAGES) else {})}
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
