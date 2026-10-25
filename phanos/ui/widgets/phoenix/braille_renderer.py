"""Sub-pixel Unicode Braille renderer (`U+2800`..`U+28FF`) with horizontal/vertical locomotion and Phoenix fire gradient.

Inspired by Mistral Vibe's `braille_renderer.py`, extended with sub-pixel `offset_x`/`offset_y`
translation and multi-tone Rich fire styling so `PetitPhenix` can glide smoothly dot-by-dot
across the terminal width.
"""

from __future__ import annotations

from rich.text import Text

# Each Braille character encodes a 2x4 grid of dots.
# Unicode Braille bit mapping (row, col) -> bit index (0-7):
#   Col 0  Col 1
#   [0]    [3]   Row 0
#   [1]    [4]   Row 1
#   [2]    [5]   Row 2
#   [6]    [7]   Row 3
_BRAILLE_BASE = 0x2800
_DOT_BITS: tuple[tuple[int, int], ...] = (
    (0, 3),
    (1, 4),
    (2, 5),
    (6, 7),
)

# Phanos Fire Palette (matches ~/.config/opencode/themes/phanos.json)
PHOENIX_ROW_COLORS: tuple[str, ...] = (
    "#FFE89E",  # Row 0: Crown sparks & wing tips (bright pale gold)
    "#FFD979",  # Row 1: Head crest & upper wings (warm gold)
    "#FFC247",  # Row 2: Body, chest & mid-wings (intense Phanos gold)
    "#F0A92A",  # Row 3: Lower wings & upper tail (amber flame)
    "#E06C75",  # Row 4: Flowing tail plumes & trailing embers (crimson flame)
)


def render_braille(
    dot_coords: set[complex],
    width: int,
    height: int,
    offset_x: int = 0,
    offset_y: int = 0,
    mirror_x: bool = False,
    sprite_width_dots: int = 26,
) -> str:
    """Render a set of complex dot coordinates (`x + y*1j`) into a multiline Braille string.

    Args:
        dot_coords: Set of complex numbers where `int(c.real)` is the dot X and `int(c.imag)` is the dot Y.
        width: Width of the output canvas in terminal character cells (each cell is 2 dots wide).
        height: Height of the output canvas in terminal character cells (each cell is 4 dots high).
        offset_x: Sub-pixel horizontal offset in Braille dots (allows smooth 1-dot-at-a-time movement).
        offset_y: Sub-pixel vertical offset in Braille dots.
        mirror_x: Whether to flip the sprite horizontally around `sprite_width_dots` (for facing left/right).
        sprite_width_dots: Width of the sprite in dots when mirroring horizontally.

    Returns:
        Multiline string of `height` rows by `width` columns of Unicode Braille characters.
    """
    transformed: set[complex] = set()
    for c in dot_coords:
        dx = int(c.real)
        dy = int(c.imag)
        if mirror_x:
            dx = (sprite_width_dots - 1) - dx
        transformed.add(complex(dx + offset_x, dy + offset_y))

    lines: list[str] = []
    for cell_y in range(height):
        row_chars: list[str] = []
        base_y = cell_y * 4
        for cell_x in range(width):
            base_x = cell_x * 2
            mask = 0
            for dy in range(4):
                for dx in range(2):
                    if complex(base_x + dx, base_y + dy) in transformed:
                        mask |= 1 << _DOT_BITS[dy][dx]
            row_chars.append(chr(_BRAILLE_BASE + mask))
        lines.append("".join(row_chars))
    return "\n".join(lines)


def render_braille_rich(
    dot_coords: set[complex],
    width: int,
    height: int,
    offset_x: int = 0,
    offset_y: int = 0,
    mirror_x: bool = False,
    sprite_width_dots: int = 26,
    extra_sparks: set[complex] | None = None,
) -> Text:
    """Render Braille dots into a Rich `Text` object with a Phanos vertical fire gradient."""
    raw = render_braille(
        dot_coords=dot_coords | (extra_sparks or set()),
        width=width,
        height=height,
        offset_x=offset_x,
        offset_y=offset_y,
        mirror_x=mirror_x,
        sprite_width_dots=sprite_width_dots,
    )
    lines = raw.split("\n")
    result = Text()
    for idx, line in enumerate(lines):
        color = PHOENIX_ROW_COLORS[min(idx, len(PHOENIX_ROW_COLORS) - 1)]
        result.append(line, style=f"bold {color}")
        if idx < len(lines) - 1:
            result.append("\n")
    return result
