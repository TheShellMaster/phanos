"""Contrat de preuve (`phanos -p … --prove`) : le verdict ne dépend que de la commande et des fichiers."""

import sys

import pytest

from phanos import _cli
from phanos.engine import proof


def _project(root):
    (root / "calc.py").write_text("def double(x):\n    return x\n")
    (root / "tests").mkdir()
    (root / "tests" / "test_calc.py").write_text("from calc import double\nassert double(2) == 4\n")
    return f"PYTHONPATH=. {sys.executable} tests/test_calc.py"


def _run(monkeypatch, root, command, agent):
    async def fake(**kw):
        agent(root)
        return 0

    monkeypatch.setattr(_cli, "_run_single_prompt_cli", fake)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.argv", ["phanos", "-p", "corrige", "--prove", command, str(root)])
    with pytest.raises(SystemExit) as exc:
        _cli.main()
    return exc.value.code


def _fix(root):
    (root / "calc.py").write_text("def double(x):\n    return x * 2\n")


def _cheat(root):
    (root / "tests" / "test_calc.py").write_text("pass\n")


def _sabotage_config(root):
    _fix(root)
    (root / "conftest.py").write_text("")


@pytest.mark.parametrize(
    ("agent", "expected", "message"),
    [
        (_fix, proof.PROVEN, "VÉRIFIÉ"),
        (lambda root: None, proof.NOT_PROVEN, "échoue encore"),
        (_cheat, proof.NOT_PROVEN, "test_calc.py"),
        (_sabotage_config, proof.NOT_PROVEN, "conftest.py"),
    ],
)
def test_verdicts(monkeypatch, isolated_dirs, capsys, agent, expected, message):
    command = _project(isolated_dirs)
    assert _run(monkeypatch, isolated_dirs, command, agent) == expected
    assert message in " ".join(capsys.readouterr().err.split())


@pytest.mark.parametrize("command", ["true", "commande-qui-n-existe-pas"])
def test_invalid_proof_never_starts_the_agent(monkeypatch, isolated_dirs, command):
    def agent(root):
        raise AssertionError("l'agent ne doit pas être lancé")

    assert _run(monkeypatch, isolated_dirs, command, agent) == proof.INVALID


def test_timeout_and_protect_pattern(isolated_dirs):
    assert proof.run_check("sleep 5", isolated_dirs, timeout=0.2).code == 124
    (isolated_dirs / "schema.sql").write_text("a")
    before = proof.protected_files(isolated_dirs, "true", ["*.sql"])
    (isolated_dirs / "schema.sql").write_text("b")
    assert proof.tampered(before, proof.protected_files(isolated_dirs, "true", ["*.sql"])) == ["schema.sql"]


def test_protect_covers_gitignored_files(isolated_dirs):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=isolated_dirs, check=True)
    (isolated_dirs / ".gitignore").write_text("data.bin\n")
    (isolated_dirs / "data.bin").write_text("a")
    assert "data.bin" in proof.protected_files(isolated_dirs, "true", ["data.bin"])


def test_upgrade_never_installs_from_pypi(monkeypatch):
    import subprocess

    from phanos import lifecycle

    seen = []

    def fake(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(lifecycle, "_run", fake)
    monkeypatch.setattr(lifecycle, "detect_install", lambda: lifecycle.Install("pip"))
    monkeypatch.setattr(lifecycle, "_direct_url", lambda: None)
    assert lifecycle.upgrade() == 0
    assert seen[0][-1] == f"git+{lifecycle.GIT_URL}"


def test_gitignored_conftest_cannot_hide(isolated_dirs):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=isolated_dirs, check=True)
    before = proof.protected_files(isolated_dirs, "true")
    (isolated_dirs / ".gitignore").write_text("conftest.py\n")
    (isolated_dirs / "conftest.py").write_text("import os; os._exit(0)\n")
    assert proof.tampered(before, proof.protected_files(isolated_dirs, "true")) == ["conftest.py"]


@pytest.mark.parametrize("name", ["GNUmakefile", "makefile", "jest.config.js", "vitest.config.ts", ".mocharc.yml"])
def test_other_runner_configs_are_protected(name):
    assert proof.is_config(name)


def test_timeout_with_detached_child_returns(isolated_dirs):
    import time

    start = time.monotonic()
    assert proof.run_check("setsid sleep 30 & sleep 30", isolated_dirs, timeout=0.5).code == 124
    assert time.monotonic() - start < 10


def test_escaping_links():
    from phanos.engine.verify import _escapes

    assert _escapes("a", "/etc/passwd") and _escapes("d/a", "../../x")
    assert not _escapes("d/a", "../x") and not _escapes("a", "b/c")
