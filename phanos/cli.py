"""CLI entrypoint (`phanos`) for Phanos CLI."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from rich.console import Console
from rich.text import Text

from phanos import __version__
from phanos.core.providers import ModelEntry, ProviderCatalog
from phanos.engine import PhanosEngine
from phanos.ui.app import PhanosApp
from phanos.ui.widgets.claude_tools.tool_call_widget import (
    BULLET_CHAR,
    TREE_CONNECTOR,
    format_tool_header,
)
from phanos.ui.widgets.phoenix.petit_phenix import STARTING_DOTS, render_frame


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phanos",
        description=(
            "🔥 Phanos CLI — Agent IA en terminal avec avatar Phénix Braille mobile, "
            "moteur agentique intégré, modèles gratuits et affichage d'outils en temps réel."
        ),
        epilog=SUBCOMMANDS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "project_dir",
        nargs="?",
        default=".",
        help="Répertoire du projet (défaut: répertoire courant)",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=None,
        help="Modèle initial au format <provider>/<model> (défaut : dernier modèle utilisé, sinon un modèle gratuit)",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        default=None,
        help="Exécuter une invite unique en mode non-interactif avec affichage d'outils en temps réel",
    )
    parser.add_argument(
        "-c",
        "--continue",
        dest="continue_last",
        action="store_true",
        help="Reprendre la dernière session du répertoire",
    )
    parser.add_argument(
        "-s",
        "--session",
        default=None,
        help="Reprendre un identifiant de session spécifique (ses_...)",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="Lister tous les modèles découverts (providers connectés) et quitter",
    )
    parser.add_argument(
        "--sessions", action="store_true", help="Lister les sessions enregistrées du répertoire et quitter"
    )
    parser.add_argument(
        "--export", metavar="SESSION", default=None, help="Exporter une session (identifiant ou 'last') et quitter"
    )
    parser.add_argument("-f", "--format", choices=["md", "json"], default="md", help="Format d'export (défaut : md)")
    parser.add_argument("-o", "--output", default=None, help="Fichier de sortie de l'export (défaut : sortie standard)")
    parser.add_argument(
        "--version",
        action="version",
        version=f"phanos {__version__}",
    )
    return parser


async def _list_models_cli(project_dir: str) -> int:
    console = Console()
    client = PhanosEngine(project_dir=project_dir)
    catalog = ProviderCatalog()
    try:
        await client.ensure_server()
        await catalog.refresh(client)
        models = catalog.list_models()

        phoenix_art = render_frame(STARTING_DOTS)
        console.print(phoenix_art)
        console.print(
            f"[bold #FFC247]🔥 Catalogue de Modèles Phanos CLI[/] "
            f"([#7EC699]{len(catalog.providers)} providers connectés[/], [#F4ECE1]{len(models)} modèles découverts[/])\n"
        )
        for entry in models:
            badge = (
                "[bold #151412 on #7EC699] GRATUIT [/]"
                if entry.is_promo_free
                else f"[#D9AE62][{entry.provider_name}][/]"
            )
            tools = "[#7EC699]🛠 tools[/]" if entry.supports_tool_call else ""
            reason = "[#66D9EF]🧠 reasoning[/]" if entry.supports_reasoning else ""
            console.print(f"  • [bold #F4ECE1]{entry.full_id:<44}[/] {badge} {tools} {reason}")
        return 0
    finally:
        await client.close()


async def _run_single_prompt_cli(
    project_dir: str,
    prompt: str,
    model_str: str | None,
) -> int:
    console = Console()
    client = PhanosEngine(project_dir=project_dir)
    catalog = ProviderCatalog()
    try:
        await client.ensure_server()
        await catalog.refresh(client)
        entry = catalog.find_model(model_str) if model_str else catalog.get_default_model()
        if entry is None and model_str and "/" in model_str:
            pid, mid = model_str.split("/", 1)
            entry = ModelEntry(provider_id=pid, provider_name=pid, model_id=mid, display_name=mid)
        elif entry is None:
            entry = catalog.get_default_model()

        session = await client.create_session()
        sid = str(session["id"])

        console.print(
            f"[bold #FFC247]🔥 Phanos[/] [dim]│[/] [#F4ECE1]{entry.full_id}[/] "
            f"[dim]│[/] [bold #7EC699]{'gratuit' if entry.is_promo_free else entry.provider_name}[/]"
        )

        printed_tools: set[str] = set()
        text_parts: dict[str, str] = {}
        part_types: dict[str, str] = {}
        user_msg_ids: set[str] = set()

        async def _send_after_connect() -> None:
            await asyncio.sleep(0.15)
            await client.send_prompt_async(
                session_id=sid,
                text=prompt,
                provider_id=entry.effective_backend_provider_id,
                model_id=entry.model_id,
            )

        send_task = asyncio.create_task(_send_after_connect())

        async for event in client.stream_events():
            payload = event.get("payload") or {}
            etype = str(payload.get("type") or "")
            props = payload.get("properties") or {}

            if etype == "message.updated":
                info = props.get("info") or {}
                if info.get("sessionID") == sid and info.get("role") == "user":
                    user_msg_ids.add(str(info.get("id") or ""))
                elif info.get("sessionID") == sid and info.get("error"):
                    console.print(f"[bold #E06C75]✗ Erreur : {info['error']}[/]")
                    break

            elif etype == "message.part.updated":
                part = props.get("part") or {}
                part_sid = str(props.get("sessionID") or part.get("sessionID") or "")
                msg_id = str(part.get("messageID") or props.get("messageID") or "")
                if part_sid != sid or msg_id in user_msg_ids:
                    continue
                pid = str(part.get("id") or "")
                ptype = str(part.get("type") or "")
                part_types[pid] = ptype

                if ptype == "tool":
                    call_id = str(part.get("callID") or pid)
                    state = part.get("state") or {}
                    status = str(state.get("status") or "")
                    if status in ("completed", "error") and call_id not in printed_tools:
                        printed_tools.add(call_id)
                        label, arg = format_tool_header(str(part.get("tool") or ""), state.get("input"))
                        color = "#7EC699" if status == "completed" else "#E06C75"
                        t = Text()
                        t.append(f"{BULLET_CHAR} ", style=f"bold {color}")
                        t.append(f"{label}({arg})\n", style="bold #F4ECE1")
                        out_lines = str(state.get("output") or state.get("error") or "").strip().splitlines()
                        summary = out_lines[0][:100] if out_lines else "Completed"
                        t.append(f"{TREE_CONNECTOR}{summary}", style="#9E9484")
                        console.print(t)
                elif ptype == "text" and part.get("text"):
                    text_parts[pid] = str(part["text"])

            elif etype == "message.part.delta":
                if props.get("sessionID") != sid or props.get("messageID") in user_msg_ids:
                    continue
                pid = str(props.get("partID") or "")
                if part_types.get(pid, "text") == "text" and props.get("field") == "text":
                    delta = str(props.get("delta") or "")
                    text_parts[pid] = text_parts.get(pid, "") + delta

            elif etype == "session.status":
                if props.get("sessionID") == sid:
                    st = (props.get("status") or {}).get("type")
                    if st == "idle" and (text_parts or printed_tools):
                        break

        await send_task
        final_text = "\n".join(v.strip() for v in text_parts.values() if v.strip())
        if final_text:
            console.print(final_text)
        return 0
    finally:
        await client.close()


def _sessions_cli(project_dir: str) -> int:
    import time

    engine = PhanosEngine(project_dir=project_dir)
    sessions = engine.store.list(engine.project_dir)
    if not sessions:
        print("Aucune session pour ce dossier.")
        return 0
    for s in sessions:
        when = time.strftime("%d/%m/%Y %H:%M", time.localtime(s.updated))
        turns = sum(1 for m in s.messages if m.get("role") == "user")
        print(f"{s.id}  {when}  {turns:>3} msg  {s.title}")
    return 0


def _export_cli(project_dir: str, sid: str, fmt: str, output: str | None) -> int:
    engine = PhanosEngine(project_dir=project_dir)
    if sid == "last":
        sessions = engine.store.list(engine.project_dir)
        if not sessions:
            print("Aucune session pour ce dossier.", file=sys.stderr)
            return 1
        sid = sessions[0].id
    if engine.store.load(sid) is None:
        print(f"Session introuvable : {sid}", file=sys.stderr)
        return 1
    text = engine.export_session(sid, fmt)
    if output:
        Path(output).write_text(text, encoding="utf-8")
        print(f"Exporté : {output}", file=sys.stderr)
    else:
        print(text)
    return 0


SUBCOMMANDS_HELP = """Sous-commandes :
  phanos upgrade                 met à jour Phanos
  phanos uninstall [--purge] [-y]  désinstalle (--purge : sessions et configuration)
  phanos doctor                  diagnostic de l'installation
  phanos serve [--host H] [--port P] [--token T] [DOSSIER]  API HTTP locale"""


def _subcommand(argv: list[str]) -> int | None:
    if not argv or argv[0] not in ("upgrade", "uninstall", "doctor", "serve"):
        return None
    from phanos import lifecycle

    cmd, rest = argv[0], argv[1:]
    if cmd == "upgrade":
        return lifecycle.upgrade()
    if cmd == "doctor":
        return lifecycle.doctor()
    if cmd == "uninstall":
        sp = argparse.ArgumentParser(prog="phanos uninstall")
        sp.add_argument("--purge", action="store_true")
        sp.add_argument("-y", "--yes", action="store_true")
        a = sp.parse_args(rest)
        return lifecycle.uninstall(a.purge, a.yes)
    sp = argparse.ArgumentParser(prog="phanos serve", description="API HTTP locale (JSON + SSE).")
    sp.add_argument("project_dir", nargs="?", default=".")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=4317)
    sp.add_argument("--token", default=None)
    a = sp.parse_args(rest)
    import asyncio

    from phanos.server import serve

    try:
        asyncio.run(serve(os.path.abspath(a.project_dir), a.host, a.port, a.token))
    except KeyboardInterrupt:
        pass
    return 0


def main() -> None:
    code = _subcommand(sys.argv[1:])
    if code is not None:
        raise SystemExit(code)
    parser = build_parser()
    args = parser.parse_args()
    project_dir = os.path.abspath(args.project_dir)

    if args.sessions:
        raise SystemExit(_sessions_cli(project_dir))
    if args.export:
        raise SystemExit(_export_cli(project_dir, args.export, args.format, args.output))

    if args.models:
        raise SystemExit(asyncio.run(_list_models_cli(project_dir)))

    if args.prompt:
        raise SystemExit(
            asyncio.run(
                _run_single_prompt_cli(
                    project_dir=project_dir,
                    prompt=args.prompt,
                    model_str=args.model,
                )
            )
        )

    app = PhanosApp(
        project_dir=project_dir,
        initial_model=args.model,
        session_id=args.session,
        continue_last=args.continue_last,
    )
    app.run()


if __name__ == "__main__":
    main()
