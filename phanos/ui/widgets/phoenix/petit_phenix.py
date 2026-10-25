"""Animated and movable Braille Royal Phoenix mascot (`PetitPhenix`) for Phanos CLI.

Sculpted in 1-pixel hollow contour line-art (32x16 Braille dots = 16x4 terminal cells)
using the exact negative-space technique of Mistral Vibe's `PetitChat`:
```
⡠⠒⠒⠤⣀ ⢠⢊⢊⢢ ⣀⠤⠒⠒⢄
⠑⠬⣉⡒⠤⣙⡎⢐⣓⠈⣞⡥⢒⣉⠥⠊
   ⠈⠉⣀⠬⢢⢠⠪⢄⡉⠁   
   ⠠⠊  ⢇⢀⠇ ⠈⠢   
```
Supports expressive eye blinking (`BLINK_EYE`), looking left & right (`HEAD_LEFT`, `HEAD_RIGHT`),
crown flame flickering (`CREST_FLAME_1`, `CREST_FLAME_2`), 3-state wing flapping (`WINGS_UP`,
`STARTING_DOTS`, `WINGS_DOWN`), tail swaying (`TAIL_SWAY_LEFT`, `TAIL_SWAY_RIGHT`), and smooth
even-aligned horizontal gliding across the terminal banner.
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static

from phanos.ui.widgets.phoenix.braille_renderer import render_braille, render_braille_rich

# Sprite dimensions in Braille dots: 32 dots wide x 16 dots tall = 16x4 terminal characters.
SPRITE_WIDTH_DOTS = 32
SPRITE_HEIGHT_DOTS = 16

DEFAULT_TRACK_CELLS_WIDTH = 30
DEFAULT_TRACK_CELLS_HEIGHT = 4


def _grid_to_dots(rows: tuple[str, ...]) -> set[complex]:
    return {
        complex(x, y)
        for y, row in enumerate(rows)
        for x, ch in enumerate(row)
        if ch == "#"
    }


# 1. Base Stance: Royal Phoenix with Outspread Hollow-Contour Wings, Blinking Eyes & 3 Tail Plumes
_MID_GRID: tuple[str, ...] = (
    "               # #              ",  # 0: Flame crest tips (15, 17)
    "  ####        # # #       ####  ",  # 1: Wing tips (2..5, 26..29) + Crest (14, 16, 18)
    " #    ##     #     #    ##    # ",  # 2: Upper wing arch + Head top (13, 19)
    "#       ##   # # # #  ##       #",  # 3: Wing arch + Eyes (15, 17) inside head (13, 19)
    "#  ###    ## #  #  # ##   ###  #",  # 4: Primary feather curve + Beak (16) + Wing joins shoulder
    " #    ##   ##  ###  ##  ##    # ",  # 5: Secondary feather curve + Head chin (15..17)
    "  ##    ##  #       # ##    ##  ",  # 6: Wing mid-tier + Hollow chest (12, 20)
    "    ###   ###  ###  ###  ###    ",  # 7: Lower wing feathers + Phoenix heart (15..17)
    "       ###   #     #  ###       ",  # 8: Wing base + Waist (13, 19)
    "              #   #             ",  # 9: Lower torso (14, 18)
    "            ## # # ##           ",  # 10: Tail root & talons (12,13, 15, 17, 19,20)
    "          ##   # #   ##         ",  # 11: 3 Tail plumes fan out (10,11, 15, 17, 21,22)
    "         #    #   #    #        ",  # 12: Flowing tail plumes (9, 14, 18, 23)
    "        #     #   #     #       ",  # 13: Tail ribbons (8, 14, 18, 24)
    "       #      #   #      #      ",  # 14: Outer tail tips (7, 14, 18, 25)
    "               # #              ",  # 15: Center tail tip (15, 17)
)

# 2. High Upstroke Stance (`WINGS_UP`):
# ⢠⠊⣉⠒⠤⡀⢠⢊⢊⢢⢀⠤⢒⡉⠑⡄
#  ⠑⠢⢍⣒⠬⡏⢐⣓⠈⡯⣖⡩⠔⠊
#      ⢀⠬⢢⢠⠪⢄
#     ⠔⠁ ⢇⢀⠇ ⠑⠄
_UP_GRID: tuple[str, ...] = (
    "   ###         # #        ###   ",  # 0
    "  #   ##      # # #     ##   #  ",  # 1
    " #      ##   #     #  ##      # ",  # 2
    " #  ##    #  # # # # #   ##   # ",  # 3
    "  #   ##   ###  #  ###  ##   #  ",  # 4
    "   ##   ##  #  ###  # ##   ##   ",  # 5
    "     ##   ###       ###  ##     ",  # 6
    "       ###  #  ###  # ###       ",  # 7
    "             #     #            ",  # 8
    "              #   #             ",  # 9
    "            ## # # ##           ",  # 10
    "           #   # #   #          ",  # 11
    "          #   #   #   #         ",  # 12
    "         #    #   #    #        ",  # 13
    "        #     #   #     #       ",  # 14
    "               # #              ",  # 15
)

# 3. Deep Downstroke Stance (`WINGS_DOWN`):
#   ⣀⣀⡀ ⢠⢊⢊⢢ ⢀⣀⣀
# ⡔⡩⠔⢒⡬⠍⢺⢐⣓⢸⠊⠭⣖⠢⢍⢢
# ⠑⠤⠔⠁ ⣀⠤⢣⢠⠣⢄⡀ ⠑⠤⠎
#    ⠔⠉  ⢇⢀⠇ ⠈⠑⠄
_DOWN_GRID: tuple[str, ...] = (
    "               # #              ",  # 0
    "              # # #             ",  # 1
    "             #     #            ",  # 2
    "    #####    # # # #   #####    ",  # 3
    "  ##     ### #  #  # ###    ##  ",  # 4
    " #   ###    ## ### ##   ###   # ",  # 5
    "#  ##   ###  #     #  ###  ##  #",  # 6
    "# #    ##    # ### #    ##   # #",  # 7
    "#     #       #   #       #    #",  # 8
    " #   #        #   #        #  # ",  # 9
    "  ###       ## # # ##       ### ",  # 10
    "          ##   # #   ##         ",  # 11
    "        ##    #   #    ##       ",  # 12
    "       #      #   #      #      ",  # 13
    "      #       #   #       #     ",  # 14
    "               # #              ",  # 15
)

STARTING_DOTS: set[complex] = _grid_to_dots(_MID_GRID)
_UP_DOTS: set[complex] = _grid_to_dots(_UP_GRID)
_DOWN_DOTS: set[complex] = _grid_to_dots(_DOWN_GRID)


@dataclass(frozen=True)
class DotTransition:
    """Delta transition applied relative to `STARTING_DOTS`."""

    to_remove: set[complex]
    to_add: set[complex]


WINGS_UP = DotTransition(
    to_remove=STARTING_DOTS - _UP_DOTS,
    to_add=_UP_DOTS - STARTING_DOTS,
)

WINGS_DOWN = DotTransition(
    to_remove=STARTING_DOTS - _DOWN_DOTS,
    to_add=_DOWN_DOTS - STARTING_DOTS,
)

# Blink eyes inside hollow head (`⢠⢊⢊⢢` -> `⢠⠊⠊⢢`)
BLINK_EYE = DotTransition(
    to_remove={15 + 3j, 17 + 3j},
    to_add=set(),
)

# Look Right (`⢠⠊⡊⣢` / `⡎⢐⣚⠈⣞`)
HEAD_RIGHT = DotTransition(
    to_remove={15 + 3j, 17 + 3j, 16 + 4j},
    to_add={16 + 3j, 18 + 3j, 17 + 4j},
)

# Look Left (`⢠⡊⡊⢢` / `⡎⢘⣒⠈⣞`)
HEAD_LEFT = DotTransition(
    to_remove={15 + 3j, 17 + 3j, 16 + 4j},
    to_add={14 + 3j, 16 + 3j, 15 + 4j},
)

# Flame Crest Flicker 1 & 2
CREST_FLAME_1 = DotTransition(
    to_remove={15 + 0j, 17 + 0j},
    to_add={14 + 0j, 16 + 0j, 18 + 0j},
)

CREST_FLAME_2 = DotTransition(
    to_remove={16 + 1j},
    to_add={16 + 0j},
)

# Tail Plumes Sway Left & Right
TAIL_SWAY_LEFT = DotTransition(
    to_remove={14 + 13j, 18 + 13j, 14 + 14j, 18 + 14j, 25 + 14j, 15 + 15j, 17 + 15j},
    to_add={6 + 14j, 13 + 13j, 17 + 13j, 12 + 14j, 16 + 14j, 13 + 15j, 15 + 15j},
)

TAIL_SWAY_RIGHT = DotTransition(
    to_remove={7 + 14j, 14 + 13j, 18 + 13j, 14 + 14j, 18 + 14j, 15 + 15j, 17 + 15j},
    to_add={26 + 14j, 15 + 13j, 19 + 13j, 16 + 14j, 20 + 14j, 17 + 15j, 19 + 15j},
)

# Floating Fire Sparks / Embers when soaring in busy mode
SPARKS_FRAME_1: set[complex] = {1 + 0j, 30 + 0j, 4 + 12j, 27 + 12j}
SPARKS_FRAME_2: set[complex] = {0 + 2j, 31 + 2j, 5 + 15j, 26 + 15j}

ALL_TRANSITIONS: tuple[DotTransition, ...] = (
    WINGS_UP,
    WINGS_DOWN,
    BLINK_EYE,
    HEAD_RIGHT,
    HEAD_LEFT,
    CREST_FLAME_1,
    CREST_FLAME_2,
    TAIL_SWAY_LEFT,
    TAIL_SWAY_RIGHT,
)


def apply_transitions(
    base_dots: set[complex],
    transitions: list[DotTransition],
) -> set[complex]:
    """Apply a sequence of `DotTransition` deltas to `base_dots`."""
    dots = set(base_dots)
    for tr in transitions:
        dots -= tr.to_remove
        dots |= tr.to_add
    return dots


class PetitPhenix(Static):
    """Animated, movable Braille Royal Phoenix widget for Phanos CLI."""

    is_busy: reactive[bool] = reactive(False)

    def __init__(
        self,
        animate: bool = True,
        track_width: int = DEFAULT_TRACK_CELLS_WIDTH,
        track_height: int = DEFAULT_TRACK_CELLS_HEIGHT,
        movable: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__("", **kwargs)
        self._animate = animate
        self._movable = movable
        self._track_width = max(16, track_width)
        self._track_height = max(4, track_height)

        self._current_dots: set[complex] = set(STARTING_DOTS)
        self._extra_sparks: set[complex] = set()

        # Horizontal locomotion state in sub-pixel Braille dots.
        # Kept strictly even (`offset_x % 2 == 0`) so 2x4 Braille cells never split across cell boundaries!
        raw_max = max(0, (self._track_width * 2) - SPRITE_WIDTH_DOTS)
        self._max_offset_x = raw_max - (raw_max % 2)
        mid_x = self._max_offset_x // 2
        self._offset_x: int = mid_x - (mid_x % 2)
        self._offset_y: int = 0
        self._direction_x: int = 1  # +1 moving right, -1 moving left
        self._facing_left: bool = False

        # Choreography state
        self._tick: int = 0
        self._wing_phase: int = 0
        self._rest_ticks: int = 0
        self._timer: Timer | None = None

    @property
    def offset_x(self) -> int:
        """Current horizontal sub-pixel offset in Braille dots (always even)."""
        return self._offset_x

    @property
    def facing_left(self) -> bool:
        """Whether the Phoenix is currently gliding left."""
        return self._facing_left

    def on_mount(self) -> None:
        self._render_phoenix()
        if self._animate:
            self._timer = self.set_interval(0.16, self._step_animation)

    def watch_is_busy(self, busy: bool) -> None:
        """Speed up flight and ignite sparks when the agent is busy."""
        if self._timer is not None:
            self._timer.stop()
        if self._animate and self.is_mounted:
            interval = 0.11 if busy else 0.16
            self._timer = self.set_interval(interval, self._step_animation)
        if not busy:
            self._extra_sparks = set()
            self._offset_y = 0
        self._render_phoenix()

    def on_click(self) -> None:
        """Clicking the Phoenix triggers an immediate wing flap & direction reverse."""
        self._rest_ticks = 0
        self._direction_x *= -1
        self._facing_left = self._direction_x < 0
        self._step_animation()

    def step_once(self) -> None:
        """Public helper for deterministic single-step advancement in tests."""
        self._step_animation()

    def _step_animation(self) -> None:
        self._tick += 1
        transitions: list[DotTransition] = []

        if self.is_busy:
            # Active soaring flight cycle: WINGS_UP -> MID -> WINGS_DOWN -> MID
            self._wing_phase = (self._wing_phase + 1) % 4
            if self._wing_phase == 1:
                transitions.append(WINGS_UP)
            elif self._wing_phase == 2:
                transitions.append(CREST_FLAME_1)
                transitions.append(TAIL_SWAY_LEFT)
            elif self._wing_phase == 3:
                transitions.append(WINGS_DOWN)
            else:
                transitions.append(CREST_FLAME_2)
                transitions.append(TAIL_SWAY_RIGHT)
            self._extra_sparks = SPARKS_FRAME_1 if (self._tick % 2 == 0) else SPARKS_FRAME_2
        else:
            # Organic Mistral Vibe-style idle choreography (blinking, looking left/right, gentle flap, rest)
            self._extra_sparks = set()
            if self._rest_ticks > 0:
                self._rest_ticks -= 1
                if self._rest_ticks == 3:
                    transitions.append(BLINK_EYE)
                elif self._rest_ticks % 4 == 0:
                    transitions.append(CREST_FLAME_2)
            else:
                self._wing_phase = (self._wing_phase + 1) % 10
                if self._wing_phase == 1:
                    transitions.append(BLINK_EYE)
                elif self._wing_phase in (2, 3):
                    transitions.append(HEAD_RIGHT if not self._facing_left else HEAD_LEFT)
                    transitions.append(TAIL_SWAY_LEFT)
                elif self._wing_phase in (4, 5):
                    transitions.append(WINGS_UP)
                elif self._wing_phase == 6:
                    transitions.append(WINGS_DOWN)
                elif self._wing_phase in (7, 8):
                    transitions.append(HEAD_LEFT if not self._facing_left else HEAD_RIGHT)
                    transitions.append(TAIL_SWAY_RIGHT)
                elif self._wing_phase == 9 and random.random() < 0.45:
                    self._rest_ticks = random.randint(6, 14)

        # Smooth cell-aligned horizontal locomotion (`step = 2` dots = 1 character cell)
        if self._movable and self._max_offset_x >= 2:
            should_move = self.is_busy or (self._rest_ticks == 0 and self._tick % 2 == 0)
            if should_move:
                next_x = self._offset_x + (self._direction_x * 2)
                if next_x >= self._max_offset_x:
                    next_x = self._max_offset_x
                    self._direction_x = -1
                    self._facing_left = True
                elif next_x <= 0:
                    next_x = 0
                    self._direction_x = 1
                    self._facing_left = False
                self._offset_x = next_x

        self._current_dots = apply_transitions(STARTING_DOTS, transitions)
        self._render_phoenix()

    def render_plain(self) -> str:
        """Return the plain multiline Braille string for the current frame."""
        return render_braille(
            dot_coords=self._current_dots | self._extra_sparks,
            width=self._track_width,
            height=self._track_height,
            offset_x=self._offset_x,
            offset_y=self._offset_y,
            mirror_x=False,
            sprite_width_dots=SPRITE_WIDTH_DOTS,
        )

    def _render_phoenix(self) -> None:
        if not self.is_mounted:
            return
        rich_art = render_braille_rich(
            dot_coords=self._current_dots,
            width=self._track_width,
            height=self._track_height,
            offset_x=self._offset_x,
            offset_y=self._offset_y,
            mirror_x=False,
            sprite_width_dots=SPRITE_WIDTH_DOTS,
            extra_sparks=self._extra_sparks,
        )
        self.update(rich_art)
