"""Claude Code style ping-pong star spinner (`· ✢ ✳ ✶ ✻ ✽`) with elapsed timer and token counter."""

from __future__ import annotations

import time
from typing import Any

from rich.text import Text
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static

# Extracted from Claude Code binary (`claude/versions/2.1.212` @ 0x05290000)
STAR_FRAMES: tuple[str, ...] = ("·", "✢", "✳", "✶", "✻", "✽", "✶", "✳", "✢")

ACTION_VERBS: tuple[str, ...] = (
    "Channelling…",
    "Forging…",
    "Igniting…",
    "Cogitating…",
    "Synthesizing…",
    "Rising from the ashes…",
    "Crystallizing…",
    "Tempering…",
)


class ClaudeStarSpinner(Static):
    """Animated status line replicating Claude Code's `✻ Verb… (esc to interrupt · Xs · ↓ Y tokens)`."""

    active: reactive[bool] = reactive(False)
    tokens_count: reactive[int] = reactive(0)
    custom_status: reactive[str] = reactive("")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._frame_idx: int = 0
        self._verb_idx: int = 0
        self._start_time: float = time.monotonic()
        self._timer: Timer | None = None

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.11, self._tick)
        self._render_spinner()

    def start(self, status_label: str = "") -> None:
        """Start the spinner and reset elapsed timer."""
        self._start_time = time.monotonic()
        self._frame_idx = 0
        self._verb_idx = (self._verb_idx + 1) % len(ACTION_VERBS)
        self.custom_status = status_label
        self.active = True
        self.display = True
        self._render_spinner()

    def stop(self) -> None:
        """Stop and hide the spinner."""
        self.active = False
        self.display = False
        self.update("")

    def _tick(self) -> None:
        if not self.active:
            return
        self._frame_idx = (self._frame_idx + 1) % len(STAR_FRAMES)
        if self._frame_idx == 0 and int(time.monotonic() - self._start_time) % 5 == 0:
            self._verb_idx = (self._verb_idx + 1) % len(ACTION_VERBS)
        self._render_spinner()

    def _render_spinner(self) -> None:
        if not self.active:
            self.update("")
            return

        star = STAR_FRAMES[self._frame_idx]
        verb = self.custom_status or ACTION_VERBS[self._verb_idx]
        elapsed = max(0.0, time.monotonic() - self._start_time)

        line = Text()
        line.append(f" {star} ", style="bold #FFC247")
        line.append(verb, style="bold #F0A92A")
        line.append(" (", style="#8E8474")
        line.append("esc", style="bold #CFC1AE")
        line.append(f" pour interrompre · {elapsed:.1f}s", style="#8E8474")
        if self.tokens_count > 0:
            line.append(f" · ↓ {self.tokens_count} tokens", style="#D9AE62")
        line.append(")", style="#8E8474")
        self.update(line)
