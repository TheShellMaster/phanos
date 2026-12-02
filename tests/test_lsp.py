"""Diagnostics LSP après écriture (faux serveur), et robustesse face à un serveur défaillant."""

import asyncio
import json
import sys
from pathlib import Path

from phanos.engine import PhanosEngine, lsp
from tests.test_engine import drive, scripted

FAKE = Path(__file__).parent / "fixtures" / "fake_lsp_server.py"


def _use_fake(monkeypatch, command=(sys.executable, str(FAKE))):
    monkeypatch.delenv("PHANOS_NO_LSP", raising=False)
    spec = lsp.ServerSpec("faux", (".txt",), tuple(command), (".git",), "plaintext")
    monkeypatch.setattr(lsp, "SERVERS", (spec,))
    monkeypatch.setattr(lsp, "_which", lambda c: c if Path(c).exists() else None)
    monkeypatch.setattr(lsp, "SETTLE", 0.05)


def test_edit_reports_diagnostics_to_model(isolated_dirs, monkeypatch):
    _use_fake(monkeypatch)
    (isolated_dirs / "a.txt").write_text("propre\n")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.config.data.setdefault("permission", {})["edit"] = "allow"
        write = {"id": "c1", "name": "write", "arguments": json.dumps({"filePath": "b.txt", "content": "ok\nERREUR\n"})}
        eng.registry.stream_chat = scripted([[("tool_call", write), ("finish", "tool_calls")], [("text", "vu")]])
        s = await eng.create_session()
        await drive(eng, s["id"], "écris b.txt")
        hist = json.dumps(eng.history(s["id"]), ensure_ascii=False)
        assert "Diagnostics faux : 1 erreur(s) dans b.txt" in hist and "ligne 2, col 1 [E1]" in hist
        # Fichier corrigé : plus rien à signaler (didChange sur un document déjà ouvert).
        assert await eng.lsp.diagnose(isolated_dirs / "a.txt") == ""
        (isolated_dirs / "b.txt").write_text("corrigé\n")
        assert await eng.lsp.diagnose(isolated_dirs / "b.txt") == ""
        assert eng.lsp.active()
        await eng.close()
        assert not eng.lsp.active()

    asyncio.run(main())


def test_broken_server_never_blocks_writes(isolated_dirs, monkeypatch):
    _use_fake(monkeypatch, command=(sys.executable, "-c", "import sys; sys.exit(3)"))

    async def main():
        m = lsp.LspManager(str(isolated_dirs))
        f = isolated_dirs / "x.txt"
        f.write_text("ERREUR\n")
        assert await m.diagnose(f) == ""
        assert await m.diagnose(f) == ""  # serveur marqué défaillant : pas de relance en boucle
        await m.close()

    asyncio.run(main())


def test_lsp_can_be_disabled(isolated_dirs, monkeypatch):
    _use_fake(monkeypatch)
    cfg = isolated_dirs.parent / "cfg"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"lsp": False}))

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        f = isolated_dirs / "x.txt"
        f.write_text("ERREUR\n")
        assert await eng.lsp.diagnose(f) == ""

    asyncio.run(main())
