"""Claude Code style real-time Tool Call widget (`⏺ Tool(args)` + `  ⎿  result`).

Extracted from Claude Code's `renderToolUseMessage` & `renderToolResultMessage` grammar:
- Bullet `\u23fa` (`⏺`): pulses gold/dim while running, solid green on success, solid red on error.
- Connector `"  \u23bf  "` (`  ⎿  `): indented sub-tree for outputs, diffs, line counts, and errors.
- Supports click / `ctrl+o` expansion for truncated outputs and diffs.
"""

from __future__ import annotations

import difflib
import os
from typing import Any

from rich.text import Text
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static

BULLET_CHAR = "\u23fa"  # ⏺
TREE_CONNECTOR = "  \u23bf  "  #   ⎿
TREE_INDENT = "     "

MAX_COLLAPSED_LINES = 5
MAX_DIFF_COLLAPSED_LINES = 10


BASE_DIR: str | None = None  # dossier du projet, fixé par l'interface


def _rel_path(path_str: str) -> str:
    """Format a path relative to cwd when inside cwd for clean Claude Code display."""
    if not path_str:
        return ""
    try:
        cwd = BASE_DIR or os.getcwd()
        abs_p = os.path.abspath(path_str)
        if abs_p.startswith(cwd + os.sep):
            return os.path.relpath(abs_p, cwd)
    except Exception:
        pass
    return path_str


def format_tool_header(tool_name: str, tool_input: dict[str, Any] | None) -> tuple[str, str]:
    """Map an OpenCode tool name + input dict to Claude Code's `(DisplayName, ArgSummary)`."""
    inp = tool_input or {}
    t = (tool_name or "tool").lower()

    if t == "bash":
        cmd = str(inp.get("command", "")).strip().replace("\n", " ; ")
        base = BASE_DIR or os.getcwd()
        for prefix in (f"cd {base} && ", f'cd "{base}" && ', f"cd {base}; "):
            cmd = cmd.removeprefix(prefix)
        cmd = cmd.replace(base + os.sep, "")
        if len(cmd) > 90:
            cmd = cmd[:87] + "…"
        return ("Bash", cmd or str(inp.get("description", "")))

    if t == "read":
        fp = _rel_path(str(inp.get("filePath") or inp.get("path") or ""))
        offset = inp.get("offset")
        limit = inp.get("limit")
        suffix = ""
        try:
            start = max(int(offset or 1), 1)
            count = int(limit) if limit else 0
        except (TypeError, ValueError):
            start, count = 1, 0
        if start > 1:
            suffix = f" (lignes {start}–{start + count - 1})" if count else f" (dès la ligne {start})"
        return ("Read", f"{fp}{suffix}")

    if t in ("edit", "multiedit", "apply_patch", "patch"):
        fp = _rel_path(str(inp.get("filePath") or inp.get("path") or ""))
        return ("Update", fp or "patch")

    if t == "write":
        fp = _rel_path(str(inp.get("filePath") or inp.get("path") or ""))
        return ("Write", fp)

    if t == "grep":
        pat = str(inp.get("pattern", ""))
        inc = str(inp.get("include", ""))
        arg = f'pattern: "{pat}"' + (f', include: "{inc}"' if inc else "")
        return ("Search", arg)

    if t == "glob":
        pat = str(inp.get("pattern", ""))
        return ("Glob", f'pattern: "{pat}"')

    if t in ("list", "ls"):
        fp = _rel_path(str(inp.get("path") or "."))
        return ("List", fp)

    if t in ("todowrite", "todoread"):
        todos = inp.get("todos")
        if isinstance(todos, list):
            return ("Todo", f"{len(todos)} tâches")
        return ("Todo", "checklist")

    if t == "task":
        desc = str(inp.get("description") or inp.get("prompt") or "")[:70]
        return ("Task", desc)

    if t == "websearch":
        return ("Search", str(inp.get("query") or ""))

    if t == "webfetch":
        return ("Fetch", str(inp.get("url") or ""))

    # Generic fallback for MCP or custom tools
    summary_parts = []
    for k, v in list(inp.items())[:2]:
        sv = str(v).replace("\n", " ")
        if len(sv) > 40:
            sv = sv[:37] + "…"
        summary_parts.append(f"{k}={sv}")
    return (tool_name.capitalize(), ", ".join(summary_parts))


class ClaudeToolWidget(Static):
    """Real-time tool execution widget with pulsing `⏺` bullet and `⎿` result tree."""

    status: reactive[str] = reactive("pending")
    expanded: reactive[bool] = reactive(False)

    def __init__(
        self,
        call_id: str,
        tool_name: str,
        tool_input: dict[str, Any] | None = None,
        status: str = "pending",
        output: str = "",
        error: str = "",
        title: str = "",
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__("", **kwargs)
        self.call_id = call_id
        self.tool_name = tool_name
        self.tool_input: dict[str, Any] = tool_input or {}
        self.output = output
        self.error = error
        self.title_text = title
        self.metadata: dict[str, Any] = metadata or {}
        self._pulse_on: bool = True
        self._pulse_timer: Timer | None = None
        self.status = status

    def on_mount(self) -> None:
        self._sync_pulse_timer()
        self._render_tool()

    def update_from_part(self, part: dict[str, Any]) -> None:
        """Update widget state from an OpenCode `message.part.updated` tool payload."""
        self.tool_name = str(part.get("tool") or self.tool_name)
        state = part.get("state") or {}
        new_status = str(state.get("status") or self.status)
        if isinstance(state.get("input"), dict) and state["input"]:
            self.tool_input = state["input"]
        if state.get("output") is not None:
            self.output = str(state.get("output") or "")
        if state.get("error") is not None:
            self.error = str(state.get("error") or "")
        if state.get("title") is not None:
            self.title_text = str(state.get("title") or "")
        if isinstance(state.get("metadata"), dict):
            self.metadata = state["metadata"]

        self.status = new_status
        self._sync_pulse_timer()
        self._render_tool()

    def toggle_expanded(self) -> None:
        """Toggle collapsed/expanded view (`ctrl+o` or click)."""
        self.expanded = not self.expanded
        self._render_tool()

    def on_click(self) -> None:
        self.toggle_expanded()

    def _sync_pulse_timer(self) -> None:
        is_running = self.status in ("pending", "running")
        if is_running and self._pulse_timer is None and self.is_mounted:
            self._pulse_timer = self.set_interval(0.35, self._tick_pulse)
        elif not is_running and self._pulse_timer is not None:
            self._pulse_timer.stop()
            self._pulse_timer = None
            self._pulse_on = True

    def _tick_pulse(self) -> None:
        self._pulse_on = not self._pulse_on
        self._render_tool()

    def _render_tool(self) -> None:
        text = Text()

        # 1. Bullet color according to status
        if self.status in ("pending", "running"):
            bullet_style = "bold #FFC247" if self._pulse_on else "#6E6659"
        elif self.status == "completed":
            bullet_style = "bold #7EC699"
        elif self.status == "error":
            bullet_style = "bold #E06C75"
        else:
            bullet_style = "bold #FFC247"

        label, arg_summary = format_tool_header(self.tool_name, self.tool_input)
        text.append(f"{BULLET_CHAR} ", style=bullet_style)
        text.append(label, style="bold #F4ECE1")
        if arg_summary:
            text.append("(", style="#8E8474")
            text.append(arg_summary, style="#D9AE62")
            text.append(")", style="#8E8474")

        # 2. Sub-tree result connector `  ⎿  `
        t = self.tool_name.lower()

        if self.status in ("pending", "running"):
            live_out = str(self.metadata.get("output") or self.output or "").strip()
            text.append("\n")
            text.append(TREE_CONNECTOR, style="#6E6659")
            if live_out:
                lines = live_out.splitlines()
                tail = lines[-3:]
                text.append(tail[0], style="#CFC1AE")
                for extra in tail[1:]:
                    text.append(f"\n{TREE_INDENT}{extra}", style="#CFC1AE")
            else:
                desc = self.title_text or "Exécution en cours…"
                text.append(desc, style="italic #8E8474")
            self.update(text)
            return

        if self.status == "error" or self.error:
            err_msg = (self.error or self.output or "Tool execution failed").strip()
            lines = err_msg.splitlines() or ["Tool execution failed"]
            text.append("\n")
            text.append(TREE_CONNECTOR, style="bold #E06C75")
            text.append(lines[0], style="#E06C75")
            for extra in lines[1:6]:
                text.append(f"\n{TREE_INDENT}{extra}", style="#E06C75")
            self.update(text)
            return

        # Completed tool rendering by tool category
        if t == "read":
            lines = self.output.splitlines() if self.output else []
            count = len(lines)
            text.append("\n")
            text.append(TREE_CONNECTOR, style="#6E6659")
            text.append(f"{count} lignes lues", style="#9E9484")
            if self.expanded and lines:
                for line in lines[:40]:
                    text.append(f"\n{TREE_INDENT}{line}", style="#CFC1AE")
            elif count > 0:
                text.append(" (ctrl+o pour déplier)", style="italic #5E584F")

        elif t in ("edit", "multiedit", "write", "apply_patch", "patch"):
            self._append_diff_result(text, t)

        elif t in ("grep", "glob", "list", "ls"):
            lines = [ln for ln in (self.output or "").splitlines() if ln.strip()]
            text.append("\n")
            text.append(TREE_CONNECTOR, style="#6E6659")
            if not lines:
                text.append("Aucun résultat", style="#8E8474")
            else:
                text.append(f"{len(lines)} lignes trouvées", style="#9E9484")
                limit = len(lines) if self.expanded else min(len(lines), 4)
                for ln in lines[:limit]:
                    text.append(f"\n{TREE_INDENT}{ln[:110]}", style="#CFC1AE")
                if not self.expanded and len(lines) > limit:
                    rem = len(lines) - limit
                    text.append(
                        f"\n{TREE_INDENT}… +{rem} lignes (ctrl+o pour déplier)",
                        style="italic #6E6659",
                    )

        else:
            # Bash & general tools
            raw_out = (self.output or str(self.metadata.get("output") or "")).strip()
            lines = raw_out.splitlines() if raw_out else []
            text.append("\n")
            text.append(TREE_CONNECTOR, style="#6E6659")
            if not lines:
                text.append(self.title_text or "Completed (no output)", style="#8E8474")
            else:
                limit = len(lines) if self.expanded else min(len(lines), MAX_COLLAPSED_LINES)
                text.append(lines[0][:120], style="#CFC1AE")
                for ln in lines[1:limit]:
                    text.append(f"\n{TREE_INDENT}{ln[:120]}", style="#CFC1AE")
                if not self.expanded and len(lines) > limit:
                    rem = len(lines) - limit
                    text.append(
                        f"\n{TREE_INDENT}… +{rem} lignes (ctrl+o pour déplier)",
                        style="italic #6E6659",
                    )

        self.update(text)

    def _append_diff_result(self, text: Text, tool_type: str) -> None:
        """Render Claude Code style inline diff summary and colored `+`/`-` lines."""
        old_str = str(self.tool_input.get("oldString") or "")
        new_str = str(self.tool_input.get("newString") or self.tool_input.get("content") or "")
        meta_diff = str(self.metadata.get("diff") or "")

        diff_lines: list[str] = []
        if meta_diff:
            diff_lines = meta_diff.splitlines()
        elif old_str or new_str:
            old_lines = old_str.splitlines()
            new_lines = new_str.splitlines()
            diff_lines = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile="a",
                    tofile="b",
                    lineterm="",
                    n=2,
                )
            )

        added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

        text.append("\n")
        text.append(TREE_CONNECTOR, style="#6E6659")
        if tool_type == "write" and not old_str:
            total_lines = len(new_str.splitlines())
            text.append(f"{total_lines} lignes écrites", style="#7EC699")
        else:
            text.append("Fichier modifié (", style="#9E9484")
            text.append(f"+{added}", style="bold #7EC699")
            text.append(", ", style="#9E9484")
            text.append(f"-{removed}", style="bold #E06C75")
            text.append(" lignes)", style="#9E9484")

        body = [ln for ln in diff_lines if not ln.startswith("--- ") and not ln.startswith("+++ ")]
        if not body and new_str:
            body = [f"+ {ln}" for ln in new_str.splitlines()[:12]]

        limit = len(body) if self.expanded else min(len(body), MAX_DIFF_COLLAPSED_LINES)
        for ln in body[:limit]:
            if ln.startswith("+"):
                style = "#7EC699"
            elif ln.startswith("-"):
                style = "#E06C75"
            elif ln.startswith("@@"):
                style = "#66D9EF"
            else:
                style = "#8E8474"
            text.append(f"\n{TREE_INDENT}{ln[:120]}", style=style)

        if not self.expanded and len(body) > limit:
            rem = len(body) - limit
            text.append(
                f"\n{TREE_INDENT}… +{rem} lignes de diff (ctrl+o pour déplier)",
                style="italic #6E6659",
            )
