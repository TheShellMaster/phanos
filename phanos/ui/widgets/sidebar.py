"""Barre latérale : session, modèle, contexte occupé, tokens, coût, fichiers modifiés et tâches."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.widgets import Static

GOLD, DIM, TEXT, OK, WARN, ERR = "#FFC247", "#8E8474", "#F4ECE1", "#7FB77E", "#E5C07B", "#E06C75"
TODO_ICON = {"completed": ("✓", OK), "in_progress": ("◐", GOLD), "cancelled": ("✗", DIM), "pending": ("○", DIM)}


def _tokens(n: float) -> str:
    n = int(n)
    return f"{n / 1_000_000:.1f} M" if n >= 1_000_000 else f"{n / 1000:.1f} k" if n >= 1000 else str(n)


def render_sidebar(info: dict[str, Any], model: str, free: bool, context_limit: int, width: int = 30) -> Text:
    t = Text(no_wrap=False)
    t.append((info.get("title") or "Nouvelle session")[: width * 2] + "\n", style=f"bold {TEXT}")
    t.append(f"{info.get('id', '')}\n\n", style=DIM)

    t.append("Modèle\n", style=f"bold {GOLD}")
    t.append(f"{model}\n", style=TEXT)
    t.append(f"agent {info.get('agent', 'build')}" + (" · gratuit" if free else "") + "\n\n", style=DIM)

    usage = info.get("usage") or {}
    ctx = int(usage.get("context") or 0)
    pct = min(100, round(100 * ctx / context_limit)) if context_limit else 0
    bar_w = max(8, width - 8)
    filled = round(bar_w * pct / 100)
    color = OK if pct < 60 else WARN if pct < 85 else ERR
    t.append("Contexte\n", style=f"bold {GOLD}")
    t.append("█" * filled, style=color)
    t.append("░" * (bar_w - filled), style="#3A352F")
    t.append(f" {pct:>3}%\n", style=TEXT)
    t.append(f"{_tokens(ctx)} / {_tokens(context_limit)} tokens\n\n", style=DIM)

    t.append("Consommation\n", style=f"bold {GOLD}")
    t.append(f"↑ {_tokens(usage.get('input', 0))} entrée  ↓ {_tokens(usage.get('output', 0))} sortie\n", style=TEXT)
    cost = float(usage.get("cost") or 0)
    t.append(("gratuit" if free and not cost else f"{cost:.4f} $") + "\n\n", style=OK if not cost else TEXT)

    files = info.get("modified") or []
    t.append(f"Fichiers modifiés ({len(files)})\n", style=f"bold {GOLD}")
    if not files:
        t.append("aucun\n", style=DIM)
    for f in files[-12:]:
        t.append(f"• {f[-(width - 2) :]}\n", style=TEXT)
    t.append("\n")

    todos = info.get("todos") or []
    if todos:
        done = sum(1 for x in todos if x.get("status") == "completed")
        t.append(f"Tâches {done}/{len(todos)}\n", style=f"bold {GOLD}")
        for x in todos[:12]:
            icon, col = TODO_ICON.get(str(x.get("status")), ("○", DIM))
            t.append(f"{icon} ", style=col)
            t.append(
                f"{str(x.get('content', ''))[: width * 2]}\n",
                style=DIM if x.get("status") in ("completed", "cancelled") else TEXT,
            )
    return t


class Sidebar(Static):
    DEFAULT_CSS = """
    Sidebar {
        dock: right;
        width: 34;
        height: 1fr;
        padding: 1 2;
        background: #1A1816;
        border-left: tall #2A2622;
    }
    Sidebar.-hidden { display: none; }
    """
