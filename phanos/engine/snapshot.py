"""Instantanés du projet dans un dépôt git fantôme (n'altère jamais le .git du projet).

Avant chaque demande, l'état du dossier est enregistré comme un arbre git ; `/undo` le restaure :
fichiers modifiés remis à l'identique, fichiers créés depuis supprimés. Le .gitignore du projet est respecté.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

from phanos.engine.config import data_dir

MAX_FILE_MB = 5
MAX_NEW_FILES = 20_000  # au-delà, le dossier n'est pas un projet de code : instantanés désactivés


class Snapshots:
    def __init__(self, project_dir: str) -> None:
        self.work = Path(project_dir)
        key = hashlib.sha1(str(self.work).encode()).hexdigest()[:16]
        self.gitdir = data_dir() / "snapshots" / key
        self.enabled = shutil.which("git") is not None and self.work not in (Path.home(), Path("/"))
        self.disabled_reason = "" if self.enabled else "git absent, dossier personnel ou racine du système"
        # Fichiers trop lourds pour être copiés que la dernière restauration n'a pas pu remettre.
        self.unrestored: list[str] = []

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
            # Copies des fichiers du projet : privées, comme les sessions.
            for d in (data_dir(), data_dir() / "snapshots", self.gitdir):
                with contextlib.suppress(OSError):
                    os.chmod(d, 0o700)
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
            if not self._guard():
                return None
            self._git("add", "-A", ".", check=False)
            tree = self._git("write-tree")
            self._record_large(tree)
            # Compacte les objets épars ; les instantanés de plus de deux semaines sont élagués.
            self._git("gc", "--auto", "--quiet", check=False)
            return tree
        except subprocess.TimeoutExpired:
            # Dossier trop lourd : on n'impose pas 60 s d'attente à chaque tour.
            self.enabled = False
            self.disabled_reason = "dossier trop volumineux (délai dépassé)"
            return None
        except (RuntimeError, OSError):
            return None

    def _guard(self) -> bool:
        """Exclut les fichiers volumineux et refuse les dossiers démesurés avant `git add`."""
        out = subprocess.run(
            [
                "git",
                f"--git-dir={self.gitdir}",
                f"--work-tree={self.work}",
                "ls-files",
                "-o",
                "--exclude-standard",
                "-z",
            ],
            cwd=self.work,
            capture_output=True,
            timeout=60,
            check=False,
        ).stdout
        names = [n for n in out.decode("utf-8", "surrogateescape").split("\0") if n]
        if len(names) > MAX_NEW_FILES:
            self.enabled = False
            self.disabled_reason = f"plus de {MAX_NEW_FILES} fichiers non suivis"
            return False
        limit = MAX_FILE_MB * 1024 * 1024
        large = []
        for n in names:
            try:
                if (self.work / n).stat().st_size > limit:
                    large.append(
                        "/" + n.replace("\\", "\\\\").replace("*", "\\*").replace("?", "\\?").replace("[", "\\[")
                    )
            except OSError:
                continue
        if large:
            with (self.gitdir / "large.txt").open("a", encoding="utf-8") as f:
                f.write("\n".join(names_large(large)) + "\n")
            excl = self.gitdir / "info" / "exclude"
            known = set(excl.read_text(encoding="utf-8").splitlines()) if excl.exists() else set()
            new = [x for x in large if x not in known]
            if new:
                with excl.open("a", encoding="utf-8") as f:
                    f.write("\n".join(new) + "\n")
        return True

    def _large_paths(self) -> list[str]:
        f = self.gitdir / "large.txt"
        if not f.is_file():
            return []
        return sorted({ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln})

    def _stat(self, rel: str) -> list[float] | None:
        try:
            st = (self.work / rel).stat()
        except OSError:
            return None
        return [st.st_size, st.st_mtime_ns]

    def _record_large(self, tree: str) -> None:
        """Note l'état des fichiers exclus (trop lourds) : la restauration saura dire s'ils ont changé."""
        paths = self._large_paths()
        if not paths:
            return
        d = self.gitdir / "large"
        d.mkdir(exist_ok=True)
        (d / f"{tree}.json").write_text(json.dumps({p: self._stat(p) for p in paths}), encoding="utf-8")

    def _large_changes(self, tree: str) -> list[str]:
        """Fichiers lourds non copiés qui diffèrent de leur état au moment de l'instantané."""
        f = self.gitdir / "large" / f"{tree}.json"
        try:
            before = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
        except (OSError, ValueError):
            before = {}
        return [p for p in self._large_paths() if before.get(p) != self._stat(p)]

    def _missing_objects(self, tree: str) -> int:
        """Nombre d'objets de `tree` absents du dépôt (élagués par `git gc` : ils ne sont référencés
        par aucun commit). Un arbre incomplet ne doit jamais être restauré à moitié."""
        listing = self._git("ls-tree", "-r", "-z", tree)
        oids = [entry.split()[2] for entry in listing.split("\0") if entry.strip() and len(entry.split()) >= 3]
        if not oids:
            return 0
        r = subprocess.run(
            ["git", f"--git-dir={self.gitdir}", "cat-file", "--batch-check"],
            input="\n".join(oids) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return sum(1 for line in r.stdout.splitlines() if line.endswith(" missing"))

    def restore(self, tree: str) -> list[str]:
        """Remet le dossier dans l'état `tree`. Renvoie la liste des fichiers changés."""
        try:
            return self._restore(tree)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Restauration interrompue : dossier trop volumineux (délai dépassé).") from exc

    def _restore(self, tree: str) -> list[str]:
        self._init()
        # Vérification complète avant de toucher au moindre fichier.
        if self._git("cat-file", "-t", tree, check=False) != "tree" or self._missing_objects(tree):
            raise RuntimeError(
                "Instantané expiré ou incomplet : les fichiers ne peuvent pas être restaurés. Aucun fichier modifié."
            )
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
        self.unrestored = self._large_changes(tree)
        self._git("read-tree", tree)
        self._git("checkout-index", "-a", "-f")
        return files


def names_large(escaped: list[str]) -> list[str]:
    """Chemins relatifs à partir des motifs d'exclusion échappés (`/chemin`)."""
    out = []
    for e in escaped:
        name = e[1:]
        for a, b in (("\\[", "["), ("\\?", "?"), ("\\*", "*"), ("\\\\", "\\")):
            name = name.replace(a, b)
        out.append(name)
    return out


def prune_orphans() -> int:
    """Supprime les instantanés dont le dossier de projet n'existe plus ; renvoie leur nombre."""
    root = data_dir() / "snapshots"
    removed = 0
    if not root.is_dir():
        return 0
    for d in root.iterdir():
        cfg = d / "config"
        if not cfg.is_file():
            continue
        try:
            work = next(
                (
                    ln.split("=", 1)[1].strip()
                    for ln in cfg.read_text().splitlines()
                    if ln.strip().startswith("worktree")
                ),
                "",
            )
        except OSError:
            continue
        # Disque amovible débranché : le dossier reviendra, on garde ses instantanés.
        removable = work.startswith(("/mnt/", "/media/", "/run/media/", "/Volumes/"))
        if work and not removable and Path(work).parent.is_dir() and not Path(work).exists():
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed
