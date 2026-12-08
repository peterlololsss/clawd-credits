---
name: console-models
description: Runs prompts on other Claude models (Fable, Opus, Sonnet, Haiku) through the Anthropic API, paid from the user's Anthropic Console balance, not the Claude plan. Use it without asking first (most runs cost cents, and it halts for the user's OK above $10) to consult Fable or another model on a hard design, bug or decision, and follow-ups; for an outside review of a diff before committing; for parallel web research (调研), one cited report per question; to have a model read big inputs (folders, logs, PDFs, URLs) that should stay out of this context; to run one prompt over many items, or as a half-price batch; to run the same prompt on several models; or when the user mentions the Console, the API key or the API balance. Not for questions about Claude models or prices (claude-api), or for work that needs tools on this machine.
---

# Other Claude models, on the Anthropic Console balance

`run` below is the `run` script in this skill's folder (`run.cmd` on Windows); type its full path each time (shell variables don't persist between commands). If a run stops with `STOPPED: no API key` or another setup problem, run `run doctor` (free) and do what its NEXT lines say; a step marked for the user, such as `run key set`, is theirs to run in their own terminal: you never ask for, see or store the key. It calls the Anthropic API with the user's Console key, so every call spends real money from that balance. Runs under the $10 limit need no OK from the user. It reads inputs from disk itself: pass files by path with `-i`, never paste their contents into the question.

| Need | Command |
|---|---|
| Consult Fable on a design, a bug or a decision | `run ask "goal, what you tried, what you need" -i src/ -i err.log` |
| Follow up on that answer | `run reply "..."` (latest thread from this folder) or `run reply ID "..."` |
| Independent review before committing | `run review` (uncommitted changes) or `run review main` (all since the branch left main), `--focus "auth"` |
| Several models' answers side by side | `run ask "..." -m fable,opus,sonnet` |
| Web research on several questions at once | `run research "Q1" "Q2" ...` or `run research -f questions.txt` |
| One prompt over many items | `run map tpl.md items.jsonl` or `run map tpl.md docs/*.pdf` |
| Prompt files already written | `run jobs prompts/*.md` |
| Read many answers compactly | `run collect tpl-out --fields verdict,score` |
| Spend so far / is the key OK | `run cost` / `run smoke` |

**Inputs.** `-i` (repeatable) takes a file, a folder (respects `.gitignore` unless the folder you name is itself ignored, like `logs/`; skips secrets such as `.env` and private keys, binaries, lockfiles), a glob in quotes, `-` for stdin, a PDF, an image, or a URL the model fetches. A file you name that can't be sent stops the run rather than being dropped. Text arrives with line numbers, so answers cite `file:line`. Example: `pytest -x 2>&1 | tail -n 150 | run ask "Why does this fail? Ruled out: X, Y." -i - -i src/pool.py`. In `map` and `research`, `-i` inputs are shared by every job and cached.

**Models.** `ask` and `review` use Fable at high effort: the strongest, at 4x Sonnet's price; `reply` keeps the thread's model and effort unless you pass `-m` or `--effort`. `research`, `map` and `jobs` use Sonnet (research at medium effort, the others at low, which suits extraction and classification; pass `--effort high` for critique or judging). `-m haiku` costs 1/20 of Sonnet (1/4 on prompts over 100K tokens) and suits simple bulk work (extract, classify); `-m opus` is a strong second opinion at half Fable's price. `--web` lets `ask` search the web too.

**Effort.** Keep the defaults: on Fable most of what effort buys arrives by `high`. Use `--effort max` only when the user asks, or for a proof, derivation or similar problem whose `high` answer failed a check you can run; ask for a short answer, since thinking and answer share one budget. More in [recipes.md](recipes.md).

**Asking well.** The model knows only what you send. Give the goal, the constraints, what you tried or ruled out, and the form of answer you need (a verdict, a ranked list, a patch). The answer is advice from a model that ran nothing: check its claims against the code before acting on them, and tell the user what came from it.

**Output.** `ask`, `reply` and `review` print the answer on stdout (it enters your context, so ask for brevity when you need little) and a status line on stderr with the cost and the thread id that `reply` takes. `--out FILE` writes the answer to a file instead (one file per model with `-m a,b`, such as `answer.fable.md`; a cut-off answer goes to `answer.partial.md`). `research` and `map` write one file per job (`research-out/<slug>.out.md`; `<template>-out/<id>.out.md`, or `.out.json` with `--schema`) and print one line per job, plus each report's TL;DR for research. Read those files selectively (`head`, `collect --fields`, `jq`), never `*.raw.json`.

**Running.** Fable at high effort can take minutes: give the Bash tool `timeout: 600000`, and start `research`, `map`, `--batch`, `xhigh` and `max` runs with `run_in_background`. Rerunning the same `map`, `jobs` or `research` command skips finished jobs. `--batch` halves the price, takes up to 24 h (usually under 1), has no refusal fallback, and resumes when rerun.

**Stops.** Every run prints an estimate first, set high on purpose (a short Fable question estimates ~$0.24 and costs about $0.01); `--dry-run` stops there.
- `HALTED:` the run would pass the $10 limit for one run or the $20 daily limit, so it didn't start; or it reached the limit midway and held the remaining jobs (finished ones are kept). Ask the user, then do what the message says: `--max-cost USD` raises one run's limit, `CONSOLE_API_DAILY_CAP=USD` the day's. Don't switch to a cheaper model unless the user picks it.
- `STOPPED:` credit, spend limit or key trouble. Tell the user; don't retry.
- `FAIL` lines say what to fix. Tell the user the cost of any run over about $1.

**More.** Pipelines (fan out then judge, persona panels, big synthesis, research then synthesis, extraction from many PDFs, prompt evals, tests from a spec), template syntax, schemas and prices are in [recipes.md](recipes.md).

The key lives in the system keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service) or in `CONSOLE_MODELS_API_KEY`, and only the runner reads it. Never print it, ask for it or write it to a file, and never spoof Claude Code headers to bill the plan instead.
