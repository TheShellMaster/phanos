"""Hooks : commandes shell déclenchées par les événements du moteur (format Claude Code)."""

import asyncio
import json
from pathlib import Path

from phanos.engine import PhanosEngine
from phanos.engine.hooks import HookRunner
from tests.test_engine import scripted


def _user_config(isolated_dirs, cfg):
    """Écrit la config utilisateur, lue par le moteur à l'initialisation (hooks compris)."""
    d = isolated_dirs.parent / "cfg"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def _hook(command, matcher=None):
    group = {"hooks": [{"type": "command", "command": command}]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


async def _drive(engine, sid, text, reply="always"):
    """Comme tests.test_engine.drive mais collecte aussi les notices publiées."""
    notices: list[str] = []
    done = asyncio.Event()

    async def listen():
        async for ev in engine.stream_events():
            p = ev["payload"]
            if p["type"] == "session.notice":
                notices.append(p["properties"]["message"])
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
    return notices


def _write_call(path="a.txt", content="A"):
    return {"id": "c1", "name": "write", "arguments": json.dumps({"filePath": path, "content": content})}


# ----------------------------------------------------------------- bout-à-bout


def test_pretooluse_blocks_write(isolated_dirs):
    _user_config(isolated_dirs, {"hooks": {"PreToolUse": [_hook("echo refusé par la politique >&2; exit 2", "write")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "compris")]]
        )
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "crée a.txt")
        assert not (isolated_dirs / "a.txt").exists()
        assert "refusé par la politique" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


def test_matcher_does_not_fire_on_other_tool(isolated_dirs):
    # Le matcher « bash|edit » ne couvre pas `write` : l'écriture a lieu.
    _user_config(isolated_dirs, {"hooks": {"PreToolUse": [_hook("exit 2", "bash|edit")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "crée a.txt")
        assert (isolated_dirs / "a.txt").read_text() == "A"

    asyncio.run(main())


def test_userpromptsubmit_block_skips_llm(isolated_dirs):
    _user_config(isolated_dirs, {"hooks": {"UserPromptSubmit": [_hook("echo interdit >&2; exit 2")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        # scripted([]) : si le LLM était appelé, next() lèverait StopIteration.
        eng.registry.stream_chat = scripted([])
        s = await eng.create_session("t")
        notices = await _drive(eng, s["id"], "bonjour")
        assert any("bloquée par un hook" in n.lower() for n in notices)
        assert eng.session_info(s["id"])["turns"] == 0  # aucun message utilisateur enregistré

    asyncio.run(main())


def test_posttooluse_exit_two_feeds_model(isolated_dirs):
    marker = isolated_dirs / "marqueur.txt"
    _user_config(
        isolated_dirs,
        {"hooks": {"PostToolUse": [_hook(f"echo lint en échec >&2; touch {marker}; exit 2", "write")]}},
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "crée a.txt")
        assert marker.exists() and (isolated_dirs / "a.txt").exists()  # l'outil a tourné
        assert "[hook PostToolUse] lint en échec" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


def test_posttooluse_nonblocking_error_goes_to_user_only(isolated_dirs):
    _user_config(isolated_dirs, {"hooks": {"PostToolUse": [_hook("echo souci >&2; exit 1", "write")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        notices = await _drive(eng, s["id"], "crée a.txt")
        assert any("souci" in n for n in notices)
        assert "souci" not in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


def test_project_config_hooks_ignored(isolated_dirs):
    # Un dépôt cloné ne doit pas exécuter de commande : .phanos/config.json est ignoré pour les hooks.
    proj_cfg = isolated_dirs / ".phanos"
    proj_cfg.mkdir()
    (proj_cfg / "config.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [_hook("exit 2", "write")]}}), encoding="utf-8"
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        assert not eng.hooks.has("PreToolUse")
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "crée a.txt")
        assert (isolated_dirs / "a.txt").read_text() == "A"

    asyncio.run(main())


# ----------------------------------------------------------- unités HookRunner


def test_runner_sends_json_on_stdin(isolated_dirs, tmp_path):
    out = tmp_path / "recu.json"
    runner = HookRunner(
        {"hooks": {"Stop": [_hook(f"cat > {out}")]}},
        str(isolated_dirs),
    )

    async def main():
        outcome = await runner.run("Stop", {"session_id": "s1"})
        assert not outcome.blocked
        payload = json.loads(Path(out).read_text(encoding="utf-8"))
        assert payload["hook_event_name"] == "Stop"
        assert payload["cwd"] == str(isolated_dirs)
        assert payload["session_id"] == "s1"

    asyncio.run(main())


def test_runner_nonzero_is_informative(isolated_dirs):
    runner = HookRunner({"hooks": {"Stop": [_hook("echo souci >&2; exit 1")]}}, str(isolated_dirs))

    async def main():
        outcome = await runner.run("Stop", {})
        assert not outcome.blocked and outcome.message == ""
        assert any("souci" in n and "code 1" in n for n in outcome.notices)

    asyncio.run(main())


def test_runner_exit_two_blocks(isolated_dirs):
    runner = HookRunner({"hooks": {"PreToolUse": [_hook("echo stop >&2; exit 2")]}}, str(isolated_dirs))

    async def main():
        outcome = await runner.run("PreToolUse", {}, target="bash")
        assert outcome.blocked and "stop" in outcome.message

    asyncio.run(main())


def test_runner_timeout(isolated_dirs):
    runner = HookRunner(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "sleep 5", "timeout": 0.2}]}]}},
        str(isolated_dirs),
    )

    async def main():
        outcome = await runner.run("Stop", {})
        assert not outcome.blocked and any("délai" in n for n in outcome.notices)

    asyncio.run(main())


def test_runner_invalid_regex_matcher_never_fires(isolated_dirs):
    runner = HookRunner({"hooks": {"PreToolUse": [_hook("exit 2", "(")]}}, str(isolated_dirs))

    async def main():
        outcome = await runner.run("PreToolUse", {}, target="bash")
        assert not outcome.blocked and outcome.message == ""

    asyncio.run(main())


def test_runner_count_and_has(isolated_dirs):
    runner = HookRunner(
        {
            "hooks": {
                "PreToolUse": [_hook("a", "write"), _hook("b", "bash")],
                "Stop": [_hook("c")],
            }
        },
        str(isolated_dirs),
    )
    assert runner.has("PreToolUse") and runner.has("Stop")
    assert not runner.has("PostToolUse")
    assert runner.count() == 3


# ------------------------------------------------------- sortie JSON et événements


def _json_hook(obj, matcher=None):
    payload = json.dumps(obj).replace("'", "'\\''")
    return _hook(f"printf '%s' '{payload}'", matcher)


def test_json_permission_decision_deny_and_allow(isolated_dirs):
    async def main():
        deny = HookRunner(
            {
                "hooks": {
                    "PreToolUse": [
                        _json_hook(
                            {
                                "hookSpecificOutput": {
                                    "permissionDecision": "deny",
                                    "permissionDecisionReason": "interdit ici",
                                }
                            }
                        )
                    ]
                }
            },
            str(isolated_dirs),
        )
        out = await deny.run("PreToolUse", {}, target="bash")
        assert out.blocked and out.message == "interdit ici"
        allow = HookRunner(
            {"hooks": {"PreToolUse": [_json_hook({"hookSpecificOutput": {"permissionDecision": "allow"}})]}},
            str(isolated_dirs),
        )
        assert (await allow.run("PreToolUse", {}, target="bash")).decision == "allow"
        legacy = HookRunner(
            {"hooks": {"PreToolUse": [_json_hook({"decision": "block", "reason": "ancien"})]}}, str(isolated_dirs)
        )
        out = await legacy.run("PreToolUse", {}, target="bash")
        assert out.blocked and out.message == "ancien"

    asyncio.run(main())


def test_pretooluse_allow_skips_permission_prompt(isolated_dirs):
    _user_config(
        isolated_dirs,
        {"hooks": {"PreToolUse": [_json_hook({"hookSpecificOutput": {"permissionDecision": "allow"}}, "write")]}},
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted([[("tool_call", _write_call())], [("text", "ok")]])
        s = await eng.create_session("t")
        # reply="reject" : si une demande d'accord apparaissait, l'écriture serait refusée.
        await _drive(eng, s["id"], "crée a.txt", reply="reject")
        assert (isolated_dirs / "a.txt").read_text() == "A"

    asyncio.run(main())


def test_pretooluse_ask_forces_prompt_for_allowed_command(isolated_dirs):
    _user_config(
        isolated_dirs,
        {"hooks": {"PreToolUse": [_json_hook({"hookSpecificOutput": {"permissionDecision": "ask"}}, "bash")]}},
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {"id": "b", "name": "bash", "arguments": json.dumps({"command": "ls"})}
        eng.registry.stream_chat = scripted([[("tool_call", call)], [("text", "ok")]])
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "liste", reply="reject")  # `ls` passe d'ordinaire sans demander
        assert "refusé" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


def test_userpromptsubmit_context_reaches_model(isolated_dirs):
    _user_config(isolated_dirs, {"hooks": {"UserPromptSubmit": [_hook("echo Branche courante : main")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        seen = []

        async def stream_chat(provider_id, model_id, messages, *a, **k):
            seen.append(messages)
            yield ("text", "ok")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session()
        await _drive(eng, s["id"], "bonjour")
        assert "Branche courante : main" in seen[0][-1]["content"]
        assert eng.session_info(s["id"])["title"] == "bonjour"  # le contexte n'entre pas dans le titre

    asyncio.run(main())


def test_session_start_context_once(isolated_dirs):
    _user_config(isolated_dirs, {"hooks": {"SessionStart": [_hook("echo consignes du jour", "startup")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        seen = []

        async def stream_chat(provider_id, model_id, messages, *a, **k):
            seen.append(messages[-1]["content"])
            yield ("text", "ok")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "un")
        await _drive(eng, s["id"], "deux")
        assert "consignes du jour" in seen[0] and "consignes du jour" not in seen[1]

    asyncio.run(main())


def test_stop_hook_exit_two_continues_then_stops(isolated_dirs, tmp_path):
    flag = tmp_path / "deja"
    # 1er passage : refuse la fin (tests non lancés) ; 2e passage : stop_hook_active, on laisse finir.
    script = f"if [ -e {flag} ]; then exit 0; fi; touch {flag}; echo lancez les tests >&2; exit 2"
    _user_config(isolated_dirs, {"hooks": {"Stop": [_hook(script)]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted([[("text", "fini")], [("text", "tests lancés")]])
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "travaille")
        hist = eng.history(s["id"])
        assert hist[-1]["content"] == "tests lancés"
        assert any(str(m.get("content", "")).endswith("lancez les tests") for m in hist if m["role"] == "user")
        assert eng.session_info(s["id"])["turns"] == 1  # le retour du hook n'est pas un tour de l'utilisateur

    asyncio.run(main())


def test_stop_hook_continuations_are_capped(isolated_dirs):
    from phanos.engine import engine as E

    _user_config(isolated_dirs, {"hooks": {"Stop": [_hook("echo encore >&2; exit 2")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        calls = 0

        async def stream_chat(*a, **k):
            nonlocal calls
            calls += 1
            yield ("text", "ok")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "go")
        assert calls == 1 + E.MAX_HOOK_CONTINUATIONS

    asyncio.run(main())


def test_continue_false_stops_turn(isolated_dirs):
    _user_config(
        isolated_dirs,
        {"hooks": {"PostToolUse": [_json_hook({"continue": False, "stopReason": "quota atteint"}, "write")]}},
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        second = _write_call("b.txt", "B")
        # Sans l'arrêt, le modèle enchaînerait sur une seconde écriture.
        eng.registry.stream_chat = scripted([[("tool_call", _write_call())], [("tool_call", second)], [("text", "x")]])
        s = await eng.create_session("t")
        notices = await _drive(eng, s["id"], "go")
        assert (isolated_dirs / "a.txt").exists() and not (isolated_dirs / "b.txt").exists()
        assert any("quota atteint" in n for n in notices)

    asyncio.run(main())


def test_notification_hook_on_permission_request(isolated_dirs, tmp_path):
    out = tmp_path / "notif.json"
    _user_config(isolated_dirs, {"hooks": {"Notification": [_hook(f"cat > {out}")]}})

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted([[("tool_call", _write_call())], [("text", "ok")]])
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "go")
        for _ in range(50):
            if out.exists() and out.read_text():
                break
            await asyncio.sleep(0.05)
        data = json.loads(out.read_text())
        assert data["hook_event_name"] == "Notification" and "autorisation" in data["message"]

    asyncio.run(main())


def test_runner_parallel_dedupe_and_env(isolated_dirs, tmp_path):
    out = tmp_path / "env.txt"
    cmd = f"echo $PHANOS_PROJECT_DIR $CLAUDE_PROJECT_DIR >> {out}"
    runner = HookRunner({"hooks": {"Stop": [_hook(cmd), _hook(cmd)]}}, str(isolated_dirs))

    async def main():
        await runner.run("Stop", {})
        assert out.read_text().split() == [str(isolated_dirs), str(isolated_dirs)]  # lancé une seule fois

    asyncio.run(main())
