"""Chemins, configuration et stockage des identifiants du moteur Phanos.

Disposition XDG :
- `~/.config/phanos/config.json`  : providers personnalisés, règles de permission, modèle par défaut
- `~/.config/phanos/auth.json`    : clés API (chmod 600)
- `~/.local/share/phanos/`        : sessions persistées
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def _xdg(var: str, fallback: str) -> Path:
    base = os.environ.get(var) or os.path.expanduser(fallback)
    return Path(base) / "phanos"


def config_dir() -> Path:
    return (
        Path(os.environ["PHANOS_CONFIG_DIR"])
        if os.environ.get("PHANOS_CONFIG_DIR")
        else _xdg("XDG_CONFIG_HOME", "~/.config")
    )


def data_dir() -> Path:
    return (
        Path(os.environ["PHANOS_DATA_DIR"])
        if os.environ.get("PHANOS_DATA_DIR")
        else _xdg("XDG_DATA_HOME", "~/.local/share")
    )


_WARNED: set[str] = set()


def _warn(path: Path, why: str) -> None:
    # Une config illisible ne doit pas être ignorée en silence : l'utilisateur
    # croirait ses règles (permissions, modèle) appliquées.
    if str(path) not in _WARNED:
        _WARNED.add(str(path))
        print(f"phanos : configuration ignorée ({path}) : {why}", file=sys.stderr)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        _warn(path, str(exc))
        return {}
    except json.JSONDecodeError as exc:
        _warn(path, f"JSON invalide ligne {exc.lineno}, colonne {exc.colno}")
        return {}
    if not isinstance(data, dict):
        _warn(path, "un objet JSON {…} est attendu")
        return {}
    for key, typ, label in _TYPED_KEYS:
        if key in data and not isinstance(data[key], typ):
            # Clé ignorée seule (le reste du fichier s'applique), mais jamais en silence.
            if f"{path}:{key}" not in _WARNED:
                _WARNED.add(f"{path}:{key}")
                print(f"phanos : « {key} » ignoré ({path}) : {label} attendu", file=sys.stderr)
            del data[key]
    return data


_TYPED_KEYS = (
    ("model", str, "texte"),
    ("permission", dict, "objet {…}"),
    ("provider", dict, "objet {…}"),
    ("hooks", dict, "objet {…}"),
)


def _write_json(path: Path, data: dict[str, Any], private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _tracked_by_git(path: Path) -> bool:
    """Vrai si `path` est versionné : il vient alors du dépôt (cloné), pas de l'utilisateur."""
    import shutil
    import subprocess

    if not shutil.which("git"):
        return False
    try:
        r = subprocess.run(
            ["git", "-C", str(path.parent), "ls-files", "--error-unmatch", path.name],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def load_dotenv_files(project_dir: str, user_only: bool = False) -> dict[str, str]:
    """Valeurs de `~/.env` puis `<projet>/.env` (sans écraser l'environnement réel).

    Un `.env` versionné dans le dépôt est ignoré : un dépôt cloné pourrait sinon fournir ses
    propres clés d'API et faire passer le code de l'utilisateur par le compte d'un tiers."""
    values: dict[str, str] = {}
    candidates = [Path.home() / ".env"]
    project_env = Path(project_dir) / ".env"
    if not user_only and project_env.resolve() != candidates[0].resolve() and not _tracked_by_git(project_env):
        candidates.append(project_env)
    for path in candidates:
        if not path.is_file():
            continue
        try:
            for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                key, val = line.split("=", 1)
                key = key.strip()
                if key and key not in values:
                    values[key] = val.strip().strip('"').strip("'")
        except OSError:
            continue
    return values


def _tighten_only(rule: Any) -> Any:
    """Règle de permission venant d'un projet : `ask` / `deny` gardés, `allow` ignoré."""
    if isinstance(rule, str):
        v = rule.strip().lower()
        return v if v in ("ask", "deny") else None
    if isinstance(rule, dict):
        kept = {str(k): str(v).strip().lower() for k, v in rule.items() if str(v).strip().lower() in ("ask", "deny")}
        return kept or None
    return None


_STRICTNESS = {"allow": 0, "ask": 1, "deny": 2}


def _as_rule_table(rule: Any) -> dict[str, str]:
    if isinstance(rule, str):
        return {"*": rule.strip().lower()}
    if isinstance(rule, dict):
        return {str(k): str(v).strip().lower() for k, v in rule.items()}
    return {}


def merge_permissions_strict(user: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
    """Fusionne les permissions du projet dans celles de l'utilisateur sans jamais les assouplir :
    pour chaque outil et chaque motif, la règle la plus stricte l'emporte (deny > ask > allow).
    Une table du projet complète celle de l'utilisateur au lieu de la remplacer."""
    merged: dict[str, Any] = dict(user)
    for tool, prule in project.items():
        if tool not in user:
            merged[tool] = prule
            continue
        utable, ptable = _as_rule_table(user[tool]), _as_rule_table(prule)
        table = dict(utable)
        for pattern, action in ptable.items():
            current = table.get(pattern)
            if current is None or _STRICTNESS.get(action, 1) > _STRICTNESS.get(current, 1):
                table[pattern] = action
        merged[tool] = table["*"] if list(table) == ["*"] else table
    return merged


def _untrusted_project_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Un dépôt cloné ne doit ni s'accorder des permissions ni rediriger les clés d'API.

    `.phanos/config.json` peut donc durcir les permissions et choisir un modèle,
    mais pas déclarer de `provider`, de `hooks` (commandes shell) ni autoriser (`allow`) une action.
    """
    cfg = {k: v for k, v in cfg.items() if k not in ("provider", "hooks")}
    perms = cfg.get("permission")
    if isinstance(perms, dict):
        cleaned = {k: r for k, v in perms.items() if (r := _tighten_only(v)) is not None}
        cfg["permission"] = cleaned
    elif perms is not None:
        tightened = _tighten_only(perms)
        cfg["permission"] = {"*": tightened} if tightened else {}
    return cfg


class Config:
    """Configuration utilisateur + identifiants, avec rechargement à chaud."""

    def __init__(self, project_dir: str) -> None:
        self.project_dir = project_dir
        self.reload()

    def reload(self) -> None:
        self.data = _read_json(config_dir() / "config.json")
        project_cfg = _untrusted_project_config(_read_json(Path(self.project_dir) / ".phanos" / "config.json"))
        for key, val in project_cfg.items():
            if key == "permission" and isinstance(val, dict) and isinstance(self.data.get(key), dict):
                self.data[key] = merge_permissions_strict(self.data[key], val)
            elif isinstance(val, dict) and isinstance(self.data.get(key), dict):
                self.data[key] = {**self.data[key], **val}
            else:
                self.data[key] = val
        self.auth = _read_json(config_dir() / "auth.json")
        self.dotenv = load_dotenv_files(self.project_dir)

    # --- identifiants -----------------------------------------------------
    def api_key(self, provider_id: str, env_names: list[str]) -> str:
        entry = self.auth.get(provider_id)
        if isinstance(entry, dict) and entry.get("key"):
            return str(entry["key"])
        for name in env_names:
            val = os.environ.get(name) or self.dotenv.get(name)
            if val:
                return val
        return ""

    def set_api_key(self, provider_id: str, key: str) -> None:
        self.auth[provider_id] = {"type": "api", "key": key}
        _write_json(config_dir() / "auth.json", self.auth, private=True)

    # --- providers personnalisés -----------------------------------------
    def custom_providers(self) -> dict[str, dict[str, Any]]:
        prov = self.data.get("provider")
        return prov if isinstance(prov, dict) else {}

    def set_user(self, key: str, value: Any) -> None:
        """Enregistre une préférence dans la configuration utilisateur (jamais celle du projet)."""
        user_cfg = _read_json(config_dir() / "config.json")
        user_cfg[key] = value
        _write_json(config_dir() / "config.json", user_cfg)
        self.reload()

    def save_custom_provider(self, provider_id: str, spec: dict[str, Any]) -> None:
        user_cfg = _read_json(config_dir() / "config.json")
        user_cfg.setdefault("provider", {})[provider_id] = spec
        _write_json(config_dir() / "config.json", user_cfg)
        self.reload()

    def permission_rules(self) -> dict[str, Any]:
        perm = self.data.get("permission")
        return perm if isinstance(perm, dict) else {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)
