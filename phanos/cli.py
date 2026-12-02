"""Point d'entrée `phanos`. Reste léger : `--version` et les sous-commandes ne chargent ni rich ni Textual."""

from __future__ import annotations

import argparse
import os
import sys

SUBCOMMANDS_HELP = """Sous-commandes :
  phanos upgrade                 met à jour Phanos
  phanos uninstall [--purge] [-y]  désinstalle (--purge : sessions et configuration)
  phanos doctor                  diagnostic de l'installation
  phanos verify --prove CMD [--base REF] [--protect MOTIF] [--json] [DOSSIER]  vérifie un changement sans modèle
  phanos serve [--host H] [--port P] [--token T] [DOSSIER]  API HTTP locale"""


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):  # noqa: ANN001
        return super().add_usage(usage, actions, groups, prefix="utilisation : ")


class FrenchParser(argparse.ArgumentParser):
    """ArgumentParser avec aide et erreurs en français."""

    def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
        kwargs.setdefault("formatter_class", HelpFormatter)
        add_help = kwargs.pop("add_help", True)
        super().__init__(*args, add_help=False, **kwargs)
        self._positionals.title = "arguments"
        self._optionals.title = "options"
        if add_help:
            self.add_argument("-h", "--help", action="help", help="Afficher cette aide et quitter")

    _FR = (
        ("unrecognized arguments", "arguments inconnus"),
        ("expected one argument", "une valeur est attendue"),
        ("invalid choice", "choix invalide"),
        ("invalid int value", "nombre entier invalide"),
        ("the following arguments are required", "arguments obligatoires manquants"),
        ("choose from", "choisir parmi"),
        ("argument ", "option "),
    )

    def error(self, message: str):  # type: ignore[override]
        for en, fr in self._FR:
            message = message.replace(en, fr)
        self.print_usage(sys.stderr)
        self.exit(2, f"phanos : erreur : {message}\n")


def _subcommand(argv: list[str]) -> int | None:
    if not argv or argv[0] not in ("upgrade", "uninstall", "doctor", "serve", "verify"):
        return None
    from phanos import lifecycle

    cmd, rest = argv[0], argv[1:]
    if cmd == "verify":
        from phanos.engine import verify

        return verify.main(rest)
    if cmd == "upgrade":
        FrenchParser(prog="phanos upgrade", description="Met à jour Phanos.").parse_args(rest)
        return lifecycle.upgrade()
    if cmd == "doctor":
        FrenchParser(prog="phanos doctor", description="Diagnostic de l'installation et des providers.").parse_args(
            rest
        )
        return lifecycle.doctor()
    if cmd == "uninstall":
        sp = FrenchParser(prog="phanos uninstall", description="Désinstalle Phanos.")
        sp.add_argument("--purge", action="store_true", help="Supprimer aussi les sessions et la configuration")
        sp.add_argument("-y", "--yes", action="store_true", help="Ne pas demander de confirmation")
        a = sp.parse_args(rest)
        return lifecycle.uninstall(a.purge, a.yes)
    sp = FrenchParser(prog="phanos serve", description="API HTTP locale (JSON + SSE).")
    sp.add_argument("project_dir", nargs="?", default=".", help="Répertoire du projet (défaut : répertoire courant)")
    sp.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute (défaut : 127.0.0.1)")
    sp.add_argument("--port", type=int, default=4317, help="Port (défaut : 4317)")
    sp.add_argument("--token", default=None, help="Jeton d'accès (ou PHANOS_SERVER_TOKEN), obligatoire hors 127.0.0.1")
    a = sp.parse_args(rest)
    if not os.path.isdir(a.project_dir):
        sp.error(f"dossier de projet introuvable : {a.project_dir}")
    import asyncio

    from phanos.server import serve

    try:
        asyncio.run(serve(os.path.abspath(a.project_dir), a.host, a.port, a.token))
    except KeyboardInterrupt:
        pass
    return 0


def main() -> None:
    argv = sys.argv[1:]
    if argv in (["--version"], ["-V"]):
        from phanos import __version__

        print(f"phanos {__version__}")
        return
    code = _subcommand(argv)
    if code is not None:
        raise SystemExit(code)
    from phanos._cli import main as full_main

    full_main()


if __name__ == "__main__":
    main()
