"""Moteur agentique avec un faux provider : boucle outil → réponse, usage, fichiers, undo, export."""

import asyncio
import json

from phanos.engine import PhanosEngine


def scripted(steps):
    it = iter(steps)

    async def stream_chat(provider_id, model_id, messages, *a, **k):
        for ev in next(it):
            yield ev

    return stream_chat


async def drive(engine, sid, text, reply="always"):
    done = asyncio.Event()

    async def listen():
        async for ev in engine.stream_events():
            p = ev["payload"]
            if p["type"] == "permission.asked":
                await engine.reply_permission(p["properties"]["id"], reply)
            if p["type"] == "session.status" and p["properties"]["status"]["type"] == "idle":
                done.set()
                return

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    await engine.send_prompt_async(sid, text, "fake", "m")
    await asyncio.wait_for(done.wait(), 20)
    await task


def test_tool_loop_usage_files_undo_export(isolated_dirs):
    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {"id": "c1", "name": "write", "arguments": json.dumps({"filePath": "hello.txt", "content": "salut"})}
        usage = {"prompt_tokens": 100, "completion_tokens": 10}
        eng.registry.stream_chat = scripted(
            [
                [("tool_call", call), ("usage", usage), ("usage", usage), ("finish", "tool_calls")],
                [("text", "Fichier créé."), ("usage", usage), ("finish", "stop")],
            ]
        )
        s = await eng.create_session("t")
        await drive(eng, s["id"], "crée hello.txt")
        assert (isolated_dirs / "hello.txt").read_text() == "salut"
        info = eng.session_info(s["id"])
        assert info["usage"]["input"] == 200  # usage dupliqué compté une seule fois par étape
        assert info["modified"] == ["hello.txt"]
        md = eng.export_session(s["id"], "md")
        assert "Fichier créé." in md and "crée hello.txt" in md
        assert md.count("## Phanos") == 1 and md.index("## Phanos") < md.index("**Outil**")
        removed, _redo = eng.truncate_at_turn(s["id"], 0, restore_files=True)
        assert removed and not (isolated_dirs / "hello.txt").exists()

    asyncio.run(main())


def test_undo_then_redo_restores_files(isolated_dirs):
    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {"id": "c1", "name": "write", "arguments": json.dumps({"filePath": "a.txt", "content": "A"})}
        eng.registry.stream_chat = scripted([[("tool_call", call), ("finish", "tool_calls")], [("text", "ok")]])
        s = await eng.create_session("t")
        await drive(eng, s["id"], "go")
        removed, redo = eng.truncate_at_turn(s["id"], 0, restore_files=True)
        assert not (isolated_dirs / "a.txt").exists()
        files = eng.restore_messages(s["id"], removed, redo)
        assert (isolated_dirs / "a.txt").read_text() == "A" and files
        assert len(eng.history(s["id"])) >= 2

    asyncio.run(main())


def test_attached_file_counts_as_read_and_clean_title(isolated_dirs):
    async def main():
        (isolated_dirs / "c.py").write_text("x = 1\n")
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {
            "id": "c1",
            "name": "edit",
            "arguments": json.dumps({"filePath": "c.py", "oldString": "x = 1", "newString": "x = 2"}),
        }
        eng.registry.stream_chat = scripted([[("tool_call", call)], [("text", "ok")]])
        s = await eng.create_session()
        await drive(eng, s["id"], 'corrige @c.py\n\n<fichier chemin="c.py">\nx = 1\n</fichier>')
        assert (isolated_dirs / "c.py").read_text() == "x = 2\n"
        assert eng.session_info(s["id"])["title"] == "corrige @c.py"

    asyncio.run(main())


def test_session_files_are_private(isolated_dirs):
    import os
    import stat

    from phanos.engine.engine import PhanosEngine, Session

    eng = PhanosEngine(project_dir=str(isolated_dirs))
    s = Session("ses_prive", str(isolated_dirs))
    eng.store.save(s)
    f = eng.store.root / "ses_prive.json"
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(eng.store.root).st_mode) == 0o700


def test_snapshot_dir_is_private(isolated_dirs):
    import os
    import shutil
    import stat

    import pytest

    from phanos.engine.snapshot import Snapshots

    if not shutil.which("git"):
        pytest.skip("git absent")
    (isolated_dirs / "a.txt").write_text("x\n")
    snap = Snapshots(str(isolated_dirs))
    snap.take()
    for d in (snap.gitdir, snap.gitdir.parent, snap.gitdir.parent.parent):
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700, d


def test_invalid_config_warns(isolated_dirs, capsys):
    from phanos.engine import config as C

    bad = isolated_dirs / "bad.json"
    bad.write_text("{oups")
    assert C._read_json(bad) == {}
    assert "JSON invalide ligne 1" in capsys.readouterr().err
    assert C._read_json(isolated_dirs / "absent.json") == {}
    assert capsys.readouterr().err == ""


def test_corrupt_session_files_are_skipped(isolated_dirs):
    from phanos.engine.engine import SessionStore

    store = SessionStore()
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "ses_a.json").write_text("{oups")
    (store.root / "ses_b.json").write_text("[]")
    (store.root / "ses_c.json").write_text('{"id": "ses_c", "messages": "pas une liste"}')
    assert store.list() == []
    assert store.load("ses_b") is None


def test_corrupt_state_file_falls_back_to_config(isolated_dirs):
    from phanos.engine.config import config_dir, data_dir
    from phanos.engine.engine import PhanosEngine

    data_dir().mkdir(parents=True, exist_ok=True)
    config_dir().mkdir(parents=True, exist_ok=True)
    (data_dir() / "state.json").write_text("[]")
    (config_dir() / "config.json").write_text('{"model": "groq/x"}')
    assert PhanosEngine(str(isolated_dirs)).last_model() == "groq/x"


def test_session_ids_cannot_escape_store(isolated_dirs):
    import pytest

    from phanos.engine.engine import SessionStore

    store = SessionStore()
    assert store.load("../../etc/x") is None
    with pytest.raises(ValueError):
        store.path("../evil")
    assert store.path("ses_abc-1").name == "ses_abc-1.json"


def test_read_only_system_diagnostics_allowed_without_asking():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    for cmd in ("df -h /", "free -h", "ps aux", "uptime", "systemctl status ssh"):
        assert pol.evaluate("bash", cmd) == "allow", cmd
    for cmd in ("ip addr add 1.2.3.4 dev lo", "systemctl stop ssh", "dfx"):
        assert pol.evaluate("bash", cmd) != "allow", cmd


def test_safe_pipelines_allowed_risky_ones_asked():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    assert pol.evaluate("bash", "ps aux | sort -k4 -nr | head -5") == "allow"
    assert pol.evaluate("bash", "df -h | grep sda") == "allow"
    for cmd in (
        "ps aux | sort -o out.txt",
        "sort -o out.txt a",
        "sort -no out.txt a",
        "ps aux | sh",
        "ps aux | xargs rm",
        "cat ~/.ssh/id_rsa | head",
        "ps aux | head > f",
        "ps aux || rm -rf x",
        "ps aux | awk '{system(\"rm x\")}'",
    ):
        assert pol.evaluate("bash", cmd) != "allow", cmd


def test_and_chains_of_safe_commands_allowed():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    assert pol.evaluate("bash", "free -h && df -h /") == "allow"
    assert pol.evaluate("bash", "uptime && ps aux | sort -k4 -nr | head") == "allow"
    for cmd in ("free -h && rm -rf x", "df && ", "df &&& rm x", "df & rm x", "ps && echo $HOME"):
        assert pol.evaluate("bash", cmd) != "allow", cmd


def test_semicolons_and_null_redirects_in_safe_chains():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    assert pol.evaluate("bash", "df -h / 2>/dev/null; echo '---'; free -h; uptime") == "allow"
    assert pol.evaluate("bash", "systemctl --failed 2>&1") == "allow"
    for cmd in (
        "df; rm x",
        "free > out.txt",
        "free 2>/dev/null > out.txt",
        'echo "$(nproc)"',
        "systemctl --failed || reboot",
        "df 2>/dev/null; cat ~/.ssh/id_rsa",
        "df 2>/dev/nullx",
    ):
        assert pol.evaluate("bash", cmd) != "allow", cmd


def test_no_pager_and_bare_echo():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    assert pol.evaluate("bash", "echo; systemctl --no-pager --failed") == "allow"
    assert pol.evaluate("bash", "systemctl --no-pager stop ssh") != "allow"


def test_auto_deny_lets_the_model_retry(isolated_dirs):
    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        risky = {"id": "c1", "name": "bash", "arguments": json.dumps({"command": "uptime | xargs echo"})}
        simple = {"id": "c2", "name": "bash", "arguments": json.dumps({"command": "uptime"})}
        eng.registry.stream_chat = scripted(
            [
                [("tool_call", risky), ("finish", "tool_calls")],
                [("tool_call", simple), ("finish", "tool_calls")],
                [("text", "Bilan fait."), ("finish", "stop")],
            ]
        )
        s = await eng.create_session("t")
        await drive(eng, s["id"], "bilan", reply="deny")
        md = eng.export_session(s["id"], "md")
        assert "refusée sans accord" in md and "Bilan fait." in md

    asyncio.run(main())


def test_harmless_awk_and_sed_in_pipelines():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    ok = (
        "ps aux | awk '{print $1, $4}' | sort -k2 -nr | head",
        "df -h | awk 'NR>1 {print $5, $6}'",
        "free -h | sed -n '2p'",
        "ps aux | sed 's/  */ /g' | head",
        "df -h | grep -i sda",
        "df -h | awk 'NR==1 || ($5+0 > 50)'",
    )
    for cmd in ok:
        assert pol.evaluate("bash", cmd) == "allow", cmd
    bad = (
        "ps | awk '{system(\"rm -rf x\")}'",
        "ps | awk '{print > \"f\"}'",
        "ps | awk '{print | \"sh\"}'",
        "ps | awk '{print ENVIRON[\"KEY\"]}'",
        "ps | awk -f prog.awk",
        "ps | sed 's/a/b/w out'",
        "ps | sed 's/a/b/e'",
        "ps | sed -i 's/a/b/' f",
        "ps | sed 'e rm x'",
        'ps | awk "{print $1}"',
        "awk 'BEGIN{system(\"id\")}'",
        "ps | sort -o f",
        "ps | awk '{print}' ~/.ssh/id_rsa",
    )
    for cmd in bad:
        assert pol.evaluate("bash", cmd) != "allow", cmd


def test_empty_reply_is_retried_then_reported(isolated_dirs):
    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted([[("reasoning", "hm")], [("text", "voilà")]])
        s = await eng.create_session("t")
        await drive(eng, s["id"], "salut")
        assert [m.get("content") for m in eng.history(s["id"])] == ["salut", "voilà"]
        eng.registry.stream_chat = scripted([[("reasoning", "a")], [("reasoning", "b")], [("reasoning", "c")]])
        await drive(eng, s["id"], "encore")
        assert eng.history(s["id"])[-1] == {"role": "user", "content": "encore"}

    asyncio.run(main())
