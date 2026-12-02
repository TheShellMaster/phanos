"""Fiabilité : noms d'outils inventés, échecs répétés, appels rejetés par le fournisseur."""

import asyncio
import json

import httpx
import pytest

from phanos.engine import PhanosEngine, llm
from phanos.engine.config import Config
from phanos.engine.llm import _salvage_call
from phanos.engine.prompt import AGENTS
from phanos.engine.tools import adapt_arguments, resolve_tool_name

BUILD = AGENTS["build"].tools
PLAN = AGENTS["plan"].tools


@pytest.mark.parametrize(
    ("invented", "expected"),
    [
        ("ls", "list"),
        ("repo_browser.list", "list"),
        ("repo_browser.open_file", "read"),
        ("functions.read", "read"),
        ("read<|channel|>commentary", "read"),
        ("container.exec", "bash"),
        ("commentary", None),
        ("repo_browser.apply_patch", None),
        ("serveur.read", None),
    ],
)
def test_resolve_tool_name(invented, expected):
    assert resolve_tool_name(invented, BUILD) == expected


def test_resolution_never_widens_the_agent_tools():
    assert resolve_tool_name("write_file", PLAN) is None
    assert resolve_tool_name("functions.edit", PLAN) is None


def test_adapt_arguments_exposes_the_real_command():
    assert adapt_arguments("bash", {"cmd": ["bash", "-lc", "rm -rf x"]})["command"] == "rm -rf x"
    assert adapt_arguments("bash", {"cmd": ["cat", "a b"]})["command"] == "cat 'a b'"
    assert adapt_arguments("read", {"cmd": "x"}) == {"cmd": "x"}


def test_salvage_rejected_call():
    tools = [{"type": "function", "function": {"name": "list"}}]

    def detail(name):
        generation = json.dumps({"name": name, "arguments": {"path": "."}})
        return json.dumps({"error": {"code": "tool_use_failed", "failed_generation": generation}})

    call = _salvage_call(detail("repo_browser.list"), tools)
    assert call["name"] == "list" and json.loads(call["arguments"]) == {"path": "."}
    assert _salvage_call(detail("commentary"), tools) is None
    assert _salvage_call(detail("write_file"), tools) is None
    assert _salvage_call('{"error": {"failed_generation": "pas du json"}}', tools) is None


def _run(tmp_path, monkeypatch, replies, agent="build"):
    return asyncio.run(_drive(tmp_path, monkeypatch, replies, agent))


async def _drive(tmp_path, monkeypatch, replies, agent):
    """Fait tourner le moteur sur des réponses de modèle scriptées ; renvoie (moteur, messages, avis)."""
    monkeypatch.setenv("PHANOS_DATA_DIR", str(tmp_path / "data"))
    engine = PhanosEngine(project_dir=str(tmp_path))
    queue = list(replies)

    async def fake_stream(*_args, **_kwargs):
        if not queue:
            yield ("text", "fini")
            return
        name, args = queue.pop(0)
        yield ("tool_call", {"id": f"c{len(queue)}", "name": name, "arguments": json.dumps(args)})

    notices = []
    monkeypatch.setattr(engine.registry, "stream_chat", fake_stream)
    publish = engine.publish
    monkeypatch.setattr(
        engine,
        "publish",
        lambda kind, props: (
            (notices.append(props["message"]) if kind == "session.notice" else None) or publish(kind, props)
        ),
    )
    session = await engine.create_session()
    await engine.send_prompt_async(session["id"], "vas-y", "p", "m", agent=agent)
    await engine._running[session["id"]]
    messages = engine.history(session["id"])
    await engine.close()
    return engine, messages, notices


def _results(messages):
    return [m["content"] for m in messages if m["role"] == "tool"]


def test_invented_name_runs_and_history_is_fixed(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("contenu")
    _, messages, _ = _run(tmp_path, monkeypatch, [("repo_browser.open_file", {"path": "a.txt"})])
    assert "contenu" in _results(messages)[0]
    assert messages[1]["tool_calls"][0]["function"]["name"] == "read"


def test_plan_agent_cannot_write_through_an_alias(tmp_path, monkeypatch):
    call = ("write_file", {"path": "x.txt", "content": "x"})
    _, messages, _ = _run(tmp_path, monkeypatch, [call], agent="plan")
    assert "indisponible" in _results(messages)[0]
    assert not (tmp_path / "x.txt").exists()


def test_identical_failure_is_not_replayed(tmp_path, monkeypatch):
    call = ("read", {"filePath": "absent.txt"})
    _, messages, _ = _run(tmp_path, monkeypatch, [call, call])
    first, second = _results(messages)
    assert "appel identique" not in first and "appel identique" in second


def test_same_call_allowed_again_after_a_success(tmp_path, monkeypatch):
    call = ("read", {"filePath": "tard.txt"})
    (tmp_path / "a.txt").write_text("a")
    replies = [call, ("read", {"filePath": "a.txt"}), call]
    _, messages, _ = _run(tmp_path, monkeypatch, replies)
    assert "appel identique" not in _results(messages)[2]


def test_turn_stops_after_too_many_failures(tmp_path, monkeypatch):
    replies = [("read", {"filePath": f"absent{i}"}) for i in range(12)]
    _, messages, notices = _run(tmp_path, monkeypatch, replies)
    assert len(_results(messages)) == 6
    assert any("échec" in n for n in notices)


def test_rate_limit_waits_do_not_consume_attempts(tmp_path, monkeypatch):
    """Cinq 429 avec Retry-After puis une réponse : la demande aboutit."""
    monkeypatch.setenv("PHANOS_DATA_DIR", str(tmp_path / "data"))
    statuses = [429] * 5 + [200]

    def handler(_request):
        status = statuses.pop(0)
        if status == 429:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "quota"}})
        body = 'data: {"choices": [{"delta": {"content": "ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=body)

    async def no_sleep(_delay):
        return None

    client = httpx.AsyncClient
    monkeypatch.setattr(llm.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("GROQ_API_KEY", "factice")
    registry = llm.ProviderRegistry(Config(str(tmp_path)))

    async def collect():
        return [event async for event in registry.stream_chat("groq", "m", [])]

    assert ("text", "ok") in asyncio.run(collect())


def test_unreadable_output_is_retried_and_note_matches_the_tools():
    detail = '{"error": {"message": "Parsing failed. The model generated output that could not be parsed."}}'
    assert llm._malformed_tool_call(detail)
    note = llm._with_tool_correction([], None, detail)[-1]["content"]
    assert "Aucun outil" in note and "`list`" not in note
