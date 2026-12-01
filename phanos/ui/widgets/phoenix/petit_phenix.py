"""Petit phénix braille : mascotte compacte (16×4 cellules) animée image par image.

Inspiré du principe de la mascotte de Mistral Vibe : un dessin au trait en points braille,
des images composées de pièces (tête, corps, aile, queue) et un minuteur fixe. L'animation
dépend de l'activité de l'agent :

- ``idle``     : respire, cligne de l'œil, la queue ondule, pauses aléatoires ;
- ``thinking`` : tourne la tête, regarde en l'air ;
- ``tool`` / ``writing`` : bat des ailes ;
- ``error``    : ailes dressées, tremblement ;
- ``done``     : grand battement puis retour au repos.
"""

from __future__ import annotations

import random
from typing import Any

from rich.text import Text
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static

WIDTH_DOTS = 32
HEIGHT_DOTS = 16
CELLS_W = WIDTH_DOTS // 2
CELLS_H = HEIGHT_DOTS // 4
FRAME_S = 0.16
FAST_FRAME_S = 0.11
IDLE_PAUSE_MIN_S = 3.0
IDLE_PAUSE_MAX_S = 9.0

ROW_COLORS = ("#FFE89E", "#FFC247", "#F0A92A", "#E0603A")


def _dots(rows: list[str], dx: int = 0, dy: int = 0) -> frozenset[complex]:
    return frozenset(complex(x + dx, y + dy) for y, r in enumerate(rows) for x, c in enumerate(r) if c != ".")


_E = "................................"

HEAD = _dots(
    [
        _E,
        "........................#.#.....",
        ".......................#.#.#....",
        "........................###.....",
        ".......................#...##...",
        "......................#.....###.",
        "......................#....##...",
        ".......................#..#.....",
        "........................#.......",
    ]
)
EYE = _dots([_E] * 5 + [".........................#......"])
HEAD_UP = _dots(
    [
        "........................#.#.....",
        ".......................#.#.#....",
        "........................###.##..",
        ".......................#....##..",
        "......................#.....#...",
        "......................#....#....",
        ".......................#..#.....",
        "........................#.......",
    ]
)
EYE_UP = _dots([_E] * 4 + [".........................#......"])

BODY = _dots(
    [_E] * 8
    + [
        "...................#####........",
        ".................##.....#.......",
        "...............##......#........",
        ".............##.......#.........",
        "...........##......###..........",
        "..........#.....###.............",
        "...........#####..#.#...........",
        "..................#..#..........",
    ]
)

TAIL = (
    _dots(
        [_E] * 12
        + [
            "#...#.......##..................",
            ".#.#.#....##....................",
            "..#...####......................",
        ]
    ),
    _dots(
        [_E] * 11
        + [
            "#...............................",
            ".#..#.#.....##..................",
            "..##...#..##....................",
            "........##......................",
        ]
    ),
    _dots(
        [_E] * 12
        + [
            "....#.......##..................",
            "#..#.#....##....................",
            ".##...####......................",
        ]
    ),
)

WING_FOLD = _dots(
    [_E] * 10
    + [
        "................##..............",
        "..............##..#.............",
        "............##...#..............",
        "..............###...............",
    ]
)
WING_MID = _dots(
    [_E] * 6
    + [
        "............#...................",
        "...........#.#..................",
        "..........#...##................",
        "...........#....##..............",
        "............#.....#.............",
        ".............##..#..............",
    ]
)
WING_UP = _dots(
    [
        "..........#.....................",
        ".........#.#....................",
        "........#...#...#...............",
        ".......#.....#.#.#..............",
        "........#.....#...#.............",
        ".........#.........#............",
        "..........#.........#...........",
        "...........#.........#..........",
        "............##........#.........",
        "..............##.....#..........",
    ]
)
WING_DOWN = _dots(
    [_E] * 10
    + [
        "................##..............",
        "..............##..#.............",
        "............#......#............",
        "...........#.#.#.#..............",
        "..........#.#.#.#...............",
    ]
)

# Ancien nom conservé pour l'API publique (dessin de départ).
STARTING_DOTS = HEAD | EYE | BODY | TAIL[0] | WING_FOLD


def compose_frame(
    *, wing: frozenset[complex] = WING_FOLD, tail: int = 0, eye: bool = True, look_up: bool = False, dx: int = 0
) -> frozenset[complex]:
    head = (HEAD_UP | (EYE_UP if eye else frozenset())) if look_up else (HEAD | (EYE if eye else frozenset()))
    dots = head | BODY | TAIL[tail % len(TAIL)] | wing
    if dx:
        dots = frozenset(complex(d.real + dx, d.imag) for d in dots)
    return frozenset(d for d in dots if 0 <= d.real < WIDTH_DOTS and 0 <= d.imag < HEIGHT_DOTS)


# Séquences d'images par activité.
SEQUENCES: dict[str, list[frozenset[complex]]] = {
    "idle": [
        compose_frame(tail=0),
        compose_frame(tail=1),
        compose_frame(tail=2),
        compose_frame(tail=1),
        compose_frame(tail=0, eye=False),
        compose_frame(tail=0),
        compose_frame(tail=1),
        compose_frame(tail=2, wing=WING_MID),
        compose_frame(tail=1),
    ],
    "thinking": [
        compose_frame(tail=0),
        compose_frame(tail=1, look_up=True),
        compose_frame(tail=2, look_up=True),
        compose_frame(tail=1, look_up=True, eye=False),
        compose_frame(tail=0, look_up=True),
        compose_frame(tail=1),
    ],
    "tool": [
        compose_frame(wing=WING_FOLD, tail=0),
        compose_frame(wing=WING_MID, tail=1),
        compose_frame(wing=WING_UP, tail=2),
        compose_frame(wing=WING_MID, tail=1),
        compose_frame(wing=WING_DOWN, tail=0),
        compose_frame(wing=WING_MID, tail=1),
    ],
    "error": [
        compose_frame(wing=WING_UP, tail=0, dx=-1),
        compose_frame(wing=WING_UP, tail=1, dx=1),
        compose_frame(wing=WING_UP, tail=2, dx=-1),
        compose_frame(wing=WING_UP, tail=0, dx=1),
        compose_frame(wing=WING_UP, tail=1, eye=False),
    ],
    "done": [
        compose_frame(wing=WING_MID, tail=1),
        compose_frame(wing=WING_UP, tail=2),
        compose_frame(wing=WING_UP, tail=0, look_up=True),
        compose_frame(wing=WING_MID, tail=1),
        compose_frame(wing=WING_DOWN, tail=2),
        compose_frame(tail=0),
    ],
}
SEQUENCES["writing"] = SEQUENCES["tool"]
ACTIVITY_LOOPS = {"thinking", "tool", "writing"}


def render_frame(dots: frozenset[complex] | set[complex], colored: bool = True) -> Text | str:
    grid = [[0] * CELLS_W for _ in range(CELLS_H)]
    bits = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))
    for d in dots:
        x, y = int(d.real), int(d.imag)
        grid[y // 4][x // 2] |= bits[y % 4][x % 2]
    lines = ["".join(chr(0x2800 + b) if b else " " for b in row) for row in grid]
    if not colored:
        return "\n".join(lines)
    text = Text(no_wrap=True, overflow="crop")
    for i, line in enumerate(lines):
        text.append(line, style=f"bold {ROW_COLORS[i]}")
        if i < len(lines) - 1:
            text.append("\n")
    return text


class PetitPhenix(Static):
    """Mascotte braille de 16×4 cellules, pilotée par `set_activity`."""

    DEFAULT_CSS = "PetitPhenix { width: 16; height: 4; }"

    is_busy: reactive[bool] = reactive(False)

    def __init__(self, animate: bool = True, **kwargs: Any) -> None:
        for legacy in ("track_width", "track_height", "movable"):
            kwargs.pop(legacy, None)
        super().__init__(render_frame(STARTING_DOTS), **kwargs)
        self._animate = animate
        self._activity = "idle"
        self._index = 0
        self._frame = STARTING_DOTS
        self._timer: Timer | None = None
        self.can_focus = False

    @property
    def activity(self) -> str:
        return self._activity

    def on_mount(self) -> None:
        if self._animate:
            self._schedule(FRAME_S)

    def _schedule(self, interval: float) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_interval(interval, self.step_once)

    def set_activity(self, activity: str, detail: str = "") -> None:
        activity = activity if activity in SEQUENCES else "idle"
        if activity == self._activity:
            return
        self._activity = activity
        self._index = 0
        if self._animate and self.is_mounted:
            self._schedule(FAST_FRAME_S if activity in ACTIVITY_LOOPS or activity == "error" else FRAME_S)
            self.step_once()

    def watch_is_busy(self, busy: bool) -> None:
        if busy and self._activity == "idle":
            self.set_activity("thinking")
        elif not busy and self._activity in ACTIVITY_LOOPS:
            self.set_activity("done")

    def on_click(self) -> None:
        self.set_activity("done")

    def step_once(self) -> None:
        seq = SEQUENCES[self._activity]
        self._frame = seq[self._index]
        if self.is_mounted:
            self.update(render_frame(self._frame))
        self._index += 1
        if self._index < len(seq):
            return
        self._index = 0
        if self._activity in ("done", "error"):
            self._activity = "idle"
            if self._animate and self.is_mounted:
                self._schedule(FRAME_S)
        elif self._activity == "idle" and self._animate and self.is_mounted:
            # Pause entre deux cycles de repos, comme la mascotte de Vibe.
            if self._timer is not None:
                self._timer.stop()
            self._timer = self.set_timer(
                random.uniform(IDLE_PAUSE_MIN_S, IDLE_PAUSE_MAX_S), lambda: self._schedule(FRAME_S)
            )

    def render_plain(self) -> str:
        return str(render_frame(self._frame, colored=False))
