"""`phanos verify` : vérifie un changement (agent ou humain) par une commande, sans aucun modèle.

La commande doit échouer sur le commit de base et réussir sur l'état actuel du dossier (modifications
non commitées et nouveaux fichiers non ignorés compris). Les deux exécutions ont lieu dans des copies
temporaires neuves, sans dépôt `.git` ; le dossier de l'utilisateur est seulement lu.

Fichiers protégés : les tests, leur configuration, les fichiers cités par la commande et les motifs
`--protect`. Ceux qui existent dans la base doivent être identiques ; aucune configuration de test
(`conftest.py`, etc.) ni aucun fichier visé par `--protect` ne peut être ajouté.

Règle de reproduction : les fichiers de test NOUVEAUX (absents de la base, reconnus par leur nom ou
leur dossier, hors configuration) sont aussi copiés dans la base. Rien d'autre ne l'est : ni code
source, ni configuration, ni test modifié. Un ajout qui ferait réussir les tests à lui seul les fait
donc réussir aussi sur la base, et la vérification est déclarée invalide. Un fichier cité par la
commande qui manque à la base ainsi composée l'invalide également (l'échec initial ne prouverait rien).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from phanos.engine import proof

VERIFIED, NOT_VERIFIED, INVALID = proof.PROVEN, proof.NOT_PROVEN, proof.INVALID
_LINK, _SUBMODULE = "120000", "160000"
_VERDICTS = {VERIFIED: "vérifié", NOT_VERIFIED: "non vérifié", INVALID: "vérification invalide"}
LIMITS = [
    "Seul le code de sortie de la commande est jugé : le code vérifié peut le forcer "
    "(sys.exit(0), os._exit(0), lanceur de tests altéré à l'exécution), ce qui n'est pas détecté.",
    "La pertinence et la couverture des tests ne sont pas évaluées ; un test instable peut fausser le résultat.",
    "La cause de l'échec sur la base n'est pas analysée (lisez sa sortie).",
    "Les dépendances et outils installés hors du dépôt, et les variables d'environnement, sont ceux de la machine.",
]

# Une entrée : (mode git, contenu ou cible du lien).
Tree = dict[str, tuple[str, bytes]]


class Invalid(Exception):
    pass


def _env() -> dict[str, str]:
    """Environnement sans les variables GIT_* qui redirigeraient git vers un autre dépôt."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    command = ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(root), *args]
    env = {**_env(), "GIT_OPTIONAL_LOCKS": "0"}
    try:
        done = subprocess.run(command, input=data, capture_output=True, env=env, check=False)
    except OSError as exc:
        raise Invalid(f"git est indisponible ({exc.strerror or exc})") from exc
    if done.returncode != 0:
        raise Invalid(f"git {args[0]} a échoué : {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def _names(raw: bytes) -> list[str]:
    return [os.fsdecode(part) for part in raw.split(b"\0") if part]


def base_tree(root: Path, commit: str) -> tuple[Tree, list[str]]:
    """Contenu exact du commit (sans filtres ni attributs d'export) et sous-modules laissés de côté."""
    entries, submodules = [], []
    for line in _names(_git(root, "ls-tree", "-r", "-z", "--full-tree", commit)):
        meta, rel = line.split("\t", 1)
        mode, _, oid = meta.split()
        if mode == _SUBMODULE:
            submodules.append(rel)
        else:
            entries.append((rel, mode, oid))
    out = _git(root, "cat-file", "--batch", data="".join(f"{oid}\n" for _, _, oid in entries).encode())
    tree: Tree = {}
    pos = 0
    for rel, mode, _ in entries:
        end = out.index(b"\n", pos)
        size = int(out[pos:end].split()[2])
        tree[rel] = (mode, out[end + 1 : end + 1 + size])
        pos = end + size + 2
    return tree, submodules


def current_tree(root: Path) -> Tree:
    """État du dossier : fichiers suivis encore présents et nouveaux fichiers non ignorés."""
    tree: Tree = {}
    for rel in _names(_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")):
        path = root / rel
        # Un dossier remplacé par un lien symbolique : ses anciens fichiers comptent comme supprimés.
        if any((root / parent).is_symlink() for parent in Path(rel).parents):
            continue
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                tree[rel] = (_LINK, os.fsencode(os.readlink(path)))
            elif stat.S_ISREG(info.st_mode):
                tree[rel] = ("100755" if info.st_mode & 0o100 else "100644", path.read_bytes())
        except (FileNotFoundError, NotADirectoryError):
            continue
    return tree


def _write(tree: Tree, root: Path) -> None:
    root.mkdir()
    # Les liens en dernier : aucune écriture ne peut en traverser un et sortir de la copie.
    for rel, (mode, data) in sorted(tree.items(), key=lambda item: item[1][0] == _LINK):
        path = root / rel
        if not path.parent.resolve().is_relative_to(root.resolve()):
            raise Invalid(f"chemin qui sort de la copie par un lien symbolique : {rel}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode == _LINK:
            path.symlink_to(os.fsdecode(data))
        else:
            path.write_bytes(data)
            path.chmod(0o755 if mode == "100755" else 0o644)


def fingerprint(base: Tree, current: Tree) -> str:
    """Empreinte SHA-256 des différences (chemin, mode et contenu ; suppressions comprises)."""
    digest = hashlib.sha256()
    for rel in sorted(base.keys() | current.keys()):
        if base.get(rel) != current.get(rel):
            mode, data = current.get(rel, ("supprimé", b""))
            digest.update(os.fsencode(rel) + f"\0{mode}\0{hashlib.sha256(data).hexdigest()}\n".encode())
    return digest.hexdigest()


def _escapes(rel: str, target: str) -> bool:
    if os.path.isabs(target):
        return True
    resolved = os.path.normpath(os.path.join(os.path.dirname(rel), target))
    return resolved == ".." or resolved.startswith("../")


def isolation(work: Path) -> tuple[str, str, list[str]]:
    """(nom, description exacte, enveloppe) de la meilleure isolation qui fonctionne réellement ici."""
    candidates = [
        (
            "bwrap",
            "réseau coupé ; système de fichiers en lecture seule hors copie temporaire et /tmp privé "
            "(les sockets Unix locales restent joignables)",
            ["bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev"]
            + ["--proc", "/proc", "--tmpfs", "/tmp", "--bind", str(work), str(work), "--setenv", "TMPDIR", "/tmp"]
            + ["--"],
        ),
        ("unshare", "réseau coupé ; système de fichiers NON protégé", ["unshare", "--map-root-user", "--net", "--"]),
        ("unshare", "réseau coupé ; système de fichiers NON protégé", ["unshare", "--net", "--"]),
    ]
    for name, detail, prefix in candidates:
        if shutil.which(prefix[0]) is None:
            continue
        try:
            if subprocess.run([*prefix, "true"], capture_output=True, timeout=20, check=False).returncode == 0:
                return name, detail, prefix
        except (OSError, subprocess.SubprocessError):
            continue
    return "aucune", "réseau et système de fichiers accessibles à la commande", []


def _verify(report: dict, directory: Path, command: str, ref: str, extra: list[str], work: Path) -> tuple[int, str]:
    if not command.strip():
        raise Invalid("la commande de preuve est vide")
    root = Path(os.fsdecode(_git(directory, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
    sub = directory.resolve().relative_to(root)
    commit = _git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    report["base"]["commit"] = commit
    base, submodules = base_tree(root, commit)
    current = current_tree(root)
    report["empreinte_diff"] = fingerprint(base, current)
    if submodules:
        report["limites"].append(f"Sous-modules absents des copies : {', '.join(submodules)}.")

    cited = {os.path.relpath(p, root) for p in proof._named_in(command, root / sub)}
    cited = {rel for rel in cited if not rel.startswith("..")}
    protected = sorted(p for p in base if p in cited or proof.is_protected(p, extra))
    report["fichiers_proteges"] = protected
    changed = [p for p in protected if base[p] != current.get(p)]
    changed += [
        p for p in current if p not in base and (proof.is_config(p) or any(fnmatch.fnmatch(p, m) for m in extra))
    ]
    if changed:
        report["fichiers_interdits"] = sorted(changed)
        return NOT_VERIFIED, f"fichiers de preuve modifiés, supprimés ou ajoutés : {', '.join(sorted(changed)[:8])}"

    added = sorted(p for p in current if p not in base and proof.is_test(p))
    report["tests_ajoutes_a_la_base"] = added
    before_tree = {**base, **{p: current[p] for p in added}}
    missing = sorted(p for p in cited if p in current and p not in before_tree)
    if missing:
        raise Invalid(f"fichiers cités par la commande absents de la base : {', '.join(missing)}")

    name, detail, prefix = isolation(work)
    report["isolation"] = {"outil": name, "detail": detail}
    if name != "bwrap":
        # Sans système de fichiers en lecture seule, un lien sortant permettrait d'écrire hors copie.
        outside = sorted(
            rel
            for tree in (before_tree, current)
            for rel, (mode, data) in tree.items()
            if mode == _LINK and _escapes(rel, os.fsdecode(data))
        )
        if outside:
            raise Invalid(f"liens symboliques sortant du dépôt, refusés sans bwrap : {', '.join(outside[:5])}")
    runs = {}
    for key, tree in (("avant", before_tree), ("apres", current)):
        copy = work / key
        _write(tree, copy)
        cwd = copy / sub
        if not cwd.is_dir():
            if key == "avant":
                raise Invalid(f"le dossier {sub} n'existe pas dans la base")
            return NOT_VERIFIED, f"le dossier {sub} n'existe plus"
        run = runs[key] = proof.run_check(command, cwd, prefix=prefix, env=_env())
        report[f"code_{key}"], report[f"sortie_{key}"] = run.code, run.tail
        if key == "avant":
            if run.code == 0:
                raise Invalid("la commande réussit déjà sur la base")
            if run.code < 0 or run.code in (124, 126, 127) or run.code > 128:
                raise Invalid(f"sur la base, la commande est introuvable, interrompue ou trop longue (code {run.code})")
    if current_tree(root) != current:
        raise Invalid("le dossier a été modifié pendant la vérification")
    if runs["apres"].code != 0:
        return NOT_VERIFIED, f"la commande échoue sur l'état actuel (code {runs['apres'].code})"
    return VERIFIED, "la commande échoue sur la base et réussit sur l'état actuel"


def verify(directory: Path, command: str, ref: str = "HEAD", extra: list[str] | None = None) -> dict:
    report: dict = {
        "base": {"ref": ref, "commit": None},
        "empreinte_diff": None,
        "commande": command,
        "code_avant": None,
        "code_apres": None,
        "isolation": {"outil": "non appliquée", "detail": "la commande n'a pas été exécutée"},
        "fichiers_proteges": [],
        "fichiers_interdits": [],
        "tests_ajoutes_a_la_base": [],
        "limites": list(LIMITS),
    }
    try:
        with tempfile.TemporaryDirectory(prefix="phanos-verify-", ignore_cleanup_errors=True) as tmp:
            code, reason = _verify(report, directory, command, ref, extra or [], Path(tmp).resolve())
    except Invalid as exc:
        code, reason = INVALID, str(exc)
    except (OSError, ValueError) as exc:
        code, reason = INVALID, f"vérification impossible : {exc}"
    return {"verdict": _VERDICTS[code], "code": code, "motif": reason, **report}


def render(report: dict) -> str:
    if report["code"] != VERIFIED:
        used = report["isolation"]
        lines = [
            f"{report['verdict'].upper()} : {report['motif']}.",
            f"Isolation : {used['outil']} ({used['detail']}).",
        ]
        for key, label in (("avant", "base"), ("apres", "état actuel")):
            if report.get(f"sortie_{key}"):
                lines.append(f"Sortie ({label}, code {report[f'code_{key}']}) :\n{report[f'sortie_{key}']}")
        return "\n".join(lines)
    added = ", ".join(report["tests_ajoutes_a_la_base"]) or "aucun"
    lines = [
        "VÉRIFIÉ sous les conditions suivantes :",
        f"- commande : {report['commande']}",
        f"- base : {report['base']['commit']} ({report['base']['ref']}), code {report['code_avant']}",
        f"- état actuel : code {report['code_apres']}, empreinte du diff {report['empreinte_diff']}",
        f"- isolation : {report['isolation']['outil']} ({report['isolation']['detail']})",
        f"- fichiers protégés inchangés : {len(report['fichiers_proteges'])}",
        f"- nouveaux tests copiés dans la base : {added}",
        "- fichiers ignorés par git absents des copies",
        "Ce n'est pas une preuve que le code est correct. Non détecté :",
        *(f"- {limit}" for limit in report["limites"]),
        f"Sortie sur la base :\n{report['sortie_avant']}",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    from phanos.cli import FrenchParser

    parser = FrenchParser(
        prog="phanos verify",
        description="Vérifie un changement sans modèle : la commande doit échouer sur la base et réussir sur "
        "l'état actuel, dans des copies temporaires, fichiers de preuve inchangés.",
        epilog="Les nouveaux fichiers de test (hors configuration) sont aussi copiés dans la base pour y reproduire "
        "le bug. Les fichiers ignorés par git ne sont pas copiés.\n"
        "Codes : 0 vérifié, 3 non vérifié, 4 vérification invalide.",
    )
    parser.add_argument("project_dir", nargs="?", default=".", help="Dossier où lancer la commande (défaut : courant)")
    parser.add_argument("--prove", metavar="COMMANDE", required=True, help="Commande de preuve")
    parser.add_argument("--base", metavar="REF", default="HEAD", help="Commit de base (défaut : HEAD)")
    parser.add_argument(
        "--protect",
        action="append",
        default=[],
        metavar="MOTIF",
        help="Autres fichiers à ne pas modifier, chemin depuis la racine du dépôt (répétable)",
    )
    parser.add_argument("--json", action="store_true", help="Rapport JSON sur la sortie standard")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.project_dir):
        parser.error(f"dossier de projet introuvable : {args.project_dir}")
    report = verify(Path(args.project_dir), args.prove, args.base, args.protect)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render(report))
    return report["code"]
