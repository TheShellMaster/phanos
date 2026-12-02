"""Thèmes : la palette de Phanos est remplacée à l'affichage par un filtre de lignes Textual.

Toutes les couleurs (feuille de style, texte Rich des widgets) passent par ce filtre ; une
couleur hors palette (coloration syntaxique d'un autre outil) est laissée telle quelle.
"""

from __future__ import annotations

from functools import lru_cache

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.color import Color as TColor
from textual.filter import LineFilter

# Palette sombre d'origine -> équivalent dans chaque thème.
_LIGHT = {
    "#151412": "#FAF7F2", "#1D1B18": "#F0EBE3", "#1E1A16": "#EDE7DE", "#1F1D19": "#EFE9E0",
    "#201E1B": "#ECE6DC", "#221F1B": "#E8E1D6", "#3A342C": "#D3CABD",
    "#F4ECE1": "#1F1B16", "#CFC1AE": "#3A332A", "#C8C8C8": "#3A3A3A", "#FFE89E": "#7A5A00",
    "#9E9484": "#5E5547", "#8E8474": "#6B6152", "#8A8070": "#6E6455", "#6E6659": "#857B6C",
    "#5E584F": "#A39A8C",
    "#FFC247": "#A86B00", "#FFD979": "#8F5E00", "#F0A92A": "#9A5C00", "#D9AE62": "#8A6420",
    "#E0603A": "#B23C14", "#E06C75": "#B3313D", "#7EC699": "#2E7D4A", "#7FB77E": "#3B7A3A",
    "#66D9EF": "#0E6F87", "#C792EA": "#7A3FB0", "#E5C07B": "#8A6A10",
}  # fmt: skip
_CONTRAST = {
    "#151412": "#000000", "#1D1B18": "#0A0A0A", "#1E1A16": "#0A0A0A", "#1F1D19": "#0D0D0D",
    "#201E1B": "#101010", "#221F1B": "#141414", "#3A342C": "#4A4A4A",
    "#F4ECE1": "#FFFFFF", "#CFC1AE": "#F0F0F0", "#C8C8C8": "#E8E8E8",
    "#9E9484": "#D0D0D0", "#8E8474": "#C8C8C8", "#8A8070": "#C0C0C0", "#6E6659": "#B0B0B0",
    "#5E584F": "#A0A0A0",
    "#FFC247": "#FFD000", "#D9AE62": "#FFD000", "#F0A92A": "#FFB000",
    "#E06C75": "#FF5F6D", "#7EC699": "#5FFF8F",
}  # fmt: skip

THEMES: dict[str, dict[str, str]] = {"sombre": {}, "clair": _LIGHT, "contraste": _CONTRAST}
DEFAULT_THEME = "sombre"


def _hex(c: Color | None) -> str | None:
    if c is None or c.triplet is None:
        return None
    return c.triplet.hex.upper()


class ThemeFilter(LineFilter):
    def __init__(self, name: str = DEFAULT_THEME) -> None:
        super().__init__(enabled=True)
        self.set(name)

    def set(self, name: str) -> None:
        self.name = name if name in THEMES else DEFAULT_THEME
        self.mapping = {k.upper(): Color.parse(v) for k, v in THEMES[self.name].items()}
        self.enabled = bool(self.mapping)
        self._style.cache_clear()

    @lru_cache(maxsize=2048)  # noqa: B019 (une instance par application)
    def _style(self, style: Style) -> Style:
        color = self.mapping.get(_hex(style.color) or "", style.color)
        bgcolor = self.mapping.get(_hex(style.bgcolor) or "", style.bgcolor)
        if color is style.color and bgcolor is style.bgcolor:
            return style
        return style + Style.from_color(color, bgcolor)

    def apply(self, segments: list[Segment], background: TColor) -> list[Segment]:
        out = []
        for text, style, control in segments:
            out.append(Segment(text, self._style(style) if style else style, control))
        return out
