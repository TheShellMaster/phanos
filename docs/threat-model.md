# Threat model

This describes what Phanos does and does not protect against, based on the current code.

## No sandbox

Shell commands run directly on your machine, with your user, your environment variables (API keys
included), your network and your files. There is no container, virtual machine, filesystem
restriction or network restriction. For untrusted code or unattended runs, isolate Phanos yourself
(disposable VM or container, dedicated user, limited keys).

## Permissions are prompts, not isolation

- Reading, searching and listing inside the project are allowed by default, **including `.env`
  files and other secrets stored there**. What the model reads is sent to the provider. A `deny` or
  `ask` rule on one tool does not stop another tool, such as `grep` or `cat`, from reading the file.
- Some shell commands are classed as read-only by pattern matching and run without asking. This
  classification is a heuristic; it has been wrong before (see `CHANGELOG.md`).
- Once a command is approved, nothing limits what it does. The path check for access outside the
  project does not confine shell commands.
- Answering "always" widens approval for the rest of the session, for some tools to every use.
- `-y` approves every request, except what a `deny` rule blocks.
- The `plan` agent cannot use the edit tools, but an approved shell command can still write.
- `!command` typed by you, custom hooks and the `--prove` command run without a permission prompt.

## Prompt injection

Repository files, instruction files (`AGENTS.md`, `CLAUDE.md` and others), web pages, search results,
command output and MCP responses reach the model and may contain instructions aimed at it. Phanos
cannot reliably tell them apart from yours. Custom agents and commands from a repository are loaded
too; an agent's `model` field can send its work to another provider you have configured.

## Untrusted repositories

In place: project configuration cannot add providers or hooks or loosen permissions; a `.env`
tracked by git is not read for keys; servers from `.mcp.json` wait for `/mcp approve`.

Not covered: running the project's tests, build or scripts executes its code. Language servers start
automatically after a file write and analyse the project; some can execute project code (for
example Rust build scripts through `rust-analyzer`). `"lsp": false` or `PHANOS_NO_LSP=1` disables
them. An approved MCP server, or a hook you configured that calls a script in the repository, runs
with your rights, and the approval does not cover later changes to the scripts they call.

## `--prove` can be bypassed

`--prove` shows that one command failed before and succeeded after, and that a set of files was not
modified. It does not show that the code is correct. A passing result can be obtained by:

- **hardcoding the answer**: returning the expected value for the tested inputs, or special-casing
  the test run;
- **changing dependencies**: installing, upgrading or patching a package, or shadowing a module or
  executable;
- **changing the environment**: files outside the project, services, databases, caches, generated
  data, the clock, background processes;
- **changing unprotected files**. Protected files are test files recognised by name or directory,
  a short list of configuration files (such as `conftest.py`, `pyproject.toml`, `package.json`,
  `Makefile`), files named in the command and `--protect` matches. Other runner configuration,
  helper scripts and tests inside source files are not. Apart from files named in the command,
  gitignored files and files under hidden or build/dependency directories are not scanned, even
  with `--protect`.

A command that fails for an unrelated reason (a missing module, for instance) still counts as the
initial failure. A flaky command can pass by chance. Files are compared only after the run, so a
temporary change that is reverted goes unnoticed, and a "not proven" result does not undo anything.
Review the diff.

## What is sent to model providers

Each request sends the conversation to the selected provider: the system prompt (including the
project path, git branch and instruction files), your messages, attached files and images, file
contents the agent read, command output and other tool results. This can include source code and
secrets. Sub-agents and history compaction also call a provider. The provider's retention and
training terms apply; Phanos does not control them and does not redact secrets.

A local Ollama model keeps model requests on your machine, but check that no cloud model or other
provider is selected, including through an agent's `model` field.

Other outbound traffic: `webfetch` and `websearch` (to the sites or search service), MCP servers,
model discovery, update checks, and whatever commands and hooks do.

## Data on disk

- Keys entered in Phanos are stored in plain text in `auth.json` (mode 600).
- Sessions are stored in plain text, with conversations and file excerpts, readable by your user.
- Snapshots keep copies of project files that git does not ignore, which may include secrets.
- Exported sessions are ordinary files: check them before sharing.

`phanos uninstall --purge` removes the configuration and data directories.

## Local API (`phanos serve`)

Without a token, any local process or user able to reach the port can drive the agent, **including
approving its permission requests**. Use `--token` on shared machines. A token passed on the command
line may be visible in the process list; `PHANOS_SERVER_TOKEN` avoids that. The server has no TLS:
do not expose it to an untrusted network. Requests with an `Origin` header are refused, and without
a token only local `Host` values are accepted.

## Undo is not a safety net

`/undo` restores project files from a snapshot. It cannot reverse effects outside the project or
data already sent, and it skips ignored files and files over 5 MB. It can be unavailable.

## Installation and updates

`install.sh` may pipe the uv installer from the network into `sh`. Updates from a clone pull code
that then runs as you. The package name `phanos-cli` is not published on PyPI by this project: do
not install it from there. An installation with no recorded source falls back to that name in
`phanos upgrade`, so install from a clone or a git URL.
