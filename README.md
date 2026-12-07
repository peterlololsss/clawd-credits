# console-models

A skill for Claude Code (and other agents that read `SKILL.md` skills, such as Codex) that lets the agent call **other Claude models through the Anthropic API**, paid from your **Anthropic Console** balance instead of your Claude plan's usage.

Your coding agent can then:

- **get a second opinion** from Fable (or Opus, Sonnet, Haiku) on a hard design, bug or decision, and follow up in the same thread;
- **review a diff** with an outside model before you commit;
- run **web research on several questions in parallel**, one cited report each;
- have a model **read big inputs** (folders, logs, PDFs, URLs) so they never fill the agent's own context;
- run **one prompt over many items**, in parallel or as a half-price batch;
- **compare models** on the same prompt.

Every run prints a cost estimate first and stops for your OK above a limit ($10 a run and $20 a day by default). Not affiliated with Anthropic.

## Install

You need Python 3.9 or newer and an API key from [console.anthropic.com](https://console.anthropic.com).

**As a Claude Code plugin**

```
/plugin marketplace add peterlololsss/console-models
/plugin install console-models@console-models
```

**With a skill manager** such as CC Switch: add the repository `peterlololsss/console-models`; the skill is in `skills/console-models`.

**By hand**: copy `skills/console-models` into your agent's skills folder (`~/.claude/skills/`, `~/.codex/skills/`, ...).

Then, once, in a terminal:

```bash
python3 <skill folder>/install.py      # a private Python environment, outside the skill folder
<skill folder>/run key set             # stores your API key in the system keychain; it is asked for, never shown
<skill folder>/run smoke               # one tiny call (well under $0.001) to check the key and balance
```

On Windows use `py -3 <skill folder>\install.py` and `<skill folder>\run.cmd`.

## Your API key

The key is kept where your operating system keeps secrets, and only the runner reads it:

| Platform | Where `run key set` stores it |
|---|---|
| macOS | Keychain (through the system `security` tool) |
| Windows | Credential Manager (through [keyring](https://pypi.org/project/keyring/)) |
| Linux | Secret Service: GNOME Keyring or KWallet (through keyring) |

On a machine with no keychain (a server, CI), set `CONSOLE_MODELS_API_KEY` instead. The runner deliberately ignores `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`, so a proxy setup in your shell can't redirect the key or spend someone else's. The agent is told never to print, ask for or store the key. `run key check` says where the key was found without showing it; `run key delete` removes it.

To use a keychain entry you already have, put its names in `config.json` in the state folder (below):

```json
{"keyring_service": "my-service", "keyring_account": "my-account"}
```

## Prices stay current

Prices, model ids and limits live in `skills/console-models/models.json`, built from Anthropic's own [pricing](https://platform.claude.com/docs/en/about-claude/pricing) and [models](https://platform.claude.com/docs/en/about-claude/models/overview) pages:

- **In this repository**, a weekly GitHub Action reads both pages and commits any change. If the result looks wrong (a model family missing, a price that moved more than 5x), it commits nothing and fails, so a person checks.
- **On your machine**, a run refreshes the prices when they are over 14 days old, keeping the old ones if the pages can't be read. `run update-prices` refreshes them now.
- `-m fable`, `opus`, `sonnet` and `haiku` always mean the newest model in each family on the models page.

## Limits and state

| Setting | Default | Change it with |
|---|---|---|
| Limit for one run | $10 | `CONSOLE_MODELS_RUN_CAP`, or `--max-cost USD` for one run |
| Limit per day | $20 | `CONSOLE_MODELS_DAILY_CAP` |
| State folder (spend ledger, threads, Python environment, refreshed prices, config) | `~/.cache/console-models`; `%LOCALAPPDATA%\console-models` on Windows | `CONSOLE_MODELS_HOME` |

`run cost` shows what you have spent today, this week and in total.

## Usage

The agent uses the skill on its own when a task fits (see [SKILL.md](skills/console-models/SKILL.md)). You can also call it yourself:

```bash
run ask "Should this job queue use SQLite or Postgres? Constraints: ..." -i src/queue/
run reply "What about write contention at 50 writes/s?"
run review main                      # an outside review of everything since the branch left main
run research "Q1" "Q2" "Q3"          # one cited report per question, in parallel
run map classify.md tickets.jsonl --schema label.json --batch
run ask "..." -m fable,opus,sonnet   # the same question to three models
```

[recipes.md](skills/console-models/recipes.md) has pipelines (fan out then judge, persona panels, research then synthesis, extraction from PDFs) and the template and schema syntax.

## Development

```bash
python -m pip install -r skills/console-models/requirements.txt
python -m unittest discover -s tests -v     # offline: no key, no network, no cost
```

CI runs the tests on Linux, macOS and Windows with Python 3.9 and 3.13.

## License

MIT
