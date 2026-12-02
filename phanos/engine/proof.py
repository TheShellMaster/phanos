"""Contrat de preuve : une tâche n'est « prouvée » que par une commande choisie par l'utilisateur.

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

from phanos.engine.tools import _walk

PROVEN, NOT_PROVEN, INVALID = 0, 3, 4
TIMEOUT = 600
_TEST_NAMES = ("test_*", "*_test.*", "*.test.*", "*.spec.*", "*Test.java")
_TEST_DIRS = {"test", "tests", "__tests__", "spec"}
_CONFIG = {"conftest.py", "pytest.ini", "tox.ini", "pyproject.toml", "setup.cfg", "package.json", "Makefile"}


@dataclass
class Run:
    code: int
    tail: str


def run_check(command: str, cwd: Path, timeout: float = TIMEOUT) -> Run:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen(
        command,
        shell=True,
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
        out, _ = proc.communicate()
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


def protected_files(project: Path, command: str, extra: list[str] | None = None) -> dict[str, str]:
    """Empreintes des fichiers qui fondent la preuve."""
    chosen = _named_in(command, project)
    for path in _walk(project):
        rel = path.relative_to(project)
        if (
            path.name in _CONFIG
            or _TEST_DIRS.intersection(rel.parts[:-1])
            or any(fnmatch.fnmatch(path.name, p) for p in _TEST_NAMES)
            or any(fnmatch.fnmatch(str(rel), p) for p in extra or [])
        ):
            chosen.add(path)
    return {os.path.relpath(p, project): _digest(p) for p in chosen}


def tampered(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Fichiers de preuve modifiés ou supprimés, et configurations de test ajoutées.
    Un nouveau fichier de test n'affaiblit pas les tests existants : il est accepté."""
    changed = [p for p, h in before.items() if after.get(p) != h]
    changed += [p for p in after if p not in before and Path(p).name in _CONFIG]
    return sorted(changed)
