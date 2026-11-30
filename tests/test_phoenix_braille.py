"""Tests du petit phénix braille."""

import unittest

from phanos.ui.widgets.phoenix.petit_phenix import CELLS_H, CELLS_W, SEQUENCES, PetitPhenix, render_frame


class PhoenixTests(unittest.TestCase):
    def test_frames_have_fixed_size(self) -> None:
        for name, seq in SEQUENCES.items():
            for frame in seq:
                lines = str(render_frame(frame, colored=False)).split("\n")
                self.assertEqual(len(lines), CELLS_H, name)
                self.assertTrue(all(len(line) == CELLS_W for line in lines), name)

    def test_activity_changes_animation(self) -> None:
        phenix = PetitPhenix(animate=False)
        idle = phenix.render_plain()
        phenix.set_activity("tool")
        frames = set()
        for _ in range(len(SEQUENCES["tool"])):
            frames.add(phenix.render_plain())
            phenix.step_once()
        self.assertGreater(len(frames), 3)
        self.assertIn(idle, {str(render_frame(f, colored=False)) for f in SEQUENCES["idle"]})

    def test_done_returns_to_idle(self) -> None:
        phenix = PetitPhenix(animate=False)
        phenix.set_activity("done")
        for _ in range(len(SEQUENCES["done"])):
            phenix.step_once()
        self.assertEqual(phenix.activity, "idle")


if __name__ == "__main__":
    unittest.main()
