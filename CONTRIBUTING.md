# Contributing

## Setup

```sh
uv venv && uv pip install -e ".[dev]"
```

## Checks

CI runs these on Python 3.11, 3.12 and 3.13:

```sh
.venv/bin/ruff check phanos tests
.venv/bin/ruff format --check phanos tests
.venv/bin/python -m pytest -q
```

Run `.venv/bin/ruff format phanos tests` to apply the formatting.

Tests use temporary configuration and data directories (`tests/conftest.py`); keep it that way so
they never touch a contributor's own files.

## Layout

| Path | Role |
|---|---|
| `phanos/cli.py`, `phanos/_cli.py` | command line |
| `phanos/engine/` | agent loop, tools, permissions, providers, snapshots, hooks, MCP, LSP, proof |
| `phanos/core/` | model catalogue |
| `phanos/ui/` | Textual interface |
| `phanos/server.py` | local HTTP API |
| `phanos/lifecycle.py` | updates, uninstall, diagnostics |

## Changes

- The interface, messages, code comments, commit messages and `CHANGELOG.md` are in French.
- Add or update tests for behaviour changes, and note user-visible changes in `CHANGELOG.md`.
- When documentation changes, update `README.md` and `README.fr.md`, and check every option,
  command and variable against the code.
- Changes to permissions, hooks, MCP, the server or `--prove` should also update
  [docs/threat-model.md](docs/threat-model.md).
- Never commit API keys or `.env` files.

Report vulnerabilities as described in [SECURITY.md](SECURITY.md). Contributions are under the
[MIT license](LICENSE).
