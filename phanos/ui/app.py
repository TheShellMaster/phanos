"""Main Textual Application (`PhanosApp`) for Phanos CLI.

Combines:
1. `PhanosBanner` with the animated & movable Braille Phoenix (`PetitPhenix`).
2. `PhanosEngine`, le moteur agentique embarqué (boucle d'outils, permissions, sous-agents).
3. Claude Code real-time tool display (`ClaudeToolWidget` `⏺`/`⎿` & `ClaudeStarSpinner` `✻`).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from rich.markdown import Markdown
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.suggester import Suggester
from textual.widgets import Input, Static

from phanos.core.providers import ModelEntry, ProviderCatalog
from phanos.engine import PhanosEngine
from phanos.engine.prompt import SUMMARY_PREFIX
from phanos.ui.modals import ActionMenuModal, ModelSelectModal, PermissionModal, ProviderManagerModal, SessionListModal
from phanos.ui.widgets.claude_tools.star_spinner import ClaudeStarSpinner
from phanos.ui.widgets.claude_tools.tool_call_widget import ClaudeToolWidget
from phanos.ui.widgets.phoenix.banner import PhanosBanner
from phanos.ui.widgets.sidebar import Sidebar, render_sidebar

SLASH_COMMANDS = [
    "/help",
    "/model",
    "/models",
    "/free",
    "/agent",
    "/todo",
    "/provider",
    "/connect",
    "/new",
    "/clear",
    "/sessions",
    "/resume",
    "/rename",
    "/fork",
    "/undo",
    "/redo",
    "/copy",
    "/export",
    "/compact",
    "/editor",
    "/init",
    "/details",
    "/status",
    "/mcp",
    "/exit",
    "/quit",
]


INIT_PROMPT = (
    "Analyse ce dépôt (structure, langages, commandes de build/test/lint, conventions de code) puis crée "
    "ou mets à jour un fichier AGENTS.md à la racine. Il doit être court et utile à un agent : commandes "
    "exactes, organisation des dossiers, conventions et pièges à connaître. N'invente rien."
)


class PromptSuggester(Suggester):
    """Complétion grisée (flèche droite pour accepter) : /commandes et @fichiers."""

    def __init__(self, root: Path) -> None:
        super().__init__(use_cache=False, case_sensitive=True)
        self.root = root

    async def get_suggestion(self, value: str) -> str | None:
        if value.startswith("/") and " " not in value:
            return next((c for c in SLASH_COMMANDS if c.startswith(value) and c != value), None)
        word = value.rsplit(" ", 1)[-1]
        if not word.startswith("@"):
            return None
        partial = word[1:]
        base = self.root / (partial.rsplit("/", 1)[0] if "/" in partial else "")
        stem = partial.rsplit("/", 1)[-1]
        try:
            names = sorted(
                n.name + ("/" if n.is_dir() else "")
                for n in base.iterdir()
                if n.name.startswith(stem) and not n.name.startswith(".")
            )
        except OSError:
            return None
        if not names or names[0] == stem:
            return None
        prefix = partial.rsplit("/", 1)[0] + "/" if "/" in partial else ""
        return value[: len(value) - len(word)] + "@" + prefix + names[0]


class UserMessage(Static):
    """Demande de l'utilisateur ; un clic ouvre ses options (copier, modifier, revenir, bifurquer)."""

    def __init__(self, text: str, turn: int, **kwargs: Any) -> None:
        msg = Text()
        msg.append("❯ ", style="bold #FFC247")
        msg.append(text, style="bold #F4ECE1")
        super().__init__(msg, classes="user-msg", **kwargs)
        self.text, self.turn = text, turn

    async def on_click(self) -> None:
        await self.app.open_message_menu(self)  # type: ignore[attr-defined]


class AssistantTextWidget(Static):
    """Streaming Markdown assistant message widget."""

    def __init__(self, part_id: str, initial_text: str = "", **kwargs: Any) -> None:
        super().__init__("", classes="assistant-msg", **kwargs)
        self.part_id = part_id
        self._text_content = initial_text

    def on_mount(self) -> None:
        self._render_md()

    def set_text(self, new_text: str) -> None:
        self._text_content = new_text
        self._render_md()

    def append_delta(self, delta: str) -> None:
        self._text_content += delta
        self._render_md()

    @property
    def raw_text(self) -> str:
        return self._text_content

    async def on_click(self) -> None:
        await self.app.open_message_menu(self)  # type: ignore[attr-defined]

    def _render_md(self) -> None:
        content = self._text_content.strip()
        if not content:
            self.update("")
            return
        self.update(Markdown(content))


class ReasoningWidget(Static):
    """Subtle collapsible reasoning/thinking trace widget."""

    def __init__(self, part_id: str, initial_text: str = "", **kwargs: Any) -> None:
        super().__init__("", classes="reasoning-msg", **kwargs)
        self.part_id = part_id
        self._text_content = initial_text

    def on_mount(self) -> None:
        self._render_reasoning()

    def set_text(self, new_text: str) -> None:
        self._text_content = new_text
        self._render_reasoning()

    def append_delta(self, delta: str) -> None:
        self._text_content += delta
        self._render_reasoning()

    def _render_reasoning(self) -> None:
        cleaned = " ".join(self._text_content.strip().split())
        if not cleaned:
            self.update("")
            return
        if len(cleaned) > 160:
            cleaned = "…" + cleaned[-157:]
        line = Text()
        line.append("  💭 ", style="#8E8474")
        line.append(cleaned, style="italic #8E8474")
        self.update(line)


class PhanosApp(App[None]):
    """Phanos CLI interactive TUI."""

    CSS_PATH = Path(__file__).with_name("app.tcss")
    TITLE = "Phanos CLI"

    BINDINGS = [
        Binding("escape", "interrupt_generation", "Interrompre", show=True),
        Binding("ctrl+o", "toggle_tool_details", "Détails outils (ctrl+o)", show=True),
        Binding("f2", "open_model_modal", "Modèles (/model)", show=True),
        Binding("ctrl+n", "new_session", "Nouvelle session", show=True),
        Binding("f3", "open_sessions", "Sessions", show=True),
        Binding("ctrl+b", "toggle_sidebar", "Panneau", show=True),
        Binding("f4", "open_editor", "Éditeur", show=True),
        Binding("ctrl+z", "undo", "Annuler", show=False),
        Binding("tab", "toggle_agent", "build/plan", show=True, priority=True),
        Binding("ctrl+c", "quit_or_interrupt", "Quitter", show=True),
    ]

    def __init__(
        self,
        project_dir: str | None = None,
        initial_model: str | None = None,
        session_id: str | None = None,
        continue_last: bool = False,
        port: int | None = None,
        animate_phoenix: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.client = PhanosEngine(project_dir=project_dir)
        self.project_root = Path(project_dir or Path.cwd()).resolve()
        from phanos.ui.widgets.claude_tools import tool_call_widget as _tcw

        _tcw.BASE_DIR = str(self.project_root)
        self.catalog = ProviderCatalog()
        self._requested_model = initial_model
        self._requested_session_id = session_id
        self._continue_last = continue_last
        self._animate_phoenix = animate_phoenix

        self.session_id: str = ""
        self.current_model: ModelEntry = self.catalog.get_default_model()
        self.is_busy: bool = False

        # Part & widget tracking per partID / callID
        self._part_types: dict[str, str] = {}
        self._text_widgets: dict[str, AssistantTextWidget] = {}
        self._reasoning_widgets: dict[str, ReasoningWidget] = {}
        self._tool_widgets: dict[str, ClaudeToolWidget] = {}
        self._user_message_ids: set[str] = set()
        self._sse_task: asyncio.Task[None] | None = None
        self._activity: str = "idle"
        self._turns: int = 0
        self._redo_stack: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []

    def compose(self) -> ComposeResult:
        yield Sidebar(id="sidebar")
        with VerticalScroll(id="main-scroll"):
            yield PhanosBanner(animate=self._animate_phoenix, id="phanos-banner")
        yield ClaudeStarSpinner(id="claude-spinner")
        with Vertical(id="bottom-bar"):
            with Horizontal(id="prompt-container"):
                yield Static("❯ ", id="prompt-prefix")
                yield Input(
                    placeholder="Demandez quelque chose…  @fichier joindre · !cmd shell · /help commandes",
                    id="prompt-input",
                    suggester=PromptSuggester(self.project_root),
                )
            yield Static("", id="status-footer")

    async def on_mount(self) -> None:
        self._backend_ready = False
        self._early_prompts: list[str] = []
        self.query_one("#prompt-input", Input).focus()
        self._update_footer("Découverte des providers et des modèles…")
        self._initialize_backend()

    async def on_unmount(self) -> None:
        if self._sse_task is not None:
            self._sse_task.cancel()
        await self.client.close()

    @work(exclusive=True)
    async def _initialize_backend(self) -> None:
        try:
            await self.client.ensure_server()
            await self.catalog.refresh(self.client)

            if self._requested_model:
                found = self.catalog.find_model(self._requested_model)
                if found is not None:
                    self.current_model = found
                elif "/" in self._requested_model:
                    pid, mid = self._requested_model.split("/", 1)
                    self.current_model = ModelEntry(provider_id=pid, provider_name=pid, model_id=mid, display_name=mid)
            else:
                self.current_model = self.catalog.get_default_model()
            model_warning = ""
            if self._requested_model and self.catalog.find_model(self._requested_model) is None:
                if "/" not in self._requested_model:
                    model_warning = (
                        f"⚠ Modèle « {self._requested_model} » introuvable : {self.current_model.full_id} utilisé."
                    )
            elif (
                not self._requested_model
                and self.catalog.providers
                and self.catalog.preferred
                and self.catalog.find_model(self.catalog.preferred) is None
            ):
                model_warning = f"⚠ Modèle configuré « {self.catalog.preferred} » indisponible : {self.current_model.full_id} utilisé."

            if self._requested_session_id:
                self.session_id = self._requested_session_id
            elif self._continue_last:
                sessions = await self.client.list_sessions()
                if sessions:
                    self.session_id = str(sessions[0].get("id") or "")

            if not self.session_id:
                created = await self.client.create_session()
                self.session_id = str(created.get("id") or "")
            else:
                await self._render_history()

            self._sync_banner_and_footer()
            self._sse_task = asyncio.create_task(self._consume_sse_events())
            self._backend_ready = True
            for queued in self._early_prompts:
                await self._send_to_engine(queued)
            self._early_prompts.clear()
            self._update_task = asyncio.create_task(self._notify_update())
            if model_warning:
                self._append_system_notice(model_warning)
            if not self.catalog.providers:
                self._append_system_notice(
                    "⚠ Aucun provider détecté. Ajoutez une clé (OPENROUTER_API_KEY, GROQ_API_KEY…) dans ~/.env "
                    "ou tapez /provider.",
                    is_error=True,
                )
        except Exception as exc:
            self._append_system_notice(f"⚠ Erreur d'initialisation du moteur : {exc}", is_error=True)
            if self._early_prompts:
                self._early_prompts.clear()
                self._set_busy_state(False)
                self._append_system_notice("✗ Demande non envoyée : le moteur n'a pas démarré.", is_error=True)
            self._update_footer(f"Erreur moteur: {exc}")

    def _sync_banner_and_footer(self) -> None:
        self.refresh_sidebar()
        banner = self.query_one("#phanos-banner", PhanosBanner)
        banner.active_model = self.current_model.full_id
        banner.is_promo_free = self.current_model.is_promo_free
        banner.providers_count = len(self.catalog.providers)
        banner.models_count = len(self.catalog.list_models())
        banner.is_busy = self.is_busy
        self._update_footer()

    def _update_footer(self, extra: str = "") -> None:
        footer = self.query_one("#status-footer", Static)
        txt = Text()
        txt.append(" 🔥 Phanos ", style="bold #FFC247")
        txt.append(f"│ {self.current_model.full_id} ", style="#F4ECE1")
        if self.current_model.is_promo_free:
            txt.append("(gratuit) ", style="bold #7EC699")
        agent = self._agent_name()
        txt.append(f"│ {agent} ", style="bold #66D9EF" if agent == "plan" else "bold #FFC247")
        txt.append("│ ", style="#5E584F")
        txt.append("ctrl+o", style="bold #CFC1AE")
        txt.append(" détails outils · ", style="#8E8474")
        txt.append("/model", style="bold #CFC1AE")
        txt.append(" modèles · ", style="#8E8474")
        txt.append("/provider", style="bold #CFC1AE")
        txt.append(" clés API · ", style="#8E8474")
        txt.append("esc", style="bold #CFC1AE")
        txt.append(" interrompre", style="#8E8474")
        if extra:
            txt.append(f"  │ {extra}", style="italic #D9AE62")
        footer.update(txt)

    def _scroll_to_bottom(self) -> None:
        scroll = self.query_one("#main-scroll", VerticalScroll)
        scroll.scroll_end(animate=False)

    def _append_user_message(self, content: str, turn: int | None = None) -> None:
        scroll = self.query_one("#main-scroll", VerticalScroll)
        if turn is None:
            msg = Text()
            msg.append("❯ ", style="bold #FFC247")
            msg.append(content, style="bold #F4ECE1")
            scroll.mount(Static(msg, classes="user-msg"))
        else:
            scroll.mount(UserMessage(content, turn))
        self._scroll_to_bottom()

    def _append_system_notice(self, message: str, is_error: bool = False) -> None:
        scroll = self.query_one("#main-scroll", VerticalScroll)
        style = "bold #E06C75" if is_error else "#D9AE62"
        scroll.mount(Static(Text(message, style=style), classes="system-notice"))
        self._scroll_to_bottom()

    @on(Input.Submitted, "#prompt-input")
    async def _on_prompt_submitted(self, event: Input.Submitted) -> None:
        raw = event.value.strip()
        event.input.value = ""
        if not raw:
            return

        if raw.startswith("/"):
            await self._handle_slash_command(raw)
            return
        if raw.startswith("!"):
            await self._run_shell(raw[1:].strip())
            return

        await self.submit_user_prompt(self._expand_mentions(raw))

    def _expand_mentions(self, text: str) -> str:
        """Joint le contenu des fichiers cités avec @chemin à la demande."""
        attached: list[str] = []
        for word in text.split():
            if not word.startswith("@") or len(word) < 2:
                continue
            path = (self.project_root / word[1:].rstrip(",.;:")).resolve()
            if not path.is_relative_to(self.project_root) or not path.exists():
                continue
            rel = path.relative_to(self.project_root)
            if path.is_dir():
                listing = "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir()))
                attached.append(f'<dossier chemin="{rel}">\n{listing}\n</dossier>')
            else:
                try:
                    body = path.read_text(errors="replace")[:60_000]
                except OSError:
                    continue
                attached.append(f'<fichier chemin="{rel}">\n{body}\n</fichier>')
        if attached:
            self._append_system_notice(f"📎 {len(attached)} élément(s) joint(s)")
            return text + "\n\n" + "\n\n".join(attached)
        return text

    async def _run_shell(self, command: str) -> None:
        """`!commande` : exécute directement dans le dossier du projet, sans passer par le modèle."""
        if not command:
            self._append_system_notice("Usage : !commande (ex. !git status)", is_error=True)
            return
        self._append_user_message("!" + command)
        proc = await asyncio.create_subprocess_shell(
            command, cwd=self.project_root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
        except TimeoutError:
            proc.kill()
            self._append_system_notice("✗ Commande arrêtée après 120 s", is_error=True)
            return
        text = out.decode(errors="replace").rstrip()[-8000:] or "(aucune sortie)"
        scroll = self.query_one("#main-scroll", VerticalScroll)
        scroll.mount(Static(Text(text, style="#C8C8C8"), classes="system-notice"))
        if proc.returncode:
            self._append_system_notice(f"code de sortie {proc.returncode}", is_error=True)
        self._scroll_to_bottom()

    async def submit_user_prompt(self, prompt_text: str) -> None:
        """Envoie la demande au moteur et démarre le spinner."""
        shown = prompt_text.split("\n\n<fichier ", 1)[0].split("\n\n<dossier ", 1)[0]
        self._append_user_message(shown, turn=self._turns)
        self._turns += 1
        self._redo_stack.clear()

        if not self._backend_ready:
            # Le moteur découvre encore les providers : la demande partira dès qu'il sera prêt.
            self._early_prompts.append(prompt_text)
            self._set_busy_state(True, status_label="Démarrage du moteur…")
            return
        await self._send_to_engine(prompt_text)

    async def _send_to_engine(self, prompt_text: str) -> None:
        if not self.session_id:
            try:
                created = await self.client.create_session()
                self.session_id = str(created.get("id") or "")
            except Exception as exc:
                self._append_system_notice(f"✗ Impossible de créer une session : {exc}", is_error=True)
                return

        self._set_busy_state(True, status_label="Igniting…")
        try:
            await self.client.send_prompt_async(
                session_id=self.session_id,
                text=prompt_text,
                provider_id=self.current_model.effective_backend_provider_id,
                model_id=self.current_model.model_id,
            )
            self._set_activity("thinking")
        except Exception as exc:
            self._set_busy_state(False)
            self._append_system_notice(f"✗ Erreur d'envoi au moteur : {exc}", is_error=True)

    def _set_busy_state(self, busy: bool, status_label: str = "") -> None:
        self.is_busy = busy
        spinner = self.query_one("#claude-spinner", ClaudeStarSpinner)
        if busy:
            spinner.start(status_label)
        else:
            spinner.stop()
        self._sync_banner_and_footer()

    async def _handle_slash_command(self, raw_cmd: str) -> None:
        parts = raw_cmd.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/model", "/models"):
            if arg:
                found = self.catalog.find_model(arg)
                if found is not None:
                    self.current_model = found
                    self._sync_banner_and_footer()
                    self._append_system_notice(f"✦ Modèle actif changé vers : {found.full_id} [{found.badge}]")
                elif "/" in arg:
                    pid, mid = arg.split("/", 1)
                    self.current_model = ModelEntry(provider_id=pid, provider_name=pid, model_id=mid, display_name=mid)
                    self.client.remember_model(self.current_model.full_id)
                    self._sync_banner_and_footer()
                    self._append_system_notice(f"✦ Modèle actif changé vers : {self.current_model.full_id}")
                else:
                    self._append_system_notice(
                        f"⚠ Modèle '{arg}' introuvable. Utilisez `/model` pour ouvrir le sélecteur.",
                        is_error=True,
                    )
            else:
                self.action_open_model_modal(promo_only=False)
            return

        if cmd in ("/free", "/promo"):
            self.action_open_model_modal(promo_only=True)
            return

        if cmd == "/agent":
            if arg in ("build", "plan"):
                self.client.set_agent(self.session_id, arg)
                self._sync_banner_and_footer()
                self._append_system_notice(f"✦ Agent actif : {arg}")
            else:
                self.action_toggle_agent()
            return

        if cmd == "/todo":
            self._show_todos(self.client._session(self.session_id).todos if self.session_id else [])
            return

        if cmd in ("/provider", "/providers", "/connect"):
            self.action_open_provider_modal()
            return

        if cmd in ("/new", "/clear"):
            await self.action_new_session()
            return

        if cmd in ("/status", "/mcp"):
            mcp_info = await self.client.get_mcp_status()
            mcp_names = ", ".join(mcp_info.keys()) if mcp_info else "aucun"
            provs = ", ".join(sorted(self.catalog.providers.keys()))
            free_models = [m.full_id for m in self.catalog.list_models(promo_only=True)]
            self._append_system_notice(
                f"🔥 Statut Phanos CLI\n"
                f"  • Session active   : {self.session_id}\n"
                f"  • Modèle actif     : {self.current_model.full_id} ({self.current_model.badge})\n"
                f"  • Providers actifs : {provs}\n"
                f"  • Agent            : {self._agent_name()}\n"
                f"  • Modèles gratuits : {len(free_models)} ({', '.join(free_models[:4])}…)\n"
                f"  • Serveurs MCP     : {mcp_names}"
            )
            return

        if cmd in ("/sessions", "/resume"):
            await self.action_open_sessions()
            return
        if cmd == "/rename":
            if not arg:
                self._append_system_notice("Usage : /rename <nouveau titre>", is_error=True)
            else:
                self.client.rename_session(self.session_id, arg)
                self._append_system_notice(f"✓ Session renommée : {arg}")
            return
        if cmd == "/fork":
            await self._fork(None)
            return
        if cmd == "/undo":
            await self.action_undo()
            return
        if cmd == "/redo":
            await self._redo()
            return
        if cmd == "/copy":
            texts = [w.raw_text for w in self.query(AssistantTextWidget) if w.raw_text.strip()]
            if texts:
                self._copy(texts[-1], "Dernière réponse copiée")
            else:
                self._append_system_notice("Rien à copier pour l'instant.", is_error=True)
            return
        if cmd == "/export":
            self._export(arg)
            return
        if cmd == "/compact":
            await self._compact()
            return
        if cmd == "/editor":
            self.action_open_editor()
            return
        if cmd == "/details":
            self.action_toggle_tool_details()
            return
        if cmd == "/init":
            await self.submit_user_prompt(INIT_PROMPT)
            return

        if cmd == "/help":
            self._append_system_notice(
                "🔥 Commandes Phanos CLI :\n"
                "  • /model [id]   : Choisir parmi tous les modèles découverts\n"
                "  • /free         : Afficher uniquement les modèles gratuits\n"
                "  • /agent [nom]  : Basculer entre build (modifie) et plan (lecture seule) · [tab]\n"
                "  • /todo         : Afficher la liste de tâches de l'agent\n"
                "  • /provider     : Connecter une clé API ou ajouter un serveur OpenAI-compatible (avec /models)\n"
                "  • /new, /clear  : Démarrer une nouvelle session propre\n"
                "  • /sessions     : Lister, reprendre ou supprimer les sessions · [F3]\n"
                "  • /rename titre : Renommer la session\n"
                "  • /fork         : Copier la session dans une nouvelle branche\n"
                "  • /undo, /redo  : Retirer / rétablir le dernier échange · [ctrl+z]\n"
                "  • /copy         : Copier la dernière réponse\n"
                "  • /export [md|json] [fichier] : Exporter la conversation\n"
                "  • /compact      : Résumer l'historique pour libérer du contexte\n"
                "  • /editor       : Écrire la demande dans $EDITOR · [F4]\n"
                "  • /init         : Générer un AGENTS.md pour ce projet\n"
                "  • /details      : Déplier les sorties d'outils · [ctrl+o]\n"
                "  • Clic sur un message : copier, modifier, revenir à ce point, bifurquer\n"
                "  • /status, /mcp : Afficher l'état du moteur, des providers et des MCP\n"
                "  • /exit, /quit  : Fermer Phanos CLI\n"
                "  • !commande     : Exécuter une commande shell (ex. !git status)\n"
                "  • @chemin       : Joindre un fichier ou un dossier à la demande\n"
                "  • [→]           : Accepter la complétion proposée\n"
                "  • Raccourcis    : [ctrl+o] Déplier/replier les sorties d'outils · [esc] Interrompre"
            )
            return

        if cmd in ("/exit", "/quit"):
            await self.action_quit()
            return

        self._append_system_notice(
            f"⚠ Commande inconnue : {cmd}. Tapez /help pour voir les commandes disponibles.",
            is_error=True,
        )

    # ------------------------------------------------------------------ sessions & messages
    async def _notify_update(self) -> None:
        """Vérification de mise à jour en arrière-plan (au plus une requête réseau par jour)."""
        from phanos.lifecycle import check_for_update

        try:
            msg = await asyncio.to_thread(check_for_update)
        except Exception:
            return
        if msg:
            self._append_system_notice(f"⬆ {msg}")

    def action_toggle_sidebar(self) -> None:
        sb = self.query_one("#sidebar", Sidebar)
        sb.toggle_class("-hidden")
        self._sidebar_pref = not sb.has_class("-hidden")
        self.refresh_sidebar()

    def on_resize(self, event: Any) -> None:
        sb = self.query_one("#sidebar", Sidebar)
        sb.set_class(event.size.width < 110 or not getattr(self, "_sidebar_pref", True), "-hidden")

    def refresh_sidebar(self) -> None:
        if not self.session_id:
            return
        try:
            sb = self.query_one("#sidebar", Sidebar)
        except Exception:
            return
        if sb.has_class("-hidden"):
            return
        info = self.client.session_info(self.session_id)
        m = self.current_model
        mi = self.client.registry.find(m.effective_backend_provider_id, m.model_id)
        limit = mi.context if mi else 128_000
        sb.update(render_sidebar(info, m.full_id, bool(m.is_promo_free or (mi and mi.free)), limit))

    async def _clear_conversation(self) -> None:
        self._part_types.clear()
        self._text_widgets.clear()
        self._reasoning_widgets.clear()
        self._tool_widgets.clear()
        scroll = self.query_one("#main-scroll", VerticalScroll)
        for child in list(scroll.children):
            if child.id != "phanos-banner":
                await child.remove()

    async def _render_history(self) -> None:
        """Réaffiche les messages enregistrés de la session courante."""
        await self._clear_conversation()
        scroll = self.query_one("#main-scroll", VerticalScroll)
        turn = 0
        for m in self.client.history(self.session_id):
            role, content = m.get("role"), str(m.get("content") or "")
            if role == "user":
                if content.startswith(SUMMARY_PREFIX):
                    self._append_system_notice("⟲ Historique compacté (résumé)")
                    continue
                shown = content.split("\n\n<fichier ", 1)[0].split("\n\n<dossier ", 1)[0]
                scroll.mount(UserMessage(shown, turn))
                turn += 1
            elif role == "assistant":
                if content.strip():
                    w = AssistantTextWidget(f"hist-{id(m)}", content)
                    scroll.mount(w)
                for c in m.get("tool_calls") or []:
                    fn = c.get("function") or {}
                    args = str(fn.get("arguments") or "")
                    line = Text("⏺ ", style="#7FB77E")
                    line.append(str(fn.get("name", "?")), style="bold")
                    line.append(f"({args[:90]}{'…' if len(args) > 90 else ''})", style="#8E8474")
                    scroll.mount(Static(line, classes="system-notice"))
        self._turns = turn
        info = self.client.session_info(self.session_id)
        if turn:
            self._append_system_notice(f"↺ Session reprise : {info['title']} ({turn} échange(s))")
        self._scroll_to_bottom()

    async def action_open_sessions(self) -> None:
        sessions = await self.client.list_sessions()
        if not sessions:
            self._append_system_notice("Aucune session enregistrée pour ce dossier.")
            return

        async def done(result: tuple[str, str] | None) -> None:
            if not result:
                return
            kind, sid = result
            if kind == "delete":
                if sid == self.session_id:
                    self._append_system_notice("Impossible de supprimer la session ouverte.", is_error=True)
                    return
                self.client.delete_session(sid)
                self._append_system_notice("🗑 Session supprimée.")
                await self.action_open_sessions()
                return
            if self.is_busy:
                await self.action_interrupt_generation()
            self.session_id = sid
            self._redo_stack.clear()
            await self._render_history()

        self.push_screen(SessionListModal(sessions, self.session_id), done)

    async def open_message_menu(self, widget: Static) -> None:
        if isinstance(widget, UserMessage):
            actions = [
                ("copy", "Copier le message"),
                ("edit", "Modifier et renvoyer"),
                ("revert", "Revenir avant ce message (le retirer avec la suite)"),
                ("fork", "Bifurquer : nouvelle session jusqu'à ce message"),
            ]
            title, text = "Options du message", widget.text
        else:
            actions = [("copy", "Copier la réponse"), ("export", "Exporter toute la conversation (Markdown)")]
            title, text = "Options de la réponse", widget.raw_text  # type: ignore[attr-defined]
        sub = " ".join(text.split())[:90]

        async def done(key: str | None) -> None:
            if key == "copy":
                self._copy(text, "Copié dans le presse-papiers")
            elif key == "export":
                self._export("")
            elif key == "edit" and isinstance(widget, UserMessage):
                if await self._revert_to(widget.turn):
                    inp = self.query_one("#prompt-input", Input)
                    inp.value = widget.text
                    inp.cursor_position = len(widget.text)
                    inp.focus()
            elif key == "revert" and isinstance(widget, UserMessage):
                await self._revert_to(widget.turn)
            elif key == "fork" and isinstance(widget, UserMessage):
                await self._fork(widget.turn + 1)

        self.push_screen(ActionMenuModal(title, sub, actions), done)

    async def _revert_to(self, turn: int) -> bool:
        try:
            removed, redo = await asyncio.to_thread(self.client.truncate_at_turn, self.session_id, turn)
        except (RuntimeError, IndexError) as exc:
            self._append_system_notice(f"✗ {exc}", is_error=True)
            return False
        self._redo_stack.append((removed, redo))
        await self._render_history()
        files = redo.get("files") or []
        detail = (
            f" · {len(files)} fichier(s) restauré(s) : {', '.join(files[:5])}{'…' if len(files) > 5 else ''}"
            if files
            else " · aucun fichier à restaurer"
        )
        self._append_system_notice(f"↶ Annulé (/redo pour rétablir){detail}")
        return True

    async def action_undo(self) -> None:
        if self._turns == 0:
            self._append_system_notice("Rien à annuler.", is_error=True)
            return
        await self._revert_to(self._turns - 1)

    async def _redo(self) -> None:
        if not self._redo_stack:
            self._append_system_notice("Rien à rétablir.", is_error=True)
            return
        removed, redo = self._redo_stack.pop()
        files = await asyncio.to_thread(self.client.restore_messages, self.session_id, removed, redo)
        await self._render_history()
        self._append_system_notice("↷ Rétabli" + (f" · {len(files)} fichier(s)" if files else ""))

    async def _fork(self, turn: int | None) -> None:
        if self.is_busy:
            self._append_system_notice("Interrompez la génération en cours d'abord (esc).", is_error=True)
            return
        info = self.client.fork_session(self.session_id, turn)
        self.session_id = info["id"]
        self._redo_stack.clear()
        await self._render_history()
        self._append_system_notice(f"⑂ Nouvelle session : {info['title']}")

    def _copy(self, text: str, label: str) -> None:
        self.copy_to_clipboard(text)
        try:
            import shutil
            import subprocess

            for tool in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
                if shutil.which(tool[0]):
                    subprocess.run(tool, input=text.encode(), timeout=3, check=False)
                    break
        except Exception:
            pass
        self._append_system_notice(f"⧉ {label}")

    def _export(self, arg: str) -> None:
        parts = arg.split()
        fmt = "json" if parts and parts[0].lower() == "json" else "md"
        if parts and parts[0].lower() in ("md", "json", "markdown"):
            parts = parts[1:]
        name = parts[0] if parts else f"phanos-{self.session_id}.{'json' if fmt == 'json' else 'md'}"
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = self.project_root / path
        try:
            path.write_text(self.client.export_session(self.session_id, fmt), encoding="utf-8")
        except OSError as exc:
            self._append_system_notice(f"✗ Export impossible : {exc}", is_error=True)
            return
        self._append_system_notice(f"⤓ Conversation exportée : {path}")

    async def _compact(self) -> None:
        self._set_busy_state(True, status_label="Compaction…")
        try:
            ok = await self.client.compact_now(
                self.session_id, self.current_model.effective_backend_provider_id, self.current_model.model_id
            )
        except Exception as exc:
            self._append_system_notice(f"✗ Compaction impossible : {exc}", is_error=True)
            ok = None
        self._set_busy_state(False)
        if ok:
            self._redo_stack.clear()
            await self._render_history()
            self._append_system_notice("⟲ Historique résumé.")
        elif ok is False:
            self._append_system_notice("Historique trop court pour être compacté.")

    def action_open_editor(self) -> None:
        import os
        import shlex
        import subprocess
        import tempfile

        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
        inp = self.query_one("#prompt-input", Input)
        with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as f:
            f.write(inp.value)
            tmp = f.name
        with self.suspend():
            subprocess.run([*shlex.split(editor), tmp], check=False)
        text = Path(tmp).read_text(encoding="utf-8").strip()
        Path(tmp).unlink(missing_ok=True)
        if text:
            self.call_later(self.submit_user_prompt, self._expand_mentions(text))

    def action_open_model_modal(self, promo_only: bool = False) -> None:
        """Open the interactive `/model` selection modal."""

        def _on_selected(selected: ModelEntry | None) -> None:
            if selected is not None:
                self.current_model = selected
                self.client.remember_model(selected.full_id)
                self._sync_banner_and_footer()
                self._append_system_notice(f"✦ Modèle sélectionné : {selected.full_id} ({selected.badge})")
            self.query_one("#prompt-input", Input).focus()

        self.push_screen(
            ModelSelectModal(
                catalog=self.catalog,
                current_full_id=self.current_model.full_id,
                promo_only=promo_only,
            ),
            _on_selected,
        )

    def action_open_provider_modal(self) -> None:
        """Open the interactive `/provider` connection modal."""

        def _on_saved(result: dict[str, Any] | None) -> None:
            if result:
                pid = result.get("provider_id", "")
                self._sync_banner_and_footer()
                self._append_system_notice(
                    f"✓ Provider '{pid}' connecté avec succès ! Tapez `/model` pour choisir ses modèles."
                )
            self.query_one("#prompt-input", Input).focus()

        self.push_screen(
            ProviderManagerModal(client=self.client, catalog=self.catalog),
            _on_saved,
        )

    async def action_new_session(self) -> None:
        """Crée une nouvelle session et vide la conversation."""
        try:
            created = await self.client.create_session()
            self.session_id = str(created.get("id") or "")
        except Exception:
            pass

        self._part_types.clear()
        self._text_widgets.clear()
        self._reasoning_widgets.clear()
        self._tool_widgets.clear()
        self._user_message_ids.clear()

        scroll = self.query_one("#main-scroll", VerticalScroll)
        for child in list(scroll.children):
            if child.id != "phanos-banner":
                await child.remove()

        self._turns = 0
        self._redo_stack.clear()
        self._set_busy_state(False)
        self._append_system_notice(f"✦ Nouvelle session initialisée ({self.session_id})")

    async def action_interrupt_generation(self) -> None:
        """Interrupt active generation when `esc` is pressed."""
        if self.is_busy and self.session_id:
            await self.client.abort_session(self.session_id)
            self._set_busy_state(False)
            self._set_activity("idle")
            self._append_system_notice("⏹ Exécution interrompue par l'utilisateur (esc).")

    def action_toggle_tool_details(self) -> None:
        """Toggle collapsed/expanded output on all Claude Code tool widgets (`ctrl+o`)."""
        widgets = list(self.query(ClaudeToolWidget))
        if not widgets:
            return
        target_state = not widgets[-1].expanded
        for w in widgets:
            w.expanded = target_state
            w._render_tool()

    async def action_quit_or_interrupt(self) -> None:
        if self.is_busy and self.session_id:
            await self.action_interrupt_generation()
        else:
            await self.action_quit()

    async def _consume_sse_events(self) -> None:
        """Listen to `/global/event` SSE stream and update Claude Code tool & message widgets in real time."""
        async for event in self.client.stream_events():
            payload = event.get("payload") or {}
            etype = str(payload.get("type") or "")
            props = payload.get("properties") or {}

            if etype == "message.updated":
                info = props.get("info") or {}
                if info.get("sessionID") != self.session_id:
                    continue
                msg_id = str(info.get("id") or "")
                role = str(info.get("role") or "")
                if role == "user" and msg_id:
                    self._user_message_ids.add(msg_id)
                elif role == "assistant":
                    tokens = info.get("tokens") or {}
                    out_tok = int(tokens.get("output", 0) or 0)
                    if out_tok > 0:
                        self.query_one("#claude-spinner", ClaudeStarSpinner).tokens_count = out_tok
                    err = info.get("error")
                    if err:
                        err_msg = err.get("data", {}).get("message") if isinstance(err, dict) else str(err)
                        self._append_system_notice(f"✗ Erreur modèle : {err_msg or err}", is_error=True)
                        self._set_activity("error")
                        self._set_busy_state(False)

            elif etype == "message.part.updated":
                part = props.get("part") or {}
                part_sid = str(props.get("sessionID") or part.get("sessionID") or "")
                if part_sid != self.session_id:
                    continue
                msg_id = str(part.get("messageID") or props.get("messageID") or "")
                if msg_id in self._user_message_ids:
                    continue

                part_id = str(part.get("id") or "")
                ptype = str(part.get("type") or "")
                if part_id and ptype:
                    self._part_types[part_id] = ptype

                await self._handle_part_updated(part_id, ptype, part)

            elif etype == "message.part.delta":
                if props.get("sessionID") != self.session_id:
                    continue
                msg_id = str(props.get("messageID") or "")
                if msg_id in self._user_message_ids:
                    continue
                part_id = str(props.get("partID") or "")
                field = str(props.get("field") or "")
                delta = str(props.get("delta") or "")
                if field == "text" and delta:
                    await self._handle_part_delta(part_id, delta)

            elif etype == "session.status":
                if props.get("sessionID") != self.session_id:
                    continue
                status_obj = props.get("status") or {}
                stype = str(status_obj.get("type") or "")
                if stype == "busy":
                    if not self.is_busy:
                        self._set_busy_state(True)
                elif stype == "idle":
                    self._set_busy_state(False)
                    if self._activity != "error":
                        self._set_activity("done")

            elif etype == "todo.updated":
                if props.get("sessionID") == self.session_id:
                    self._show_todos(props.get("todos") or [])
                    self.refresh_sidebar()

            elif etype == "session.notice":
                if props.get("sessionID") == self.session_id:
                    self._append_system_notice(f"⚠ {props.get('message', '')}")

            elif etype in ("session.usage", "session.files"):
                if props.get("sessionID") == self.session_id:
                    self.refresh_sidebar()

            elif etype == "session.compacted":
                if props.get("sessionID") == self.session_id:
                    self._append_system_notice("✦ Contexte compacté : l'historique ancien a été résumé.")

            elif etype == "permission.asked":
                if props.get("sessionID") != self.session_id:
                    continue
                req_id = str(props.get("id") or "")
                if req_id:
                    self._prompt_permission(req_id, props)

    async def _handle_part_updated(self, part_id: str, ptype: str, part: dict[str, Any]) -> None:
        scroll = self.query_one("#main-scroll", VerticalScroll)
        spinner = self.query_one("#claude-spinner", ClaudeStarSpinner)

        if ptype == "tool":
            call_id = str(part.get("callID") or part_id)
            tool_name = str(part.get("tool") or "tool")
            state = part.get("state") or {}
            status = str(state.get("status") or "pending")

            if status in ("pending", "running"):
                spinner.custom_status = f"{tool_name}…"
                self._set_activity("tool", tool_name)
            else:
                spinner.custom_status = ""

            if call_id in self._tool_widgets:
                self._tool_widgets[call_id].update_from_part(part)
            else:
                widget = ClaudeToolWidget(
                    call_id=call_id,
                    tool_name=tool_name,
                    tool_input=state.get("input") if isinstance(state.get("input"), dict) else {},
                    status=status,
                    output=str(state.get("output") or ""),
                    error=str(state.get("error") or ""),
                    title=str(state.get("title") or ""),
                    metadata=state.get("metadata") if isinstance(state.get("metadata"), dict) else {},
                )
                self._tool_widgets[call_id] = widget
                await scroll.mount(widget)
            self._scroll_to_bottom()

        elif ptype == "reasoning":
            text_val = str(part.get("text") or "")
            if part_id in self._reasoning_widgets:
                if text_val:
                    self._reasoning_widgets[part_id].set_text(text_val)
            elif text_val.strip():
                rw = ReasoningWidget(part_id=part_id, initial_text=text_val)
                self._reasoning_widgets[part_id] = rw
                await scroll.mount(rw)
            self._scroll_to_bottom()

        elif ptype == "text":
            text_val = str(part.get("text") or "")
            if part_id in self._text_widgets:
                if text_val:
                    self._text_widgets[part_id].set_text(text_val)
            elif text_val.strip():
                tw = AssistantTextWidget(part_id=part_id, initial_text=text_val)
                self._text_widgets[part_id] = tw
                await scroll.mount(tw)
            self._scroll_to_bottom()

    async def _handle_part_delta(self, part_id: str, delta: str) -> None:
        scroll = self.query_one("#main-scroll", VerticalScroll)
        ptype = self._part_types.get(part_id, "text")

        self._set_activity("thinking" if ptype == "reasoning" else "writing")
        if ptype == "reasoning":
            if part_id in self._reasoning_widgets:
                self._reasoning_widgets[part_id].append_delta(delta)
            else:
                rw = ReasoningWidget(part_id=part_id, initial_text=delta)
                self._reasoning_widgets[part_id] = rw
                await scroll.mount(rw)
        else:
            if part_id in self._text_widgets:
                self._text_widgets[part_id].append_delta(delta)
            else:
                tw = AssistantTextWidget(part_id=part_id, initial_text=delta)
                self._text_widgets[part_id] = tw
                await scroll.mount(tw)

        self._scroll_to_bottom()

    # ------------------------------------------------------------------ agent & avatar
    def _agent_name(self) -> str:
        if not self.session_id:
            return "build"
        return self.client._session(self.session_id).agent

    def action_toggle_agent(self) -> None:
        if not self.session_id or self.is_busy:
            return
        nxt = "plan" if self._agent_name() == "build" else "build"
        self.client.set_agent(self.session_id, nxt)
        self._sync_banner_and_footer()
        label = "plan (lecture seule, propose un plan)" if nxt == "plan" else "build (peut modifier et exécuter)"
        self._append_system_notice(f"✦ Agent : {label}")

    def _set_activity(self, activity: str, detail: str = "") -> None:
        if activity == self._activity and activity != "tool":
            return
        self._activity = activity
        try:
            self.query_one("#phanos-banner", PhanosBanner).set_activity(activity, detail)
        except Exception:
            pass

    def _show_todos(self, todos: list[dict[str, Any]]) -> None:
        if not todos:
            self._append_system_notice("☐ Aucune tâche en cours.")
            return
        marks = {"completed": ("☒", "#7EC699"), "in_progress": ("◐", "#FFC247"), "cancelled": ("⊘", "#5E584F")}
        txt = Text()
        txt.append("  Tâches\n", style="bold #FFC247")
        for t in todos:
            mark, color = marks.get(str(t.get("status")), ("☐", "#CFC1AE"))
            done = t.get("status") == "completed"
            txt.append(f"  {mark} ", style=color)
            txt.append(f"{t.get('content', '')}\n", style="strike #8E8474" if done else "#F4ECE1")
        scroll = self.query_one("#main-scroll", VerticalScroll)
        scroll.mount(Static(txt, classes="todo-list"))
        self._scroll_to_bottom()

    def _prompt_permission(self, request_id: str, props: dict[str, Any]) -> None:
        async def _send_reply(decision: str | None) -> None:
            await self.client.reply_permission(request_id, decision or "reject")

        self.push_screen(
            PermissionModal(props),
            lambda dec: asyncio.create_task(_send_reply(dec)),
        )
