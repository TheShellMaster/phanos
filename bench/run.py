#!/usr/bin/env python3
"""Banc de fiabilité : cinq mini-tâches réelles, vérifiées par script.

    python bench/run.py [--model M] [--timeout 250] [--max-turns 8] [--pause 60] [--only a,b]

Chaque tâche tourne dans un dossier temporaire sous /tmp avec un PHANOS_DATA_DIR jetable.
Verdicts : OK, ECHEC (l'agent), FIN_KO (fichiers justes, session en erreur), HORS_DELAI, QUOTA ou RESEAU (fournisseur : exclus du taux de réussite).
Les journaux (stream-json) restent dans le dossier affiché à la fin.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _py(cwd: Path, code: str) -> bool:
    return subprocess.run([sys.executable, "-B", "-c", code], cwd=cwd, capture_output=True, timeout=20).returncode == 0


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


TASKS: list[tuple[str, dict[str, str], str, Callable[[Path], bool]]] = [
    (
        "correctif",
        {"calc.py": "def moyenne(valeurs):\n    return sum(valeurs) / (len(valeurs) - 1)\n"},
        "La fonction moyenne de calc.py renvoie un résultat faux. Corrige-la.",
        lambda d: _py(d, "from calc import moyenne; assert moyenne([2, 4, 6]) == 4"),
    ),
    (
        "creation",
        {},
        "Crée un fichier salut.py avec une fonction saluer(nom) qui renvoie 'Bonjour, <nom> !'.",
        lambda d: _py(d, "from salut import saluer; assert saluer('Ada') == 'Bonjour, Ada !'"),
    ),
    (
        "renommage",
        {
            "geo.py": "def aire(l, h):\n    return l * h\n",
            "main.py": "from geo import aire\n\nprint(aire(3, 4))\n",
        },
        "Renomme la fonction aire en surface dans tout le projet.",
        lambda d: (
            _py(d, "import geo, main; assert geo.surface(2, 5) == 10 and not hasattr(geo, 'aire')")
            and "aire(" not in _text(d / "main.py").replace("surface(", "")
        ),
    ),
    (
        "recherche",
        {
            "app/__init__.py": "",
            "app/reglages.py": "DELAI_CONNEXION = 37\n",
            "app/reseau.py": "from app.reglages import DELAI_CONNEXION\n",
        },
        "Trouve la valeur de DELAI_CONNEXION dans ce projet et écris uniquement ce nombre dans reponse.txt.",
        lambda d: _text(d / "reponse.txt").strip() == "37",
    ),
    (
        "inventaire",
        {"src/a.py": "", "src/b.py": "", "src/outils/c.py": "", "src/notes.md": ""},
        "Écris dans inventaire.txt les chemins relatifs de tous les fichiers .py du dossier src, un par ligne.",
        lambda d: (
            sorted(x.strip().removeprefix("./") for x in _text(d / "inventaire.txt").split())
            == ["src/a.py", "src/b.py", "src/outils/c.py"]
        ),
    ),
]

QUOTA = re.compile(r"HTTP 429|rate.?limit|quota|tokens per|requests per|HTTP 413|Request too large", re.I)
NETWORK = re.compile(r"connexion interrompue|HTTP 5\d\d|ConnectError|Aucun provider|HTTP 40[13]", re.I)


def analyse(log: str) -> dict:
    tools: dict[str, tuple[str, str, str]] = {}
    out = {"attente": 0, "refus_fournisseur": 0, "entree": 0, "sortie": 0, "erreur": ""}
    for line in log.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind, props = event.get("type"), event.get("properties") or {}
        part = props.get("part") or {}
        if kind == "message.part.updated" and part.get("type") == "tool":
            state = part.get("state") or {}
            tools[part.get("callID")] = (part.get("tool"), state.get("status"), str(state.get("error") or "")[:200])
        elif kind == "session.notice":
            message = str(props.get("message") or "")
            wait = re.search(r"nouvel essai dans (\d+) s", message)
            if wait:
                out["attente"] += int(wait.group(1))
            if message.startswith("Appel d'outil refusé par le fournisseur"):
                out["refus_fournisseur"] += 1
        elif kind == "session.usage":
            usage = props.get("usage") or {}
            out["entree"], out["sortie"] = int(usage.get("input") or 0), int(usage.get("output") or 0)
        elif kind == "message.updated" and (props.get("info") or {}).get("error"):
            out["erreur"] = str((props["info"]["error"].get("data") or {}).get("message"))
        elif event.get("type") == "result" and event.get("is_error"):
            out["erreur"] = out["erreur"] or str(event.get("result"))
    out["appels"] = [t[0] for t in tools.values()]
    out["appels_en_erreur"] = [f"{t[0]} : {t[2]}" for t in tools.values() if t[1] == "error"]
    return out


def run_task(task, args, logs: Path) -> dict:
    name, files, prompt, check = task
    with tempfile.TemporaryDirectory(prefix=f"phanos-bench-{name}-", dir="/tmp") as tmp:
        work, data = Path(tmp) / "projet", Path(tmp) / "data"
        work.mkdir()
        for rel, content in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(content, encoding="utf-8")
        env = {**os.environ, "PHANOS_DATA_DIR": str(data), "PHANOS_NO_UPDATE_CHECK": "1", "PYTHONPATH": str(REPO)}
        command = [sys.executable, "-m", "phanos._cli", "-y", "-m", args.model, "--max-turns", str(args.max_turns)]
        command += ["--output-format", "stream-json", "-p", prompt]
        log_path = logs / f"{name}.jsonl"
        start, expired = time.monotonic(), False
        with log_path.open("w") as log, (logs / f"{name}.err").open("w") as err:
            proc = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=err, start_new_session=True)
            try:
                proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                expired = True
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        info = analyse(log_path.read_text(encoding="utf-8"))
        info.update(tache=name, duree=round(time.monotonic() - start), delai_depasse=expired)
        error = info["erreur"] or ("" if expired else _text(logs / f"{name}.err")[-600:] if proc.returncode else "")
        if check(work):
            # Fichiers justes mais session coupée ou terminée en erreur : pas une réussite.
            verdict = "HORS_DELAI" if expired else "FIN_KO" if proc.returncode else "OK"
        elif QUOTA.search(error) or (expired and info["attente"] > args.timeout / 2):
            verdict = "QUOTA"
        elif NETWORK.search(error):
            verdict = "RESEAU"
        else:
            verdict = "ECHEC"
        info["verdict"] = verdict
        return info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="groq/openai/gpt-oss-120b")
    parser.add_argument("--timeout", type=int, default=250)
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--pause", type=int, default=60, help="secondes entre deux tâches (quota par minute)")
    parser.add_argument("--only", help="noms de tâches séparés par des virgules")
    args = parser.parse_args()
    selected = [t for t in TASKS if not args.only or t[0] in args.only.split(",")]
    logs = Path(tempfile.mkdtemp(prefix="phanos-bench-journaux-", dir="/tmp"))
    results = []
    for i, task in enumerate(selected):
        if i:
            time.sleep(args.pause)
        r = run_task(task, args, logs)
        results.append(r)
        print(
            f"{r['tache']:<11} {r['verdict']:<10} {r['duree']:>4} s  attente {r['attente']:>3} s  "
            f"{len(r['appels'])} appels ({len(r['appels_en_erreur'])} en erreur)  "
            f"refus fournisseur {r['refus_fournisseur']}  jetons {r['entree']}+{r['sortie']}",
            flush=True,
        )
        print(f"            outils : {', '.join(r['appels']) or '-'}")
        for line in r["appels_en_erreur"] + ([r["erreur"][:250]] if r["erreur"] else []):
            print(f"            ! {line}", flush=True)
    (logs / "resultats.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    judged = [r for r in results if r["verdict"] not in ("QUOTA", "RESEAU")]
    print(
        f"\nRéussite : {sum(r['verdict'] == 'OK' for r in judged)}/{len(judged)} jugées "
        f"({len(results) - len(judged)} écartées : quota ou réseau). "
        f"Durée {sum(r['duree'] for r in results)} s, jetons {sum(r['entree'] + r['sortie'] for r in results)}. "
        f"Journaux : {logs}"
    )
    return 0 if len(judged) == len(results) and all(r["verdict"] == "OK" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
