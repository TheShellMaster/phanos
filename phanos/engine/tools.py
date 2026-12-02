"""Registre d'outils de l'agent Phanos.

Chaque outil expose un schéma JSON (format « function calling » OpenAI), une clé de
permission et une coroutine `run(args, ctx)`. Les noms et paramètres (`filePath`,
`oldString`, `newString`, `replaceAll`, …) suivent les conventions des agents de code
existants pour que les modèles les utilisent sans friction.
"""

from __future__ import annotations

import asyncio
import codecs
import difflib
import fnmatch
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

MAX_OUTPUT_CHARS = 30_000
READ_DEFAULT_LIMIT = 2000
STREAM_READ_BYTES = 8 * 1024 * 1024  # au-delà, `read` lit le fichier en flux
MAX_LINE_CHARS = 2000
IGNORED_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "target",
    ".idea",
    ".cache",
}


class ToolError(Exception):
    """Erreur renvoyée au modèle (il peut corriger et réessayer)."""


class PermissionDenied(ToolError):
    pass


@dataclass
class ToolResult:
    output: str
    title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolContext:
    project_dir: str
    session_id: str
    call_id: str
    agent: str
    abort: asyncio.Event
    ask: Callable[[str, list[str], dict[str, Any]], Awaitable[None]]
    update: Callable[[dict[str, Any]], None]
    read_files: set[str]
    todos: list[dict[str, Any]]
    run_subagent: Callable[[str, str, str], Awaitable[str]] | None = None
    # Diagnostics du serveur de langage après une écriture (texte vide : rien à signaler).
    diagnose: Callable[[Path], Awaitable[str]] | None = None

    def resolve(self, path: str) -> Path:
        p = Path(os.path.expanduser(path or "."))
        if not p.is_absolute():
            p = Path(self.project_dir) / p
        return p.resolve()

    async def guard_external(self, path: Path) -> None:
        """Demande l'autorisation avant de lire hors du dossier du projet."""
        base = Path(self.project_dir).resolve()
        if path == base or base in path.parents:
            return
        folder = path if path.is_dir() else path.parent
        await self.ask("external_directory", [f"{folder}/*"], {"filePath": str(path)})


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    run: Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]

    def schema(self) -> dict[str, Any]:
        # Sans `required` ni `additionalProperties: false` côté fournisseur : certains (Groq) valident
        # le schéma et rejettent toute la réponse pour un argument mal nommé (`path` au lieu de
        # `filePath`). L'outil normalise les alias et signale lui-même ce qui manque.
        params = {k: v for k, v in self.parameters.items() if k not in ("required", "additionalProperties")}
        required = self.parameters.get("required") or []
        desc = self.description + (f" Paramètres requis : {', '.join(required)}." if required else "")
        return {"type": "function", "function": {"name": self.name, "description": desc, "parameters": params}}

    def normalize(self, args: dict[str, Any]) -> dict[str, Any]:
        """Arguments sous leur nom canonique (alias courants des modèles), puis contrôle des requis."""
        props = self.parameters.get("properties") or {}
        out = dict(args)
        for prop in props:
            if prop in out:
                continue
            snake = re.sub(r"(?<!^)([A-Z])", r"_\1", prop).lower()
            for alias in (snake, *_ARG_ALIASES.get(prop, ())):
                if alias in out and alias not in props:
                    out[prop] = out.pop(alias)
                    break
        # Absent seulement : une chaîne vide est valide (`oldString` vide crée un fichier).
        # `description` (libellé affiché) n'est jamais bloquant.
        required = [r for r in self.parameters.get("required") or [] if r != "description"]
        missing = [r for r in required if out.get(r) is None]
        if missing:
            raise ToolError(f"Paramètre(s) requis manquant(s) pour {self.name} : {', '.join(missing)}.")
        return out


_ARG_ALIASES = {
    "filePath": ("path", "file", "filename", "file_name"),
    "oldString": ("old", "old_text", "search"),
    "newString": ("new", "new_text", "replace"),
    "offset": ("line_start", "start_line"),
}


# Noms inventés par certains modèles (gpt-oss surtout) dont l'équivalent est sans ambiguïté.
_TOOL_ALIASES = {
    "ls": "list",
    "list_files": "list",
    "list_dir": "list",
    "list_directory": "list",
    "print_tree": "list",
    "cat": "read",
    "read_file": "read",
    "open_file": "read",
    "write_file": "write",
    "create_file": "write",
    "edit_file": "edit",
    "search": "grep",
    "search_files": "grep",
    "shell": "bash",
    "exec": "bash",
    "run_command": "bash",
}
_TOOL_NAMESPACES = ("functions", "function", "tools", "tool", "repo_browser", "container")


def resolve_tool_name(name: str, available: Collection[str]) -> str | None:
    """Outil disponible désigné par un nom inventé, ou None au moindre doute.

    Seuls les outils de `available` (ceux de l'agent) peuvent sortir d'ici, et l'appel suit ensuite
    le même chemin qu'un appel normal : mêmes permissions, mêmes hooks."""
    if name in available:
        return name
    short = name.split("<|", 1)[0].strip()  # jetons de canal collés au nom
    prefix, dot, rest = short.rpartition(".")
    if dot:
        if prefix not in _TOOL_NAMESPACES:
            return None
        short = rest
    short = short if short in available else _TOOL_ALIASES.get(short.lower(), short.lower())
    return short if short in available else None


def adapt_arguments(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Arguments au format d'un autre agent : `cmd` (texte ou liste) pour `bash`."""
    if name != "bash" or args.get("command") or not args.get("cmd"):
        return args
    out = dict(args)
    cmd = out.pop("cmd")
    if isinstance(cmd, list):
        words = [str(w) for w in cmd]
        # `["bash", "-lc", "…"]` : la permission doit porter sur la commande réelle.
        wrapped = len(words) == 3 and words[0] in ("bash", "sh") and words[1] in ("-c", "-lc")
        cmd = words[2] if wrapped else shlex.join(words)
    out["command"] = str(cmd)
    out.setdefault("description", out["command"][:80])
    return out


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def _json_arg(value: Any) -> Any:
    """Certains modèles envoient une liste sous forme de texte JSON : on la décode."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _bool(value: Any) -> bool:
    """Booléen tolérant : certains modèles envoient "false" en texte, qui serait vrai pour bool()."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "oui")
    return bool(value)


def _lines(n: int) -> str:
    return f"{n} ligne" if n <= 1 else f"{n} lignes"


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n\n… [{len(text) - limit} caractères tronqués] …\n\n{tail}"


def _unified_diff(path: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )


def _rel(ctx: ToolContext, p: Path) -> str:
    try:
        return str(p.relative_to(ctx.project_dir))
    except ValueError:
        return str(p)


# ---------------------------------------------------------------------------- bash


def _int_arg(args: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    """Entier borné ; une valeur non numérique donne une erreur lisible par le modèle."""
    raw = args.get(key)
    if raw in (None, "", 0):
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        raise ToolError(f"`{key}` doit être un nombre entier (reçu : {raw!r}).") from None
    return min(max(value, lo), hi)


async def _bash(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    command = str(args.get("command") or "").strip()
    if not command:
        raise ToolError("Le paramètre `command` est requis.")
    timeout_ms = _int_arg(args, "timeout", 120_000, 1_000, 600_000)
    await ctx.ask("bash", [command], {"command": command, "description": args.get("description", "")})

    # Sortie dans un fichier temporaire plutôt qu'un tube : un processus lancé en
    # arrière-plan (`serveur &`) garderait le tube ouvert et bloquerait l'outil.
    sink = tempfile.TemporaryFile()
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=ctx.project_dir,
        stdout=sink,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
        start_new_session=True,
        env={**os.environ, "PHANOS": "1", "GIT_PAGER": "cat", "PAGER": "cat"},
    )
    # Mémoire bornée : on garde le début et la fin, le milieu est seulement compté
    # (une commande bavarde comme `yes` ne doit pas saturer la RAM).
    half = MAX_OUTPUT_CHARS // 2
    head, tail, dropped = "", "", 0
    pos = 0
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def collected() -> str:
        if not dropped:
            return head + tail
        return f"{head}\n\n… [{dropped} caractères tronqués] …\n\n{tail}"

    def drain() -> None:
        nonlocal pos, head, tail, dropped
        # pread ne déplace pas la position du fichier, partagée avec la commande :
        # un seek ici ferait écrire la commande au mauvais endroit (sortie perdue).
        data = os.pread(sink.fileno(), 4_000_000, pos)
        while data:
            pos += len(data)
            text = decoder.decode(data)
            if len(head) < half:
                take = half - len(head)
                head, text = head + text[:take], text[take:]
            tail += text
            if len(tail) > half:
                dropped += len(tail) - half
                tail = tail[-half:]
            data = os.pread(sink.fileno(), 4_000_000, pos)
        ctx.update({"output": _truncate(collected(), 8000)})

    async def pump() -> None:
        while proc.returncode is None:
            drain()
            await asyncio.sleep(0.1)

    def kill_group() -> None:
        try:
            os.killpg(proc.pid, 9)
        except (ProcessLookupError, PermissionError):
            pass

    pump_task = asyncio.create_task(pump())
    wait_task = asyncio.create_task(proc.wait())
    abort_task = asyncio.create_task(ctx.abort.wait())
    try:
        done, _ = await asyncio.wait(
            {wait_task, abort_task}, timeout=timeout_ms / 1000, return_when=asyncio.FIRST_COMPLETED
        )
    except asyncio.CancelledError:
        # Tâche annulée (fermeture de Phanos, interruption forcée) : pas de processus orphelin.
        for task in (pump_task, wait_task, abort_task):
            task.cancel()
        kill_group()
        sink.close()
        raise
    pump_task.cancel()
    note = ""
    if wait_task not in done:
        note = "\n[commande interrompue]" if abort_task in done else f"\n[délai dépassé après {timeout_ms} ms]"
        kill_group()
    abort_task.cancel()
    code = await proc.wait()
    drain()
    sink.close()
    out = collected().rstrip() + note
    if code not in (0, None) and not note:
        out += f"\n[code de sortie {code}]"
    return ToolResult(
        out or "(aucune sortie)",
        title=str(args.get("description") or command)[:80],
        metadata={"output": _truncate(out, 8000), "exit": code},
    )


# ---------------------------------------------------------------------------- read
async def _read(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = ctx.resolve(str(args.get("filePath") or ""))
    await ctx.guard_external(path)
    if not path.exists():
        siblings = [p.name for p in path.parent.iterdir()] if path.parent.is_dir() else []
        close = difflib.get_close_matches(path.name, siblings, n=3)
        hint = f" Vouliez-vous dire : {', '.join(close)} ?" if close else ""
        raise ToolError(f"Fichier introuvable : {path}.{hint}")
    if path.is_dir():
        raise ToolError(f"{path} est un dossier. Utilisez l'outil `list`.")
    offset = _int_arg(args, "offset", 1, 1, 10**9)
    limit = _int_arg(args, "limit", READ_DEFAULT_LIMIT, 1, 10**9)
    size = path.stat().st_size
    with path.open("rb") as fh:
        start = fh.read(8000)
    if b"\x00" in start:
        raise ToolError(f"{path} semble binaire ({size} octets) : lecture refusée.")
    if size > STREAM_READ_BYTES:
        # Gros fichier (journal de plusieurs Go) : lecture en flux, seule la fenêtre reste en mémoire.
        window, total = [], 0
        with path.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
            for total, line in enumerate(fh, start=1):  # noqa: B007
                if offset <= total < offset + limit:
                    window.append(line.rstrip("\n"))
        lines_count = total
    else:
        lines = _decode(path.read_bytes())[0].splitlines()
        window = lines[offset - 1 : offset - 1 + limit]
        lines_count = len(lines)
    body = "\n".join(
        f"{i:>6}\t{ln if len(ln) <= MAX_LINE_CHARS else ln[:MAX_LINE_CHARS] + f'… [ligne tronquée : {len(ln) - MAX_LINE_CHARS} caractères de plus]'}"
        for i, ln in enumerate(window, start=offset)
    )
    end = offset - 1 + len(window)
    if end < lines_count:
        body += f"\n\n[Fichier tronqué : {lines_count} lignes au total. Poursuivre avec offset={end + 1}]"
    if not body and lines_count:
        body = f"(aucune ligne à partir de la ligne {offset} : le fichier compte {_lines(lines_count)})"
    ctx.read_files.add(str(path))
    _SEEN_MTIME[str(path)] = path.stat().st_mtime_ns
    return ToolResult(
        body or "(fichier vide)", title=_rel(ctx, path), metadata={"lines": len(window), "total": lines_count}
    )


# ---------------------------------------------------------------------------- write
# Date de modification vue au dernier `read` / `write` : `write` refuse d'écraser un
# fichier changé entre-temps (l'utilisateur a pu l'éditer pendant la session).
_SEEN_MTIME: dict[str, int] = {}

# Un verrou par fichier : lecture, demande d'accord et écriture forment un tout. Sans lui, deux
# modifications lancées en parallèle sur le même fichier partaient du même contenu et la
# seconde écrasait la première.
_PATH_LOCKS: dict[str, asyncio.Lock] = {}


def _path_lock(path: Path) -> asyncio.Lock:
    return _PATH_LOCKS.setdefault(str(path), asyncio.Lock())


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _unchanged_since(path: Path, before: int | None) -> None:
    """Refuse d'écrire si le fichier a changé pendant la demande d'accord."""
    if _mtime(path) != before:
        raise ToolError(f"{path} a été modifié pendant la demande d'accord. Relisez-le avec `read` puis recommencez.")


async def _write(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = ctx.resolve(str(args.get("filePath") or ""))
    await ctx.guard_external(path)
    async with _path_lock(path):
        result = await _write_locked(path, args, ctx)
    return await _with_diagnostics(result, path, ctx)


async def _with_diagnostics(result: ToolResult, path: Path, ctx: ToolContext) -> ToolResult:
    if ctx.diagnose is None or not path.is_file():
        return result
    try:
        report = await ctx.diagnose(path)
    except Exception:  # noqa: BLE001 - un serveur de langage défaillant ne doit pas faire échouer l'écriture
        return result
    if report:
        result.output = f"{result.output}\n\n{report}"
        result.metadata = {**(result.metadata or {}), "diagnostics": report}
    return result


async def _write_locked(path: Path, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    content = str(args.get("content") if args.get("content") is not None else "")
    if path.is_dir():
        raise ToolError(f"{path} est un dossier : indiquez un chemin de fichier.")
    existed = path.exists()
    if existed and str(path) not in ctx.read_files:
        raise ToolError(f"Lisez d'abord {path} avec `read` avant de l'écraser.")
    seen = _SEEN_MTIME.get(str(path))
    if existed and seen is not None and path.stat().st_mtime_ns != seen:
        raise ToolError(
            f"{path} a été modifié depuis votre dernière lecture (par l'utilisateur ou un autre outil). "
            "Relisez-le avec `read` pour ne pas écraser ces changements."
        )
    before, eol = _load_text(path) if existed else ("", "\n")
    stamp = _mtime(path)
    diff = _unified_diff(_rel(ctx, path), before, content)
    await ctx.ask("edit", [_rel(ctx, path)], {"filePath": str(path), "diff": diff})
    _unchanged_since(path, stamp)
    path.parent.mkdir(parents=True, exist_ok=True)
    _save_text(path, content, eol)
    ctx.read_files.add(str(path))
    _SEEN_MTIME[str(path)] = path.stat().st_mtime_ns
    verb = "Fichier remplacé" if existed else "Fichier créé"
    return ToolResult(
        f"{verb} : {path} ({_lines(len(content.splitlines()))})",
        title=_rel(ctx, path),
        metadata={"diff": diff, "created": not existed},
    )


# ---------------------------------------------------------------------------- edit
def _find_exact(content: str, old: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    while (idx := content.find(old, start)) != -1:
        spans.append((idx, idx + len(old)))
        start = idx + max(len(old), 1)
    return spans


def _line_spans(content: str) -> list[tuple[int, int, str]]:
    spans, pos = [], 0
    for line in content.splitlines(keepends=True):
        spans.append((pos, pos + len(line), line.rstrip("\r\n")))
        pos += len(line)
    return spans


def _find_by_lines(content: str, old: str, norm: Callable[[str], str]) -> list[tuple[int, int]]:
    """Correspondance ligne à ligne après normalisation (espaces de fin, indentation…)."""
    target = [norm(ln) for ln in old.strip("\n").splitlines()]
    if not target or not any(target):
        return []
    lines = _line_spans(content)
    out = []
    for i in range(len(lines) - len(target) + 1):
        if all(norm(lines[i + k][2]) == target[k] for k in range(len(target))):
            last = lines[i + len(target) - 1]
            end = last[0] + len(last[2])
            out.append((lines[i][0], end))
    return out


def _reindent(new: str, old: str, matched: str) -> str:
    """Applique à `new` le décalage d'indentation constaté entre `old` et le texte trouvé."""

    def indent(s: str) -> str:
        for ln in s.splitlines():
            if ln.strip():
                return ln[: len(ln) - len(ln.lstrip())]
        return ""

    src, dst = indent(old), indent(matched)
    if src == dst:
        return new
    out = []
    for ln in new.splitlines():
        out.append(dst + ln[len(src) :] if ln.startswith(src) else ln)
    return "\n".join(out)


REPLACERS: list[tuple[str, Callable[[str], str]]] = [
    ("fin de ligne", lambda s: s.rstrip()),
    ("indentation", lambda s: s.strip()),
    ("espaces", lambda s: re.sub(r"\s+", " ", s).strip()),
]


def _closest_hint(content: str, old: str) -> str:
    """Passage du fichier le plus proche de `oldString`, avec les différences : le modèle voit
    ce qu'il a mal recopié au lieu de réessayer à l'aveugle."""
    import difflib

    lines, target = content.splitlines(), old.splitlines() or [old]
    n = len(target)
    if not lines or n > 200 or len(lines) > 20_000:  # coût borné sur les très gros fichiers
        return " Relisez le fichier et copiez le texte exact."
    best, best_i = 0.0, 0
    joined = "\n".join(target)
    for i in range(max(1, len(lines) - n + 1)):
        ratio = difflib.SequenceMatcher(None, "\n".join(lines[i : i + n]), joined, autojunk=False).quick_ratio()
        if ratio > best:
            best, best_i = ratio, i
    window = lines[best_i : best_i + n]
    exact = difflib.SequenceMatcher(None, "\n".join(window), joined, autojunk=False).ratio()
    if exact < 0.5:
        return " Aucun passage proche : relisez le fichier et copiez le texte exact."
    diff = difflib.unified_diff(window, target, "fichier", "oldString", lineterm="", n=0)
    shown = "\n".join(list(diff)[2:][:30])
    return (
        f" Passage le plus proche (lignes {best_i + 1}-{best_i + len(window)}, {exact:.0%} identique) ; "
        f"différences (- fichier, + votre oldString) :\n{shown}\nCopiez le texte exact du fichier."
    )


def _apply_edit(content: str, old: str, new: str, replace_all: bool) -> tuple[str, int, str]:
    """Applique un remplacement (exact, puis tolérant). Renvoie (contenu, nb de remplacements, stratégie)."""
    if old == new:
        raise ToolError("`oldString` et `newString` sont identiques : aucune modification.")
    spans = _find_exact(content, old)
    strategy = "exacte"
    replacement = new
    if not spans:
        for label, norm in REPLACERS:
            spans = _find_by_lines(content, old, norm)
            if spans:
                strategy = label
                replacement = _reindent(new, old, content[spans[0][0] : spans[0][1]])
                break
    if not spans:
        # Seulement pour un `newString` assez distinctif : « x » figure dans presque tout fichier.
        if len(new.strip()) >= 12 and new in content:
            raise ToolError(
                "`oldString` introuvable, mais `newString` est déjà présent : la modification semble déjà appliquée."
            )
        raise ToolError("`oldString` introuvable dans le fichier." + _closest_hint(content, old))
    if len(spans) > 1 and not replace_all:
        raise ToolError(
            f"`oldString` apparaît {len(spans)} fois. Ajoutez du contexte pour le rendre unique "
            "ou passez `replaceAll: true`."
        )
    updated = content
    for start, end in reversed(spans if replace_all else spans[:1]):
        updated = updated[:start] + replacement + updated[end:]
    return updated, (len(spans) if replace_all else 1), strategy


def _decode(raw: bytes) -> tuple[str, str]:
    """UTF-8 d'abord ; sinon Windows-1252/Latin-1 (vieux fichiers) pour ne pas abîmer les accents."""
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8"


def _load_text(path: Path) -> tuple[str, str]:
    """Contenu normalisé en `\n` et format d'origine (fin de ligne + encodage), rendu tel quel à l'écriture."""
    raw, enc = _decode(path.read_bytes())
    eol = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), eol if enc == "utf-8" else f"{eol}\0{enc}"


def _save_text(path: Path, text: str, eol: str = "\n") -> None:
    eol, _, enc = eol.partition("\0")
    text = text.replace("\r\n", "\n")
    out = text.replace("\n", eol) if eol != "\n" else text
    try:
        data = out.encode(enc or "utf-8")
    except UnicodeEncodeError:
        data = out.encode("utf-8")  # caractère absent de l'ancien encodage : on passe en UTF-8
    path.write_bytes(data)


async def _multiedit(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = ctx.resolve(str(args.get("filePath") or ""))
    await ctx.guard_external(path)
    async with _path_lock(path):
        result = await _multiedit_locked(path, args, ctx)
    return await _with_diagnostics(result, path, ctx)


async def _multiedit_locked(path: Path, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    edits = _json_arg(args.get("edits")) or []
    if not isinstance(edits, list) or not edits:
        raise ToolError("`edits` doit être une liste non vide de {oldString, newString, replaceAll?}.")
    if not path.is_file():
        raise ToolError(f"Fichier introuvable : {path}")
    if str(path) not in ctx.read_files:
        raise ToolError(f"Lisez d'abord {path} avec `read` avant de le modifier.")
    stamp = _mtime(path)
    content, eol = _load_text(path)
    updated, total = content, 0
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise ToolError(f"Modification {i}/{len(edits)} : objet {{oldString, newString}} attendu.")
        try:
            updated, n, _ = _apply_edit(
                updated, str(e.get("oldString") or ""), str(e.get("newString") or ""), _bool(e.get("replaceAll"))
            )
        except ToolError as exc:
            raise ToolError(f"Modification {i}/{len(edits)} : {exc} Aucune modification n'a été écrite.") from exc
        total += n
    diff = _unified_diff(_rel(ctx, path), content, updated)
    await ctx.ask("edit", [_rel(ctx, path)], {"filePath": str(path), "diff": diff})
    _unchanged_since(path, stamp)
    _save_text(path, updated, eol)
    _SEEN_MTIME[str(path)] = path.stat().st_mtime_ns
    return ToolResult(
        f"{path} modifié : {len(edits)} modification(s), {total} remplacement(s).",
        title=_rel(ctx, path),
        metadata={"diff": diff, "replacements": total},
    )


async def _edit(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    path = ctx.resolve(str(args.get("filePath") or ""))
    await ctx.guard_external(path)
    old = str(args.get("oldString") if args.get("oldString") is not None else "")
    new = str(args.get("newString") if args.get("newString") is not None else "")
    replace_all = _bool(args.get("replaceAll"))
    if old == new:
        raise ToolError("`oldString` et `newString` sont identiques : aucune modification.")

    if old == "":  # création via edit
        if path.exists() and path.read_text(encoding="utf-8", errors="replace").strip():
            raise ToolError("`oldString` vide n'est autorisé que pour créer un fichier inexistant ou vide.")
        ctx.read_files.add(str(path))
        return await _write({"filePath": str(path), "content": new}, ctx)

    async with _path_lock(path):
        result = await _edit_locked(path, old, new, replace_all, ctx)
    return await _with_diagnostics(result, path, ctx)


async def _edit_locked(path: Path, old: str, new: str, replace_all: bool, ctx: ToolContext) -> ToolResult:
    if not path.is_file():
        raise ToolError(f"Fichier introuvable : {path}")
    if str(path) not in ctx.read_files:
        raise ToolError(f"Lisez d'abord {path} avec `read` avant de le modifier.")
    stamp = _mtime(path)
    content, eol = _load_text(path)
    updated, n, strategy = _apply_edit(content, old.replace("\r\n", "\n"), new, replace_all)
    diff = _unified_diff(_rel(ctx, path), content, updated)
    await ctx.ask("edit", [_rel(ctx, path)], {"filePath": str(path), "diff": diff})
    _unchanged_since(path, stamp)
    _save_text(path, updated, eol)
    _SEEN_MTIME[str(path)] = path.stat().st_mtime_ns
    note = "" if strategy == "exacte" else f" (correspondance tolérante : {strategy})"
    return ToolResult(
        f"{path} modifié : {n} remplacement(s){note}.",
        title=_rel(ctx, path),
        metadata={"diff": diff, "replacements": n, "strategy": strategy},
    )


# ---------------------------------------------------------------------------- recherche
def _git_files(root: Path) -> list[Path] | None:
    """Fichiers suivis ou non suivis mais non ignorés (`.gitignore` respecté), ou None hors dépôt."""
    if not shutil.which("git"):
        return None
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = []
    for raw in r.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", "surrogateescape")
        parts = rel.split("/")
        if any(d in IGNORED_DIRS or d.startswith(".") for d in parts[:-1]):
            continue
        path = root / rel
        if path.is_file():  # supprimé mais encore dans l'index : ignoré
            out.append(path)
    return out


def _walk(root: Path):
    files = _git_files(root)
    if files is not None:
        yield from files
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")]
        for name in filenames:
            yield Path(dirpath) / name


def _require_dir(root: Path) -> None:
    if not root.exists():
        raise ToolError(f"Dossier introuvable : {root}")
    if not root.is_dir():
        raise ToolError(f"{root} est un fichier, pas un dossier. Utilisez l'outil `read`.")


def _glob_match(path: str, pattern: str) -> bool:
    """Glob façon shell : `*` et `?` ne traversent pas `/`, `**` couvre plusieurs dossiers."""
    rx = _GLOB_CACHE.get(pattern)
    if rx is None:
        out, i = "", 0
        brace_open: list[bool] = []
        while i < len(pattern):
            c = pattern[i]
            if pattern.startswith("**", i):
                out, i = out + ".*", i + 2
                continue
            if c == "*":
                out += "[^/]*"
            elif c == "?":
                out += "[^/]"
            elif c == "{" and "}" in pattern[i:]:
                out += "(?:"
                brace_open.append(True)
            elif c == "," and brace_open:
                out += "|"
            elif c == "}" and brace_open:
                out += ")"
                brace_open.pop()
            elif c == "[":
                j = pattern.find("]", i + 1)
                if j == -1:
                    out += re.escape(c)
                else:
                    body = pattern[i + 1 : j].replace("\\", "\\\\")
                    out += "[^" + body[1:] + "]" if body.startswith("!") else "[" + body + "]"
                    i = j
            else:
                out += re.escape(c)
            i += 1
        rx = _GLOB_CACHE[pattern] = re.compile(out + r"\Z", re.S)
    return rx.match(path) is not None


_GLOB_CACHE: dict[str, re.Pattern[str]] = {}


async def _glob(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    pattern = str(args.get("pattern") or "")
    root = ctx.resolve(str(args.get("path") or "."))
    await ctx.guard_external(root)
    _require_dir(root)
    if not pattern:
        raise ToolError("Le paramètre `pattern` est requis.")
    # Motif absolu ou en « ./ » : le rendre relatif au dossier de recherche.
    if pattern.startswith(str(root) + os.sep):
        pattern = pattern[len(str(root)) + 1 :]
    while pattern.startswith("./"):
        pattern = pattern[2:]

    def run() -> list[Path]:
        pat = pattern if "/" in pattern or pattern.startswith("**") else f"**/{pattern}"
        # `**/` couvre aussi zéro dossier : `**/*.py` doit trouver `calc.py` à la racine.
        pats, todo = {pat}, [pat]
        while todo:
            cur = todo.pop()
            i = cur.find("**/")
            while i != -1:
                variant = cur[:i] + cur[i + 3 :]
                if variant not in pats:
                    pats.add(variant)
                    todo.append(variant)
                i = cur.find("**/", i + 1)
        hits = []
        for p in _walk(root):
            rel = str(p.relative_to(root))
            if any(_glob_match(rel, q) for q in pats) or ("/" not in pattern and _glob_match(p.name, pattern)):
                hits.append(p)
        hits.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        return hits

    hits = await asyncio.to_thread(run)
    shown = hits[:100]
    out = "\n".join(_rel(ctx, p) for p in shown) or "Aucun fichier trouvé."
    if len(hits) > 100:
        out += f"\n\n[{len(hits) - 100} résultats supplémentaires : affinez le motif]"
    return ToolResult(out, title=pattern, metadata={"count": len(hits)})


async def _grep(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    pattern = str(args.get("pattern") or "")
    root = ctx.resolve(str(args.get("path") or "."))
    await ctx.guard_external(root)
    if not root.is_file():
        _require_dir(root)
    include = str(args.get("include") or "")
    if not pattern:
        raise ToolError("Le paramètre `pattern` est requis.")
    rg = shutil.which("rg")
    if rg:
        cmd = [rg, "-n", "--no-heading", "--color=never", "-M", "400", "--max-count", "50"]
        if include:
            cmd += ["--glob", include]
        cmd += ["-e", pattern, str(root)]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode == 2:
            err = stderr.decode("utf-8", "replace").strip()
            if "regex parse error" in err:
                err = "Expression régulière invalide (échappez les caractères spéciaux comme ( [ { avec \\) :\n" + err
            raise ToolError(err or "Erreur ripgrep")
        lines = stdout.decode("utf-8", "replace").splitlines()
    else:
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            raise ToolError(f"Expression régulière invalide : {exc}") from exc

        def run() -> list[str]:
            res = []
            for p in [root] if root.is_file() else _walk(root):
                if include and not _glob_match(p.name, include):
                    continue
                try:
                    raw = p.read_bytes()
                    if b"\0" in raw[:8192]:
                        continue  # binaire
                    for i, ln in enumerate(_decode(raw)[0].splitlines(), 1):
                        if rx.search(ln):
                            res.append(f"{p}:{i}:{ln[:400]}")
                except (UnicodeDecodeError, OSError):
                    continue
                if len(res) > 400:
                    break
            return res

        lines = await asyncio.to_thread(run)
    # Chemins relatifs au projet : plus courts à lire (et moins de jetons).
    prefix = str(Path(ctx.project_dir).resolve()) + os.sep
    lines = [ln[len(prefix) :] if ln.startswith(prefix) else ln for ln in lines]
    total = len(lines)
    out = "\n".join(lines[:200]) or "Aucune correspondance."
    if total > 200:
        out += f"\n\n[{total - 200} correspondances supplémentaires : précisez le motif ou `include`]"
    return ToolResult(out, title=pattern, metadata={"matches": total})


async def _list(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    root = ctx.resolve(str(args.get("path") or "."))
    await ctx.guard_external(root)
    _require_dir(root)
    raw_ignore = _json_arg(args.get("ignore")) or []
    # Un modèle peut envoyer un seul motif en texte : ne pas l'itérer caractère par caractère.
    extra_ignore = [raw_ignore] if isinstance(raw_ignore, str) else [str(x) for x in raw_ignore]
    lines: list[str] = [f"{root}/"]
    count = 0

    def rec(d: Path, depth: int) -> None:
        nonlocal count
        try:
            entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for p in entries:
            if p.name in IGNORED_DIRS or any(fnmatch.fnmatch(p.name, g) for g in extra_ignore):
                continue
            if count >= 300:
                return
            count += 1
            if p.is_symlink():
                # Lien affiché mais jamais suivi : il peut pointer hors du projet (ex. `/`).
                lines.append("  " * depth + f"- {p.name} -> {os.readlink(p)}")
                continue
            lines.append("  " * depth + ("- " + p.name + ("/" if p.is_dir() else "")))
            if p.is_dir() and depth < 3:
                rec(p, depth + 1)

    await asyncio.to_thread(rec, root, 1)
    if count >= 300:
        lines.append("[liste tronquée à 300 entrées]")
    return ToolResult("\n".join(lines), title=_rel(ctx, root), metadata={"count": count})


# ---------------------------------------------------------------------------- todo
async def _todowrite(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    todos = _json_arg(args.get("todos"))
    if not isinstance(todos, list):
        raise ToolError("`todos` doit être une liste.")
    clean = []
    for i, t in enumerate(todos):
        if not isinstance(t, dict) or not t.get("content"):
            continue
        clean.append(
            {
                "id": str(t.get("id") or i + 1),
                "content": str(t["content"]),
                "status": str(t.get("status") or "pending"),
                "priority": str(t.get("priority") or "medium"),
            }
        )
    ctx.todos[:] = clean
    remaining = sum(1 for t in clean if t["status"] not in ("completed", "cancelled"))
    marks = {"completed": "☒", "in_progress": "◐", "cancelled": "⊘"}
    out = "\n".join(f"{marks.get(t['status'], '○')} {t['content']}" for t in clean)
    return ToolResult(out or "(liste vide)", title=f"{remaining} tâche(s) restante(s)", metadata={"todos": clean})


async def _todoread(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return await _todowrite({"todos": list(ctx.todos)}, ctx)


# ---------------------------------------------------------------------------- webfetch
def _html_to_text(raw: str) -> str:
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    raw = re.sub(r"(?is)<head\b.*?</head>", "", raw)
    raw = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>", "", raw)
    block = r"p|div|h[1-6]|tr|section|article|header|footer|main|nav|ul|ol|table|blockquote|pre"
    raw = re.sub(rf"(?i)<br\s*/?>|</?(?:{block})\b[^>]*>", "\n", raw)
    raw = re.sub(r"(?i)\n?<li\b[^>]*>", "\n- ", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    raw = html.unescape(raw)
    raw = re.sub(r"[ \t]+", " ", raw)
    text = re.sub(r"\n\s*\n+", "\n\n", raw).strip()
    if title and title.group(1).strip():
        text = f"# {html.unescape(title.group(1).strip())}\n\n{text}"
    return text


async def _webfetch(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    url = str(args.get("url") or "").strip()
    # « exemple.com/page » sans protocole : on suppose https.
    if url and "://" not in url and re.match(r"^[\w-]+(\.[\w-]+)+(:\d+)?(/\S*)?$", url):
        url = "https://" + url
    if not url.startswith(("http://", "https://")):
        raise ToolError("L'URL doit commencer par http:// ou https://")
    fmt = str(args.get("format") or "text")
    await ctx.ask("webfetch", [url], {"url": url})
    limit = 5 * 1024 * 1024
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as http:
        # Redirections suivies à la main : un nouvel hôte redemande l'autorisation
        # (sinon un site autorisé pourrait renvoyer vers localhost ou un autre domaine).
        for _hop in range(6):
            async with http.stream("GET", url, headers={"User-Agent": "phanos-agent"}) as stream:
                location = stream.headers.get("location")
                if stream.is_redirect and location:
                    nxt = str(stream.url.join(location))
                    if not nxt.startswith(("http://", "https://")):
                        raise ToolError(f"Redirection refusée vers {nxt}")
                    if httpx.URL(nxt).host != stream.url.host:
                        await ctx.ask("webfetch", [nxt], {"url": nxt, "redirectFrom": url})
                    url = nxt
                    continue
                buf = bytearray()
                async for part in stream.aiter_bytes():
                    buf += part
                    if len(buf) > limit:
                        break
                # Octets déjà décompressés : on retire content-encoding pour ne pas décoder deux fois.
                headers = {
                    k: v for k, v in stream.headers.items() if k.lower() not in ("content-encoding", "content-length")
                }
                resp = httpx.Response(stream.status_code, headers=headers, content=bytes(buf[:limit]))
                break
        else:
            raise ToolError("Trop de redirections.")
    if resp.status_code >= 400:
        raise ToolError(f"HTTP {resp.status_code} pour {url}")
    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    textual = ctype.startswith("text/") or any(t in ctype for t in ("json", "xml", "javascript", "yaml", "csv"))
    if (ctype and not textual) or b"\x00" in resp.content[:4000]:
        return ToolResult(
            f"Contenu non textuel ({ctype or 'inconnu'}, {len(resp.content)} octets) : non affiché.",
            title=url,
            metadata={"status": resp.status_code, "content_type": ctype},
        )
    body = resp.text
    if fmt != "html" and "html" in resp.headers.get("content-type", ""):
        body = _html_to_text(body)
    return ToolResult(_truncate(body, 50_000), title=url, metadata={"status": resp.status_code})


# ---------------------------------------------------------------------------- websearch
def _search_key(*names: str) -> str:
    """Clé d'API de recherche : environnement ou ~/.env de l'utilisateur, jamais le .env d'un dépôt."""
    from phanos.engine.config import load_dotenv_files

    user_env = load_dotenv_files(str(Path.home()), user_only=True)
    for name in names:
        if value := (os.environ.get(name) or user_env.get(name) or "").strip():
            return value
    return ""


def _parse_duckduckgo(html: str, limit: int) -> list[dict[str, str]]:
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    results: list[dict[str, str]] = []
    blocks = re.split(r'(?i)<div[^>]+class="[^"]*\bresult\b', html)[1:]
    for block in blocks:
        link = re.search(r'(?is)<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block)
        if not link:
            continue
        href = unescape(link.group(1))
        if href.startswith("//duckduckgo.com/l/") or "duckduckgo.com/l/?" in href:
            href = parse_qs(urlsplit(href if href.startswith("http") else "https:" + href).query).get("uddg", [href])[0]
        if "duckduckgo.com/y.js" in href:  # annonce
            continue
        snippet = re.search(r'(?is)class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div)>', block)
        strip = lambda t: unescape(re.sub(r"<[^>]+>", "", t)).strip()  # noqa: E731
        results.append(
            {"title": strip(link.group(2)), "url": href, "snippet": strip(snippet.group(1)) if snippet else ""}
        )
        if len(results) >= limit:
            break
    return results


async def _websearch(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("Le paramètre `query` est requis.")
    limit = _int_arg(args, "limit", 8, 1, 20)
    await ctx.ask("websearch", [query], {"query": query})
    headers = {"User-Agent": "phanos-agent", "Accept": "application/json"}
    results: list[dict[str, str]] = []
    engine = ""
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as http:
            if key := _search_key("BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY"):
                engine = "Brave"
                r = await http.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": query, "count": limit},
                    headers={**headers, "X-Subscription-Token": key},
                )
                r.raise_for_status()
                for item in (r.json().get("web") or {}).get("results") or []:
                    results.append(
                        {
                            "title": str(item.get("title") or ""),
                            "url": str(item.get("url") or ""),
                            "snippet": re.sub(r"<[^>]+>", "", str(item.get("description") or "")),
                        }
                    )
            elif key := _search_key("TAVILY_API_KEY"):
                engine = "Tavily"
                r = await http.post(
                    "https://api.tavily.com/search",
                    json={"query": query, "max_results": limit},
                    headers={**headers, "Authorization": f"Bearer {key}"},
                )
                r.raise_for_status()
                for item in r.json().get("results") or []:
                    results.append(
                        {
                            "title": str(item.get("title") or ""),
                            "url": str(item.get("url") or ""),
                            "snippet": str(item.get("content") or ""),
                        }
                    )
            else:
                engine = "DuckDuckGo"
                r = await http.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) phanos-agent", "Accept": "text/html"},
                )
                if r.status_code == 202 or "anomaly" in r.text[:5000].lower():
                    raise ToolError(
                        "DuckDuckGo limite les requêtes automatiques en ce moment. Réessayez plus tard, ou "
                        "définissez BRAVE_API_KEY ou TAVILY_API_KEY pour une recherche fiable."
                    )
                r.raise_for_status()
                results = _parse_duckduckgo(r.text, limit)
    except httpx.HTTPStatusError as exc:
        raise ToolError(f"Recherche {engine} : HTTP {exc.response.status_code}.") from exc
    except httpx.HTTPError as exc:
        raise ToolError(f"Recherche {engine} impossible : {type(exc).__name__}.") from exc
    results = [r for r in results if r["url"].startswith(("http://", "https://"))][:limit]
    if not results:
        return ToolResult(f"Aucun résultat pour « {query} » ({engine}).", title=query, metadata={"engine": engine})
    lines = [f"Résultats ({engine}) pour « {query} » :"]
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title'] or item['url']}\n   {item['url']}")
        if item["snippet"]:
            lines.append(f"   {_clip_text(item['snippet'], 300)}")
    lines.append("\nPour lire une page, utilisez webfetch avec son URL.")
    return ToolResult("\n".join(lines), title=query, metadata={"engine": engine, "results": len(results)})


def _clip_text(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


# ---------------------------------------------------------------------------- task
async def _task(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    if ctx.run_subagent is None:
        raise ToolError("Les sous-agents ne sont pas disponibles ici.")
    prompt = str(args.get("prompt") or "")
    if not prompt:
        raise ToolError("Le paramètre `prompt` est requis.")
    agent = str(args.get("subagent_type") or "general")
    result = await ctx.run_subagent(agent, str(args.get("description") or "sous-tâche"), prompt)
    return ToolResult(result, title=str(args.get("description") or agent))


# ---------------------------------------------------------------------------- registre
TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        Tool(
            "bash",
            "Exécute une commande shell dans le dossier du projet et renvoie sa sortie (stdout+stderr). "
            "Préférez les outils dédiés (read, grep, glob, edit) aux équivalents shell. "
            "Utilisez des chemins absolus plutôt que `cd`. Délai par défaut 120 s, maximum 600 s. "
            "Pour s'informer sur le système, les commandes de lecture (df, free, ps, uptime, lsblk, "
            "systemctl status…) suivies au besoin de `| sort | head | grep | wc`, ou d'un awk/sed entre "
            "apostrophes qui ne fait que transformer le texte, passent sans demander l'accord ; system(), "
            "$(…), xargs, sed -i ou une redirection vers un fichier exigent l'accord de l'utilisateur.",
            _obj(
                {
                    "command": {"type": "string", "description": "Commande à exécuter"},
                    "description": {"type": "string", "description": "Ce que fait la commande, en 5 à 10 mots"},
                    "timeout": {"type": "integer", "description": "Délai en millisecondes (max 600000)"},
                },
                ["command", "description"],
            ),
            _bash,
        ),
        Tool(
            "read",
            "Lit un fichier texte et renvoie ses lignes numérotées. Par défaut jusqu'à 2000 lignes ; "
            "utilisez `offset` (1 = première ligne) et `limit` pour les gros fichiers. "
            "Un fichier doit être lu avant d'être modifié.",
            _obj(
                {
                    "filePath": {"type": "string", "description": "Chemin du fichier (absolu de préférence)"},
                    "offset": {"type": "integer", "description": "Ligne de départ (1-indexée)"},
                    "limit": {"type": "integer", "description": "Nombre de lignes à lire"},
                },
                ["filePath"],
            ),
            _read,
        ),
        Tool(
            "write",
            "Crée un fichier ou remplace entièrement son contenu. Pour une modification ciblée, "
            "préférez `edit`. Un fichier existant doit d'abord être lu avec `read`.",
            _obj({"filePath": {"type": "string"}, "content": {"type": "string"}}, ["filePath", "content"]),
            _write,
        ),
        Tool(
            "edit",
            "Remplace le texte exact `oldString` par `newString` dans un fichier déjà lu. "
            "`oldString` doit être unique sauf si `replaceAll` vaut true ; ajoutez du contexte sinon. "
            "Copiez le texte tel qu'il apparaît, sans les numéros de ligne de `read`.",
            _obj(
                {
                    "filePath": {"type": "string"},
                    "oldString": {"type": "string", "description": "Texte exact à remplacer"},
                    "newString": {"type": "string", "description": "Texte de remplacement (différent de oldString)"},
                    "replaceAll": {"type": "boolean", "description": "Remplacer toutes les occurrences"},
                },
                ["filePath", "oldString", "newString"],
            ),
            _edit,
        ),
        Tool(
            "multiedit",
            "Applique plusieurs remplacements à un même fichier en une seule opération atomique : les "
            "modifications s'enchaînent dans l'ordre (chacune voit le résultat de la précédente) et rien "
            "n'est écrit si l'une échoue. Mêmes règles que `edit` pour chaque élément.",
            _obj(
                {
                    "filePath": {"type": "string"},
                    "edits": {
                        "type": "array",
                        "items": _obj(
                            {
                                "oldString": {"type": "string"},
                                "newString": {"type": "string"},
                                "replaceAll": {"type": "boolean"},
                            },
                            ["oldString", "newString"],
                        ),
                    },
                },
                ["filePath", "edits"],
            ),
            _multiedit,
        ),
        Tool(
            "grep",
            "Recherche une expression régulière dans le contenu des fichiers (ripgrep). "
            'Renvoie `chemin:ligne:texte`. Filtrez avec `include` (ex. "*.py").',
            _obj(
                {"pattern": {"type": "string"}, "path": {"type": "string"}, "include": {"type": "string"}}, ["pattern"]
            ),
            _grep,
        ),
        Tool(
            "glob",
            'Trouve des fichiers par motif glob (ex. "**/*.ts"), triés du plus récent au plus ancien.',
            _obj({"pattern": {"type": "string"}, "path": {"type": "string"}}, ["pattern"]),
            _glob,
        ),
        Tool(
            "list",
            "Affiche l'arborescence d'un dossier (3 niveaux, dossiers de build ignorés).",
            _obj({"path": {"type": "string"}, "ignore": {"type": "array", "items": {"type": "string"}}}, []),
            _list,
        ),
        Tool(
            "todowrite",
            "Crée ou met à jour la liste de tâches de la session. À utiliser pour tout travail en plusieurs "
            "étapes : une seule tâche `in_progress` à la fois, marquée `completed` dès qu'elle est finie.",
            _obj(
                {
                    "todos": {
                        "type": "array",
                        "items": _obj(
                            {
                                "content": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "completed", "cancelled"],
                                },
                                "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                                "id": {"type": "string"},
                            },
                            ["content", "status"],
                        ),
                    }
                },
                ["todos"],
            ),
            _todowrite,
        ),
        Tool("todoread", "Relit la liste de tâches courante.", _obj({}, []), _todoread),
        Tool(
            "webfetch",
            "Télécharge une URL et renvoie son contenu (texte extrait par défaut).",
            _obj({"url": {"type": "string"}, "format": {"type": "string", "enum": ["text", "html"]}}, ["url"]),
            _webfetch,
        ),
        Tool(
            "websearch",
            "Recherche sur le web et renvoie titres, URL et extraits. Pour l'actualité, la documentation "
            "récente ou tout ce qui dépasse vos connaissances ; lisez ensuite les pages utiles avec webfetch.",
            _obj(
                {
                    "query": {"type": "string", "description": "Requête de recherche"},
                    "limit": {"type": "integer", "description": "Nombre de résultats (1 à 20, défaut 8)"},
                },
                ["query"],
            ),
            _websearch,
        ),
        Tool(
            "task",
            "Lance un sous-agent avec son propre contexte pour une tâche autonome (exploration large, "
            "recherche dans beaucoup de fichiers). Il renvoie uniquement sa conclusion, ce qui économise "
            "le contexte. Donnez-lui une consigne complète : il ne voit pas la conversation.",
            _obj(
                {
                    "description": {"type": "string", "description": "Résumé en 3 à 5 mots"},
                    "prompt": {"type": "string", "description": "Consigne complète pour le sous-agent"},
                    "subagent_type": {"type": "string", "enum": ["general", "explore"]},
                },
                ["description", "prompt"],
            ),
            _task,
        ),
    ]
}
