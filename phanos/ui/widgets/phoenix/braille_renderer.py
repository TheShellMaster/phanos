"""Sub-pixel Unicode Braille renderer (`U+2801`..`U+28FF` + space `" "` for empty cells).

Directly follows Mistral Vibe's `braille_renderer.py` convention where empty 2x4 cells emit
an ASCII space `" "` instead of `U+2800` (`⠀`) so terminal fonts never render background dots,
and enforces even sub-pixel horizontal alignment (`offset_x`) so 1-pixel contour line art
never splits across Braille cell boundaries.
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
    "#FFE89E",  # Row 0: Flame crown, head & upper wing arch (bright pale gold)
    "#FFC247",  # Row 1: Primary wing feathers, eyes & beak (intense Phanos gold)
    "#F0A92A",  # Row 2: Torso, talons & tail root (warm amber flame)
    "#E06C75",  # Row 3: Flowing 3-plume tail & trailing embers (crimson flame)
)


def render_braille(
    dot_coords: set[complex],
    width: int,
    height: int,
    offset_x: int = 0,
    offset_y: int = 0,
    mirror_x: bool = False,
    sprite_width_dots: int = 32,
    empty_char: str = " ",
) -> str:
    """Render a set of complex dot coordinates (`x + y*1j`) into a multiline Braille string.

    Args:
        dot_coords: Set of complex numbers where `int(c.real)` is the dot X and `int(c.imag)` is the dot Y.
        width: Width of the output canvas in terminal character cells (each cell is 2 dots wide).
        height: Height of the output canvas in terminal character cells (each cell is 4 dots high).
        offset_x: Sub-pixel horizontal offset in Braille dots (kept even by `PetitPhenix` for sharp cell alignment).
        offset_y: Sub-pixel vertical offset in Braille dots.
        mirror_x: Whether to flip the sprite horizontally around `sprite_width_dots`.
        sprite_width_dots: Width of the sprite in dots when mirroring horizontally.
        empty_char: Character emitted when a 2x4 cell has 0 active dots (`" "` by default, like Mistral Vibe).

    Returns:
        Multiline string of `height` rows by `width` columns.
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
            row_chars.append(chr(_BRAILLE_BASE + mask) if mask else empty_char)
        lines.append("".join(row_chars))
    return "\n".join(lines)


def render_braille_rich(
    dot_coords: set[complex],
    width: int,
    height: int,
    offset_x: int = 0,
    offset_y: int = 0,
    mirror_x: bool = False,
    sprite_width_dots: int = 32,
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
