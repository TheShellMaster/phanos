# Phanos

[English](README.md) | Français

Phanos est un agent de développement IA qui tourne dans le terminal. Il lit le code, le modifie,
lance des commandes, gère une liste de tâches et vous rend la main, en s'appuyant sur les modèles
de votre choix (Groq, OpenRouter, OpenAI, Ollama, ou toute API compatible OpenAI).

Le moteur agentique est écrit en Python et n'a aucune dépendance à un serveur externe : une seule
commande, `phanos`, et un phénix animé pour vous tenir compagnie.

## Installation

Prérequis : Linux ou macOS, Python 3.11 ou plus (installé automatiquement par `uv` si besoin), `git`
recommandé.

```sh
git clone https://github.com/TheShellMaster/phanos.git
cd phanos && ./install.sh
```

Le script installe [uv](https://docs.astral.sh/uv/) s'il est absent, puis Phanos comme outil isolé
(`uv tool install`). Depuis un clone, l'installation est éditable : `phanos upgrade` fait un `git pull`.

Vérifiez ensuite l'installation :

```sh
phanos doctor
```

### Clés API

Phanos lit les clés dans l'environnement ou dans `~/.env` : `GROQ_API_KEY`, `OPENROUTER_API_KEY`,
`OPENAI_API_KEY`, `OLLAMA_API_KEY`… Vous pouvez aussi les saisir dans l'application avec `/provider`
(elles sont alors stockées dans `~/.config/phanos/`, en permissions 600). Ollama local est détecté
automatiquement.

## Vérifier un changement

`phanos verify --prove "CMD" [--base REF] [--protect MOTIF] [--json] [DOSSIER]` vérifie le travail de n'importe quel agent ou personne, sans modèle : la commande doit échouer sur la révision de base et réussir sur l'état actuel, tests inchangés. Copies temporaires, sans réseau quand `bwrap` ou `unshare` fonctionne ; le rapport dit l'isolation appliquée. Codes : 0 vérifié, 3 non vérifié, 4 vérification invalide. « Vérifié » signifie seulement que la commande a réussi dans ces conditions : le code jugé peut encore forcer un succès.

## Utilisation

```sh
phanos                 # dans le dossier du projet
phanos ~/mon/projet    # ou en indiquant le dossier
phanos -c              # reprendre la dernière session
phanos -s ses_…        # reprendre une session précise
```

### Sans interface (scripts, CI)

```sh
phanos -p "corrige le test qui échoue"      # actions qui modifient le projet refusées
cat erreur.log | phanos -p                   # invite lue sur l'entrée standard
phanos -y -p "corrige le test qui échoue"   # tout autoriser (dossiers de confiance)
```

La sortie standard ne contient que la réponse finale ; la progression va sur la sortie d'erreur.
Options : `--output-format text|json|stream-json` (JSON : résultat, session, coût ; stream-json : un
événement par ligne), `--agent nom`, `--max-turns n`.

Code de retour : `0` succès, `1` erreur ou action refusée, `2` aucun provider configuré.

| Saisie | Effet |
|---|---|
| texte libre | demande à l'agent |
| `@chemin` | joint un fichier ou un dossier (complétion avec →) |
| `@image.png` ou image glissée | transmise aux modèles avec vision (5 Mo maximum) |
| `!commande` | exécute une commande shell et l'ajoute au contexte |
| `/commande` | commande interne (complétion avec →), `/help` pour la liste |

### Raccourcis

| Touche | Action |
|---|---|
| `Tab` | bascule entre l'agent **build** (modifie) et **plan** (lecture seule) |
| `Échap` | interrompt la génération |
| `ctrl+z` | annule le dernier tour, fichiers compris |
| `ctrl+b` | panneau latéral : contexte, tokens, coût, fichiers modifiés, tâches |
| `ctrl+o` | détails des outils |
| `ctrl+n` / `F3` | nouvelle session / liste des sessions |
| `F2` | choix du modèle |
| `F4` | rédiger le message dans `$EDITOR` |
| `@fichier` | joindre un fichier ou un dossier |
| `!commande` | lancer une commande shell |
| `/` | liste des commandes |

Un clic sur un message ouvre ses options : copier, modifier et renvoyer, revenir à ce point,
bifurquer dans une nouvelle session, exporter.

### Commandes

`/model` `/models` `/free` `/agent` `/agents` `/hooks` `/mcp` `/provider` `/connect` · `/new` `/sessions`
`/resume` `/rename` `/fork` `/clear` · `/undo` `/redo` `/compact` · `/copy` `/export` · `/todo` `/details`
`/status` `/usage` `/cost` `/context` `/permissions` `/config` `/review` `/memory` `/doctor` · `/init`
`/editor` `/help` `/exit`

### Annuler sans risque

Avant chaque demande, Phanos prend un instantané du projet dans un dépôt git séparé
(`~/.local/share/phanos/snapshots/`) qui ne touche jamais à votre propre dépôt. `/undo` retire le
dernier tour **et** restaure les fichiers créés, modifiés ou supprimés ; `/redo` le rétablit.

## Commandes personnalisées

Un fichier `.phanos/commands/test.md` (ou `.claude/commands/`, `.opencode/command/`, `~/.config/phanos/commands/`)
devient la commande `/test`. `$ARGUMENTS` reçoit le texte tapé après la commande :

```markdown
---
description: Lancer les tests et corriger
---
Lance les tests de $ARGUMENTS et corrige les échecs.
```

## Agents et sous-agents

Phanos fournit quatre agents intégrés : **build** (lit et modifie), **plan** (lecture seule),
et les sous-agents **general** et **explore**. `Tab` bascule entre build et plan ; `/agent nom`
choisit un agent principal, `/agents` liste tout.

Un agent personnalisé est un fichier Markdown dans `.phanos/agents/`, `.claude/agents/`,
`.opencode/agent/` ou `~/.config/phanos/agents/` :

```markdown
---
description: Relit le code et signale les défauts
mode: subagent            # primary | subagent | all (subagent par défaut)
tools: read, grep, glob   # ou liste YAML, ou dict opencode (read: true)
max_steps: 20
temperature: 0.2
model: groq/llama-3.3-70b-versatile   # facultatif : fournisseur/modèle
---
Vous êtes un relecteur exigeant…
```

Le corps devient les instructions de l'agent. Un sous-agent sans aucun outil d'écriture est
automatiquement en lecture seule. Les sous-agents sont lançables par l'agent principal via l'outil
`task`. Les agents intégrés ne peuvent pas être remplacés.

## Hooks

Des commandes shell déclenchées par les événements du moteur, au format Claude Code, déclarées sous
la clé `hooks` de `~/.config/phanos/config.json` uniquement (un dépôt cloné ne peut donc rien exécuter
à l'ouverture). `/hooks` liste ceux qui sont configurés.

```json
{
  "hooks": {
    "PreToolUse": [{"matcher": "bash|edit", "hooks": [{"type": "command", "command": "./verif.sh"}]}],
    "PostToolUse": [{"matcher": "edit", "hooks": [{"type": "command", "command": "ruff format -q ."}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "journal.sh"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "notify-send Phanos 'Tour terminé'"}]}]
  }
}
```

Événements : `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, `SubagentStop`, `Notification`,
`PreCompact` (`manual`/`auto`), `SessionStart` (`startup`/`resume`), `SessionEnd`. Les hooks d'un même
événement s'exécutent en parallèle.

La commande reçoit un objet JSON sur l'entrée standard (`hook_event_name`, `cwd`, `session_id`,
`tool_name`, `tool_input`, `tool_response`, `prompt`… selon l'événement) et les variables
`PHANOS_PROJECT_DIR` / `CLAUDE_PROJECT_DIR`. Un code de sortie 2 bloque l'action et transmet la sortie
d'erreur au modèle ; un autre code non nul est signalé à l'utilisateur. Une sortie JSON est comprise :
`continue: false`, `systemMessage`, `decision: "block"` + `reason`, et `hookSpecificOutput`
(`permissionDecision` allow/deny/ask pour PreToolUse, `additionalContext`). Un hook `Stop` qui bloque
relance l'agent avec sa raison (8 relances au plus).

## Serveurs MCP

Déclarez-les dans `~/.config/phanos/config.json`, au format Claude Code (`mcpServers`) ou opencode (`mcp`) :

```json
{
  "mcpServers": {
    "fichiers": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
    "distant": {"type": "http", "url": "https://exemple.com/mcp", "headers": {"Authorization": "Bearer ${MON_TOKEN}"}}
  }
}
```

Leurs outils apparaissent sous le nom `<serveur>_<outil>` et demandent l'accord avant chaque usage
(`"permission": {"mcp": "allow"}` pour ne plus demander). Un `.mcp.json` à la racine du projet est lu aussi,
mais ses serveurs ne démarrent qu'après `/mcp approve <nom>` : lancer un serveur, c'est exécuter son code.
`/mcp` affiche l'état de chaque serveur, ses outils, prompts et ressources, `/mcp restart` les relance.
Les prompts d'un serveur deviennent des commandes `/serveur:prompt` ; l'agent lit ses ressources avec
`list_mcp_resources` et `read_mcp_resource`.

## Outils de l'agent

`bash`, `read`, `write`, `edit`, `multiedit` (plusieurs remplacements atomiques), `glob`, `grep`,
`list`, `todowrite`/`todoread`, `webfetch`, `websearch` (Brave ou Tavily si `BRAVE_API_KEY` /
`TAVILY_API_KEY` est défini, DuckDuckGo sinon), et `task` (sous-agent d'exploration). Les actions
sensibles demandent une autorisation (une fois, toujours, ou refus) ; l'agent **plan** ne peut pas
éditer de fichiers (une commande shell qu'il propose et que vous acceptez peut en revanche modifier le système).

Les commandes qui ne font que lire passent sans demander : `ls`, `cat`, `git status`…, et le
diagnostic système (`df`, `free`, `ps`, `uptime`, `lsblk`, `systemctl status`, `ip a`…), y compris
enchaînées par `&&`, `;` ou suivies de `| sort | head | grep | wc` ou d'un `awk`/`sed` qui ne fait
que transformer le texte. Vous pouvez donc demander
« fais un bilan de santé de ma machine » ; tout ce qui modifie le système attend votre accord.

```sh
phanos -p "Combien de place reste-t-il sur le disque ?"   # sans interface
```

### Diagnostics du langage (LSP)

Après chaque `write`, `edit` ou `multiedit`, Phanos interroge le serveur de langage du fichier s'il est
installé (`pyright-langserver` ou `ruff server` pour Python, `typescript-language-server`, `gopls`,
`rust-analyzer`, `clangd`) et renvoie ses erreurs au modèle, qui peut les corriger aussitôt. Rien n'est
installé par Phanos ; un serveur absent ou défaillant est simplement ignoré. Désactivation :
`"lsp": false` dans la configuration, ou `PHANOS_NO_LSP=1`.

### Thème

`/theme` liste les thèmes, `/theme clair` (ou `sombre`, `contraste`) l'applique et l'enregistre.

## En ligne de commande

```sh
phanos --sessions                     # lister les sessions du dossier
phanos --export last -f md -o s.md    # exporter une session (md ou json)
phanos --models                       # modèles disponibles
phanos upgrade                        # mise à jour
phanos uninstall [--purge]            # désinstallation (--purge : sessions et configuration)
phanos doctor                         # diagnostic
```

Phanos vérifie au plus une fois par jour si une mise à jour existe et l'indique au démarrage
(désactivable avec `PHANOS_NO_UPDATE_CHECK=1`).

## API locale

`phanos serve` expose le moteur en HTTP (JSON et flux SSE) pour piloter Phanos depuis un éditeur ou
un script. Il écoute sur `127.0.0.1:4317` ; Un jeton est toujours exigé (`Authorization: Bearer …`) :
`--token`, `PHANOS_SERVER_TOKEN`, ou un jeton tiré et affiché au démarrage. Écouter sur une autre
interface exige un jeton choisi par vous.

```sh
export PHANOS_SERVER_TOKEN="$(openssl rand -hex 24)"
phanos serve &
curl -s -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" -XPOST localhost:4317/sessions -d '{"title":"api"}'
curl -s -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" -XPOST localhost:4317/sessions/<id>/prompt -d '{"text":"explique ce dépôt"}'
curl -N -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" localhost:4317/events
```

Routes : `GET /health`, `GET /models`, `GET|POST /sessions`, `GET|DELETE /sessions/{id}`,
`POST /sessions/{id}/prompt`, `POST /sessions/{id}/abort`, `GET /sessions/{id}/export?format=md|json`,
`POST /permissions/{id}`, `GET /events`.

## Configuration

| Emplacement | Contenu |
|---|---|
| `~/.config/phanos/` | clés saisies, providers personnalisés, préférences |
| `~/.local/share/phanos/` | sessions, instantanés, cache |
| `AGENTS.md` du projet | consignes lues par l'agent à chaque demande (`/init` le génère) |

Variables : `PHANOS_CONFIG_DIR`, `PHANOS_DATA_DIR`, `PHANOS_NO_UPDATE_CHECK`, `PHANOS_SERVER_TOKEN`.

## Développement

```sh
uv venv && uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/ruff check phanos tests && .venv/bin/ruff format phanos tests
```

| Module | Rôle |
|---|---|
| `phanos/engine/` | moteur : boucle agentique, outils, permissions, providers, instantanés, prompt système |
| `phanos/ui/` | interface Textual, modales, widgets (phénix, outils, panneau latéral) |
| `phanos/server.py` | API HTTP locale |
| `phanos/lifecycle.py` | mises à jour, désinstallation, diagnostic |

Sécurité : [SECURITY.md](SECURITY.md) et [modèle de menace](docs/threat-model.md) (en anglais).

## Licence

MIT, voir [LICENSE](LICENSE). © 2026 TheShellMaster.
