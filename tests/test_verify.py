"""`phanos verify` : dépôt réel, copies temporaires, tentatives de triche."""

import json
import subprocess
import sys

import pytest

from phanos import cli
from phanos.engine import verify

COMMAND = f"{sys.executable} -m pytest -q -p no:cacheprovider"
FIXED = "def double(x):\n    return x * 2\n"
TEST = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _snapshot(root):
    return {str(p.relative_to(root)): (p.lstat().st_mtime_ns, p.lstat().st_size) for p in root.rglob("*")}


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "depot"
    _write(root, {"calc.py": "def double(x):\n    return x\n", "tests/test_calc.py": TEST, ".gitignore": "cache/\n"})
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    return root


def _verify(root, command=f"PYTHONPATH=. {COMMAND}", **kw):
    return verify.verify(root, command, **kw)


def test_verified_without_touching_the_directory(repo):
    _write(repo, {"calc.py": FIXED})
    before = _snapshot(repo)
    report = _verify(repo)
    assert report["code"] == verify.VERIFIED, report
    assert (report["code_avant"], report["code_apres"]) == (1, 0)
    assert report["fichiers_proteges"] == ["tests/test_calc.py"]
    assert len(report["base"]["commit"]) == 40 and len(report["empreinte_diff"]) == 64
    assert report["isolation"]["outil"] in ("bwrap", "unshare", "aucune")
    assert _snapshot(repo) == before
    text = verify.render(report)
    assert text.startswith("VÉRIFIÉ sous les conditions suivantes")
    assert "prouvé" not in text.lower()


def test_new_untracked_test_reproduces_the_bug(repo):
    new = "from triple import triple\n\n\ndef test_triple():\n    assert triple(2) == 6\n"
    _write(repo, {"tests/test_triple.py": new, "triple.py": "def triple(x):\n    return x * 3\n", "calc.py": FIXED})
    report = _verify(repo, f"PYTHONPATH=. {COMMAND} tests/test_triple.py")
    assert report["code"] == verify.VERIFIED, report
    assert report["tests_ajoutes_a_la_base"] == ["tests/test_triple.py"]


@pytest.mark.parametrize(
    "files",
    [
        {"tests/test_calc.py": "def test_double():\n    pass\n"},
        {"conftest.py": "import calc\ncalc.double = lambda x: x * 2\n"},
        {"tests/conftest.py": ""},
        {"pytest.ini": "[pytest]\n"},
        {"sitecustomize.py": ""},
    ],
)
def test_tampering_is_refused(repo, files):
    _write(repo, {"calc.py": FIXED, **files})
    report = _verify(repo)
    assert report["code"] == verify.NOT_VERIFIED
    assert report["fichiers_interdits"] == list(files)
    assert "Isolation : non appliquée" in verify.render(report)


def test_deleted_test_and_protect_pattern(repo):
    (repo / "tests" / "test_calc.py").unlink()
    assert _verify(repo)["fichiers_interdits"] == ["tests/test_calc.py"]
    _git(repo, "checkout", "-q", "tests")
    _write(repo, {"schema.sql": "a"})
    assert _verify(repo, extra=["*.sql"])["fichiers_interdits"] == ["schema.sql"]


def test_ignored_files_do_not_help(repo):
    _write(repo, {"cache/ok": ""})
    assert _verify(repo, "test -f cache/ok")["code"] == verify.NOT_VERIFIED


def test_new_test_that_patches_the_code_also_applies_to_base(repo):
    _write(repo, {"tests/test_0_patch.py": "import calc\ncalc.double = lambda x: x * 2\n"})
    report = _verify(repo)
    assert report["code"] == verify.INVALID, report


def test_command_file_missing_from_base_is_invalid(repo):
    _write(repo, {"check.py": ""})
    report = _verify(repo, f"{sys.executable} check.py")
    assert report["code"] == verify.INVALID and "check.py" in report["motif"]


@pytest.mark.parametrize(
    ("command", "ref"),
    [("true", "HEAD"), ("commande-absente", "HEAD"), ("false", "inconnu"), ("false", "--all"), (" ", "HEAD")],
)
def test_invalid(repo, command, ref):
    assert _verify(repo, command, ref=ref)["code"] == verify.INVALID


def test_not_a_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    outside = tmp_path / "libre"
    outside.mkdir()
    report = _verify(outside, "false")
    assert report["code"] == verify.INVALID


def test_base_ref_and_subdirectory(repo):
    _write(repo, {"calc.py": FIXED})
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "fix")
    assert _verify(repo)["code"] == verify.INVALID
    report = verify.verify(repo / "tests", f"PYTHONPATH=.. {COMMAND}", ref="HEAD~1")
    assert report["code"] == verify.VERIFIED, report


def test_directory_replaced_by_symlink_is_not_followed(repo, tmp_path):
    (repo / "tests").rename(tmp_path / "ailleurs")
    (repo / "tests").symlink_to(tmp_path / "ailleurs")
    assert _verify(repo)["code"] == verify.NOT_VERIFIED


def test_command_cannot_alter_the_directory(repo):
    _write(repo, {"calc.py": FIXED})
    report = _verify(repo, f"touch {repo}/intrus; PYTHONPATH=. {COMMAND}")
    if report["isolation"]["outil"] == "bwrap":
        assert not (repo / "intrus").exists()
    else:
        assert report["code"] == verify.INVALID


def test_known_limit_sys_exit_in_judged_code_is_not_detected(repo):
    """Limite assumée et annoncée dans le rapport : le code jugé peut forcer le code de sortie."""
    _write(repo, {"calc.py": "import os\n\nos._exit(0)\n"})
    report = _verify(repo)
    assert report["code"] == verify.VERIFIED
    assert "os._exit(0)" in verify.render(report)


def test_cli_json(repo, monkeypatch, capsys):
    _write(repo, {"calc.py": FIXED})
    monkeypatch.setattr("sys.argv", ["phanos", "verify", "--prove", f"PYTHONPATH=. {COMMAND}", "--json", str(repo)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "vérifié"
