#!/usr/bin/env sh
# Installation de Phanos.
#   curl -fsSL <url>/install.sh | sh          (dépôt public)
#   ./install.sh                              (depuis un clone : installation éditable)
# Variables : PHANOS_REPO (URL git), PHANOS_REF (branche ou tag, défaut main).
set -eu

REPO="${PHANOS_REPO:-https://github.com/TheShellMaster/phanos.git}"
REF="${PHANOS_REF:-main}"

say() { printf '\033[38;2;255;194;71m▸\033[0m %s\n' "$*"; }
die() { printf '\033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }

command -v git >/dev/null 2>&1 || say "git absent : /undo (instantanés de fichiers) sera désactivé."

if ! command -v uv >/dev/null 2>&1; then
    say "Installation de uv (gestionnaire Python)…"
    command -v curl >/dev/null 2>&1 || die "curl est requis pour installer uv."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null 2>&1 || die "uv introuvable après installation."
fi

HERE=$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo "")
if [ -n "$HERE" ] && [ -f "$HERE/pyproject.toml" ] && grep -q 'name = "phanos-cli"' "$HERE/pyproject.toml"; then
    say "Installation éditable depuis $HERE"
    uv tool install --force --python 3.12 -e "$HERE"
else
    say "Installation depuis $REPO ($REF)"
    uv tool install --force --python 3.12 "git+$REPO@$REF"
fi

uv tool update-shell >/dev/null 2>&1 || true
say "Terminé. Lancez : phanos   (diagnostic : phanos doctor)"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) say "Ouvrez un nouveau terminal pour que ~/.local/bin soit dans le PATH.";; esac
