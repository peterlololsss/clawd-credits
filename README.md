# clawd-credits

**Spend your Anthropic Console credits from inside Claude Code.**

Claude Max and Team plans include a monthly API credit on the Anthropic Console, which [can't be spent inside Claude Code itself](https://support.claude.com/en/articles/11145838-about-claude-s-max-plan). clawd-credits is a skill that lets Claude Code, Codex or any agent that reads `SKILL.md` skills spend that credit, or any Console balance, on calls to other Claude models:

- **A second opinion from Fable** (or Opus, Sonnet, Haiku) on a hard design, bug or decision, with follow-ups in the same thread.
- **An outside review of your diff** before you commit.
- **Parallel web research**: several questions at once, one cited report each.
- **Big inputs read elsewhere**: folders, logs, PDFs and URLs that would otherwise fill your agent's context.
- **One prompt over many items**, in parallel or as a half-price batch.
- **The same prompt on several models**, side by side.

Every run prints a cost estimate first, and stops for your OK above $10 a run or $20 a day.

- **No dependencies.** Plain Python 3.9+, nothing to install with pip.
- **Runs everywhere.** macOS, Linux and Windows.
- **Current prices.** They update themselves from Anthropic's pricing page.

*Community project. Not affiliated with Anthropic.*

## Install

**Let your agent do it.** Paste this into Claude Code, Codex or another coding agent:

> Install the clawd-credits skill for me by following https://github.com/peterlololsss/clawd-credits/blob/main/INSTALL.md

The agent copies the skill into place and runs a free check. Then it hands you one command to run yourself, which stores your API key in your system's keychain. The agent never sees the key.

**As a Claude Code plugin**, type:

```
/plugin marketplace add peterlololsss/clawd-credits
/plugin install clawd-credits@clawd-credits
```

**With a skill manager:** tools that install skills from GitHub repositories, such as CC Switch, can use this repository; the skill is the `skills/console-models` folder.

**By hand:** copy `skills/console-models` into your agent's skills folder (`~/.claude/skills/`, `~/.codex/skills/`, ...).

After any of these, store your key once and check it:

```bash
<skills folder>/console-models/run key set     # asks for the key without showing it
<skills folder>/console-models/run doctor      # free: what's set up and what's left
<skills folder>/console-models/run smoke       # one tiny call, well under $0.001
```

On Windows, use `run.cmd` instead of `run`.

## Your API key

Create one at [console.anthropic.com](https://console.anthropic.com). If your plan includes API credits, create it in the Console organization linked to the plan. `run key set` stores the key where your operating system keeps secrets, using only what the system already has:

| Platform | Where the key goes | Through |
|---|---|---|
| macOS | Keychain | the built-in `security` tool |
| Windows | Credential Manager | the system's own API, called from Python |
| Linux | Secret Service (GNOME Keyring, KWallet) | `secret-tool` from libsecret |

On a server or in a container, set `CONSOLE_MODELS_API_KEY` instead. The runner deliberately ignores `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`, so a proxy configured in your shell can't redirect your key. The skill tells agents never to ask for, print or store the key. `run key check` shows where the key was found, never the key itself.

To use a keychain entry you already have, put its names in `config.json` in the state folder:

```json
{"keyring_service": "my-service", "keyring_account": "my-account"}
```

## Prices stay current

Prices, model ids and limits come from Anthropic's [pricing](https://platform.claude.com/docs/en/about-claude/pricing) and [models](https://platform.claude.com/docs/en/about-claude/models/overview) pages, stored in `skills/console-models/models.json`. They stay current three ways:

- **Weekly in this repository.** A GitHub Action reads both pages and commits any change. If the result looks wrong, for example a model family is missing or a price moved more than 5x, it fails instead of committing, so a person checks.
- **On your machine.** A run refreshes prices older than 14 days, and keeps the old ones if the pages can't be read. `run update-prices` refreshes them now.
- **Always the newest model.** `-m fable`, `opus`, `sonnet` and `haiku` mean the newest model in each family.

## Limits and state

| Setting | Default | Change it with |
|---|---|---|
| Limit for one run | $10 | `CONSOLE_MODELS_RUN_CAP`, or `--max-cost USD` for one run |
| Limit per day | $20 | `CONSOLE_MODELS_DAILY_CAP` |
| State folder (spend ledger, threads, refreshed prices, config) | `~/.cache/console-models`, or `%LOCALAPPDATA%\console-models` on Windows | `CONSOLE_MODELS_HOME` |

`run cost` shows what you've spent today, this week and in total.

## Usage

Your agent uses the skill on its own when a task fits ([SKILL.md](skills/console-models/SKILL.md) tells it when). You can also call it yourself:

```bash
run ask "Should this job queue use SQLite or Postgres? Constraints: ..." -i src/queue/
run reply "What about write contention at 50 writes/s?"
run review main                      # outside review of everything since the branch left main
run research "Q1" "Q2" "Q3"          # one cited report per question, in parallel
run map classify.md tickets.jsonl --schema label.json --batch
run ask "..." -m fable,opus,sonnet   # the same question to three models
```

[recipes.md](skills/console-models/recipes.md) covers pipelines (fan out then judge, persona panels, research then synthesis, extraction from PDFs), template and schema syntax, and what things cost.

## Development

```bash
python -m unittest discover -s tests -v      # offline: no key, no network, no cost
```

CI runs on Linux, macOS and Windows with Python 3.9 and 3.13. Coding agents working on this repository should read [AGENTS.md](AGENTS.md).

## License

MIT
