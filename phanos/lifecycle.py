"""Cycle de vie de l'outil : détection d'installation, mises à jour, désinstallation, diagnostic.

Méthodes d'installation reconnues :
- ``clone``  : installation éditable depuis un clone git (``uv tool install -e``) ; mise à jour = git pull ;
- ``uv``     : ``uv tool install`` depuis un index ou une URL git ;
- ``pipx``   : ``pipx install`` ;
- ``pip``    : environnement Python classique.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from phanos import __version__
from phanos.engine.config import config_dir, data_dir

PACKAGE = "phanos-cli"
REPO = "TheShellMaster/phanos"
GIT_URL = f"https://github.com/{REPO}.git"
CHECK_EVERY_S = 24 * 3600


@dataclass
class Install:
    method: str
    source: Path | None = None  # dossier du clone pour la méthode « clone »

    def describe(self) -> str:
        return f"{self.method} ({self.source})" if self.source else self.method


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)


def detect_install() -> Install:
    pkg_root = Path(__file__).resolve().parent.parent
    if (pkg_root / ".git").exists() and (pkg_root / "pyproject.toml").exists():
        return Install("clone", pkg_root)
    exe = Path(sys.executable).resolve().as_posix()
    if "/uv/tools/" in exe:
        return Install("uv")
    if "/pipx/venvs/" in exe:
        return Install("pipx")
    return Install("pip")


def _version_tuple(v: str) -> tuple[int, ...]:
    out = []
    for part in v.lstrip("v").split("."):
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        out.append(int(digits or 0))
    return tuple(out)


def _direct_url() -> str | None:
    """URL d'origine (PEP 610) si Phanos a été installé depuis git / une URL, sinon None."""
    try:
        from importlib.metadata import distribution

        raw = distribution(PACKAGE).read_text("direct_url.json")
    except Exception:
        return None
    if not raw:
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        return None
    url = str(info.get("url") or "")
    vcs = info.get("vcs_info") or {}
    if vcs.get("vcs") == "git" and url:
        return f"git+{url}"
    return url or None


def check_for_update(force: bool = False) -> str | None:
    """Renvoie un message court si une mise à jour existe (résultat mis en cache 24 h), sinon None."""
    if os.environ.get("PHANOS_NO_UPDATE_CHECK"):
        return None
    cache = data_dir() / "update-check.json"
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if not force and time.time() - float(data.get("at", 0)) < CHECK_EVERY_S:
            return data.get("message") or None
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    message: str | None = None
    inst = detect_install()
    try:
        if inst.method == "clone" and inst.source:
            if _run(["git", "fetch", "--quiet"], cwd=inst.source, timeout=20).returncode == 0:
                behind = _run(["git", "rev-list", "--count", "HEAD..@{u}"], cwd=inst.source).stdout.strip()
                if behind.isdigit() and int(behind) > 0:
                    message = f"{behind} nouveau(x) commit(s) disponible(s) : lancez `phanos upgrade`."
        elif _direct_url() is None:
            # Installé depuis PyPI uniquement : sinon le nom pourrait désigner un autre paquet.
            import httpx

            r = httpx.get(f"https://pypi.org/pypi/{PACKAGE}/json", timeout=5)
            if r.status_code == 200:
                latest = str(r.json()["info"]["version"])
                if _version_tuple(latest) > _version_tuple(__version__):
                    message = f"Phanos {latest} est disponible (vous avez {__version__}) : lancez `phanos upgrade`."
    except Exception:
        message = None
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"at": time.time(), "message": message}), encoding="utf-8")
    except OSError:
        pass
    return message


def upgrade() -> int:
    inst = detect_install()
    print(f"Phanos {__version__} · installation : {inst.describe()}")
    if inst.method == "clone" and inst.source:
        status = _run(["git", "status", "--porcelain"], cwd=inst.source).stdout.strip()
        if status:
            print("✗ Le clone contient des modifications locales non commitées ; mise à jour annulée.")
            return 1
        r = _run(["git", "pull", "--ff-only"], cwd=inst.source)
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode:
            return r.returncode
        if shutil.which("uv"):
            r = _run(["uv", "tool", "install", "--reinstall", "-e", str(inst.source)])
            if r.returncode:
                print(r.stderr.strip())
                return r.returncode
    elif inst.method == "uv":
        r = _run(["uv", "tool", "upgrade", PACKAGE])
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode:
            return r.returncode
    elif inst.method == "pipx":
        r = _run(["pipx", "upgrade", PACKAGE])
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode:
            return r.returncode
    else:
        source = _direct_url() or PACKAGE
        r = _run([sys.executable, "-m", "pip", "install", "--upgrade", source])
        print(r.stdout.strip()[-800:] or r.stderr.strip()[-800:])
        if r.returncode:
            return r.returncode
    (data_dir() / "update-check.json").unlink(missing_ok=True)
    new = _run([shutil.which("phanos") or "phanos", "--version"]).stdout.strip()
    print(f"✓ À jour : {new or 'relancez phanos'}")
    return 0


def uninstall(purge: bool, assume_yes: bool) -> int:
    inst = detect_install()
    targets = [data_dir()] if purge else []
    if purge:
        targets.append(config_dir())
    print(f"Désinstallation de Phanos ({inst.describe()}).")
    if purge:
        print("Seront aussi supprimés : sessions, instantanés, cache et configuration (clés API comprises) :")
        for t in targets:
            print(f"  • {t}")
    if not assume_yes:
        if input("Confirmer ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
            print("Annulé.")
            return 1
    if inst.method in ("clone", "uv"):
        r = _run(["uv", "tool", "uninstall", PACKAGE])
    elif inst.method == "pipx":
        r = _run(["pipx", "uninstall", PACKAGE])
    else:
        r = _run([sys.executable, "-m", "pip", "uninstall", "-y", PACKAGE])
    print(r.stdout.strip() or r.stderr.strip())
    for t in targets:
        if t.exists() and t.name == "phanos":
            shutil.rmtree(t, ignore_errors=True)
            print(f"  supprimé : {t}")
    if inst.method == "clone" and inst.source:
        print(f"Le clone {inst.source} est conservé ; supprimez-le vous-même si besoin.")
    return r.returncode


def doctor() -> int:
    """Diagnostic : installation, dépendances système, providers, chemins."""
    from phanos.engine.config import Config
    from phanos.engine.llm import ProviderRegistry

    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        ok, warn, bad = "\033[32m✓\033[0m", "\033[33m!\033[0m", "\033[31m✗\033[0m"
    else:
        ok, warn, bad = "✓", "!", "✗"
    code = 0
    inst = detect_install()
    print(f"Phanos {__version__} · Python {sys.version.split()[0]} · installation {inst.describe()}")
    on_path = shutil.which("phanos")
    print(
        f"{ok if on_path else warn} commande `phanos` dans le PATH : {on_path or 'non (ajoutez ~/.local/bin au PATH)'}"
    )
    for tool, why in (
        ("git", "instantanés /undo et infos dépôt"),
        ("rg", "recherche rapide (grep)"),
        ("uv", "installation et mises à jour"),
    ):
        found = shutil.which(tool)
        print(f"{ok if found else warn} {tool:<4} {'présent' if found else 'absent'} — {why}")
    import asyncio

    reg = ProviderRegistry(Config(os.getcwd()))
    try:
        asyncio.run(reg.refresh())
    except Exception:
        pass
    usable = [(p.name, len(reg.models.get(p.id, []))) for p in reg.connected() if reg.models.get(p.id)]
    silent = [p.name for p in reg.connected() if not reg.models.get(p.id)]
    print(
        f"{ok if usable else bad} providers utilisables : "
        + (", ".join(f"{n} ({c} modèles)" for n, c in usable) or "aucun")
    )
    # Ollama local est sondé par défaut : absent, ce n'est pas une anomalie à signaler.
    silent = [n for n in silent if not (n == "Ollama (local)" and not _ollama_configured(reg))]
    if silent:
        print(f"{warn} configurés mais injoignables ou sans modèle : {', '.join(silent)}")
    if not usable:
        code = 1
        print("    → ajoutez une clé (GROQ_API_KEY, OPENROUTER_API_KEY…) dans ~/.env ou via /provider")
    print(f"  configuration : {config_dir()}")
    import json as _json

    for cfg in (config_dir() / "config.json", Path.cwd() / ".phanos" / "config.json"):
        if cfg.is_file():
            try:
                if not isinstance(_json.loads(cfg.read_text(encoding="utf-8")), dict):
                    raise ValueError("un objet JSON {…} est attendu")
            except _json.JSONDecodeError as exc:
                code = 1
                print(f"{bad} {cfg} invalide, ignoré : JSON invalide ligne {exc.lineno}, colonne {exc.colno}")
            except (OSError, ValueError) as exc:
                code = 1
                print(f"{bad} {cfg} invalide, ignoré : {exc}")
    print(f"  données       : {data_dir()}")
    msg = check_for_update(force=True)
    print(f"{warn if msg else ok} mises à jour : {msg or 'à jour (ou vérification impossible)'}")
    return code


def _ollama_configured(reg: Any) -> bool:
    """Ollama local compte comme configuré s'il a une clé ou une entrée `provider.ollama` dans la config."""
    spec = reg.specs().get("ollama")
    return bool(spec and reg.key_for(spec)) or "ollama" in reg.config.custom_providers()
