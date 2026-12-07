"""Model prices and limits for console-models, read from models.json and refreshed from Anthropic's own pages.

Standard library only, so the installer and the price-update job can use it before the SDK is installed.

  python catalog.py --update models.json   fetch the official pricing and models pages, check, write
  python catalog.py --check models.json    fetch and compare, write nothing (exit 1 when prices changed)
"""
import json, os, re, sys, time, urllib.request
from pathlib import Path

PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
MODELS_URL = "https://platform.claude.com/docs/en/about-claude/models/overview.md"
FAMILIES = ("fable", "opus", "sonnet", "haiku")  # the short names -m takes; each points at the family's newest model
HERE = Path(__file__).resolve().parent
BUNDLED = HERE / "models.json"
MAX_AGE_DAYS = 14          # older than this, a run refreshes the prices before estimating
RETRY_HOURS = 24           # after a failed refresh, wait this long before trying again


# ---------------------------------------------------------------- where state lives

def state_dir():
    """Ledger, threads, venv, config and refreshed prices. CONSOLE_MODELS_HOME wins; a folder from the skill's
    earlier name is kept; otherwise the platform's usual per-user cache folder."""
    env = os.environ.get("CONSOLE_MODELS_HOME") or os.environ.get("CONSOLE_API_STATE")
    if env:
        return Path(env).expanduser()
    legacy = Path.home() / ".cache" / "console-api-run"
    if legacy.is_dir():
        return legacy
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "console-models"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "console-models"


def config():
    """Settings in <state>/config.json. Never a key: only where to find one."""
    p = state_dir() / "config.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- loading

def load(refresh=True, note=lambda s: print(s, file=sys.stderr)):
    """The newest of the bundled catalog and the refreshed copy in the state folder; refreshes a stale one."""
    best = _read(BUNDLED)
    local = state_dir() / "models.json"
    mine = _read(local)
    if mine and mine.get("updated", "") >= best.get("updated", ""):
        best = mine
    if refresh and _age_days(best) > MAX_AGE_DAYS and os.environ.get("CONSOLE_MODELS_NO_REFRESH") != "1":
        best = _refresh(best, local, note) or best
    return best


def _read(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return {}


def _age_days(cat):
    try:
        return (time.time() - time.mktime(time.strptime(cat["updated"], "%Y-%m-%d"))) / 86400
    except (KeyError, ValueError):
        return 1e9


def _refresh(old, local, note):
    stamp = local.with_name("models.retry")
    if stamp.exists() and time.time() - stamp.stat().st_mtime < RETRY_HOURS * 3600:
        return None
    try:
        new = build(fetch(PRICING_URL), fetch(MODELS_URL))
        validate(new, old)
    except Exception as e:  # any failure keeps the prices we have
        local.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(e))
        note(f"note: prices are {int(_age_days(old))} days old and the refresh failed ({e}); estimates use them anyway")
        return None
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(json.dumps(new, indent=1) + "\n")
    changed = diff(old, new)
    note("prices refreshed from the official pricing page" + (f": {'; '.join(changed)}" if changed else ""))
    return new


def rates(cat, model, prompt_tokens=0):
    """USD per million tokens for a model id: (input, output, cache read, 5-minute write, 1-hour write).
    Longest matching id prefix, so dated snapshots match. A long prompt switches to the long-prompt rate card."""
    models = cat.get("models", {})
    k = max((k for k in models if model.startswith(k)), key=len, default=None)
    if not k:
        return None
    m = models[k]
    lp = m.get("long_prompt")
    if lp and prompt_tokens > lp["over"]:
        m = lp
    return m["input"], m["output"], m["cache_read"], m["cache_write_5m"], m["cache_write_1h"]


# ---------------------------------------------------------------- building from the official pages

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "console-models-price-update"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8")


def _usd(cell):
    m = re.search(r"\$\s*([\d.,]+)", cell)
    return float(m.group(1).replace(",", "")) if m else None


def _tokens(cell):
    m = re.search(r"([\d.]+)\s*([KM])", cell)
    return int(float(m.group(1)) * (1_000 if m.group(2) == "K" else 1_000_000)) if m else None


def _rows(md):
    for line in md.splitlines():
        if line.startswith("|") and not re.match(r"^\|\s*:?-+", line):
            yield [c.strip() for c in line.strip().strip("|").split("|")]


def model_id(name):
    """'Claude Opus 5.5' -> 'claude-opus-5-5'. The docs' API ids follow this pattern from the 4.6 generation on."""
    name = re.sub(r"\(.*", "", name).strip()
    return re.sub(r"[\s.]+", "-", name.lower())


def parse_pricing(md):
    """{model id: rates} from the model pricing table; retired models are left out."""
    out = {}
    cols = None
    for row in _rows(md):
        if row and row[0] == "Model":  # only the main rate card has base input, both cache writes and output
            low = [c.lower() for c in row]
            want = ("base input", "5m cache", "1h cache", "cache hits", "output")
            cols = low if all(any(w in c for c in low) for w in want) else None
            if cols and out:
                break  # a second full rate card further down is not the standard one
            continue
        if not cols or len(row) != len(cols) or not row[0].startswith("Claude"):
            if cols and row and not row[0].startswith("Claude"):
                cols = None  # the table ended
            continue
        name = row[0]
        if "retired" in name.lower():
            continue
        pick = lambda word: _usd(next(row[i] for i, c in enumerate(cols) if word in c))
        r = {"input": pick("base input"), "cache_write_5m": pick("5m cache"), "cache_write_1h": pick("1h cache"),
             "cache_read": pick("cache hits"), "output": pick("output")}
        if None in r.values():
            raise ValueError(f"could not read every price for {name!r}")
        mid = model_id(name)
        over = re.search(r"over ([\d,]+) tokens", name)
        if over:
            out.setdefault(mid, {})["long_prompt"] = dict(r, over=int(over.group(1).replace(",", "")))
        else:
            out[mid] = dict(r, **out.get(mid, {}), name=re.sub(r"\(.*", "", name).strip())
    return out


def parse_models(md):
    """The 'latest models' table: [{id, name, context, max_output, default_effort}]."""
    table, names = {}, None
    for row in _rows(md):
        if row and row[0] == "Feature":
            names = row[1:]
            continue
        if names and len(row) == len(names) + 1:
            table[re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", row[0]).strip().lower()] = row[1:]
        elif names and table:
            break
    ids = [re.sub(r"[`\s]", "", c) for c in table.get("claude api id", [])]
    if not ids:
        raise ValueError("no 'Claude API ID' row in the latest-models table")
    return [{"id": i, "name": names[n], "context": _tokens(table.get("context window", [""] * len(ids))[n]),
             "max_output": _tokens(table.get("max output", [""] * len(ids))[n]),
             "default_effort": re.sub(r"[`\s]", "", table.get("default effort", [""] * len(ids))[n]) or None}
            for n, i in enumerate(ids)]


def build(pricing_md, models_md):
    prices, latest = parse_pricing(pricing_md), parse_models(models_md)
    for m in latest:
        if m["id"] not in prices:
            raise ValueError(f"{m['id']} is in the models table but has no price")
        prices[m["id"]].update({k: v for k, v in m.items() if k not in ("id", "name") and v})
    aliases = {}
    for fam in FAMILIES:
        hit = [m["id"] for m in latest if f"-{fam}-" in m["id"] + "-"]
        if hit:
            aliases[fam] = hit[0]
    search = re.search(r"web search costs \*{0,2}\$([\d.]+)[^*]*?per 1,000 searches", pricing_md, re.I)
    return {"updated": time.strftime("%Y-%m-%d"), "source": [PRICING_URL, MODELS_URL], "aliases": aliases,
            "web_search_per_search": float(search.group(1)) / 1000 if search else None, "models": prices}


def validate(new, old=None):
    """Refuse a catalog that looks wrong rather than spend money on bad numbers."""
    missing = [f for f in FAMILIES if f not in new.get("aliases", {})]
    if missing:
        raise ValueError(f"no current model found for {', '.join(missing)}")
    if not new.get("web_search_per_search"):
        raise ValueError("no web search price found")
    for mid, m in new["models"].items():
        for k in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"):
            if not (isinstance(m.get(k), (int, float)) and m[k] > 0):
                raise ValueError(f"{mid}: bad {k} {m.get(k)!r}")
    for fam, mid in new["aliases"].items():
        m = new["models"][mid]
        if not (m.get("context") and m.get("max_output")):
            raise ValueError(f"{mid}: no context window or max output")
    for mid, m in (old or {}).get("models", {}).items():
        n = new["models"].get(mid)
        if n and not (0.2 <= n["input"] / m["input"] <= 5 and 0.2 <= n["output"] / m["output"] <= 5):
            raise ValueError(f"{mid}: price moved more than 5x ({m['input']}/{m['output']} -> {n['input']}/{n['output']}); "
                             "check the pricing page by hand")
    return new


def diff(old, new):
    """Human-readable changes in aliases and prices."""
    out = []
    for fam, mid in new.get("aliases", {}).items():
        if old.get("aliases", {}).get(fam) not in (None, mid):
            out.append(f"{fam} is now {mid}")
    for mid, m in new.get("models", {}).items():
        o = old.get("models", {}).get(mid)
        if not o:
            out.append(f"new model {mid}")
            continue
        for k in ("input", "output", "cache_read"):
            if o.get(k) != m.get(k):
                out.append(f"{mid} {k} ${o.get(k)} -> ${m.get(k)}")
    return out


def main(argv):
    if len(argv) != 2 or argv[0] not in ("--update", "--check"):
        sys.exit(__doc__)
    path = Path(argv[1])
    old = _read(path)
    new = validate(build(fetch(PRICING_URL), fetch(MODELS_URL)), old)
    changes = diff(old, new)
    print("\n".join(changes) or "no price changes")
    if argv[0] == "--update" and (changes or not old):
        path.write_text(json.dumps(new, indent=1) + "\n")
    return 1 if argv[0] == "--check" and changes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
