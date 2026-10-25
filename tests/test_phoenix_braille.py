"""Unit tests for the Braille Phoenix renderer (`braille_renderer.py`) and movable `PetitPhenix` widget."""

from __future__ import annotations

import unittest

from phanos.ui.widgets.phoenix.braille_renderer import render_braille, render_braille_rich
from phanos.ui.widgets.phoenix.petit_phenix import (
    ALL_TRANSITIONS,
    STARTING_DOTS,
    PetitPhenix,
    apply_transitions,
)


class TestPhoenixBraille(unittest.TestCase):
    def test_render_braille_dimensions_and_clean_spaces(self) -> None:
        art = render_braille(STARTING_DOTS, width=16, height=4, offset_x=0)
        lines = art.split("\n")
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0], "⡠⠒⠒⠤⣀ ⢠⢊⢊⢢ ⣀⠤⠒⠒⢄")
        self.assertEqual(lines[1], "⠑⠬⣉⡒⠤⣙⡎⢐⣓⠈⣞⡥⢒⣉⠥⠊")
        for line in lines:
            self.assertEqual(len(line), 16)
            for ch in line:
                self.assertTrue(
                    ch == " " or (0x2801 <= ord(ch) <= 0x28FF),
                    f"Unexpected char: {ch!r}",
                )

    def test_all_transitions_produce_valid_distinct_frames(self) -> None:
        base_art = render_braille(STARTING_DOTS, width=16, height=4)
        for tr in ALL_TRANSITIONS:
            mutated = apply_transitions(STARTING_DOTS, [tr])
            frame_art = render_braille(mutated, width=16, height=4)
            self.assertNotEqual(base_art, frame_art)

    def test_horizontal_locomotion_keeps_even_alignment(self) -> None:
        phenix = PetitPhenix(animate=False, track_width=30, track_height=4, movable=True)
        initial_x = phenix.offset_x
        self.assertEqual(initial_x % 2, 0)
        initial_frame = phenix.render_plain()

        phenix.is_busy = True
        positions = {initial_x}
        for _ in range(25):
            phenix.step_once()
            self.assertEqual(phenix.offset_x % 2, 0, "offset_x must stay even so Braille cells never split")
            positions.add(phenix.offset_x)

        self.assertGreater(len(positions), 5, "PetitPhenix should glide horizontally across the track")
        self.assertNotEqual(initial_frame, phenix.render_plain())

    def test_rich_fire_gradient(self) -> None:
        rich_text = render_braille_rich(STARTING_DOTS, width=16, height=4, offset_x=0)
        self.assertEqual(len(rich_text.plain.split("\n")), 4)
        self.assertTrue(len(rich_text.spans) >= 4)


if __name__ == "__main__":
    unittest.main()
