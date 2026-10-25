# 🔥 Phanos CLI (`phanos`)

**Phanos CLI** est un agent de développement IA en terminal (TUI) combinant :

1. **Avatar `PetitPhenix` en Braille Unicode Mobile** :
   - Dessin au trait fin 1-pixel creux (`16×4` caractères = `32×16` points Braille) avec dégradé de feu Phanos (`#FFE89E` → `#FFC247` → `#F0A92A` → `#E06C75`).
   - Animations organiques (`WINGS_UP`, `WINGS_DOWN`, `CREST_FLAME`, `BLINK_EYE`, `HEAD_LEFT`, `HEAD_RIGHT`, `TAIL_SWAY`) et locomotion horizontale fluide sur le terminal.
2. **Modèles Promo Gratuits 0$ & Multi-Providers** :
   - Accès natif aux outils `bash`, `read`, `write`, `edit`, `apply_patch`, `grep`, `glob`, `todowrite`, `task`, `webfetch`, LSP et MCP.
   - Accès immédiat et gratuit aux **modèles Promo Phanos (`0$`)** (`phanos/big-pickle`, `phanos/glm-5.3-flash-free`, `phanos/deepseek-v4.1-flash-free`, `phanos/mimo-v2.6-flash-free`, `phanos/nemotron-3-ultra-free`, `phanos/flint-40b-free`, `phanos/beam-free`) ainsi qu'aux providers externes (`nvidia`, `groq`, `openrouter`, `anthropic`, `openai`, etc.) via `/model` et `/provider`.
3. **Affichage d'Outils en Temps Réel & Spinner Étoilé** :
   - Puces d'outils `⏺` (`\u23FA`) clignotantes pendant l'exécution (`⏺ Bash(...)`, `⏺ Read(...)`, `⏺ Update(...)`, `⏺ Search(...)`) et connecteurs d'arborescence `  ⎿  ` (`\u23BF`) avec diffs colorés et expansion `ctrl+o`.
   - Spinner étoilé ping-pong `· ✢ ✳ ✶ ✻ ✽` avec verbes d'action dynamiques, chronomètre et compteur de tokens (`esc to interrupt · Xs · ↓ Y tokens`).
