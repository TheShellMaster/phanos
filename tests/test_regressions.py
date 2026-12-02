"""Non-régression des bugs trouvés à l'audit : permissions contournables, écritures perdues, compaction."""

import asyncio
import json
import os

import pytest

from phanos.engine import PhanosEngine
from phanos.engine import engine as E
from phanos.engine.permission import PermissionPolicy
from tests.test_engine import drive, scripted

# ------------------------------------------------------------------ permissions

ESCAPES = [
    "echo rm -rf src | sed e",  # sed e : exécute son entrée comme commande
    "echo id | sed 1e",
    "ls | sed wout.txt",  # sed w : écrit un fichier
    "ls | awk {print}",  # programme awk non analysé
    "ls | uniq - out.txt",  # uniq entrée sortie : écrase la sortie
    "uniq a.txt b.txt",
    "file -C -m x",  # écrit un fichier magic
    "sort --compress-program=sh big.txt",  # exécute un programme
    "ls | sort -S1 --compress-program sh",
    "git branch -vD main",  # options regroupées : suppression
    "git branch -rd origin/x",
    "git branch -v --delete x",
    "ps eww",  # environnement des processus : clés API
    "ps auxe",
]

STILL_ALLOWED = [
    "ps aux",
    "ps -ef",
    "ps -eo pid,user,%mem",
    "ps aux | sort -k4 -nr | head",
    "git branch -v",
    "git branch -vv",
    "git branch --show-current",
    "ls | uniq -c",
    "uniq a.txt",
    "file a.txt",
    "ls | sed 's/a/b/'",
    "ls | sed -n '1,5p'",
    "df -h | awk '{print $5}'",
    "cat a | awk -F: '{print $1}' | sort",
]


@pytest.mark.parametrize("command", ESCAPES)
def test_dangerous_commands_are_not_auto_allowed(command):
    assert PermissionPolicy({}).evaluate("bash", command) != "allow"


@pytest.mark.parametrize("command", STILL_ALLOWED)
def test_read_only_commands_stay_allowed(command):
    assert PermissionPolicy({}).evaluate("bash", command) == "allow"


# ------------------------------------------------------- écritures parallèles


def test_parallel_edits_on_same_file_are_not_lost(isolated_dirs):
    (isolated_dirs / "f.txt").write_text("a\nb\n")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        rd = {"id": "r", "name": "read", "arguments": json.dumps({"filePath": "f.txt"})}
        e1 = {
            "id": "e1",
            "name": "edit",
            "arguments": json.dumps({"filePath": "f.txt", "oldString": "a", "newString": "A"}),
        }
        e2 = {
            "id": "e2",
            "name": "edit",
            "arguments": json.dumps({"filePath": "f.txt", "oldString": "b", "newString": "B"}),
        }
        eng.registry.stream_chat = scripted(
            [[("tool_call", rd)], [("tool_call", e1), ("tool_call", e2)], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        await drive(eng, s["id"], "go")
        assert (isolated_dirs / "f.txt").read_text() == "A\nB\n"

    asyncio.run(main())


def test_edit_refuses_when_file_changes_during_permission_prompt(isolated_dirs):
    target = isolated_dirs / "f.txt"
    target.write_text("a\n")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        rd = {"id": "r", "name": "read", "arguments": json.dumps({"filePath": "f.txt"})}
        ed = {
            "id": "e",
            "name": "edit",
            "arguments": json.dumps({"filePath": "f.txt", "oldString": "a", "newString": "A"}),
        }
        eng.registry.stream_chat = scripted([[("tool_call", rd)], [("tool_call", ed)], [("text", "ok")]])
        s = await eng.create_session("t")
        done = asyncio.Event()

        async def listen():
            async for ev in eng.stream_events():
                p = ev["payload"]
                if p["type"] == "permission.asked":
                    # L'utilisateur modifie le fichier pendant que la demande d'accord est affichée.
                    target.write_text("modifié à la main\n")
                    st = target.stat()
                    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                    await eng.reply_permission(p["properties"]["id"], "once")
                if p["type"] == "session.status" and p["properties"]["status"]["type"] == "idle":
                    done.set()
                    return

        task = asyncio.create_task(listen())
        await asyncio.sleep(0)
        await eng.send_prompt_async(s["id"], "go", "fake", "m")
        await asyncio.wait_for(done.wait(), 20)
        await task
        assert target.read_text() == "modifié à la main\n"
        assert "pendant la demande d'accord" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


# ------------------------------------------------------------------ compaction


class _Model:
    context = 4000
    free = True
    price_in = price_out = 0.0


def test_auto_compaction_keeps_undo_aligned(isolated_dirs, monkeypatch):
    monkeypatch.setattr(E, "COMPACT_RATIO", 0.75)

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.find = lambda p, m: _Model()

        def w(i, c):
            return {"id": f"w{i}", "name": "write", "arguments": json.dumps({"filePath": f"f{i}.txt", "content": c})}

        big = "x" * 9000
        eng.registry.stream_chat = scripted(
            [
                [("tool_call", w(1, "un"))],
                [("text", "t1 " + big)],
                [("tool_call", w(2, "deux"))],
                [("text", "t2 " + big)],
                [("text", "RESUME")],  # compaction
                [("text", "t3")],
            ]
        )
        s = await eng.create_session("t")
        for t in ("tour1", "tour2", "tour3"):
            await drive(eng, s["id"], t)
        sess = eng._session(s["id"])
        turns = len(eng._user_positions(sess))
        assert len(sess.snapshots) == turns
        # Annuler le dernier tour (qui n'a rien écrit) ne doit pas effacer le travail des tours résumés.
        eng.truncate_at_turn(s["id"], turns - 1, True)
        assert (isolated_dirs / "f1.txt").exists() and (isolated_dirs / "f2.txt").exists()

    asyncio.run(main())


def test_single_turn_compaction_keeps_the_request(isolated_dirs, monkeypatch):
    monkeypatch.setattr(E, "COMPACT_RATIO", 0.75)
    (isolated_dirs / "gros.txt").write_text(("y" * 80 + "\n") * 250)

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.find = lambda p, m: _Model()
        seen: list[list[dict]] = []
        steps = iter(
            [
                [("tool_call", {"id": "r", "name": "read", "arguments": json.dumps({"filePath": "gros.txt"})})],
                [("text", "RESUME")],  # compaction
                [("text", "fini")],
            ]
        )

        async def stream_chat(provider_id, model_id, messages, *a, **k):
            seen.append(messages)
            for ev in next(steps):
                yield ev

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session("t")
        await drive(eng, s["id"], "analyse gros.txt")
        last_call = seen[-1]
        assert last_call[-1]["role"] == "user"  # le modèle a une demande à traiter
        assert any(m.get("content") == "analyse gros.txt" for m in last_call)

    asyncio.run(main())


# ------------------------------------------------------------------ outils


def _ctx(project_dir):
    from phanos.engine.tools import ToolContext

    async def allow(*a):
        return None

    return ToolContext(
        project_dir=str(project_dir),
        session_id="s",
        call_id="c",
        agent="build",
        abort=asyncio.Event(),
        ask=allow,
        update=lambda m: None,
        read_files=set(),
        todos=[],
    )


def test_cancelled_bash_leaves_no_orphan_process(isolated_dirs):
    import subprocess

    from phanos.engine.tools import TOOLS

    marker = f"phanos-orphelin-{os.getpid()}"

    async def main():
        task = asyncio.create_task(TOOLS["bash"].run({"command": f"sleep 300 # {marker}"}, _ctx(isolated_dirs)))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.5)
        ps = subprocess.run(["ps", "-eo", "stat,args"], capture_output=True, text=True).stdout
        alive = [ln for ln in ps.splitlines() if marker in ln and not ln.startswith("Z")]
        assert alive == []

    asyncio.run(main())


def test_read_window_in_large_file_streams(isolated_dirs, monkeypatch):
    from phanos.engine import tools as T

    monkeypatch.setattr(T, "STREAM_READ_BYTES", 1000)  # force la lecture en flux
    (isolated_dirs / "big.log").write_text("".join(f"ligne {i}\n" for i in range(1, 501)))

    async def main():
        r = await T.TOOLS["read"].run({"filePath": "big.log", "offset": 400, "limit": 2}, _ctx(isolated_dirs))
        assert "   400\tligne 400" in r.output and "   401\tligne 401" in r.output
        assert "500 lignes au total" in r.output and "offset=402" in r.output

    asyncio.run(main())
