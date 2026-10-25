"""Interactive Textual Modals for Phanos CLI (`/model`, `/provider`, and Tool Permission prompts)."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList
from textual.widgets.option_list import Option

from phanos.core.opencode_client import OpenCodeClient
from phanos.core.providers import (
    ModelEntry,
    ProviderCatalog,
    discover_openai_compatible_models,
)


class ModelSelectModal(ModalScreen[ModelEntry | None]):
    """Interactive `/model` selector modal with live search and 🔥 OpenCode Zen Promo highlighting."""

    BINDINGS = [
        Binding("escape", "cancel", "Fermer", show=True),
    ]

    def __init__(
        self,
        catalog: ProviderCatalog,
        current_full_id: str,
        promo_only: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.catalog = catalog
        self.current_full_id = current_full_id
        self.promo_only = promo_only
        self._filtered_entries: list[ModelEntry] = []

    def compose(self) -> ComposeResult:
        title_str = (
            "🔥 Sélecteur de Modèles — PROMO GRATUITS (OpenCode Zen 0$)"
            if self.promo_only
            else "🔥 Sélecteur de Modèles Phanos (/model)"
        )
        with Vertical(id="modal-dialog"):
            yield Label(title_str, id="modal-title")
            yield Label(
                "Sélectionnez un modèle directement par son identifiant <provider>/<model> (Entrée pour valider, Échap pour annuler)",
                id="modal-subtitle",
            )
            yield Input(
                placeholder="Filtrer les modèles (ex: opencode, free, big-pickle, glm, deepseek, groq, nvidia)…",
                id="model-filter-input",
            )
            yield OptionList(id="model-option-list")

    def on_mount(self) -> None:
        self._populate_options("")
        self.query_one("#model-option-list", OptionList).focus()

    @on(Input.Changed, "#model-filter-input")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._populate_options(event.value)

    def _populate_options(self, query: str) -> None:
        opt_list = self.query_one("#model-option-list", OptionList)
        opt_list.clear_options()
        self._filtered_entries.clear()

        q = query.strip().lower()
        entries = self.catalog.list_models(promo_only=self.promo_only)
        selected_idx = 0

        for entry in entries:
            haystack = f"{entry.full_id} {entry.display_name} {entry.badge}".lower()
            if q and q not in haystack:
                continue

            idx = len(self._filtered_entries)
            self._filtered_entries.append(entry)
            if entry.full_id == self.current_full_id:
                selected_idx = idx

            label = Text()
            is_cur = entry.full_id == self.current_full_id
            label.append("● " if is_cur else "  ", style="bold #FFC247" if is_cur else "#5E584F")
            label.append(f"{entry.full_id:<44}", style="bold #F4ECE1" if is_cur else "#CFC1AE")
            if entry.is_promo_free and entry.provider_id == "opencode":
                label.append(" [🔥 PROMO 0$] ", style="bold #151412 on #FFC247")
            elif entry.is_promo_free:
                label.append(" [FREE] ", style="bold #151412 on #7EC699")
            else:
                label.append(f" [{entry.provider_name}] ", style="#D9AE62")

            if entry.supports_tool_call:
                label.append(" 🛠 tools", style="#7EC699")
            if entry.supports_reasoning:
                label.append(" 🧠 reasoning", style="#66D9EF")

            opt_list.add_option(Option(label, id=entry.full_id))

        if self._filtered_entries:
            opt_list.highlighted = selected_idx

    @on(OptionList.OptionSelected, "#model-option-list")
    def _on_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = event.option.id
        if opt_id:
            chosen = self.catalog.find_model(str(opt_id))
            self.dismiss(chosen)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ProviderManagerModal(ModalScreen[dict[str, Any] | None]):
    """Interactive `/provider` modal to connect API keys or add an OpenAI-compatible endpoint with `/models` discovery."""

    BINDINGS = [
        Binding("escape", "cancel", "Fermer", show=True),
    ]

    def __init__(self, client: OpenCodeClient, catalog: ProviderCatalog, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.client = client
        self.catalog = catalog
        self._discovered_models: list[str] = []

    def compose(self) -> ComposeResult:
        connected_ids = ", ".join(sorted(self.catalog.providers.keys())) or "opencode"
        with Vertical(id="modal-dialog"):
            yield Label("🔌 Gestionnaire de Providers IA (/provider)", id="modal-title")
            yield Label(
                f"Providers connectés : {connected_ids}  (OpenCode Zen est inclus gratuitement par défaut)",
                id="modal-subtitle",
            )
            yield Label("1. Identifiant du Provider (ex: anthropic, openai, groq, openrouter, nvidia, mistral, custom) :")
            yield Input(placeholder="ex: groq, openrouter, anthropic, mistral, custom-local…", id="prov-id-input")
            yield Label("2. Clé API (optionnelle pour serveurs locaux) :")
            yield Input(placeholder="sk-...", password=True, id="prov-key-input")
            yield Label("3. Base URL OpenAI-compatible (optionnel — laisser vide pour un provider natif OpenCode) :")
            yield Input(placeholder="ex: https://api.groq.com/openai/v1 ou http://localhost:11434/v1", id="prov-url-input")
            yield Label("", id="prov-discovery-status")
            with Horizontal(id="modal-buttons"):
                yield Button("🔍 Découvrir /models", id="btn-discover", variant="default")
                yield Button("💾 Connecter & Enregistrer", id="btn-save", variant="warning")
                yield Button("Annuler", id="btn-cancel", variant="error")

    @on(Button.Pressed, "#btn-discover")
    async def _on_discover(self) -> None:
        base_url = self.query_one("#prov-url-input", Input).value.strip()
        api_key = self.query_one("#prov-key-input", Input).value.strip()
        status_lbl = self.query_one("#prov-discovery-status", Label)

        if not base_url:
            status_lbl.update("⚠ Renseignez une Base URL (ex: https://.../v1) pour interroger /models en direct.")
            return

        status_lbl.update(f"⏳ Appel HTTP GET {base_url.rstrip('/')}/models en cours…")
        try:
            models = await discover_openai_compatible_models(base_url, api_key)
            self._discovered_models = models
            sample = ", ".join(models[:5])
            status_lbl.update(f"✓ {len(models)} modèles découverts via /models : {sample}")
        except Exception as exc:
            status_lbl.update(f"✗ Échec de découverte /models : {exc}")

    @on(Button.Pressed, "#btn-save")
    async def _on_save(self) -> None:
        prov_id = self.query_one("#prov-id-input", Input).value.strip()
        api_key = self.query_one("#prov-key-input", Input).value.strip()
        base_url = self.query_one("#prov-url-input", Input).value.strip()
        status_lbl = self.query_one("#prov-discovery-status", Label)

        if not prov_id:
            status_lbl.update("⚠ L'identifiant du provider est requis.")
            return

        try:
            if base_url:
                if not self._discovered_models:
                    self._discovered_models = await discover_openai_compatible_models(base_url, api_key)
                await self.client.add_custom_openai_provider(
                    provider_id=prov_id,
                    display_name=prov_id.upper(),
                    base_url=base_url,
                    api_key=api_key,
                    model_ids=self._discovered_models,
                )
            else:
                if not api_key:
                    status_lbl.update("⚠ Une clé API est requise pour connecter ce provider.")
                    return
                await self.client.set_provider_api_key(prov_id, api_key)

            await self.catalog.refresh(self.client)
            self.dismiss({"provider_id": prov_id, "models_count": len(self._discovered_models)})
        except Exception as exc:
            status_lbl.update(f"✗ Erreur lors de l'enregistrement : {exc}")

    @on(Button.Pressed, "#btn-cancel")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class PermissionModal(ModalScreen[str]):
    """Interactive Claude Code style permission confirmation modal for sensitive tool calls."""

    BINDINGS = [
        Binding("y", "allow_once", "Autoriser (1x)", show=True),
        Binding("a", "allow_always", "Toujours autoriser", show=True),
        Binding("n", "reject", "Refuser", show=True),
        Binding("escape", "reject", "Refuser", show=False),
    ]

    def __init__(self, permission_props: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.props = permission_props

    def compose(self) -> ComposeResult:
        perm_type = str(self.props.get("permission") or "tool")
        patterns = self.props.get("patterns") or []
        pat_str = ", ".join(str(p) for p in patterns) if isinstance(patterns, list) else str(patterns)
        with Vertical(id="modal-dialog"):
            yield Label(f"🛡 Autorisation requise : {perm_type}", id="modal-title")
            yield Label(f"Cible / commande : {pat_str}", id="modal-subtitle")
            with Horizontal(id="modal-buttons"):
                yield Button("Autoriser (y)", id="btn-once", variant="success")
                yield Button("Toujours (a)", id="btn-always", variant="warning")
                yield Button("Refuser (n)", id="btn-reject", variant="error")

    @on(Button.Pressed, "#btn-once")
    def action_allow_once(self) -> None:
        self.dismiss("once")

    @on(Button.Pressed, "#btn-always")
    def action_allow_always(self) -> None:
        self.dismiss("always")

    @on(Button.Pressed, "#btn-reject")
    def action_reject(self) -> None:
        self.dismiss("reject")
