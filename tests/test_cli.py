import subprocess
import sys


def run(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "phanos.cli", *args], capture_output=True, text=True, env=env, timeout=60
    )


def test_help_lists_subcommands():
    r = run("--help")
    assert r.returncode == 0 and "phanos serve" in r.stdout and "uninstall" in r.stdout


def test_version():
    from phanos import __version__

    r = run("--version")
    assert __version__ in r.stdout


def test_serve_refuses_public_host_without_token(monkeypatch):
    monkeypatch.delenv("PHANOS_SERVER_TOKEN", raising=False)
    r = run("serve", "--host", "0.0.0.0", "--port", "0")
    assert r.returncode != 0 and "jeton" in (r.stderr + r.stdout)


def test_version_tuple():
    from phanos.lifecycle import _version_tuple

    assert _version_tuple("0.10.0") > _version_tuple("0.9.3")
    assert _version_tuple("v1.2.3rc1") == (1, 2, 3)


def test_prompt_mode_accepts_continue_and_session():
    import inspect

    from phanos import _cli

    params = inspect.signature(_cli._run_single_prompt_cli).parameters
    assert "continue_last" in params and "session_id" in params


def test_subcommand_help_does_not_run(monkeypatch, capsys):
    import pytest

    from phanos import cli, lifecycle

    called = []
    monkeypatch.setattr(lifecycle, "upgrade", lambda: called.append("upgrade") or 0)
    monkeypatch.setattr(lifecycle, "doctor", lambda: called.append("doctor") or 0)
    for cmd in ("upgrade", "doctor"):
        with pytest.raises(SystemExit) as e:
            cli._subcommand([cmd, "--help"])
        assert e.value.code == 0
    assert called == []
    assert "utilisation : phanos doctor" in capsys.readouterr().out


def test_summarize_tool_output():
    from phanos._cli import summarize_tool_output as s

    assert s("read", "completed", {"output": "1 a\n2 b"}) == "2 lignes lues"
    assert s("edit", "completed", {"output": "/abs/path/x.py modifié"}) == "Fichier modifié"
    assert s("bash", "completed", {"output": ".\n1 passed in 0.1s"}) == "1 passed in 0.1s"
    assert s("grep", "completed", {"output": ""}) == "Aucun résultat"
    assert s("glob", "completed", {"output": "Aucun fichier trouvé."}) == "Aucun résultat"
    assert s("glob", "completed", {"output": "a.py"}) == "1 résultat"
    assert s("task", "completed", {"output": "a\nb"}) == "Sous-agent terminé (2 lignes de réponse)"
    assert s("bash", "error", {"error": "boom\ndetail"}) == "boom"
    long = s("edit", "error", {"error": "mot " * 40})
    assert long.endswith("mot…") and len(long) <= 100


def test_bash_header_hides_project_dir(monkeypatch):
    from phanos.ui.widgets.claude_tools import tool_call_widget as w

    monkeypatch.setattr(w, "BASE_DIR", "/p/proj")
    assert w.format_tool_header("bash", {"command": "cd /p/proj && pytest /p/proj/tests"}) == ("Bash", "pytest tests")


def test_read_header_hides_default_window():
    from phanos.ui.widgets.claude_tools.tool_call_widget import format_tool_header as h

    assert h("read", {"filePath": "a.py", "offset": 1, "limit": 200}) == ("Read", "a.py")
    assert h("read", {"filePath": "a.py", "offset": 50, "limit": 20}) == ("Read", "a.py (lignes 50–69)")
    assert h("read", {"filePath": "a.py", "offset": 50}) == ("Read", "a.py (dès la ligne 50)")


def test_prompt_from_stdin_requires_text(monkeypatch, capsys):
    import io

    import pytest

    from phanos import _cli

    monkeypatch.setattr("sys.argv", ["phanos", "-p"])
    monkeypatch.setattr("sys.stdin", io.StringIO("   "))
    with pytest.raises(SystemExit) as exc:
        _cli.main()
    assert exc.value.code == 2
    assert "aucune invite" in capsys.readouterr().err


def test_unknown_session_and_missing_dir_rejected(monkeypatch, tmp_path, capsys):
    import pytest

    from phanos import _cli

    monkeypatch.setattr("sys.argv", ["phanos", "-p", "x", str(tmp_path / "absent")])
    with pytest.raises(SystemExit) as exc:
        _cli.main()
    assert exc.value.code == 2

    monkeypatch.setattr("sys.argv", ["phanos", "-s", "ses_inconnue", "-p", "x", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        _cli.main()
    assert exc.value.code == 1
    assert "Session introuvable" in capsys.readouterr().err


def test_serve_rejects_missing_dir(monkeypatch, tmp_path):
    import pytest

    from phanos import cli

    monkeypatch.setattr("sys.argv", ["phanos", "serve", str(tmp_path / "absent")])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_doctor_flags_invalid_config(isolated_dirs, monkeypatch, capsys):
    from phanos import lifecycle
    from phanos.engine.config import config_dir

    monkeypatch.setattr(lifecycle, "check_for_update", lambda force=False: "")
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text("{oups")
    assert lifecycle.doctor() == 1
    assert "JSON invalide ligne 1, colonne 2" in capsys.readouterr().out


def test_upgrade_uses_install_source_not_pypi_name(monkeypatch):
    from phanos import lifecycle

    monkeypatch.setattr(lifecycle, "_direct_url", lambda: "git+https://example.com/phanos.git")
    calls = []
    inst = type("I", (), {"method": "pip", "source": None, "describe": lambda self: "pip"})()
    monkeypatch.setattr(lifecycle, "detect_install", lambda: inst)

    class R:
        returncode = 1
        stdout = stderr = ""

    monkeypatch.setattr(lifecycle, "_run", lambda cmd, **kw: calls.append(cmd) or R())
    lifecycle.upgrade()
    assert calls[0][-1] == "git+https://example.com/phanos.git"


def test_update_check_survives_corrupt_cache(isolated_dirs, monkeypatch):
    from phanos import lifecycle
    from phanos.engine.config import data_dir

    monkeypatch.delenv("PHANOS_NO_UPDATE_CHECK", raising=False)
    data_dir().mkdir(parents=True, exist_ok=True)
    (data_dir() / "update-check.json").write_text("[]")
    inst = type("I", (), {"method": "clone", "source": None})()
    monkeypatch.setattr(lifecycle, "detect_install", lambda: inst)
    assert lifecycle.check_for_update() is None


def test_export_to_unwritable_path_is_clean(isolated_dirs):
    import os

    from phanos.engine.engine import Session, SessionStore

    s = Session("ses_export1", str(isolated_dirs))
    s.messages.append({"role": "user", "content": "bonjour"})
    SessionStore().save(s)
    env = {**os.environ}
    r = subprocess.run(
        [sys.executable, "-m", "phanos.cli", str(isolated_dirs), "--export", "ses_export1", "-o", "/nexiste/pas/x.md"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert r.returncode == 1 and "Écriture impossible" in r.stderr and "Traceback" not in r.stderr


def test_yes_without_prompt_is_rejected(tmp_path):
    import subprocess
    import sys

    r = subprocess.run(
        [sys.executable, "-m", "phanos", "-y", str(tmp_path)], capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 2 and "--yes" in r.stderr


def _fake_prompt_env(monkeypatch, steps):
    """Mode -p sans réseau : un fournisseur factice et des réponses scriptées."""
    from phanos import _cli
    from phanos.core.providers import ModelEntry
    from phanos.engine import PhanosEngine
    from phanos.engine.llm import ProviderRegistry

    entry = ModelEntry(provider_id="fake", provider_name="Fake", model_id="m", display_name="m")

    class Catalog:
        providers = {"fake": object()}
        preferred = ""

        async def refresh(self, client):
            return None

        def find_model(self, s):
            return entry

        def get_default_model(self):
            return entry

    it = iter(steps)

    async def stream_chat(self, provider_id, model_id, messages, *a, **k):
        for ev in next(it):
            yield ev

    async def no_server(self):
        return {"healthy": True}

    monkeypatch.setattr(_cli, "ProviderCatalog", Catalog)
    monkeypatch.setattr(ProviderRegistry, "stream_chat", stream_chat)
    monkeypatch.setattr(PhanosEngine, "ensure_server", no_server)
    return _cli


def test_prompt_mode_stdout_has_final_answer_only(isolated_dirs, monkeypatch, capsys):
    import asyncio
    import json as _json

    call = {"id": "c", "name": "list", "arguments": _json.dumps({"path": "."})}
    cli = _fake_prompt_env(
        monkeypatch, [[("text", "Je regarde le dossier."), ("tool_call", call)], [("text", "Réponse finale.")]]
    )
    code = asyncio.run(cli._run_single_prompt_cli(str(isolated_dirs), "liste", None))
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == "Réponse finale."  # ni en-tête, ni outils, ni narration intermédiaire
    assert "Phanos" in captured.err and "Je regarde" not in captured.out


def test_prompt_mode_json_output(isolated_dirs, monkeypatch, capsys):
    import asyncio
    import json as _json

    usage = {"prompt_tokens": 12, "completion_tokens": 3}
    cli = _fake_prompt_env(monkeypatch, [[("text", "quarante-deux"), ("usage", usage)]])
    code = asyncio.run(cli._run_single_prompt_cli(str(isolated_dirs), "q", None, output_format="json"))
    data = _json.loads(capsys.readouterr().out)
    assert code == 0
    assert data["type"] == "result" and data["result"] == "quarante-deux" and data["is_error"] is False
    assert data["usage"] == {"input_tokens": 12, "output_tokens": 3} and data["session_id"].startswith("ses_")


def test_prompt_mode_stream_json_lines(isolated_dirs, monkeypatch, capsys):
    import asyncio
    import json as _json

    cli = _fake_prompt_env(monkeypatch, [[("text", "ok")]])
    asyncio.run(cli._run_single_prompt_cli(str(isolated_dirs), "q", None, output_format="stream-json"))
    lines = [_json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert any(ln.get("type") == "message.part.delta" for ln in lines)
    assert lines[-1]["type"] == "result" and lines[-1]["result"] == "ok"


def test_prompt_mode_refused_write_exits_one_with_clear_reason(isolated_dirs, monkeypatch, capsys):
    import asyncio
    import io
    import json as _json

    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # pas de terminal : refus automatique
    call = {"id": "w", "name": "write", "arguments": _json.dumps({"filePath": "x.txt", "content": "a"})}
    cli = _fake_prompt_env(monkeypatch, [[("tool_call", call)], [("text", "Voici le contenu : a")]])
    code = asyncio.run(cli._run_single_prompt_cli(str(isolated_dirs), "écris", None, output_format="json"))
    data = _json.loads(capsys.readouterr().out)
    assert code == 1 and data["permission_denied"] is True and not (isolated_dirs / "x.txt").exists()


def test_prompt_mode_unknown_agent(isolated_dirs, monkeypatch, capsys):
    import asyncio

    cli = _fake_prompt_env(monkeypatch, [])
    assert asyncio.run(cli._run_single_prompt_cli(str(isolated_dirs), "q", None, agent="inexistant")) == 2
    assert "Agent principal inconnu" in capsys.readouterr().err


def test_prompt_only_flags_rejected_without_prompt(tmp_path, monkeypatch, capsys):
    import pytest

    from phanos import _cli

    for flags in (["--output-format", "json"], ["--agent", "plan"], ["--max-turns", "3"]):
        monkeypatch.setattr("sys.argv", ["phanos", *flags, str(tmp_path)])
        with pytest.raises(SystemExit):
            _cli.main()
        assert "qu'avec -p" in capsys.readouterr().err


def test_prompt_flag_followed_by_options_takes_positional_prompt(monkeypatch, isolated_dirs):
    import pytest

    from phanos import _cli

    seen = {}

    async def fake_run(**kw):
        seen.update(kw)
        return 0

    monkeypatch.chdir(isolated_dirs)
    monkeypatch.setattr(_cli, "_run_single_prompt_cli", fake_run)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.argv", ["phanos", "-p", "--output-format", "json", "explique ce dépôt"])
    with pytest.raises(SystemExit) as exc:
        _cli.main()
    assert exc.value.code == 0
    assert seen["prompt"] == "explique ce dépôt" and seen["output_format"] == "json"
    assert seen["project_dir"] == str(isolated_dirs)
