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
        (_fix, proof.PROVEN, "PROUVÉ"),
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
