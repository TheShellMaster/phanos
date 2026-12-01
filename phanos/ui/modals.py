"""Interactive Textual Modals for Phanos CLI (`/model`, `/provider`, and Tool Permission prompts)."""

from __future__ import annotations

from typing import Any

import httpx
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList
from textual.widgets.option_list import Option

from phanos.core.providers import (
    ModelEntry,
    ProviderCatalog,
    discover_openai_compatible_models,
)
from phanos.engine import PhanosEngine


class ModelSelectModal(ModalScreen[ModelEntry | None]):
    """Interactive `/model` selector modal avec recherche en direct."""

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
            "🔥 Sélecteur de Modèles — PROMO GRATUITS (0$)"
            if self.promo_only
            else "🔥 Sélecteur de Modèles Phanos (/model)"
        )
        with Vertical(id="modal-dialog"):
            yield Label(title_str, id="modal-title")
            yield Label(
                "Tapez pour filtrer · ↑↓ pour choisir · Entrée pour valider · Échap pour annuler",
                id="modal-subtitle",
            )
            yield Input(
                placeholder="Filtrer : groq, free, llama, deepseek, qwen…",
                id="model-filter-input",
            )
            yield OptionList(id="model-option-list")

    def on_mount(self) -> None:
        self._populate_options("")
        self.query_one("#model-filter-input", Input).focus()

    def on_key(self, event) -> None:
        if event.key in ("up", "down", "pageup", "pagedown") and isinstance(self.focused, Input):
            opt = self.query_one("#model-option-list", OptionList)
            {
                "up": opt.action_cursor_up,
                "down": opt.action_cursor_down,
                "pageup": opt.action_page_up,
                "pagedown": opt.action_page_down,
            }[event.key]()
            event.stop()

    @on(Input.Submitted, "#model-filter-input")
    def _on_filter_submitted(self, event: Input.Submitted) -> None:
        opt = self.query_one("#model-option-list", OptionList)
        if opt.highlighted is not None and self._filtered_entries:
            chosen = self.catalog.find_model(str(opt.get_option_at_index(opt.highlighted).id))
            self.dismiss(chosen)

    @on(Input.Changed, "#model-filter-input")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._populate_options(event.value)

    def _populate_options(self, query: str) -> None:
        opt_list = self.query_one("#model-option-list", OptionList)
        opt_list.clear_options()
        self._filtered_entries.clear()

        terms = query.lower().split()
        entries = self.catalog.list_models(promo_only=self.promo_only)
        selected_idx = 0

        for entry in entries:
            haystack = f"{entry.full_id} {entry.display_name} {entry.badge}".lower()
            if any(t not in haystack for t in terms):
                continue

            idx = len(self._filtered_entries)
            self._filtered_entries.append(entry)
            if entry.full_id == self.current_full_id:
                selected_idx = idx

            label = Text()
            is_cur = entry.full_id == self.current_full_id
            label.append("● " if is_cur else "  ", style="bold #FFC247" if is_cur else "#5E584F")
            label.append(f"{entry.full_id:<44}", style="bold #F4ECE1" if is_cur else "#CFC1AE")
            if entry.is_promo_free:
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
        else:
            opt_list.add_option(
                Option(Text(f"  Aucun modèle ne correspond à « {query.strip()} »", style="#8A8070"), disabled=True)
            )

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

    def __init__(self, client: PhanosEngine, catalog: ProviderCatalog, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.client = client
        self.catalog = catalog
        self._discovered_models: list[str] = []

    def compose(self) -> ComposeResult:
        connected_ids = ", ".join(sorted(self.catalog.providers.keys())) or "aucun"
        with Vertical(id="modal-dialog"):
            yield Label("🔌 Gestionnaire de Providers IA (/provider)", id="modal-title")
            yield Label(
                f"Providers connectés : {connected_ids}",
                id="modal-subtitle",
            )
            yield Label(
                "1. Identifiant du Provider (ex: anthropic, openai, groq, openrouter, nvidia, mistral, custom) :"
            )
            yield Input(placeholder="ex: groq, openrouter, anthropic, mistral, custom-local…", id="prov-id-input")
            yield Label("2. Clé API (optionnelle pour serveurs locaux) :")
            yield Input(placeholder="sk-...", password=True, id="prov-key-input")
            yield Label("3. Base URL OpenAI-compatible (optionnel — laisser vide pour un provider standard) :")
            yield Input(
                placeholder="ex: https://api.groq.com/openai/v1 ou http://localhost:11434/v1", id="prov-url-input"
            )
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

    @on(Input.Submitted, "#prov-id-input, #prov-key-input, #prov-url-input")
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
        except httpx.HTTPError as exc:
            status_lbl.update(
                f"✗ Impossible de joindre {base_url.rstrip('/')}/models — vérifiez l'URL et que le serveur tourne "
                f"({type(exc).__name__})."
            )
        except Exception as exc:
            status_lbl.update(f"✗ Erreur lors de l'enregistrement : {exc}")

    @on(Button.Pressed, "#btn-cancel")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class PermissionModal(ModalScreen[str]):
    """Interactive permission confirmation modal for sensitive tool calls."""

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


class ActionMenuModal(ModalScreen[str | None]):
    """Menu d'actions générique (options d'un message, etc.). Renvoie la clé choisie."""

    BINDINGS = [Binding("escape", "cancel", "Fermer", show=True)]

    def __init__(self, title: str, subtitle: str, actions: list[tuple[str, str]], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._title, self._subtitle, self._actions = title, subtitle, actions

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            yield Label(self._title, id="modal-title")
            yield Label(self._subtitle, id="modal-subtitle")
            yield OptionList(*[Option(label, id=key) for key, label in self._actions], id="action-list")

    def on_mount(self) -> None:
        self.query_one("#action-list", OptionList).focus()

    @on(OptionList.OptionSelected, "#action-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionListModal(ModalScreen[tuple[str, str] | None]):
    """`/sessions` : reprendre (Entrée), supprimer (d), filtrer en tapant."""

    BINDINGS = [
        Binding("escape", "cancel", "Fermer", show=True),
        Binding("ctrl+d", "delete", "Supprimer", show=True),
    ]

    def __init__(self, sessions: list[dict[str, Any]], current_id: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._sessions = sessions
        self._current = current_id
        self._shown: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            yield Label(f"Sessions de ce dossier ({len(self._sessions)})", id="modal-title")
            yield Label("Entrée : reprendre · ctrl+d : supprimer · Échap : fermer", id="modal-subtitle")
            yield Input(placeholder="Filtrer par titre…", id="session-filter")
            yield OptionList(id="session-list")

    def on_mount(self) -> None:
        self._fill("")
        self.query_one("#session-filter", Input).focus()

    def _fill(self, query: str) -> None:
        import time as _t

        ol = self.query_one("#session-list", OptionList)
        ol.clear_options()
        q = query.lower()
        self._shown = [s for s in self._sessions if q in str(s.get("title", "")).lower()]
        for s in self._shown:
            when = _t.strftime("%d/%m %H:%M", _t.localtime(s.get("time", {}).get("updated", 0)))
            mark = "● " if s["id"] == self._current else "  "
            label = Text(mark, style="#FFC247")
            label.append(str(s.get("title") or "Sans titre")[:70], style="bold")
            label.append(f"   {when}", style="#8E8474")
            ol.add_option(Option(label, id=s["id"]))
        if self._shown:
            ol.highlighted = 0

    @on(Input.Changed, "#session-filter")
    def _filter(self, event: Input.Changed) -> None:
        self._fill(event.value)

    @on(Input.Submitted, "#session-filter")
    def _submit(self) -> None:
        ol = self.query_one("#session-list", OptionList)
        if ol.highlighted is not None and self._shown:
            self.dismiss(("open", self._shown[ol.highlighted]["id"]))

    def on_key(self, event: Any) -> None:
        if event.key in ("up", "down"):
            ol = self.query_one("#session-list", OptionList)
            if event.key == "up":
                ol.action_cursor_up()
            else:
                ol.action_cursor_down()
            event.stop()

    @on(OptionList.OptionSelected, "#session-list")
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(("open", str(event.option.id)))

    def action_delete(self) -> None:
        ol = self.query_one("#session-list", OptionList)
        if ol.highlighted is not None and self._shown:
            self.dismiss(("delete", self._shown[ol.highlighted]["id"]))

    def action_cancel(self) -> None:
        self.dismiss(None)
