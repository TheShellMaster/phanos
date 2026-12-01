"""Instantanés du projet dans un dépôt git fantôme (n'altère jamais le .git du projet).

Avant chaque demande, l'état du dossier est enregistré comme un arbre git ; `/undo` le restaure :
fichiers modifiés remis à l'identique, fichiers créés depuis supprimés. Le .gitignore du projet est respecté.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

from phanos.engine.config import data_dir

MAX_FILE_MB = 5


class Snapshots:
    def __init__(self, project_dir: str) -> None:
        self.work = Path(project_dir)
        key = hashlib.sha1(str(self.work).encode()).hexdigest()[:16]
        self.gitdir = data_dir() / "snapshots" / key
        self.enabled = shutil.which("git") is not None and self.work != Path.home()

    def _git(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(
            ["git", f"--git-dir={self.gitdir}", f"--work-tree={self.work}", *args],
            cwd=self.work,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if check and r.returncode:
            raise RuntimeError(r.stderr.strip() or f"git {args[0]} a échoué")
        return r.stdout.strip()

    def _init(self) -> None:
        if not (self.gitdir / "HEAD").exists():
            self.gitdir.mkdir(parents=True, exist_ok=True)
            self._git("init", "-q")
            self._git("config", "core.autocrlf", "false")
            excl = self.gitdir / "info" / "exclude"
            excl.parent.mkdir(exist_ok=True)
            excl.write_text(".git/\nnode_modules/\n.venv/\nvenv/\n__pycache__/\n*.pyc\n.next/\ndist/\nbuild/\n")

    def take(self) -> str | None:
        """Enregistre l'état courant ; renvoie l'identifiant d'arbre (ou None si indisponible)."""
        if not self.enabled:
            return None
        try:
            self._init()
            self._git("add", "-A", ".", check=False)
            return self._git("write-tree")
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            return None

    def restore(self, tree: str) -> list[str]:
        """Remet le dossier dans l'état `tree`. Renvoie la liste des fichiers changés."""
        self._init()
        self._git("add", "-A", ".", check=False)
        changed = self._git("diff", "--cached", "--name-status", "--no-renames", tree).splitlines()
        files: list[str] = []
        for line in changed:
            status, _, path = line.partition("\t")
            if not path:
                continue
            files.append(path)
            if status == "A":  # créé après l'instantané : on le supprime
                (self.work / path).unlink(missing_ok=True)
        self._git("read-tree", tree)
        self._git("checkout-index", "-a", "-f")
        return files
