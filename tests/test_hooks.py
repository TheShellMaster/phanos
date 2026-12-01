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


def test_posttooluse_message_appended(isolated_dirs):
    marker = isolated_dirs / "marqueur.txt"
    _user_config(
        isolated_dirs,
        {"hooks": {"PostToolUse": [_hook(f"echo formaté >&2; touch {marker}; exit 1", "write")]}},
    )

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        eng.registry.stream_chat = scripted(
            [[("tool_call", _write_call()), ("finish", "tool_calls")], [("text", "ok")]]
        )
        s = await eng.create_session("t")
        await _drive(eng, s["id"], "crée a.txt")
        assert marker.exists()
        assert "[hook PostToolUse]" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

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
        assert not outcome.blocked
        assert "souci" in outcome.message and "code 1" in outcome.message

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
        assert not outcome.blocked and "délai" in outcome.message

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
