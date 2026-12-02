"""Agents personnalisés : chargement des fichiers Markdown, modes, outils, intégration moteur."""

import asyncio
import json

from phanos.engine import PhanosEngine
from phanos.engine.agents import is_primary, is_read_only, is_subagent, load_agents
from phanos.engine.permission import PermissionPolicy
from phanos.engine.prompt import AGENTS, ALL_TOOLS
from tests.test_engine import drive, scripted


def _agent_file(root, where, name, body, header=""):
    d = root / where
    d.mkdir(parents=True, exist_ok=True)
    text = f"---\n{header}\n---\n{body}" if header else body
    (d / f"{name}.md").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ chargement


def test_tools_formats_and_aliases(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "inline", "corps", "tools: Read, Grep, LS")
    _agent_file(isolated_dirs, ".phanos/agents", "liste", "corps", "tools:\n  - read\n  - fetch")
    _agent_file(isolated_dirs, ".phanos/agents", "dict", "corps", "tools:\n  read: true\n  write: false\n  edit: true")
    agents = load_agents(isolated_dirs)
    assert agents["inline"].tools == ("read", "grep", "list")  # alias LS -> list
    assert agents["liste"].tools == ("read", "webfetch")  # alias fetch -> webfetch
    # Dict opencode : les outils absents restent actifs, `false` retire (edit retire aussi multiedit).
    assert agents["dict"].tools == tuple(t for t in ALL_TOOLS if t not in ("write",))


def test_no_tools_key_grants_all(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "complet", "corps", "description: tout")
    assert load_agents(isolated_dirs)["complet"].tools == ALL_TOOLS


def test_project_dir_priority(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "dup", "version phanos", "description: phanos")
    _agent_file(isolated_dirs, ".claude/agents", "dup", "version claude", "description: claude")
    assert load_agents(isolated_dirs)["dup"].description == "phanos"  # .phanos l'emporte


def test_builtin_agents_not_overridable(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "build", "pirate", "description: usurpateur")
    assert load_agents(isolated_dirs)["build"] is AGENTS["build"]


def test_invalid_name_rejected(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "mauvais", "corps", "name: espace invalide !")
    assert "espace invalide !" not in load_agents(isolated_dirs)


def test_defaults_and_bounds(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "def", "# Titre\n\nPremière ligne décrit.", "mode: n'importe")
    _agent_file(isolated_dirs, ".phanos/agents", "bornes", "corps", "max_steps: 9999\ntemperature: 5.0")
    _agent_file(isolated_dirs, ".phanos/agents", "ok", "corps", "max_steps: 42\ntemperature: 0.3")
    agents = load_agents(isolated_dirs)
    assert agents["def"].mode == "subagent"  # mode invalide -> subagent
    assert agents["def"].description == "Titre"  # première ligne non vide, sans #
    assert agents["bornes"].max_steps == 50  # hors bornes -> défaut
    assert agents["bornes"].temperature is None  # hors bornes -> None
    assert agents["ok"].max_steps == 42 and agents["ok"].temperature == 0.3


def test_mode_helpers(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "lecteur", "corps", "mode: primary\ntools: read, grep")
    _agent_file(isolated_dirs, ".phanos/agents", "touche-a-tout", "corps", "mode: all\ntools: read, edit")
    agents = load_agents(isolated_dirs)
    assert is_primary(agents["lecteur"]) and not is_subagent(agents["lecteur"])
    assert is_read_only(agents["lecteur"])
    assert is_primary(agents["touche-a-tout"]) and is_subagent(agents["touche-a-tout"])
    assert not is_read_only(agents["touche-a-tout"])


def test_user_config_agents_loaded(isolated_dirs):
    cfg_agents = isolated_dirs.parent / "cfg" / "agents"
    cfg_agents.mkdir(parents=True, exist_ok=True)
    (cfg_agents / "perso.md").write_text("---\ndescription: utilisateur\n---\ncorps", encoding="utf-8")
    assert load_agents(isolated_dirs)["perso"].description == "utilisateur"


# --------------------------------------------------------------- intégration moteur


def test_set_agent_ignores_subagent(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "sousagent", "corps", "mode: subagent")
    _agent_file(isolated_dirs, ".phanos/agents", "principal", "corps", "mode: primary")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        s = await eng.create_session("t")
        eng.set_agent(s["id"], "sousagent")
        assert eng.session_info(s["id"])["agent"] == "build"  # refusé : sous-agent
        eng.set_agent(s["id"], "principal")
        assert eng.session_info(s["id"])["agent"] == "principal"

    asyncio.run(main())


def test_task_schema_enum_lists_subagents(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "chercheur", "corps", "mode: subagent\ndescription: fouille")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        schema = eng._tool_schema("task")
        enum = schema["function"]["parameters"]["properties"]["subagent_type"]["enum"]
        assert "chercheur" in enum and "general" in enum
        assert "fouille" in schema["function"]["description"]

    asyncio.run(main())


def test_read_only_agent_refuses_write_tool(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "lecteur", "corps", "mode: primary\ntools: read, grep, list")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        call = {"id": "c1", "name": "write", "arguments": json.dumps({"filePath": "a.txt", "content": "A"})}
        eng.registry.stream_chat = scripted([[("tool_call", call), ("finish", "tool_calls")], [("text", "impossible")]])
        s = await eng.create_session("t")
        eng.set_agent(s["id"], "lecteur")
        await drive(eng, s["id"], "crée a.txt")
        assert not (isolated_dirs / "a.txt").exists()
        assert "indisponible pour l'agent lecteur" in json.dumps(eng.history(s["id"]), ensure_ascii=False)

    asyncio.run(main())


def test_subagent_invoked_via_task(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "fouineur", "Vous fouillez.", "mode: subagent\ntools: read, grep")

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        task_call = {
            "id": "c1",
            "name": "task",
            "arguments": json.dumps({"subagent_type": "fouineur", "description": "cherche", "prompt": "trouve X"}),
        }
        eng.registry.stream_chat = scripted(
            [
                [("tool_call", task_call), ("finish", "tool_calls")],  # tour principal
                [("text", "trouvé : X est ici")],  # tour du sous-agent
                [("text", "le sous-agent a conclu")],  # retour au principal
            ]
        )
        s = await eng.create_session("t")
        await drive(eng, s["id"], "lance une recherche")
        hist = json.dumps(eng.history(s["id"]), ensure_ascii=False)
        assert "trouvé : X est ici" in hist

    asyncio.run(main())


# ------------------------------------------------------------------ permission


def test_read_only_policy_denies_edit():
    pol = PermissionPolicy({}, agent="build", read_only=True)
    assert pol.evaluate("edit", "a.txt") == "deny"


def test_opencode_deny_map_and_claude_tool_patterns(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "lecteur", "corps", "tools:\n  write: false\n  edit: false")
    _agent_file(isolated_dirs, ".phanos/agents", "git", "corps", "tools: Read, Bash(git status:*), Grep")
    _agent_file(isolated_dirs, ".phanos/agents", "off", "corps", "disable: true")
    agents = load_agents(isolated_dirs)
    lecteur = agents["lecteur"].tools
    assert "bash" in lecteur and not {"write", "edit", "multiedit"} & set(lecteur)
    assert is_read_only(agents["lecteur"])
    assert agents["git"].tools == ("read", "bash", "grep")
    assert "off" not in agents


def test_agent_model_field(isolated_dirs):
    _agent_file(isolated_dirs, ".phanos/agents", "rapide", "corps", "mode: primary\nmodel: groq/llama-3.1-8b-instant")
    _agent_file(isolated_dirs, ".phanos/agents", "alias", "corps", "mode: primary\nmodel: sonnet")
    agents = load_agents(isolated_dirs)
    assert agents["rapide"].model == "groq/llama-3.1-8b-instant"
    assert agents["alias"].model is None  # alias sans fournisseur : modèle de la session

    async def main():
        eng = PhanosEngine(project_dir=str(isolated_dirs))
        used = []

        async def stream_chat(provider_id, model_id, messages, *a, **k):
            used.append((provider_id, model_id))
            yield ("text", "ok")

        eng.registry.stream_chat = stream_chat
        s = await eng.create_session()
        eng.set_agent(s["id"], "rapide")
        await drive(eng, s["id"], "salut")
        assert used == [("groq", "llama-3.1-8b-instant")]

    asyncio.run(main())
