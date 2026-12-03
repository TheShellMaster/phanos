"""CLI complet de Phanos (interface, mode non interactif, sessions, export). Chargé à la demande par `phanos.cli`."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

from rich.console import Console
from rich.text import Text

from phanos import __version__
from phanos.cli import SUBCOMMANDS_HELP
from phanos.cli import FrenchParser as _Parser
from phanos.cli import HelpFormatter as _HelpFormatter
from phanos.core.providers import ModelEntry, ProviderCatalog
from phanos.engine import PhanosEngine


def _clip(text: str, width: int = 100) -> str:
    text = text.strip()
    if len(text) <= width:
        return text
    cut = text[: width - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "…"


def summarize_tool_output(tool: str, status: str, state: dict) -> str:
    """Résumé d'une ligne du résultat d'un outil pour le mode non interactif."""
    raw = str(state.get("output") or state.get("error") or "").strip()
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if status == "error":
        return _clip(lines[0]) if lines else "Erreur"
    t = tool.lower()
    if t == "read":
        return f"{len(lines)} lignes lues"
    if t in ("edit", "multiedit", "apply_patch", "patch"):
        return "Fichier modifié"
    if t == "write":
        return "Fichier écrit"
    if t in ("grep", "glob", "list", "ls"):
        if not lines or lines[0].startswith("Aucun"):
            return "Aucun résultat"
        return f"{len(lines)} résultat" + ("s" if len(lines) > 1 else "")
    if t == "task":
        return f"Sous-agent terminé ({len(lines)} lignes de réponse)"
    if t == "websearch":
        found = sum(1 for ln in lines if re.match(r"^\d+\. ", ln))
        return f"{found} résultat" + ("s" if found > 1 else "") if found else _clip(lines[0])
    if not lines:
        return "Terminé"
    return _clip(lines[-1] if t == "bash" else lines[0])


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        add_help=False,
        prog="phanos",
        description=(
            "Phanos CLI — Agent IA en terminal avec avatar Phénix Braille mobile, "
            "moteur agentique intégré, modèles gratuits et affichage d'outils en temps réel."
        ),
        epilog=SUBCOMMANDS_HELP,
        formatter_class=_HelpFormatter,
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
        nargs="?",
        const="-",
        default=None,
        help="Exécuter une invite unique sans interface (« - » ou rien : lue sur l'entrée standard)",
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
        "-y",
        "--yes",
        action="store_true",
        help="Avec -p : autoriser toutes les actions sans demander (à réserver aux dossiers de confiance)",
    )
    parser.add_argument(
        "--output-format",
        choices=["text", "json", "stream-json"],
        default="text",
        help="Avec -p : format de sortie (text : réponse seule ; json : objet résultat ; stream-json : un événement JSON par ligne)",
    )
    parser.add_argument(
        "--agent", default=None, help="Avec -p : agent principal à utiliser (build, plan, personnalisé)"
    )
    parser.add_argument(
        "--max-turns", type=int, default=None, metavar="N", help="Avec -p : nombre maximal d'étapes de l'agent"
    )
    parser.add_argument(
        "--prove",
        metavar="COMMANDE",
        default=None,
        help="Avec -p : preuve exigée. La commande doit échouer avant et réussir après, tests inchangés "
        "(code 0 vérifié, 3 non vérifié, 4 vérification invalide)",
    )
    parser.add_argument(
        "--protect",
        action="append",
        default=[],
        metavar="MOTIF",
        help="Avec --prove : autres fichiers que l'agent ne doit pas modifier (répétable)",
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
        help="Afficher la version et quitter",
    )
    parser.add_argument("-h", "--help", action="help", help="Afficher cette aide et quitter")
    return parser


async def _list_models_cli(project_dir: str) -> int:
    # Import tardif : Textual coûte plusieurs secondes à charger, inutile pour --sessions ou --export.
    from phanos.ui.widgets.phoenix.petit_phenix import STARTING_DOTS, render_frame

    console = Console()
    client = PhanosEngine(project_dir=project_dir)
    catalog = ProviderCatalog()
    try:
        await client.ensure_server()
        await catalog.refresh(client)
        models = catalog.list_models()

        if not console.is_terminal:
            # Sortie redirigée : une ligne par modèle, colonnes séparées par des tabulations.
            for entry in models:
                flags = [
                    "gratuit" if entry.is_promo_free else entry.provider_name,
                    "tools" if entry.supports_tool_call else "",
                    "reasoning" if entry.supports_reasoning else "",
                ]
                print("\t".join([entry.full_id, *flags]).rstrip("\t"))
            return 0
        phoenix_art = render_frame(STARTING_DOTS)
        console.print(phoenix_art)
        console.print(
            f"[bold #FFC247]Catalogue de Modèles Phanos CLI[/] "
            f"([#7EC699]{len(catalog.providers)} providers connectés[/], [#F4ECE1]{len(models)} modèles découverts[/])\n"
        )
        for entry in models:
            badge = (
                "[bold #151412 on #7EC699] GRATUIT [/]"
                if entry.is_promo_free
                else f"[#D9AE62][{entry.provider_name}][/]"
            )
            tools = "[#7EC699]tools[/]" if entry.supports_tool_call else ""
            reason = "[#66D9EF]raisonnement[/]" if entry.supports_reasoning else ""
            console.print(f"  • [bold #F4ECE1]{entry.full_id:<44}[/] {badge} {tools} {reason}")
        return 0
    finally:
        await client.close()


def _run_proven(args: argparse.Namespace, project_dir: str, run_agent) -> int:
    """Encadre la demande par la commande de preuve ; le verdict va sur la sortie d'erreur."""
    from pathlib import Path

    from phanos.engine import proof

    project = Path(project_dir)
    err = Console(stderr=True, markup=False, highlight=False)
    before = proof.run_check(args.prove, project)
    if before.code in (0, 126, 127):
        why = "elle réussit déjà" if before.code == 0 else "elle est introuvable ou non exécutable"
        err.print(f"VÉRIFICATION INVALIDE : la commande ne peut rien vérifier, {why}. Rien n'a été fait.")
        return proof.INVALID
    files = proof.protected_files(project, args.prove, args.protect)
    err.print(f"Preuve : échec initial confirmé (code {before.code}), {len(files)} fichier(s) protégé(s).")
    code = run_agent()
    changed = proof.tampered(files, proof.protected_files(project, args.prove, args.protect))
    if changed:
        err.print(f"NON VÉRIFIÉ : fichiers de preuve modifiés : {', '.join(changed[:8])}")
        return proof.NOT_PROVEN
    after = proof.run_check(args.prove, project)
    if after.code != 0:
        err.print(f"NON VÉRIFIÉ : la commande échoue encore (code {after.code}).\n{after.tail}")
        return proof.NOT_PROVEN
    suffix = f" (la session s'est pourtant terminée avec le code {code})" if code else ""
    err.print(f"VÉRIFIÉ : « {args.prove} » échouait, elle réussit, tests inchangés{suffix}.")
    return proof.PROVEN


async def _run_single_prompt_cli(
    project_dir: str,
    prompt: str,
    model_str: str | None,
    auto_approve: bool = False,
    session_id: str | None = None,
    continue_last: bool = False,
    output_format: str = "text",
    agent: str | None = None,
    max_turns: int | None = None,
) -> int:
    """Une demande sans interface. Sortie standard : la réponse finale seule (ou du JSON) ;
    progression, outils, avis et questions : sortie d'erreur, pour que `phanos -p … > f` reste propre."""
    import json

    from phanos.engine.agents import is_primary
    from phanos.ui.widgets.claude_tools.tool_call_widget import (
        BULLET_CHAR,
        TREE_CONNECTOR,
        format_tool_header,
    )

    out = Console()
    err = Console(stderr=True)
    as_json = output_format in ("json", "stream-json")

    def emit_json(obj: dict) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    client = PhanosEngine(project_dir=project_dir)
    catalog = ProviderCatalog()
    try:
        if agent:
            spec = client.agents().get(agent)
            if spec is None or not is_primary(spec):
                primaries = ", ".join(n for n, a in client.agents().items() if is_primary(a))
                err.print(f"[bold #E06C75]Agent principal inconnu : {agent}.[/] Disponibles : {primaries}.")
                return 2
        client.max_steps_override = max_turns
        await client.ensure_server()
        await catalog.refresh(client)
        if not catalog.providers:
            err.print(
                "[bold #E06C75]✗ Aucun provider connecté.[/] Ajoutez une clé dans ~/.env "
                "(GROQ_API_KEY, OPENROUTER_API_KEY, OPENAI_API_KEY…) ou lancez [bold]phanos[/] puis /provider. "
                "Diagnostic : [bold]phanos doctor[/]"
            )
            return 2
        entry = catalog.find_model(model_str) if model_str else catalog.get_default_model()
        if entry is None and model_str and "/" in model_str:
            pid, mid = model_str.split("/", 1)
            entry = ModelEntry(provider_id=pid, provider_name=pid, model_id=mid, display_name=mid)
        elif entry is None:
            entry = catalog.get_default_model()
            err.print(
                f"[#D9AE62]Modèle « {model_str} » introuvable : {entry.full_id} utilisé (liste : phanos --models).[/]"
            )
        if not model_str and catalog.preferred and catalog.find_model(catalog.preferred) is None:
            err.print(f"[#D9AE62]Modèle configuré « {catalog.preferred} » indisponible : {entry.full_id} utilisé.[/]")

        from phanos.ui.widgets.claude_tools import tool_call_widget as _tcw

        _tcw.BASE_DIR = client.project_dir
        sid = session_id or ""
        if not sid and continue_last:
            existing = await client.list_sessions()
            sid = str(existing[0].get("id") or "") if existing else ""
        if not sid:
            sid = str((await client.create_session())["id"])

        if not as_json:
            err.print(
                f"[bold #FFC247]Phanos[/] [dim]│[/] [#F4ECE1]{entry.full_id}[/] "
                f"[dim]│[/] [bold #7EC699]{'gratuit' if entry.is_promo_free else entry.provider_name}[/]"
            )

        failed = False
        refused = False
        error_text = ""
        printed_tools: set[str] = set()
        text_parts: dict[str, str] = {}
        part_types: dict[str, str] = {}
        part_message: dict[str, str] = {}
        message_order: list[str] = []
        user_msg_ids: set[str] = set()

        async def _send_after_connect() -> None:
            await asyncio.sleep(0.15)
            await client.send_prompt_async(
                session_id=sid,
                text=prompt,
                provider_id=entry.effective_backend_provider_id,
                model_id=entry.model_id,
                agent=agent,
            )

        send_task = asyncio.create_task(_send_after_connect())

        def note_text(pid: str, msg_id: str) -> None:
            part_message[pid] = msg_id
            if msg_id and msg_id not in message_order:
                message_order.append(msg_id)

        async for event in client.stream_events():
            payload = event.get("payload") or {}
            etype = str(payload.get("type") or "")
            props = payload.get("properties") or {}
            event_sid = (
                props.get("sessionID")
                or (props.get("info") or {}).get("sessionID")
                or (props.get("part") or {}).get("sessionID")
            )
            if output_format == "stream-json" and event_sid == sid:
                emit_json(payload)

            if etype == "message.updated":
                info = props.get("info") or {}
                if info.get("sessionID") == sid and info.get("role") == "user":
                    user_msg_ids.add(str(info.get("id") or ""))
                elif info.get("sessionID") == sid and info.get("error"):
                    e = info["error"]
                    if isinstance(e, dict):
                        e = (e.get("data") or {}).get("message") or e.get("message") or e
                    error_text = str(e)
                    err.print(f"[bold #E06C75]✗ {error_text}[/]", markup=True, highlight=False)
                    failed = True
                    break

            elif etype == "session.notice":
                if props.get("sessionID") == sid:
                    err.print(f"[#E5C07B]{props.get('message', '')}[/]", markup=True, highlight=False)
                    if props.get("blocked"):
                        failed = True
                        error_text = str(props.get("message") or "")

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
                    if status in ("completed", "error") and call_id not in printed_tools and not as_json:
                        printed_tools.add(call_id)
                        label, arg = format_tool_header(str(part.get("tool") or ""), state.get("input"))
                        color = "#7EC699" if status == "completed" else "#E06C75"
                        t = Text()
                        t.append(f"{BULLET_CHAR} ", style=f"bold {color}")
                        t.append(f"{label}({arg})\n", style="bold #F4ECE1")
                        summary = summarize_tool_output(str(part.get("tool") or ""), status, state)
                        t.append(f"{TREE_CONNECTOR}{summary}", style="#9E9484")
                        err.print(t)
                elif ptype == "text":
                    note_text(pid, msg_id)
                    if part.get("text"):
                        text_parts[pid] = str(part["text"])

            elif etype == "message.part.delta":
                if props.get("sessionID") != sid or props.get("messageID") in user_msg_ids:
                    continue
                pid = str(props.get("partID") or "")
                if part_types.get(pid, "text") == "text" and props.get("field") == "text":
                    note_text(pid, str(props.get("messageID") or ""))
                    text_parts[pid] = text_parts.get(pid, "") + str(props.get("delta") or "")

            elif etype == "permission.asked":
                if props.get("sessionID") != sid:
                    continue
                req_id = str(props.get("id") or "")
                what = f"{props.get('permission', '?')} : {', '.join(map(str, props.get('patterns') or []))}"
                if auto_approve:
                    reply = "always"
                elif sys.stdin.isatty():
                    answer = await asyncio.to_thread(
                        err.input, f"\nAutoriser {what} ? [o]ui / [t]oujours / [N]on : ", markup=False
                    )
                    a = answer.strip().lower()
                    reply = "always" if a.startswith("t") else "once" if a.startswith(("o", "y")) else "reject"
                else:
                    reply = "deny"
                    err.print(f"[#E5C07B]Refusé ({what}) : relancez avec --yes pour autoriser les actions.[/]")
                if reply in ("reject", "deny"):
                    refused = True
                await client.reply_permission(req_id, reply)

            elif etype == "session.status":
                if props.get("sessionID") == sid:
                    st = (props.get("status") or {}).get("type")
                    if st == "idle" and send_task.done():
                        break

        await send_task
        # Résultat : le texte du dernier message de l'assistant (comme `claude -p`).
        result = ""
        for msg_id in reversed(message_order):
            chunk = "\n".join(
                text_parts[p].strip() for p, m in part_message.items() if m == msg_id and text_parts.get(p, "").strip()
            )
            if chunk:
                result = chunk
                break
        code = 1 if failed or refused else 0
        if as_json:
            info = client.session_info(sid)
            usage = info.get("usage") or {}
            emit_json(
                {
                    "type": "result",
                    "is_error": bool(failed),
                    "result": result if not failed else (result or error_text),
                    "session_id": sid,
                    "model": entry.full_id,
                    "agent": info.get("agent"),
                    "num_turns": info.get("turns"),
                    "permission_denied": refused,
                    "usage": {
                        "input_tokens": int(usage.get("input") or 0),
                        "output_tokens": int(usage.get("output") or 0),
                    },
                    "total_cost": round(float(usage.get("cost") or 0.0), 6),
                }
            )
        elif result:
            if out.is_terminal:
                from rich.markdown import Markdown

                out.print(Markdown(result))
            else:
                out.print(result, markup=False, highlight=False, soft_wrap=True)
        return code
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
        turns = len(engine._user_positions(s))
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
        try:
            Path(output).write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"Écriture impossible : {output} ({exc.strerror or exc})", file=sys.stderr)
            return 1
        print(f"Exporté : {output}", file=sys.stderr)
    else:
        print(text)
    return 0


def _read_ready_stdin(wait: float = 0.2) -> str:
    """Lit l'entrée standard si des données arrivent ; ne bloque pas sur un flux ouvert mais muet (CI)."""
    import select

    try:
        ready, _, _ = select.select([sys.stdin], [], [], wait)
    except (OSError, ValueError):
        return ""
    return sys.stdin.read().strip() if ready else ""


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    # `phanos -p --output-format json "question"` : -p sans valeur, la question arrive en positionnel.
    if args.prompt == "-" and args.project_dir != "." and not os.path.isdir(args.project_dir):
        args.prompt, args.project_dir = args.project_dir, "."
    project_dir = os.path.abspath(args.project_dir)
    if not os.path.isdir(project_dir):
        parser.error(f"dossier de projet introuvable : {args.project_dir}")
    if args.yes and args.prompt is None:
        parser.error("--yes ne s'utilise qu'avec -p (l'interface demande toujours votre accord)")
    if args.prompt is None and (args.output_format != "text" or args.max_turns is not None or args.agent or args.prove):
        parser.error("--output-format, --agent, --max-turns et --prove ne s'utilisent qu'avec -p")
    if args.max_turns is not None and args.max_turns < 1:
        parser.error("--max-turns doit être au moins 1")
    if args.session and PhanosEngine(project_dir=project_dir).store.load(args.session) is None:
        print(f"Session introuvable : {args.session} (voir phanos --sessions)", file=sys.stderr)
        raise SystemExit(1)

    if args.sessions:
        raise SystemExit(_sessions_cli(project_dir))
    if args.export:
        raise SystemExit(_export_cli(project_dir, args.export, args.format, args.output))

    if args.models:
        raise SystemExit(asyncio.run(_list_models_cli(project_dir)))

    if args.prompt == "-":
        args.prompt = "" if sys.stdin.isatty() else sys.stdin.read().strip()
        if not args.prompt:
            parser.error("option -p/--prompt : aucune invite fournie (argument ou entrée standard)")
    elif args.prompt and not sys.stdin.isatty():
        # `cat erreur.log | phanos -p "explique"` : l'entrée standard accompagne l'invite.
        piped = _read_ready_stdin()
        if piped:
            args.prompt = f"{args.prompt}\n\n{piped}"
    if args.prompt:

        def run_agent() -> int:
            return asyncio.run(
                _run_single_prompt_cli(
                    project_dir=project_dir,
                    prompt=args.prompt,
                    model_str=args.model,
                    auto_approve=args.yes,
                    session_id=args.session,
                    continue_last=args.continue_last,
                    output_format=args.output_format,
                    agent=args.agent,
                    max_turns=args.max_turns,
                )
            )

        raise SystemExit(_run_proven(args, project_dir, run_agent) if args.prove else run_agent())

    from phanos.ui.app import PhanosApp

    app = PhanosApp(
        project_dir=project_dir,
        initial_model=args.model,
        session_id=args.session,
        continue_last=args.continue_last,
    )
    app.run()


if __name__ == "__main__":
    main()
