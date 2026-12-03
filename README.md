# Phanos

English | [Français](README.fr.md)

Phanos is an AI coding agent for the terminal. It reads and edits code, runs commands and keeps a
task list, using the model provider you choose. The agent engine is written in Python and runs in
the Phanos process.

The interface, `--help` output and messages are currently in French.

**There is no sandbox.** Approved commands run with your user's rights, and code is sent to the
provider you select. Read the [threat model](docs/threat-model.md) first.

## Install

Requirements: Linux or macOS (CI runs on Linux), Python 3.11 or later, `git` recommended (needed
for `/undo`). The package is not published on PyPI and the repository is private, so you need
access to it.

```sh
git clone https://github.com/TheShellMaster/phanos.git
cd phanos && ./install.sh
phanos doctor
```

`install.sh` installs [uv](https://docs.astral.sh/uv/) if it is missing (by piping its installer to
`sh`), then installs Phanos with `uv tool install` and Python 3.12. From a clone the install is
editable, and `phanos upgrade` runs `git pull --ff-only`. Outside a clone, the script installs from
`PHANOS_REPO` (git URL) at `PHANOS_REF` (default `main`).

### Providers and API keys

| Provider id | Key variable |
|---|---|
| `openrouter` | `OPENROUTER_API_KEY` |
| `groq` | `GROQ_API_KEY` |
| `openai` | `OPENAI_API_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `mistral` | `MISTRAL_API_KEY` |
| `deepseek` | `DEEPSEEK_API_KEY` |
| `gemini` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |
| `nvidia` | `NVIDIA_API_KEY` |
| `ollama-cloud` | `OLLAMA_API_KEY` |
| `ollama` (local, `127.0.0.1:11434`) | none required (`OLLAMA_LOCAL_KEY` optional) |

Keys come from `/provider` (stored in `~/.config/phanos/auth.json`, mode 600), the environment,
`~/.env`, or the project's `.env` if git does not track it. `/provider` also adds OpenAI-compatible
servers.

## Verify any change

`phanos verify --prove "CMD" [--base REF] [--protect PATTERN] [--json] [DIR]` checks work done by any agent or person, without any model: the command must fail on the base revision and pass on the current tree, with test files unchanged. It runs in temporary copies, without network when `bwrap` or `unshare` works; the report says which isolation was applied. Exit codes: 0 verified, 3 not verified, 4 invalid check. A verified verdict only means the command passed under the stated conditions: code under test can still force a success exit.

## Usage

```sh
phanos                      # in the current project
phanos ~/my/project         # or name the directory
phanos -m provider/model    # initial model
phanos -c                   # continue the last session of this directory
phanos -s ses_...           # resume a given session
```

### Without the interface

```sh
phanos -p "fix the failing test"        # actions that need approval: asked on a TTY, refused otherwise
cat error.log | phanos -p               # prompt read from standard input
phanos -y -p "fix the failing test"     # approve everything (trusted directories only)
```

Standard output carries the final answer; progress goes to standard error.

| Option (with `-p`) | Effect |
|---|---|
| `-y`, `--yes` | approve all actions; `deny` rules still apply |
| `--output-format text\|json\|stream-json` | answer only, one result object, or one JSON event per line |
| `--agent NAME` | primary agent (`build`, `plan`, or custom) |
| `--max-turns N` | maximum number of agent steps |
| `--prove COMMAND` | require a command to fail before and pass after (below) |
| `--protect PATTERN` | with `--prove`, more files the agent must not change (repeatable) |

Exit codes: `0` success, `1` error or refused action, `2` usage error, unknown agent or no provider.

### `--prove`

```sh
phanos -y -p "fix the date parsing bug" --prove "pytest -q tests/test_dates.py"
```

Phanos runs the command first; if it already succeeds, or exits with 126 or 127, nothing is done.
After the agent finishes, protected files (test files, common test configuration, files named in the
command, `--protect` matches) must be unchanged and the command must succeed. Exit codes: `0` verified,
`3` not verified, `4` invalid check. The command runs without a permission prompt, with a 600 second
limit. This is a check, not a guarantee: [it can be bypassed](docs/threat-model.md#--prove-can-be-bypassed).

### Other commands

```sh
phanos --sessions                     # sessions of this directory
phanos --export last -f md -o s.md    # export a session (md or json)
phanos --models                       # discovered models
phanos --version
phanos upgrade
phanos doctor
phanos uninstall [--purge] [-y]       # --purge also deletes sessions and configuration
phanos serve [--host H] [--port P] [--token T] [DIRECTORY]
```

## In the interface

| Input | Effect |
|---|---|
| free text | request to the agent |
| `@path` | attach a file or directory from the project |
| `@image.png` or an image path | send the image to vision models (5 MB maximum) |
| `!command` | run a shell command directly, without a permission prompt |
| `/command` | built-in or custom command |

| Key | Action |
|---|---|
| `Tab` | switch between the **build** and **plan** agents |
| `Esc` | interrupt generation |
| `ctrl+z` | undo the last turn, files included |
| `ctrl+b` | side panel |
| `ctrl+o` | tool details |
| `ctrl+n` / `F3` | new session / session list |
| `F2` | model picker |
| `F4` | write the message in `$VISUAL` or `$EDITOR` |

Commands: `/help` `/model` `/models` `/free` `/agent` `/agents` `/hooks` `/mcp` `/provider`
`/connect` `/new` `/clear` `/sessions` `/resume` `/rename` `/fork` `/undo` `/redo` `/compact`
`/copy` `/export` `/todo` `/details` `/status` `/usage` `/cost` `/context` `/permissions` `/config`
`/review` `/memory` `/doctor` `/theme` `/init` `/editor` `/exit` `/quit`.

Themes are `sombre` (dark, default), `clair` (light) and `contraste` (high contrast):
`/theme clair`.

### Undo

Before each request Phanos snapshots the project into a separate git directory under
`~/.local/share/phanos/snapshots/`, leaving your repository alone. `/undo` removes the last turn and
restores the files; `/redo` brings it back. It does not cover ignored files, files over 5 MB or
effects outside the project. Snapshots are disabled without git, in your home directory or `/`, and
for very large directories.

## Agent tools and permissions

Tools: `bash`, `read`, `write`, `edit`, `multiedit`, `glob`, `grep`, `list`, `todowrite`,
`todoread`, `webfetch`, `websearch`, `task` (sub-agent). `websearch` uses Brave (`BRAVE_API_KEY` or
`BRAVE_SEARCH_API_KEY`), else Tavily (`TAVILY_API_KEY`), else DuckDuckGo; search keys are read from
the environment or `~/.env` only.

By default, reading and searching inside the project need no approval, nor do shell commands matched
as read-only. File edits, other commands, web access, MCP tools and access outside the project ask.
The **plan** agent cannot use the edit tools, but a shell command you approve can still change things.

Rules go in `~/.config/phanos/config.json`:

```json
{"permission": {"edit": "ask", "bash": {"git status*": "allow", "rm -rf*": "deny", "*": "ask"}}}
```

A project's `.phanos/config.json` can tighten these rules, not loosen them, and cannot declare
providers or hooks.

### Language diagnostics

After a file write, errors from an installed language server are returned to the model:
`pyright-langserver`, `basedpyright-langserver`, `ruff server`, `typescript-language-server`,
`gopls`, `rust-analyzer`, `clangd`. Phanos installs none of them. Disable with `"lsp": false` or
`PHANOS_NO_LSP=1`.

## Extending

**Instructions.** `AGENTS.md`, `CLAUDE.md`, `PHANOS.md`, `.cursorrules` and
`.github/copilot-instructions.md` (searched up to the repository root or your home directory) and
`~/.config/phanos/AGENTS.md` are added to the system prompt. `/init` generates an `AGENTS.md`.

**Custom commands.** Markdown files in `.phanos/commands/`, `.claude/commands/`,
`.opencode/command/`, `.opencode/commands/` or `~/.config/phanos/commands/`. `test.md` becomes
`/test`; `$ARGUMENTS`, `$1`, `$2` are substituted.

**Custom agents.** Markdown files in `.phanos/agents/`, `.claude/agents/`, `.opencode/agent/`,
`.opencode/agents/` or `~/.config/phanos/agents/`. The body is the agent's instructions. Built-in
agents (`build`, `plan`, `general`, `explore`) cannot be replaced.

```markdown
---
description: Reviews code and reports defects
mode: subagent            # primary | subagent | all
tools: read, grep, glob
max_steps: 20
temperature: 0.2
model: groq/llama-3.3-70b-versatile   # optional: provider/model
---
You are a demanding reviewer.
```

**Hooks.** Shell commands run on engine events, in Claude Code format, read from
`~/.config/phanos/config.json` only:

```json
{"hooks": {"PostToolUse": [{"matcher": "edit", "hooks": [{"type": "command", "command": "ruff format -q ."}]}]}}
```

Events: `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, `SubagentStop`, `Notification`,
`PreCompact`, `SessionStart`, `SessionEnd`. The command receives JSON on standard input and
`PHANOS_PROJECT_DIR` / `CLAUDE_PROJECT_DIR`. Exit code 2 blocks.

**MCP servers.** Declare them in `~/.config/phanos/config.json` under `mcpServers` (Claude Code
format) or `mcp` (opencode format):

```json
{"mcpServers": {"files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}}}
```

Servers from a project's `.mcp.json` start only after `/mcp approve <name>`. `/mcp` shows their
state and `/mcp restart` restarts them. Tools are named `<server>_<tool>`, prompts become
`/<server>:<prompt>`, and resources are read with `list_mcp_resources` and `read_mcp_resource`.

## Local API

`phanos serve` exposes the engine over HTTP (JSON and SSE) on `127.0.0.1:4317`. A token is always
required, sent as `Authorization: Bearer ...`: `--token`, `PHANOS_SERVER_TOKEN`, or a random one
printed at startup. Listening on another interface requires a token you chose.

```sh
export PHANOS_SERVER_TOKEN="$(openssl rand -hex 24)"
phanos serve &
curl -s -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" -XPOST localhost:4317/sessions -d '{"title":"api"}'
curl -s -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" -XPOST localhost:4317/sessions/<id>/prompt -d '{"text":"explain this repository"}'
curl -N -H "Authorization: Bearer $PHANOS_SERVER_TOKEN" localhost:4317/events
```

Routes: `GET /health`, `GET /models`, `GET|POST /sessions`, `GET|DELETE /sessions/{id}`,
`POST /sessions/{id}/prompt`, `POST /sessions/{id}/abort`,
`GET /sessions/{id}/export?format=md|json`, `POST /permissions/{id}`, `GET /events`.

## Files and variables

| Location | Content |
|---|---|
| `~/.config/phanos/` | configuration, API keys, MCP approvals |
| `~/.local/share/phanos/` | sessions, snapshots, caches |

`PHANOS_CONFIG_DIR` and `PHANOS_DATA_DIR` override these directories (`XDG_CONFIG_HOME` and
`XDG_DATA_HOME` are also honoured). Phanos checks for updates at most once a day;
`PHANOS_NO_UPDATE_CHECK=1` disables this.

## Contributing, security, license

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
MIT, see [LICENSE](LICENSE). Copyright 2026 TheShellMaster.
