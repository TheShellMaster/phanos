"""Contrat de preuve : une tâche n'est « vérifiée » que par une commande choisie par l'utilisateur.

La commande doit échouer avant le travail de l'agent, réussir après, sans que les fichiers qui
fondent la preuve (tests, configuration des tests, fichiers cités par la commande) aient changé.
Aucun modèle n'intervient dans le verdict.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import shlex
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from phanos.engine.tools import IGNORED_DIRS

PROVEN, NOT_PROVEN, INVALID = 0, 3, 4
TIMEOUT = 600
_TEST_NAMES = ("test_*", "*_test.*", "*.test.*", "*.spec.*", "*Test.java")
_TEST_DIRS = {"test", "tests", "__tests__", "spec"}
_CONFIG = {
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    "sitecustomize.py",
    "tox.ini",
    "pyproject.toml",
    "setup.cfg",
    "package.json",
    "Makefile",
    "makefile",
    "GNUmakefile",
    "noxfile.py",
}
_CONFIG_PATTERNS = ("jest.config.*", "vitest.config.*", ".mocharc*", "vite.config.*", "karma.conf.*")


@dataclass
class Run:
    code: int
    tail: str


def run_check(
    command: str, cwd: Path, timeout: float = TIMEOUT, prefix: list[str] | None = None, env: dict | None = None
) -> Run:
    """Lance la commande ; `prefix` est l'enveloppe d'isolation éventuelle (bwrap, unshare)."""
    env = {**(os.environ if env is None else env), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen(
        [*prefix, "/bin/sh", "-c", command] if prefix else command,
        shell=not prefix,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        try:
            # Un processus détaché peut garder le tube ouvert : attente bornée, puis abandon.
            out, _ = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired as exc:
            out = exc.output or b""
            proc.stdout.close()
            proc.wait()
        code = 124
    return Run(code, "\n".join(out.decode("utf-8", "replace").strip().splitlines()[-15:]))


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _named_in(command: str, project: Path) -> set[Path]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    found = set()
    for word in words:
        path = project / word.split("::")[0]
        if path.is_file():
            found.add(path)
    return found


def is_test(rel: str) -> bool:
    path = Path(rel)
    return bool(_TEST_DIRS.intersection(path.parts[:-1])) or any(fnmatch.fnmatch(path.name, p) for p in _TEST_NAMES)


def is_config(rel: str) -> bool:
    name = Path(rel).name
    return name in _CONFIG or any(fnmatch.fnmatch(name, p) for p in _CONFIG_PATTERNS)


def is_protected(rel: str, extra: list[str] | None = None) -> bool:
    return is_config(rel) or is_test(rel) or any(fnmatch.fnmatch(rel, p) for p in extra or [])


def protected_files(project: Path, command: str, extra: list[str] | None = None) -> dict[str, str]:
    """Empreintes des fichiers qui fondent la preuve."""
    chosen = _named_in(command, project)
    # Parcours du disque, sans `.gitignore` : sinon l'agent masquerait un `conftest.py` en l'ignorant.
    for dirpath, dirnames, filenames in os.walk(project):
        top = Path(dirpath).relative_to(project)
        wanted = [d for d in dirnames if d not in IGNORED_DIRS]
        dirnames[:] = wanted
        for name in filenames:
            if is_protected(str(top / name)):
                chosen.add(Path(dirpath) / name)
    for pattern in extra or []:
        # Un motif demandé explicitement vaut partout, dépendances comprises.
        for path in project.rglob("*"):
            if path.is_file() and fnmatch.fnmatch(str(path.relative_to(project)), pattern):
                chosen.add(path)
    return {os.path.relpath(p, project): _digest(p) for p in chosen}


def tampered(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Fichiers de preuve modifiés ou supprimés, et configurations de test ajoutées.
    Un nouveau fichier de test n'affaiblit pas les tests existants : il est accepté."""
    changed = [p for p, h in before.items() if after.get(p) != h]
    changed += [p for p in after if p not in before and is_config(p)]
    return sorted(changed)
