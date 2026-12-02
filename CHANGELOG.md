# Changelog

## Non publié

### Vérification et fiabilité
- `phanos verify` : vérification sans modèle, en copies temporaires, avec isolation annoncée.
- `-p --prove` : échec avant, réussite après, fichiers de preuve inchangés (`--protect` couvre aussi les fichiers ignorés).
- Noms d'outils inventés ramenés au bon outil sans élargir les permissions ; échec identique non rejoué ; arrêt après
  des échecs répétés ; limites de débit annoncées. Banc `bench/run.py` : aucun gain mesurable démontré à ce jour.
- Sécurité : `upgrade` n'installe plus depuis PyPI (nom non publié, usurpable).
- Sécurité, changement de comportement : `phanos serve` exige toujours un jeton (affiché au démarrage s'il
  n'est pas fourni).
- Documentation en anglais, `README.fr.md`, `SECURITY.md`, `CONTRIBUTING.md`, modèle de menace.

### Ajouté
- Diagnostics LSP : après une écriture, les erreurs du serveur de langage installé (pyright, ruff,
  typescript-language-server, gopls, rust-analyzer, clangd) sont renvoyées au modèle.
- `/theme` : thèmes sombre, clair et contraste, enregistrés dans la configuration.
- Images jointes : `@capture.png` ou image glissée dans le terminal, transmise aux modèles avec vision ;
  repli automatique en texte (avec avis) pour les autres.
- Outil `websearch` : Brave Search ou Tavily avec clé, DuckDuckGo sans clé ; accord demandé par défaut.
- Hooks complets : événements `SubagentStop`, `Notification`, `PreCompact`, `SessionStart`, `SessionEnd`,
  sortie JSON (`continue`, `systemMessage`, `decision`, `hookSpecificOutput`), relance par un hook `Stop`,
  exécution en parallèle.
- MCP : prompts (commandes `/serveur:prompt`) et ressources (`list_mcp_resources`, `read_mcp_resource`).
- `phanos -p` : sortie standard limitée à la réponse finale, `--output-format text|json|stream-json`,
  `--agent`, `--max-turns`, entrée standard ajoutée à l'invite.
- Agents : champ `model` (fournisseur/modèle), champ `disable`, `tools` au format opencode et `Bash(...)`.
- Agents personnalisés : fichiers Markdown de `.phanos/agents/`, `.claude/agents/`, `.opencode/agent/`
  ou `~/.config/phanos/agents/` (en-tête `description`, `mode`, `tools`, `max_steps`, `temperature` ;
  formats de `tools` en ligne, liste YAML ou dict opencode). Un sous-agent sans outil d'écriture est en
  lecture seule ; l'outil `task` ne propose que les sous-agents disponibles. `/agents` les liste,
  `/agent nom` change d'agent principal. Les agents intégrés ne sont jamais remplacés.
- Hooks : commandes shell déclenchées par les événements `PreToolUse`, `PostToolUse`, `UserPromptSubmit`
  et `Stop`, au format Claude Code, lues depuis `~/.config/phanos/config.json` seulement (un dépôt cloné
  n'exécute rien). Code de sortie 2 : l'action est bloquée et l'erreur transmise au modèle ; un `matcher`
  (regex) cible les outils ; JSON de contexte sur l'entrée standard. `/hooks` les liste.
- Serveurs MCP réels : stdio et HTTP « streamable » (réponses JSON ou SSE, session), formats `mcpServers`
  (Claude Code) et `mcp` (opencode), `.mcp.json` de projet soumis à `/mcp approve`, accord demandé avant chaque
  outil (`permission.mcp`), `/mcp`, `/mcp restart`. Auparavant `/mcp` n'affichait qu'une liste vide.
- Menu des commandes à la frappe de `/` : descriptions, ↑↓, Tab complète, Entrée exécute la commande surlignée, Échap ferme.
- Commandes personnalisées : fichiers Markdown de `.phanos/commands/`, `.claude/commands/`, `.opencode/command/`
  ou `~/.config/phanos/commands/` (`description:` en en-tête, `$ARGUMENTS`, `$1`…, sous-dossiers en `/dossier:nom`).
- `/usage`, `/cost`, `/context`, `/permissions`, `/config`, `/review`, `/memory`, `/doctor`.
- Interface sans emojis : symboles monochromes uniquement.

### Sécurité
- Commandes jugées en lecture seule à tort et exécutées sans accord : `sed e`, `uniq` à deux opérandes,
  `file -C`, `sort --compress-program`, `git branch -D` groupé, `ps e`.
- `.phanos/config.json` d'un projet ne peut plus assouplir les permissions de l'utilisateur (la règle la
  plus stricte l'emporte, motif par motif).
- Un `.env` versionné dans le dépôt n'est plus lu pour les clés d'API.
- L'empreinte d'approbation d'un serveur MCP couvre tout sa définition (environnement, en-têtes).

### Corrigé
- `phanos -p --output-format json "question"` : la question n'est plus prise pour un dossier de projet.
- Groq rejetait toute la réponse quand le modèle nommait mal un argument (`path` au lieu de `filePath`) :
  schéma tolérant, alias acceptés, paramètres requis vérifiés par l'outil. Un appel d'outil mal formé
  (outil inventé) est relancé au lieu d'arrêter le tour.
- `edit` : en cas d'échec, le passage le plus proche du fichier et les différences sont montrés au modèle ;
  l'indication « déjà appliquée » ne se déclenche plus pour un `newString` très court.
- `glob` et `grep` sans ripgrep respectent le `.gitignore` (fichiers générés et dépendances exclus).
- `/undo` sur un instantané élagué supprimait les fichiers récents avant d'échouer : intégrité vérifiée d'abord.
- Éditions parallèles d'un même fichier : plus de modification perdue ; refus si le fichier change
  pendant la demande d'accord.
- Compaction : `/undo` ne défait plus le travail des tours résumés ; une demande unique n'est plus perdue.
- `bash` annulé : plus de processus orphelins. `read` sur un très gros fichier : lecture en flux.
- `/memory` et F4 ne plantent plus quand l'éditeur externe ne peut pas être lancé.
- Les fichiers joints avec `@` comptent comme lus : l'agent peut les modifier directement.
- Titre de session sans le contenu des pièces jointes ; chemins affichés relatifs au projet.
- `phanos -p` : erreurs lisibles, code de retour non nul, aide si aucun provider ; `-c` et `-s` reprennent la session.
- `phanos doctor` vérifie que les providers répondent et compte leurs modèles.
- Sélecteur de modèles : filtre au clavier (plusieurs mots), Entrée valide ; modèles audio, voix et filtres exclus.
- `/provider` : Entrée enregistre, erreur de connexion explicite.
- Fenêtre de permission : touches o / t / n.
- Libellés des outils et du spinner en français.
- Modèles sans appels d'outils (ex. `groq/allam-2-7b`) : repli automatique en simple discussion au lieu d'une erreur 400.
- `upgrade --help` et `doctor --help` affichent l'aide au lieu d'exécuter la commande.
- `phanos -p` : code de retour 1 si une action est refusée ; résumés d'outils lisibles.
- Outil `glob` : `**/*.py` trouve aussi les fichiers à la racine (et `src/**/*.py` ceux de `src/`).
- Outil `webfetch` : titre de page séparé, listes conservées, plus de « - » parasite venant de `<link>`.
- Outil `webfetch` : une image ou un fichier binaire n'est plus déversé dans la conversation (résumé du type et de la taille). Téléchargement plafonné à 5 Mo.
- Outil `read` : lecture au-delà de la fin signalée (au lieu de « fichier vide ») ; `write` sur un dossier : message explicite.
- Outil `bash` : une commande qui lance un processus en arrière-plan (`… &`) rend la main tout de suite au lieu d'attendre sa fin.
- Outils `edit`, `multiedit`, `write` : les fichiers en fins de ligne Windows (CRLF) le restent au lieu d'être convertis en entier.
- Outils `grep` et `glob` : chemins relatifs au projet et message clair pour une expression régulière invalide.
- Outil `read` : une ligne très longue tronquée indique combien de caractères manquent.
- Outil `write` : refuse d'écraser un fichier modifié depuis sa dernière lecture (vos changements faits pendant la session sont préservés).
- Outils `read` et `bash` : `offset`, `limit`, `timeout` non numériques donnent une erreur claire ; un délai négatif ou trop court est relevé à 1 s.
- Un fichier de session corrompu est ignoré au lieu de faire planter `phanos --sessions`.
- Outils `glob`, `grep`, `list` : message clair si le dossier n'existe pas ou désigne un fichier.
- Sécurité : `git branch -D`, `rg --pre`, `--output` et `tree -o` ne sont plus autorisés sans demander. `echo $VARIABLE` non plus (fuite de clés).
- Une configuration JSON invalide est signalée (fichier, ligne, colonne) au lieu d'être ignorée en silence. `phanos doctor` la signale aussi (code de sortie 1).
- Permissions : `"Deny"` / `"DENY"` sont reconnus ; une valeur inconnue vaut `ask`.
- `webfetch` : « Toujours » n'autorise que le site concerné, plus tout le réseau.
- Interface : menu des commandes à la frappe de `/` (descriptions, ↑↓, Tab pour compléter, Entrée exécute la commande surlignée, Échap ferme) ; nouvelles commandes `/usage`, `/cost`, `/context`, `/permissions`, `/config`.
- Interface : une demande tapée avant la fin de la découverte des providers est mise en attente puis envoyée (elle restait bloquée sur « Igniting… »).
- awk/sed dans un enchaînement `|` autorisés quand le programme ne fait que transformer le texte (ni `system`, `getline`, `ENVIRON`, redirection, `sed -i`, `w`/`e`, `awk -f`) ; instantanés conservés pour un disque débranché.
- Mode `-p` sans terminal : une action refusée renvoie au modèle une explication et il peut retenter avec des commandes simples ; `;`, `2>/dev/null`, `2>&1`, `--no-pager` et `echo` seul acceptés dans les chaînes sûres.
- Enchaînements `&&` de commandes sûres autorisés ; enchaînements `|` vers des filtres sûrs (`sort`, `head`, `grep`, `wc`…) autorisés quand chaque morceau l'est ; `sort -o` demande l'accord.
- Diagnostic système sans demande : `df`, `free`, `ps`, `uptime`, `lsblk`, `systemctl status`, `ip a`… (lecture seule) ; `grep` accepte un fichier unique ; `glob` comprend `./` et les chemins absolus ; listes envoyées en texte JSON acceptées.
- Sécurité : « Toujours » sur une commande destructrice (`rm`, `sudo`, `git push`…) ou dont le 2e mot est une option (`rm -rf build`) n'autorise que cette commande exacte, plus un préfixe (`rm -rf*` autorisait `rm -rf /`).
- Sécurité : `webfetch` suit les redirections lui-même et redemande l'autorisation quand elles changent d'hôte (un site autorisé ne peut plus renvoyer vers un autre domaine ou une adresse locale sans accord).
- `bash` : une partie de la sortie pouvait être perdue ou écrasée sur les commandes bavardes (lecture qui déplaçait la position d'écriture de la commande) ; corrigé avec une lecture positionnelle.
- Configuration : une clé de mauvais type (`"model": 123`…) est signalée sur stderr au lieu d'être ignorée en silence.
- Sécurité : `list` affiche les liens symboliques sans les suivre (un lien vers `/` exposait l'arborescence système sans demander `external_directory`).
- `read`/`edit` : les fichiers en Latin-1/Windows-1252 sont lus correctement et réécrits dans leur encodage (les accents ne sont plus remplacés par �). Idem pour `grep` sans ripgrep, qui ignore aussi les binaires.
- `glob` : `*` ne traverse plus les dossiers (`src/*.py` ne renvoie plus `src/sub/b.py`) ; `**` reste récursif. Les accolades `*.{ts,tsx}` sont reconnues (aussi pour `include` de `grep` sans ripgrep).
- `bash` : la sortie gardée en mémoire est bornée (début + fin), une commande très bavarde ne sature plus la RAM.
- Sécurité : écrire hors du dossier du projet (`write`, `edit`, `multiedit`) demande l'accord `external_directory`, même si `edit` est en `allow`.
- Sécurité : un identifiant de session (`-s`, API) ne peut plus contenir `../` pour lire ou écrire hors du dossier des sessions.
- Sécurité : `phanos serve` refuse les requêtes venant d'un navigateur (en-tête `Origin`) et, sans jeton, tout `Host` non local (protection CSRF et DNS rebinding).
- Sécurité : `phanos upgrade` (pip) et la vérification de mises à jour suivent la source réelle de l'installation (git…) au lieu d'un nom PyPI non réservé.
- `phanos` et `phanos -p` : avertissement si le modèle demandé (`-m`) ou configuré est introuvable, au lieu d'en changer en silence.
- Sécurité : lire, chercher ou lister hors du dossier du projet demande une autorisation (`external_directory`) ; `env` (qui affiche les clés d'API) n'est plus autorisé sans demande.
- Sécurité : une commande autorisée d'office (`cat`, `ls`, `git status`…) ne couvre plus une commande chaînée (`;`, `&&`, `|`, `$(…)`), redirigée, destructrice (`find -delete`) ou visant un chemin hors du projet : elle est demandée. « Toujours » sur un dossier externe n'autorise plus tous les autres.
- Sécurité : `.phanos/config.json` d'un projet ne peut plus s'accorder de permissions (`allow` ignoré) ni déclarer de `provider` (qui aurait pu détourner vos clés d'API) ; il peut toujours durcir les règles et choisir un modèle.
- Sécurité : sessions enregistrées en privé (dossier 700, fichiers 600) au lieu d'être lisibles par les autres comptes de la machine.
- `phanos -p` lit l'invite sur l'entrée standard (`echo … | phanos -p`) ; `phanos doctor` sans codes couleur hors terminal.
- `-s` avec une session inconnue ne crée plus une session à ce nom (erreur, code 1) ; dossier de projet inexistant refusé (code 2), y compris par `phanos serve`.
- `phanos --models` redirigé (`| grep`, fichier) : une ligne par modèle, sans logo ni couleurs.

## 0.2.0 — 2026-12-01

### Ajouté
- Sessions : reprise avec historique, liste (`F3`, `/sessions`), renommage, bifurcation, suppression,
  export Markdown/JSON (`/export`, `phanos --export`).
- Menu d'options sur chaque message : copier, modifier et renvoyer, revenir, bifurquer, exporter.
- `/undo` et `/redo` restaurent aussi les fichiers grâce à des instantanés git séparés.
- Saisie : `!commande`, `@fichier`, complétion des commandes et des chemins, `$EDITOR` (`F4`).
- Panneau latéral (`ctrl+b`) : occupation du contexte, tokens, coût, fichiers modifiés, tâches.
- Outil `multiedit` (remplacements multiples atomiques).
- Prompt système réécrit : ton, autonomie, gestion des tâches, conventions, git, sécurité.
- Relances automatiques des appels LLM (429/5xx, `Retry-After`, coupures réseau) et calcul du coût.
- `phanos serve` : API HTTP locale (JSON + SSE) avec jeton.
- `phanos upgrade`, `phanos uninstall [--purge]`, `phanos doctor`, vérification quotidienne des mises à jour.
- `install.sh`, intégration continue, tests (moteur, outils, instantanés, serveur, CLI).

### Corrigé
- L'usage en tokens n'est plus compté deux fois quand le provider le renvoie plusieurs fois.
- `/redo` signale correctement les fichiers rétablis.
- Les sessions vides ne s'accumulent plus.

## 0.1.0
- Première version : moteur agentique maison, TUI Textual, phénix Braille animé, multi-providers.
