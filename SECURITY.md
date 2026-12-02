# Security policy

## Reporting a vulnerability

Contact the maintainer through GitHub: <https://github.com/TheShellMaster>. Do not put exploit
details or secrets in a public place. Ask for a private channel first.

Include the output of `phanos --version`, your operating system, steps to reproduce and the impact.
Remove API keys and private code from what you send.

## Scope

Phanos has no sandbox: a command that you approve, or that `-y` approves, can do anything your user
can. That is a documented limit, described in the [threat model](docs/threat-model.md).

Reports of particular interest:

- an action that runs without approval although the rules say it should ask or be denied;
- a cloned repository that executes code, loosens permissions or redirects API keys;
- API keys or session content exposed to someone who should not have them;
- unauthorized access to `phanos serve`.
