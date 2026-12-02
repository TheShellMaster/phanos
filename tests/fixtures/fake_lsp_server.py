"""Faux serveur LSP pour les tests : signale une erreur sur chaque ligne contenant « ERREUR »."""

import json
import sys


def read():
    length = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        line = line.strip()
        if not line:
            break
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":")[1])
    return json.loads(sys.stdin.buffer.read(length))


def send(msg):
    body = json.dumps({"jsonrpc": "2.0", **msg}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def publish(uri, text):
    diags = [
        {"range": {"start": {"line": i, "character": 0}, "end": {"line": i, "character": 1}},
         "severity": 1, "code": "E1", "message": "erreur simulée"}
        for i, ln in enumerate(text.splitlines()) if "ERREUR" in ln
    ]  # fmt: skip
    send({"method": "textDocument/publishDiagnostics", "params": {"uri": uri, "diagnostics": diags}})


while True:
    msg = read()
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"capabilities": {"textDocumentSync": 1}}})
        send({"id": 99, "method": "workspace/configuration", "params": {"items": [{}]}})
    elif method == "shutdown":
        send({"id": msg["id"], "result": None})
    elif method == "exit":
        sys.exit(0)
    elif method == "textDocument/didOpen":
        doc = msg["params"]["textDocument"]
        publish(doc["uri"], doc["text"])
    elif method == "textDocument/didChange":
        publish(msg["params"]["textDocument"]["uri"], msg["params"]["contentChanges"][-1]["text"])
