"""Phanos Welcome Banner widget hosting the movable `PetitPhenix` Braille avatar."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Static

from phanos import __version__
from phanos.ui.widgets.phoenix.petit_phenix import PetitPhenix


class PhanosBanner(Static):
    """Top welcome banner combining the animated/movable `PetitPhenix` and session telemetry."""

    active_model: reactive[str] = reactive("…")
    is_promo_free: reactive[bool] = reactive(True)
    providers_count: reactive[int] = reactive(4)
    models_count: reactive[int] = reactive(9)
    is_busy: reactive[bool] = reactive(False)

    def __init__(self, animate: bool = True, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._animate = animate
        self.phenix = PetitPhenix(animate=animate, id="petit-phenix")

    def compose(self) -> ComposeResult:
        with Horizontal(id="banner-row"):
            with Vertical(id="banner-phoenix-box"):
                yield self.phenix
                yield Static(
                    Text("✦ Phénix Braille Mobile (cliquez pour voler)", style="italic #8E8474"),
                    id="banner-phoenix-caption",
                )
            with Vertical(id="banner-info-box"):
                yield Static("", id="banner-title")
                yield Static("", id="banner-meta")
                yield Static("", id="banner-commands")

    def on_mount(self) -> None:
        self._refresh_info()

    def watch_active_model(self, _: str) -> None:
        self._refresh_info()

    def watch_is_promo_free(self, _: bool) -> None:
        self._refresh_info()

    def watch_providers_count(self, _: int) -> None:
        self._refresh_info()

    def watch_models_count(self, _: int) -> None:
        self._refresh_info()

    def set_activity(self, activity: str, detail: str = "") -> None:
        """Relaye l'activité du moteur (thinking, tool, writing, error, done, idle) à l'avatar."""
        if hasattr(self.phenix, "set_activity"):
            self.phenix.set_activity(activity, detail)

    def watch_is_busy(self, busy: bool) -> None:
        self.phenix.is_busy = busy
        self._refresh_info()

    def _refresh_info(self) -> None:
        if not self.is_mounted:
            return

        # 1. Title line
        title = Text()
        title.append("🔥 PHANOS CLI ", style="bold #FFC247")
        title.append(f"v{__version__}", style="#D9AE62")
        title.append("  ·  ", style="#5E584F")
        title.append("Agent IA Terminal", style="italic #CFC1AE")
        if self.is_busy:
            title.append("  ·  ", style="#5E584F")
            title.append("⚡ EN VOL", style="bold #FFD979")
        self.query_one("#banner-title", Static).update(title)

        # 2. Active model + Free Promo badge + Provider stats
        meta = Text()
        meta.append("Modèle : ", style="#8E8474")
        meta.append(self.active_model, style="bold #F4ECE1")
        if self.is_promo_free:
            meta.append("  ")
            meta.append("[GRATUIT]", style="bold #151412 on #7EC699")
        else:
            meta.append("  ")
            meta.append("[PROVIDER CONNECTÉ]", style="bold #151412 on #7EC699")
        meta.append(
            f"   ({self.providers_count} providers · {self.models_count} modèles)",
            style="#8E8474",
        )
        self.query_one("#banner-meta", Static).update(meta)

        # 3. Quick commands line
        cmds = Text()
        cmds.append("Commandes : ", style="#8E8474")
        for cmd, desc in (
            ("/model", "changer de modèle"),
            ("/provider", "ajouter/gérer clés API"),
            ("/agent", "build ⇄ plan"),
            ("/new", "nouvelle session"),
            ("/help", "aide"),
        ):
            cmds.append(cmd, style="bold #FFC247")
            cmds.append(f" {desc}  ", style="#9E9484")
        self.query_one("#banner-commands", Static).update(cmds)
