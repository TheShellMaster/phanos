"""Animated and movable Braille Phoenix mascot (`PetitPhenix`) for Phanos CLI.

Modeled after Mistral Vibe's `PetitChat` (`complex` dot coordinates + `DotTransition` sets +
organic animation cycles), re-imagined as a royal fire Phoenix that flaps its wings, flickers
its crown flames, blinks, sways its tail plumes, and glides/walks horizontally across the terminal.
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static

from phanos.ui.widgets.phoenix.braille_renderer import render_braille, render_braille_rich

# Sprite dimensions in Braille dots (26 dots wide x 16 dots tall = 13x4 cells).
# Track width in cells is larger (default 30 cells = 60 dots) so the Phoenix can move horizontally!
SPRITE_WIDTH_DOTS = 26
SPRITE_HEIGHT_DOTS = 16

DEFAULT_TRACK_CELLS_WIDTH = 30
DEFAULT_TRACK_CELLS_HEIGHT = 4

# Base Phoenix stance ("Mid-Glide / Perched Majesty") in complex (x + y*1j) dot coordinates:
STARTING_DOTS: set[complex] = {
    # --- Royal 3-plume Flame Crest (y = 0..2) ---
    11 + 0j, 13 + 0j, 15 + 0j,
    11 + 1j, 12 + 1j, 13 + 1j, 14 + 1j, 15 + 1j,
    12 + 2j, 13 + 2j, 14 + 2j,
    # --- Head, Glowing Eye (13+4j hollow/spark) & Beak (y = 3..5) ---
    11 + 3j, 12 + 3j, 13 + 3j, 14 + 3j, 15 + 3j,
    10 + 4j, 11 + 4j, 12 + 4j, 14 + 4j, 15 + 4j, 16 + 4j, 17 + 4j,
    11 + 5j, 12 + 5j, 13 + 5j, 14 + 5j, 15 + 5j,
    # --- Left Swept Wing (x = 2..9, y = 3..9) ---
    2 + 4j, 3 + 4j, 4 + 4j,
    3 + 5j, 4 + 5j, 5 + 5j, 6 + 5j, 7 + 5j,
    4 + 6j, 5 + 6j, 6 + 6j, 7 + 6j, 8 + 6j, 9 + 6j,
    5 + 7j, 6 + 7j, 7 + 7j, 8 + 7j, 9 + 7j,
    6 + 8j, 8 + 8j, 9 + 8j,
    7 + 9j, 9 + 9j,
    # --- Right Swept Wing (x = 16..23, y = 3..9) ---
    21 + 4j, 22 + 4j, 23 + 4j,
    18 + 5j, 19 + 5j, 20 + 5j, 21 + 5j, 22 + 5j,
    16 + 6j, 17 + 6j, 18 + 6j, 19 + 6j, 20 + 6j, 21 + 6j,
    16 + 7j, 17 + 7j, 18 + 7j, 19 + 7j, 20 + 7j,
    16 + 8j, 17 + 8j, 19 + 8j,
    16 + 9j, 18 + 9j,
    # --- Phoenix Chest & Torso (x = 10..15, y = 6..10) ---
    10 + 6j, 11 + 6j, 12 + 6j, 13 + 6j, 14 + 6j, 15 + 6j,
    10 + 7j, 11 + 7j, 12 + 7j, 13 + 7j, 14 + 7j, 15 + 7j,
    10 + 8j, 11 + 8j, 12 + 8j, 13 + 8j, 14 + 8j, 15 + 8j,
    11 + 9j, 12 + 9j, 13 + 9j, 14 + 9j,
    11 + 10j, 12 + 10j, 13 + 10j, 14 + 10j,
    # --- Talons & Flowing 3-Plume Fire Tail (y = 11..15) ---
    10 + 11j, 12 + 11j, 13 + 11j, 15 + 11j,
    9 + 12j, 11 + 12j, 12 + 12j, 13 + 12j, 14 + 12j, 16 + 12j,
    8 + 13j, 10 + 13j, 12 + 13j, 13 + 13j, 15 + 13j, 17 + 13j,
    7 + 14j, 11 + 14j, 12 + 14j, 14 + 14j, 18 + 14j,
    6 + 15j, 12 + 15j, 13 + 15j, 19 + 15j,
}


@dataclass(frozen=True)
class DotTransition:
    """Delta transition applied relative to `STARTING_DOTS`."""

    to_remove: set[complex]
    to_add: set[complex]


# High Wing Upstroke: Wing tips soar up to y = 1..4
WINGS_UP = DotTransition(
    to_remove={
        5 + 7j, 6 + 7j, 7 + 7j, 6 + 8j, 8 + 8j, 9 + 8j, 7 + 9j, 9 + 9j,
        18 + 7j, 19 + 7j, 20 + 7j, 16 + 8j, 17 + 8j, 19 + 8j, 16 + 9j, 18 + 9j,
    },
    to_add={
        1 + 1j, 2 + 1j, 2 + 2j, 3 + 2j, 4 + 2j, 3 + 3j, 4 + 3j, 5 + 3j, 6 + 3j, 5 + 4j, 6 + 4j, 7 + 4j,
        23 + 1j, 24 + 1j, 21 + 2j, 22 + 2j, 23 + 2j, 19 + 3j, 20 + 3j, 21 + 3j, 22 + 3j, 18 + 4j, 19 + 4j, 20 + 4j,
    },
)

# Deep Wing Downstroke: Wings sweep down to y = 7..12
WINGS_DOWN = DotTransition(
    to_remove={
        2 + 4j, 3 + 4j, 4 + 4j, 3 + 5j, 4 + 5j, 5 + 5j, 6 + 5j,
        21 + 4j, 22 + 4j, 23 + 4j, 19 + 5j, 20 + 5j, 21 + 5j, 22 + 5j,
    },
    to_add={
        3 + 8j, 4 + 8j, 5 + 8j, 2 + 9j, 3 + 9j, 4 + 9j, 5 + 9j, 6 + 9j,
        2 + 10j, 3 + 10j, 4 + 10j, 5 + 10j, 1 + 11j, 2 + 11j, 3 + 11j,
        20 + 8j, 21 + 8j, 22 + 8j, 19 + 9j, 20 + 9j, 21 + 9j, 22 + 9j, 23 + 9j,
        20 + 10j, 21 + 10j, 22 + 10j, 23 + 10j, 22 + 11j, 23 + 11j, 24 + 11j,
    },
)

# Flame Crest Dance 1 & 2
CREST_FLAME_1 = DotTransition(
    to_remove={11 + 0j, 13 + 0j, 15 + 0j},
    to_add={10 + 0j, 12 + 0j, 14 + 0j, 16 + 0j},
)

CREST_FLAME_2 = DotTransition(
    to_remove={11 + 1j, 15 + 1j},
    to_add={12 + 0j, 13 + 0j, 14 + 0j},
)

# Blink glowing eye & open beak
BLINK_EYE = DotTransition(
    to_remove={16 + 4j, 17 + 4j},
    to_add={13 + 4j, 16 + 3j, 17 + 3j, 16 + 5j},
)

# Tail Plumes Sway Left & Right
TAIL_SWAY_LEFT = DotTransition(
    to_remove={
        16 + 12j, 17 + 13j, 18 + 14j, 19 + 15j, 12 + 15j, 13 + 15j,
    },
    to_add={
        7 + 12j, 6 + 13j, 5 + 14j, 4 + 15j, 9 + 15j, 10 + 15j, 14 + 15j,
    },
)

TAIL_SWAY_RIGHT = DotTransition(
    to_remove={
        9 + 12j, 8 + 13j, 7 + 14j, 6 + 15j, 12 + 15j, 13 + 15j,
    },
    to_add={
        18 + 12j, 19 + 13j, 20 + 14j, 21 + 15j, 11 + 15j, 15 + 15j, 16 + 15j,
    },
)

# Floating Fire Sparks / Embers when soaring
SPARKS_FRAME_1: set[complex] = {0 + 2j, 25 + 2j, 1 + 13j, 24 + 13j, 13 + 0j}
SPARKS_FRAME_2: set[complex] = {1 + 0j, 24 + 0j, 0 + 8j, 25 + 8j, 3 + 15j, 22 + 15j}

ALL_TRANSITIONS: tuple[DotTransition, ...] = (
    WINGS_UP,
    WINGS_DOWN,
    CREST_FLAME_1,
    CREST_FLAME_2,
    BLINK_EYE,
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
    """Animated, movable Braille Phoenix widget for Phanos CLI.

    Just like Mistral Vibe's `PetitChat`, `PetitPhenix` uses sub-pixel Unicode Braille dots
    and supports organic frame animations AND horizontal movement across the terminal banner.
    When `is_busy` is True (agent thinking / executing tools), the Phoenix takes flight and
    glides faster across the track while shedding ember sparks.
    """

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
        self._track_width = max(14, track_width)
        self._track_height = max(4, track_height)

        self._current_dots: set[complex] = set(STARTING_DOTS)
        self._extra_sparks: set[complex] = set()

        # Horizontal locomotion state in sub-pixel Braille dots (0 .. max_offset_x)
        self._max_offset_x = max(0, (self._track_width * 2) - SPRITE_WIDTH_DOTS)
        self._offset_x: int = self._max_offset_x // 2
        self._offset_y: int = 0
        self._direction_x: int = 1  # +1 moving right, -1 moving left
        self._facing_left: bool = False

        # Animation cycle state
        self._tick: int = 0
        self._wing_phase: int = 0  # 0=mid, 1=up, 2=mid, 3=down
        self._rest_ticks: int = 0
        self._timer: Timer | None = None

    @property
    def offset_x(self) -> int:
        """Current horizontal sub-pixel offset in Braille dots."""
        return self._offset_x

    @property
    def facing_left(self) -> bool:
        """Whether the Phoenix is currently facing left."""
        return self._facing_left

    def on_mount(self) -> None:
        self._render_phoenix()
        if self._animate:
            self._timer = self.set_interval(0.14, self._step_animation)

    def watch_is_busy(self, busy: bool) -> None:
        """Speed up flight and ignite sparks when the agent is busy."""
        if self._timer is not None:
            self._timer.stop()
        if self._animate and self.is_mounted:
            interval = 0.085 if busy else 0.14
            self._timer = self.set_interval(interval, self._step_animation)
        if not busy:
            self._extra_sparks = set()
            self._offset_y = 0
        self._render_phoenix()

    def on_click(self) -> None:
        """Clicking the Phoenix triggers a joyful wing flap & direction dash."""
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

        # 1. Crown flame always flickers gently
        if self._tick % 2 == 0:
            transitions.append(CREST_FLAME_1)
        elif self._tick % 3 == 0:
            transitions.append(CREST_FLAME_2)

        # 2. Wing & body cycle (active flight when busy, organic glide + rest when idle)
        if self.is_busy:
            self._wing_phase = (self._wing_phase + 1) % 4
            if self._wing_phase == 1:
                transitions.append(WINGS_UP)
                transitions.append(TAIL_SWAY_LEFT)
                self._offset_y = -1
            elif self._wing_phase == 3:
                transitions.append(WINGS_DOWN)
                transitions.append(TAIL_SWAY_RIGHT)
                self._offset_y = 0
            else:
                self._offset_y = 0
            self._extra_sparks = SPARKS_FRAME_1 if (self._tick % 2 == 0) else SPARKS_FRAME_2
        else:
            self._extra_sparks = set()
            self._offset_y = 0
            if self._rest_ticks > 0:
                self._rest_ticks -= 1
                if self._rest_ticks % 5 == 0:
                    transitions.append(BLINK_EYE)
            else:
                self._wing_phase = (self._wing_phase + 1) % 6
                if self._wing_phase in (1, 2):
                    transitions.append(WINGS_UP)
                    transitions.append(TAIL_SWAY_LEFT)
                elif self._wing_phase == 4:
                    transitions.append(WINGS_DOWN)
                    transitions.append(TAIL_SWAY_RIGHT)
                elif self._wing_phase == 5 and random.random() < 0.35:
                    transitions.append(BLINK_EYE)
                    self._rest_ticks = random.randint(4, 10)

        # 3. Horizontal locomotion across the terminal track
        if self._movable and self._max_offset_x > 0:
            should_move = self.is_busy or (self._rest_ticks == 0 and self._tick % 2 == 0)
            if should_move:
                step = 2 if self.is_busy else 1
                next_x = self._offset_x + (self._direction_x * step)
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
            mirror_x=self._facing_left,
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
            mirror_x=self._facing_left,
            sprite_width_dots=SPRITE_WIDTH_DOTS,
            extra_sparks=self._extra_sparks,
        )
        self.update(rich_art)
