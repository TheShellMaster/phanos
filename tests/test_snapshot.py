import shutil

import pytest

from phanos.engine.snapshot import Snapshots


@pytest.mark.skipif(not shutil.which("git"), reason="git requis")
def test_take_and_restore(isolated_dirs):
    p = isolated_dirs
    (p / "keep.txt").write_text("v1")
    (p / "gone.txt").write_text("x")
    snap = Snapshots(str(p))
    tree = snap.take()
    assert tree
    (p / "keep.txt").write_text("v2")
    (p / "gone.txt").unlink()
    (p / "new.txt").write_text("n")
    changed = snap.restore(tree)
    assert (p / "keep.txt").read_text() == "v1"
    assert (p / "gone.txt").exists()
    assert not (p / "new.txt").exists()
    assert changed


@pytest.mark.skipif(not shutil.which("git"), reason="git requis")
def test_large_files_excluded_and_kept(isolated_dirs):
    p = isolated_dirs
    (p / "small.txt").write_text("s")
    snap = Snapshots(str(p))
    tree = snap.take()
    (p / "big [1].bin").write_bytes(b"0" * (6 * 1024 * 1024))
    tree2 = snap.take()
    assert tree2 == tree  # le gros fichier n'entre pas dans l'instantané
    snap.restore(tree)
    assert (p / "big [1].bin").exists()  # et un restore ne le supprime pas


@pytest.mark.skipif(not shutil.which("git"), reason="git requis")
def test_huge_folder_disables(isolated_dirs, monkeypatch):
    import phanos.engine.snapshot as m

    monkeypatch.setattr(m, "MAX_NEW_FILES", 5)
    for i in range(10):
        (isolated_dirs / f"f{i}").write_text("x")
    snap = Snapshots(str(isolated_dirs))
    assert snap.take() is None and not snap.enabled


def test_snapshot_timeout_disables_snapshots(isolated_dirs, monkeypatch):
    import subprocess

    from phanos.engine import snapshot as S

    snap = S.Snapshots(str(isolated_dirs))

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 60)

    monkeypatch.setattr(S.subprocess, "run", boom)
    assert snap.take() is None
    assert not snap.enabled and "délai" in snap.disabled_reason
    assert not S.Snapshots("/").enabled


def test_orphan_snapshots_are_pruned(isolated_dirs, tmp_path):
    import shutil

    from phanos.engine.snapshot import Snapshots, prune_orphans

    gone = tmp_path / "projet_supprime"
    gone.mkdir()
    (gone / "a.txt").write_text("x")
    kept = Snapshots(str(isolated_dirs))
    (isolated_dirs / "b.txt").write_text("y")
    s = Snapshots(str(gone))
    assert s.take() and kept.take()
    shutil.rmtree(gone)
    assert prune_orphans() == 1
    assert not s.gitdir.exists() and kept.gitdir.exists()


def test_prune_keeps_snapshots_of_unmounted_disks(isolated_dirs):
    from phanos.engine.config import data_dir
    from phanos.engine.snapshot import prune_orphans

    for name, work in (("a", "/mnt/disque/projet"), ("b", "/chemin/parent/absent/projet")):
        d = data_dir() / "snapshots" / name
        d.mkdir(parents=True)
        (d / "config").write_text(f"[core]\n\tworktree = {work}\n")
    assert prune_orphans() == 0


def test_incomplete_snapshot_is_refused_before_touching_files(isolated_dirs):
    import shutil
    import subprocess

    import pytest

    from phanos.engine.snapshot import Snapshots

    if not shutil.which("git"):
        pytest.skip("git absent")
    (isolated_dirs / "a.txt").write_text("ancien")
    snap = Snapshots(str(isolated_dirs))
    tree = snap.take()
    (isolated_dirs / "a.txt").write_text("modifié")
    (isolated_dirs / "nouveau.txt").write_text("travail précieux")
    # Un blob élagué par `git gc` (objets non référencés de plus de deux semaines).
    blob = subprocess.run(
        ["git", f"--git-dir={snap.gitdir}", "rev-parse", f"{tree}:a.txt"], capture_output=True, text=True
    ).stdout.strip()
    (snap.gitdir / "objects" / blob[:2] / blob[2:]).unlink()
    with pytest.raises(RuntimeError, match="Aucun fichier modifié"):
        snap.restore(tree)
    assert (isolated_dirs / "nouveau.txt").read_text() == "travail précieux"
    assert (isolated_dirs / "a.txt").read_text() == "modifié"


def test_large_files_not_restored_are_reported(isolated_dirs, monkeypatch):
    import shutil

    import pytest

    from phanos.engine import snapshot as S

    if not shutil.which("git"):
        pytest.skip("git absent")
    monkeypatch.setattr(S, "MAX_FILE_MB", 0.001)  # ~1 Ko
    big = "x" * 4000
    (isolated_dirs / "petit.txt").write_text("a")
    (isolated_dirs / "gros [1].bin").write_text(big)
    snap = S.Snapshots(str(isolated_dirs))
    tree = snap.take()
    (isolated_dirs / "petit.txt").write_text("b")
    (isolated_dirs / "gros [1].bin").write_text(big + "modifié")
    (isolated_dirs / "nouveau-gros.bin").write_text(big)
    snap.take()  # comme truncate_at_turn : instantané de l'état courant avant la restauration
    snap.restore(tree)
    assert (isolated_dirs / "petit.txt").read_text() == "a"
    assert sorted(snap.unrestored) == ["gros [1].bin", "nouveau-gros.bin"]
    # Rien de modifié depuis : rien à signaler.
    tree2 = snap.take()
    snap.restore(tree2)
    assert snap.unrestored == []
