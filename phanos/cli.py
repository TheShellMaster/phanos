"""Point d'entrée `phanos`. Reste léger : `--version` et les sous-commandes ne chargent ni rich ni Textual."""

from __future__ import annotations

import argparse
import os
import sys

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
