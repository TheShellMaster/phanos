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
