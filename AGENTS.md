# Working on this repository (for coding agents)

To **install** the skill for a user, follow [INSTALL.md](INSTALL.md) instead.

## Layout

- `skills/console-models/`: the skill itself, the only thing users install.
  - `SKILL.md` (loaded when the skill triggers) and `recipes.md` (loaded on demand).
  - `run.py`: the CLI, with `run` and `run.cmd` as its wrappers.
  - `api.py`: the HTTP client for the Anthropic API.
  - `keystore.py`: reads and writes the OS secret store.
  - `catalog.py`: prices and the price updater.
  - `models.json`: the price data.
- `tests/`: offline tests. They need no key, no network and no money.
- `.github/workflows/`: CI on Linux, macOS and Windows, plus the weekly price update.
- `.claude-plugin/`: the Claude Code plugin and marketplace manifests.

## Rules

- **Standard library only.** Don't add third-party packages: zero install steps is a feature.
- **Python 3.9 compatibility.** No `match`, no `X | Y` type unions, no `tomllib`.
- **Keep the SKILL.md frontmatter valid strict YAML.** No `: ` or ` #` inside the unquoted description, which must stay under 1024 characters. `tests/test_offline.py` checks this.
- **Never handle a real API key** in code, tests, logs or commits. Tests use fake keys, and `run key check` never prints the key.
- **Paid calls need the maintainer's OK.** Run `python -m unittest discover -s tests` first: it is free. If you need a live check, say what it costs (use `-m haiku` and short prompts).
- **Don't edit `models.json` by hand.** Run `python skills/console-models/catalog.py --update skills/console-models/models.json`.
