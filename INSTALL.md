# Installing clawd-credits (instructions for an AI agent)

You are a coding agent asked to install this skill for your user. Follow these steps in order. Every command is safe to rerun. Nothing here needs `pip`, `npm` or admin rights: the skill is plain Python 3.9+ standard library.

## Rules while installing

- **Never ask for, read, print or store the user's API key.** Only the user types it, in their own terminal, into their operating system's secret store (step 4). If the user pastes a key into the chat anyway, don't use it: tell them to revoke it at console.anthropic.com and create a new one.
- **Don't make paid calls without telling the user first.** Only step 5 costs money (under $0.001).
- **Don't change the user's shell profile, other skills or settings** unless they ask.
- If the user installs skills through a skill manager (CC Switch, for example) or as a Claude Code plugin, let that tool do steps 1–2 and continue from step 3.

## 1. Check Python

```bash
python3 --version        # Windows: py -3 --version
```

You need 3.9 or newer. If it's missing or older, stop and tell the user to install Python from python.org or their package manager.

## 2. Put the skill in your skills folder

The skill is the folder `skills/console-models` in this repository. Copy it into the skills folder of the agent you are:

| Agent | Skills folder |
|---|---|
| Claude Code | `~/.claude/skills/` (all projects) or `.claude/skills/` in one project |
| Codex | `~/.codex/skills/` |
| Another agent that reads `SKILL.md` skills | that agent's documented skills folder |

```bash
git clone --depth 1 https://github.com/peterlololsss/clawd-credits.git /tmp/clawd-credits
mkdir -p ~/.claude/skills
cp -R /tmp/clawd-credits/skills/console-models ~/.claude/skills/console-models
```

On Windows (PowerShell):

```powershell
git clone --depth 1 https://github.com/peterlololsss/clawd-credits.git $env:TEMP\clawd-credits
Copy-Item -Recurse $env:TEMP\clawd-credits\skills\console-models $HOME\.claude\skills\console-models
```

Without git, download `https://github.com/peterlololsss/clawd-credits/archive/refs/heads/main.zip` and copy the same folder out of it. If `console-models` already exists there, replace it: the user's spend records and threads live elsewhere (the state folder) and are kept.

## 3. Run the free check

```bash
~/.claude/skills/console-models/run doctor        # Windows: ...\console-models\run.cmd doctor
```

Each line starts with `ok` or `todo`, and the `NEXT:` list says what is left and whose step it is (`agent:` or `user:`). It makes no paid calls. It exits 0 once everything but the final check is done.

## 4. The user stores their API key

Tell the user to create a key at [console.anthropic.com](https://console.anthropic.com) (Settings → API keys) and then run, **in their own terminal**:

```bash
~/.claude/skills/console-models/run key set
```

It asks for the key without showing it and stores it in the macOS Keychain, the Windows Credential Manager or the Linux Secret Service. On a machine without one (a server, a container), they can set the environment variable `CONSOLE_MODELS_API_KEY` instead. If their plan includes monthly API credits, they should create the key in the Console organization linked to that plan, so the calls draw on those credits.

Wait for the user to say it's done, then run `run doctor` again.

## 5. One tiny paid check, with the user's OK

Tell the user it costs well under $0.001, then:

```bash
~/.claude/skills/console-models/run smoke
```

`smoke ok` means the key and the balance work. A `STOPPED:` line names the problem (key, credit or spend limit) for the user to fix in the Console.

## 6. Tell the user what they have

- You can now consult Fable or other Claude models, get outside reviews of diffs, run parallel web research and batch jobs, paid from their Console balance.
- Runs over $10, or over $20 in a day, stop and ask them first. They can change both (see the README).
- `run cost` shows what has been spent.
- Prices update themselves from Anthropic's pricing page.

## Updating and removing

- **Update**: repeat step 2. Prices refresh on their own; `run update-prices` refreshes them now.
- **Remove**: delete the skill folder, run `run key delete` first if the user wants the key gone too, and delete the state folder that `run doctor` prints if they want their spend records gone.
