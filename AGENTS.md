# AGENTS.md

## What this repo is

- French marketing site for **Phanos**: `index.html` + `home.css` + `home.js` (homepage), `styles.css` (tokens, fonts, header/footer shared with the legal pages), `assets/`. No framework, no build.
- Lives on the `site` branch of the Phanos repo (the CLI code is on `main`). Deployable as-is on GitHub Pages (`.github/workflows/pages.yml`, `.nojekyll`) or Vercel (`vercel.json`, no build step). Keep every path relative so it works under a Pages sub-path.
- `cli/avatarcli.py`: a standalone, **zero-dependency** Python 3 terminal animation (the phoenix "avatar") demoed on the page and offered as a download. This is the only executable code.

## No toolchain — do not invent one

- There is **no `package.json`, no lockfile, no bundler, no linter/formatter, no tests, no CI besides the Pages deploy workflow, and no task runner**. Never run install commands (`npm install`, `pip install`) or scaffold tooling; nothing here is installed.
- The site is plain static files. Every asset path is relative, so opening `index.html` over `file://` works. To test in a browser over HTTP: `python3 -m http.server 8080` from the repo root.

## The only real developer commands

```bash
# Regenerate a CLI screenshot used by the site (all six captures are 832×464 px)
python3 cli/avatarcli.py --state hurle --seed 3 --cols 104 --rows 30 --scale 8 \
  --snapshot assets/img/cli-hurle.png
```

- `--cols 104 --rows 30 --scale 8` is what produces the existing 832×464 captures. The default is `--cols 120` (different aspect) — don't regenerate captures without those flags.
- Useful defaults: `--state` accepts only `dort|reveil|regarde|bat|hurle|vole`; `--time 1.8` (seconds simulated before a snapshot); `--scale 4`; seed falls back to `7` when `--seed` is omitted.
- Without `--snapshot` the CLI animates **forever** (Ctrl-C to stop). Use `--duration N` for a bounded run when testing changes.
- Syntax check for the CLI: `python3 -m py_compile cli/avatarcli.py`. That is the only automated verification available.
- No test suite exists. The "tests go green" copy on the page is product marketing, not this repo's state — verify changes by opening the page and running the CLI.

## CSS/JS wiring

- Motion uses `var(--ease)` only. Reveal: `home.js` adds `.js` on `<html>` and `is-in` on `.reveal` via IntersectionObserver; everything is gated on `reduceMotion` and mirrored in the `prefers-reduced-motion` block of `home.css`.
- CSP (`_headers`, `vercel.json`) forbids inline scripts: keep all JS in files.
- Tab data lives twice: static HTML for the default state, and `AVATAR` / `INSTALL` objects in `home.js`. Adding a tab means editing both.

## Housekeeping

- Typography: `--font` / `--mono` map to woff2 files in `assets/fonts/`, each preloaded via `<link rel="preload">` in `<head>` and declared in the `@font-face` block at the top of `styles.css`. Adding a weight means touching all three.
- `assets/img/cli-*.png` captures are **generated** — if you change the CLI's rendering, regenerate them or the site drifts from the script.
- `cli/avatarcli.py` is executable (755) and linked with `download` from `index.html`; keep the `#!/usr/bin/env python3` shebang.
