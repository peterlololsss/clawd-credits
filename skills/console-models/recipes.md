# console-models recipes

`run` is the `run` script in this skill's folder (`run.cmd` on Windows). Sections: pipelines, map templates and items, schemas, costs and limits.

## Pipelines

**Fan out, then judge.** One critique per candidate, then one judge that reads them all:
```bash
run map critic.md cands/*.json --schema verdict.json     # critic-out/<id>.out.json
run collect critic-out --out critiques.jsonl
run ask -f judge.md -i critiques.jsonl --out ranking.md
```
The other order (rank first, then critique the top three) is `ask --schema` for the ranking, then `map` over the winners.

**Persona panel over one document.** One row per reviewer; the document is sent with every job and cached after the first:
```bash
# personas.jsonl rows look like {"id": "sre", "who": "an SRE paged at 3 a.m. by this service"}
run map panel.md personas.jsonl -i DESIGN.md -m fable --effort high
```
`panel.md` might say: "You are {{who}}. Review the design above from that seat ..."

**Big synthesis.** One answer can't do justice to 60 files. Summarise each, then write from the summaries:
```bash
run map summarize.md 'src/**/*.py' --schema summary.json -m haiku
run collect summarize-out --out summaries.jsonl
run ask "Write the architecture overview" -i summaries.jsonl --out ARCHITECTURE.md
```

**Several models, then reconcile.**
```bash
run ask "..." -i src/ -m fable,opus,sonnet > answers.md     # answers under ### headers; status lines stay on stderr
run ask "Where do these answers disagree, and which is right?" -i answers.md
```

**Research, then synthesis.**
```bash
run research -f questions.txt -j 8     # in the background; research-out/<slug>.out.md each
run ask "Compare the options and recommend one for <context>" -i 'research-out/*.out.md'
run reply ID "Dig into the pricing of option B"     # ID from that question's line; keeps its sources
```
For harder questions use `-m fable --effort high`, at several times the cost of the Sonnet default.

**Extraction from many PDFs or images.** Each file goes with its own job, and `{{item}}` is its path:
```bash
run map extract.md invoices/*.pdf --schema invoice.json --batch     # half price; rerun to resume
run collect extract-out --out invoices.jsonl
```

**Low effort first, then the failures at high.** Only when a check can tell a wrong answer from a right one: a test, a validator, a known answer. A schema checks only the shape, so a wrong label passes it. Run at the default low effort, delete the outputs that fail the check, and rerun at high: it redoes only the missing items. In Anthropic's coding runs this kept the quality of running everything at the higher setting for a little over half the cost. A cheaper model as the first pass pays twice for every item it gets wrong, so use one only after a sample shows it passes nearly all of them.
```bash
run map fix.md bugs.jsonl
run map fix.md bugs.jsonl --effort high     # after deleting the outputs whose tests failed
```

**Prompt evaluation.**
```bash
run map prompt.md cases.jsonl --out-dir runs/v2     # the prompt under test, once per case
run collect runs/v2 --out runs/v2.jsonl             # one {"id", "text"} row per case
run map judge.md runs/v2.jsonl -i rubric.md -i cases.jsonl --schema score.json -m fable --out-dir runs/v2-judged
run collect runs/v2-judged --fields score,why
```
`judge.md` uses `{{id}}` and `{{text}}`, and finds the case by its id in `cases.jsonl`.

**Tests from the spec alone.** Tests written without seeing the code check intent, not current behaviour:
```bash
run ask "Write pytest tests for this spec. Reply with one Python file." -i SPEC.md -i src/api.pyi --out tests/test_spec.py
```
If the answer is a single fenced code block, `--out` writes it without the fence.

**Pre-mortem.**
```bash
run ask "Assume this plan failed six months from now. Give the three likeliest causes and the earliest sign of each." -i PLAN.md
```

## Map templates and items

- Items are a `.jsonl` file (one job per row), a `.json` list, or files (one job each; globs work quoted or not; a folder doesn't).
- `{{field}}` is that field of the row. `{{item}}` is the whole row, a text file's contents, or a PDF's or image's path (the file itself goes with that job). Files also have `{{id}}` and `{{name}}`. A missing field stops the run before any call.
- A row's `id` (default `001`, `002`, ...) or a file's name names its answer: `<template>-out/<id>.out.md`, or `.out.json` with `--schema`. Files that share a name are told apart by their paths. `--out-dir` puts answers elsewhere.
- `-i` inputs go before every job's prompt and are cached, so a big shared document is paid in full only once.

## Schemas

`--schema s.json` takes a JSON Schema, which the runner makes strict (every property required, no others). Keep it flat, use `enum` for verdicts (compare them ignoring case: the case can differ), and pick fields later with `collect --fields`. `minimum`, `maxLength`, `oneOf` and recursive schemas are rejected with a 400:
```json
{"type": "object", "properties": {"verdict": {"type": "string", "enum": ["keep", "drop"]}, "why": {"type": "string"}}}
```

## Costs and limits

Prices and model ids come from `models.json`, built from Anthropic's pricing and models pages. A run refreshes them when they are over 14 days old, and `run update-prices` does it now; `-m fable`, `opus`, `sonnet` and `haiku` always mean the newest model in each family. At the end of 2026, per million tokens: Fable $8 in and $40 out, Opus $4 / $20, Sonnet $2 / $10, Haiku $0.10 / $0.50 ($0.50 / $2.50 on prompts over 100K tokens).

Cached input costs 2.5% (Fable) to 10% (Haiku) of the input price, `--batch` halves everything, and web search adds $10 per 1,000 searches. Web jobs cache their own search rounds, which re-send everything read so far: in a test research run with 5 searches, 74% of the input came from the cache. In testing (a few runs each), a Fable answer to a short question on small files cost under $0.01, a Sonnet research question $0.07, and a Haiku map job under $0.001 (several tests used Haiku only to keep their own cost down; research defaults to Sonnet); go by the estimate each run prints. `reply --effort` changes effort without losing the cached thread, but `reply -m` re-sends the whole thread at full price, since each model has its own cache. Pass text as text: rendering 200 lines of code as a PNG cut Haiku's input tokens by 2 to 5 times, but it copied 1 of 4 lines right from the images (4 of 4 from the text) and spent more output tokens, so the total cost did not drop.

`--effort max` is for the rare problem where being right matters far more than time or money, such as a proof or a derivation; the docs reserve it for that and for measuring a model's ceiling. Its turns are slow, and if the budget runs out while it is still thinking, you pay for an empty answer. `xhigh` is for long-running coding and agent work, which one call here isn't. In `map`, `jobs` and `research`, use either level only when a sample shows a gain. `--effort xhigh` and `max` raise the output budget (thinking included) to 64K and 128K tokens unless `--max-tokens` sets it. Max can think through all of it, so its estimate is that ceiling: about $5.12 a call on Fable, $2.60 on Opus, $1.30 on Sonnet and $0.06 on Haiku. A Haiku max run on a short math question used 1.9K tokens ($0.001).

Each run is capped at $10 (`CONSOLE_MODELS_RUN_CAP`), and spending across runs at $20 a day (`CONSOLE_MODELS_DAILY_CAP`). `--max-cost USD` sets one run's limit only. Every call is logged to `ledger.jsonl` in the state folder (`~/.cache/console-models`, or `%LOCALAPPDATA%\console-models` on Windows; `CONSOLE_MODELS_HOME` moves it), which `run cost` sums; threads, the Python environment and refreshed prices live there too.
