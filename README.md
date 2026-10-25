# 🔥 Phanos CLI (`phanos`)

**Phanos CLI** est un agent de développement IA en terminal (TUI) fusionnant trois architectures :

1. **Avatar `PetitPhenix` en Braille Unicode Mobile (style Mistral Vibe)** :
   - Rendu sous-pixel en caractères Braille Unicode (`U+2800`..`U+28FF`, grille 2×4 points par cellule) avec dégradé de feu Phanos (`#FFE89E` → `#FFC247` → `#F0A92A` → `#E06C75`).
   - Animations organiques (`WINGS_UP`, `WINGS_DOWN`, `CREST_FLAME`, `BLINK_EYE`, `TAIL_SWAY`) et locomotion horizontale fluide sur le terminal (marche/plané au repos, vol rapide avec étincelles pendant que l'agent réfléchit ou exécute des outils).
2. **Noyau OpenCode Core & Modèles Promo Gratuits 0$ (`opencode serve`)** :
   - Propulsé par le moteur `opencode serve` (HTTP + SSE `/global/event`) donnant accès natif aux outils `bash`, `read`, `write`, `edit`, `apply_patch`, `grep`, `glob`, `todowrite`, `task`, `webfetch`, LSP et MCP sans réinventer la roue.
   - Accès immédiat et gratuit aux **modèles en promotion OpenCode Zen (`0$`)** (`opencode/big-pickle`, `opencode/glm-5.3-flash-free`, `opencode/deepseek-v4.1-flash-free`, `opencode/mimo-v2.6-flash-free`, `opencode/nemotron-3-ultra-free`, `opencode/flint-40b-free`, `opencode/beam-free`) ainsi qu'aux providers externes (`nvidia`, `groq`, `openrouter`, `anthropic`, `openai`, etc.) via `/model` et `/provider`.
3. **Affichage d'Outils en Temps Réel & Spinner Étoilé (style Claude Code)** :
   - Puces d'outils `⏺` (`\u23FA`) clignotantes pendant l'exécution (`⏺ Bash(...)`, `⏺ Read(...)`, `⏺ Update(...)`, `⏺ Search(...)`) et connecteurs d'arborescence `  ⎿  ` (`\u23BF`) avec diffs colorés et expansion `ctrl+o`.
   - Spinner étoilé ping-pong `· ✢ ✳ ✶ ✻ ✽` avec verbes d'action dynamiques, chronomètre et compteur de tokens (`esc to interrupt · Xs · ↓ Y tokens`).
