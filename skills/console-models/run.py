"""Call Claude models through the Anthropic API, billed to the Console balance rather than the Claude plan.

  ask "question" [-i PATH ...] [-m fable,opus]   consult; prints the answer and a thread id
  reply [ID] "follow-up" [-i PATH ...]           continue a thread (default: the latest from this folder)
  review [REV] [--focus TEXT]                     independent review of git changes (default: uncommitted)
  research "Q1" ["Q2" ...] [-f FILE]             web research: one cited report per question, in parallel
  map TEMPLATE ITEMS...                          one job per item, from a {{field}} template
  jobs A.md [B.md ...]                           one job per prompt file
  collect DIR [--fields a,b]                     answers in DIR as JSON lines
  cost [DIR ...]                                 spend today, this week, all time (or *.raw.json under DIRs)
  smoke                                          one tiny call: key and balance OK?
  key set|check|delete                           store the API key in the system keychain (never printed)
  update-prices                                  refresh prices and models from Anthropic's pricing page
  doctor                                         free setup checks, and what to do next

-i (repeatable) takes a file, a folder (git-aware; skips secrets, binaries, lockfiles), a glob, - for stdin,
a PDF, an image or a URL. -m takes fable, opus, sonnet, haiku or a model id. `run <command> -h` lists flags.
"""
import argparse, base64, glob as globlib, hashlib, json, math, os, pathlib, random, re, string, struct, subprocess, sys, tempfile, threading, time, zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
if sys.version_info < (3, 9):
    sys.exit("console-models needs Python 3.9 or newer")
import api, catalog, keystore  # this folder's own modules; standard library only, nothing to install

Path = pathlib.Path
for _s in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page; answers are UTF-8
    if hasattr(_s, "reconfigure") and (_s.encoding or "").lower() not in ("utf-8", "utf8"):
        _s.reconfigure(encoding="utf-8", errors="replace")

# Prices, model ids and limits come from models.json, refreshed from Anthropic's pricing page (see catalog.py).
# Batches halve token prices; a model with a long-prompt rate card switches to it past its threshold.
CAT = catalog.load(refresh=sys.argv[1:2] not in ([], ["cost"], ["collect"], ["key"], ["update-prices"], ["doctor"], ["-h"], ["--help"]))
MODELS = CAT["aliases"]
SHORT = {v: k for k, v in MODELS.items()}
SEARCH_USD = CAT.get("web_search_per_search") or 0.01
EFFORT_BETA = "mid-conversation-output-config-2026-07-01"  # a reply that changes effort keeps the cached thread
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # a policy refusal is retried on another model inside the same call
MAX_ROUNDS = 8             # server-tool pauses (pause_turn) resumed within one answer
POLL_SECONDS = 30          # how often --batch checks the batch status
STATE = catalog.state_dir()
THREADS = STATE / "threads"
_env = lambda new, old, default: float(os.environ.get(new) or os.environ.get(old) or default)
DAILY_CAP = _env("CONSOLE_MODELS_DAILY_CAP", "CONSOLE_API_DAILY_CAP", 20)  # spending across runs in one day (USD)
RUN_CAP = _env("CONSOLE_MODELS_RUN_CAP", "CONSOLE_API_RUN_CAP", 10)        # one run, unless --max-cost says more
# per command: model, effort, max output tokens, cost limit for one run (USD)
DEFAULTS = {"ask": ("fable", "high", 64000, RUN_CAP), "review": ("fable", "high", 64000, RUN_CAP),
            "reply": (None, None, None, RUN_CAP), "research": ("sonnet", "medium", 32000, RUN_CAP),
            "map": ("sonnet", "low", 16000, RUN_CAP), "jobs": ("sonnet", "low", 16000, RUN_CAP),
            "smoke": ("fable", "low", 64, 1)}
OUT_GUESS = {"low": 1500, "medium": 3000, "high": 6000, "xhigh": 12000}  # output tokens a job, for estimates
MAX_OUT = min(CAT["models"][m].get("max_output") or 128_000 for m in MODELS.values())  # one synchronous call, thinking included
DEEP = {"xhigh": 64_000, "max": MAX_OUT}  # least output budget these efforts need, or they stop mid-thought
WEB_IN_GUESS = 80_000      # search results and pages one web job reads, for estimates (seen: 24K to 150K)
SUBCOMMANDS = ("ask", "reply", "review", "research", "map", "jobs", "collect", "cost", "smoke", "key", "update-prices", "doctor")
OWN_FILES = re.compile(r"\.(out|partial|prompt)\.(md|json)$")
RECORDS = re.compile(r"(\.\d+)?\.raw\.json$|\.(partial|prompt)\.md$|^\.batch-\w+\.json$")  # the runner's own
VAR = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")

CONSULT = ("You are being consulted by another AI agent, a coding assistant working for a developer. It will act on "
           "your answer, so be direct and concrete. Lead with the answer or recommendation, then the reasons that "
           "matter. Point to specifics in the material (file:line, function, page). If the question rests on a wrong "
           "assumption, say so. Say what you are unsure of and how the agent could check it. Keep it under about 600 "
           "words unless the question needs more. No preamble.")
REVIEW = ("You are an independent senior reviewer of a code change. Report real defects only: bugs, security holes, "
          "data loss, race conditions, broken contracts or tests, and changes that don't do what they intend. Skip "
          "style and nitpicks. Each finding points at a file and line of the new code and says how to fix it. Most "
          "severe first. If the change looks correct, return no findings and say so in the summary.")
RESEARCH = ("Research the question with web search and by reading pages. Prefer primary sources (official docs, "
            "papers, changelogs, original announcements) and check dates; say when evidence is thin, old or "
            "conflicting. Start with one line 'TL;DR: ...', then the findings with sources cited inline, then a "
            "'Sources' list of the URLs you relied on. Be concise: the reader is an AI agent that will act on it.")
REVIEW_SCHEMA = {"type": "object", "properties": {
    "findings": {"type": "array", "items": {"type": "object", "properties": {
        "severity": {"type": "string", "enum": ["high", "medium", "low"]}, "file": {"type": "string"},
        "line": {"type": "integer"}, "issue": {"type": "string"}, "fix": {"type": "string"}}}},
    "summary": {"type": "string"}}}

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".next",
             ".nuxt", ".gradle", ".idea", ".vscode", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "coverage"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "poetry.lock", "Pipfile.lock", "uv.lock",
             "Cargo.lock", "Gemfile.lock", "composer.lock", "go.sum", "flake.lock"}
SECRET = re.compile(  # file names that are never sent
    r"^(\.env(rc)?([.-].*)?|.+\.env|\.npmrc|\.pypirc|\.netrc|\.pgpass|\.git-credentials|\.dockercfg|\.htpasswd|"
    r"id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|(credentials|secrets?)(\.(json|ya?ml|toml|ini|txt|xml|env|cfg|conf))?|"
    r"kubeconfig(\..+)?|tokens?\.json|service[-_]?account.*\.json|client[-_]?secret.*\.json|"
    r".+\.(pem|key|p8|p12|pfx|jks|keystore|ppk|tfvars|tfstate|tfstate\.backup))$", re.I)
NOT_SECRET = (".example", ".sample", ".template", ".dist")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")  # file contents that are never sent
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
BIG_FILE = 1_000_000       # bytes: inside folders and globs, bigger text files are skipped (name one to include it)

halt = threading.Event()   # set when no further job should start
halt_why = []              # [(reason, fatal)]
io_lock = threading.Lock()


def note(msg):
    print(msg, file=sys.stderr, flush=True)


def tok(text):
    return len(text.encode()) * 2 // 5  # ~2.5 characters a token on the current tokenizer (1M tokens ~ 2.5M characters)


def resolve(name):
    return MODELS.get(name.strip().lower(), name.strip())


def short(model):
    return SHORT.get(model, model)


def rel(p):
    p = os.path.abspath(p)
    return os.path.relpath(p) if p.startswith(os.getcwd() + os.sep) else p


# ---------------------------------------------------------------- inputs

def list_files(d, walk_ignored=False):
    """Files under d: git's view in a repo (honours .gitignore), else a walk that skips build, VCS and hidden names.
    A folder that git ignores entirely is walked only when it was named on purpose (-i logs/)."""
    r = subprocess.run(["git", "-C", str(d), "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True)
    if r.returncode == 0:
        names = sorted({os.fsdecode(f) for f in r.stdout.split(b"\0") if f})  # a set: a conflict lists a file 3 times
        files = [d / f for f in names if (d / f).is_file()]
        if files or not walk_ignored:
            return files
    out = []
    for root, dirs, files in os.walk(d):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        out += [Path(root) / f for f in sorted(files) if not f.startswith(".")]
    return out


def expand(spec):
    """A glob's matches, leaving out build and VCS folders unless the pattern names one."""
    allowed = set(Path(spec).parts) & SKIP_DIRS
    return [Path(h) for h in sorted(globlib.glob(os.path.expanduser(spec), recursive=True))
            if not set(Path(h).parts) & (SKIP_DIRS - allowed)]


def image_tokens(data):
    """Visual tokens one image costs on current models: one per 28x28-pixel patch after the long edge is fitted in
    2,576 px, at most 4,784. Reads PNG, GIF and JPEG sizes; any other image counts the most."""
    w = h = 0
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
    elif data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data) and data[i] == 0xFF:
            marker = data[i + 1]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame: height, width
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                break
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    if not (w and h):
        return 4784
    k = min(1.0, 2576 / max(w, h))
    return min(4784, math.ceil(w * k / 28) * math.ceil(h * k / 28))


def pdf_pages(data):
    """Pages in a PDF, counting page objects packed into compressed object streams too (pdfTeX, Ghostscript)."""
    parts = [data]
    for m in re.finditer(rb"/Type\s*/ObjStm\b.{0,600}?>>\s*stream\r?\n", data, re.S):
        end = data.find(b"endstream", m.end())
        try:
            parts.append(zlib.decompressobj().decompress(data[m.end():end if end > 0 else None], 50_000_000))
        except zlib.error:
            pass
    found = max([sum(len(re.findall(rb"/Type\s*/Page(?![A-Za-z])", p)) for p in parts)]
                + [int(c) for p in parts for c in re.findall(rb"/Count\s+(\d+)", p)])
    return found or max(1, len(data) // 200_000)  # nothing readable (encrypted?): guess from the size


class Inputs:
    """-i specs turned into content blocks, read from disk here so they never pass through the agent's context."""

    def __init__(self, specs=()):
        self.blocks, self.urls, self.tokens, self.n, self.skipped, self.seen = [], [], 0, {}, {}, set()
        for s in specs:
            self.add(s)

    def count(self, kind, tokens):
        self.n[kind] = self.n.get(kind, 0) + 1
        self.tokens += tokens

    def skip(self, reason, p, named=False):
        if named:  # asked for by name: stop rather than send the question without it
            sys.exit(f"input {rel(p)} is not sent: {reason}")
        self.skipped.setdefault(reason, []).append(rel(p))

    def add(self, spec):
        if spec == "-":
            return self.text("stdin", sys.stdin.read(), "stdin")
        if re.match(r"https?://", spec):
            return None if spec in self.urls else self.urls.append(spec)
        p = Path(spec).expanduser()
        if not p.exists() and any(c in spec for c in "*?["):  # app/[id]/page.tsx is a file, not a glob
            hits = expand(spec)
            if not hits:
                sys.exit(f"input matches nothing: {spec}")
            for h in hits:
                self.add_dir(h) if h.is_dir() else self.add_file(h, named=False)
            return
        if p.is_dir():
            before = len(self.blocks)
            self.add_dir(p, named=True)
            if len(self.blocks) == before:
                sys.exit(f"input folder {spec} has no file to send ({self.summary()})")
            return
        if p.is_file():
            return self.add_file(p, named=True)
        sys.exit(f"input not found: {spec}")

    def add_dir(self, d, named=False):
        for p in list_files(d, walk_ignored=named):
            self.add_file(p, named=False)

    def add_file(self, p, named):
        real = p.resolve()
        if real in self.seen:  # reached twice through overlapping folders and globs: sent once
            return
        self.seen.add(real)
        name, suffix = p.name, p.suffix.lower()
        if SECRET.search(name) and not name.endswith(NOT_SECRET):
            return self.skip("secret", p, named)
        if suffix == ".pdf":
            data = p.read_bytes()
            self.blocks.append({"type": "document", "title": rel(p), "source": {
                "type": "base64", "media_type": "application/pdf", "data": base64.b64encode(data).decode()}})
            return self.count("PDF", pdf_pages(data) * 4000)  # text 1,500-3,000 tokens a page, plus its image (at most 1,568)
        if suffix in IMAGES:
            self.blocks.append({"type": "text", "text": f'<image path="{rel(p)}"/>'})
            data = p.read_bytes()
            self.blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": IMAGES[suffix], "data": base64.b64encode(data).decode()}})
            return self.count("image", image_tokens(data))
        if not named and RECORDS.search(name):
            return
        if not named and (name in LOCKFILES or p.stat().st_size > BIG_FILE):
            return self.skip("lockfile or over 1 MB", p)
        data = p.read_bytes()
        if b"\0" in data[:8192]:
            return self.skip("binary", p, named)
        if PRIVATE_KEY.search(data):
            return self.skip("secret", p, named)
        self.text(rel(p), data.decode("utf-8", errors="replace"))

    def text(self, label, text, kind="file"):
        lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]  # as editors count: not splitlines()
        if lines and lines[-1] == "":
            lines.pop()
        body = "\n".join(f"{i}| {line}" for i, line in enumerate(lines, 1))  # numbered, so answers can cite lines
        self.blocks.append({"type": "text", "text": f'<file path="{label}">\n{body}\n</file>'})
        self.count(kind, tok(text) + len(lines))

    def raw(self, kind, text):
        self.blocks.append({"type": "text", "text": text})
        self.count(kind, tok(text))

    def shared(self, cache):
        """The blocks as a prefix every job shares, cache-marked on the last one ("5m", "1h" or None)."""
        blocks = [dict(b) for b in self.blocks]
        if blocks and cache:
            blocks[-1]["cache_control"] = {"type": "ephemeral", "ttl": cache}
        return blocks

    def summary(self):
        parts = [f"{v} {k}{'' if v == 1 else 's'}" for k, v in self.n.items()]
        if self.urls:
            parts.append(f"{len(self.urls)} URL{'' if len(self.urls) == 1 else 's'}")
        s = f"inputs: {', '.join(parts)} (~{self.tokens:,} tokens)" if parts else "inputs: none"
        for reason, names in self.skipped.items():
            s += f"; skipped {reason}: " + ", ".join(names[:5]) + (f" +{len(names) - 5} more" if len(names) > 5 else "")
        return s


def with_urls(text, urls):
    return text + ("\n\nURLs to read:\n" + "\n".join(f"- {u}" for u in urls) if urls else "")


def system_text(x, default):
    s = x.system
    if s is None:
        return default
    if s.lower() == "none":
        return None
    return Path(s[1:]).read_text() if s.startswith("@") else s


# ---------------------------------------------------------------- API

KEY_ENV = "CONSOLE_MODELS_API_KEY"  # its own name: a proxy setup's ANTHROPIC_API_KEY is never picked up by mistake


def key_place():
    c = catalog.config()
    return c.get("keyring_service", "console-models"), c.get("keyring_account", "anthropic-api-key")


def find_key():
    """(key, where) from the environment or the system's secret store; (None, why) when there is none."""
    if os.environ.get(KEY_ENV):
        return os.environ[KEY_ENV].strip(), KEY_ENV
    return keystore.get(*key_place())


def key():
    k, where = find_key()
    if not k:
        sys.exit(f"STOPPED: no API key ({where}). Ask the user to run `run key set` in a terminal, or to set {KEY_ENV}.")
    return k


def cmd_key(x):
    svc, acct = key_place()
    if x.action == "check":
        k, where = find_key()
        return print(f"key found in {where}" if k else f"no key: {where}")
    if x.action == "delete":
        keystore.delete(svc, acct)
        return print(f"deleted the key stored under {svc} / {acct}")
    if not sys.stdin.isatty():
        sys.exit("run `key set` in a terminal of your own: it asks for the key without showing it")
    print(keystore.set_interactive(svc, acct))


def cmd_doctor(x):
    """Free checks an installing agent can read: each line 'ok' or 'todo', then what to do next. Spends nothing."""
    here = Path(__file__).resolve().parent
    run = here / ("run.cmd" if os.name == "nt" else "run")
    todo = []
    say = lambda ok, what: print(f"{'ok  ' if ok else 'todo'} {what}")
    say(True, f"Python {sys.version.split()[0]} at {sys.executable}")
    say(True, f"skill folder {here}")
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / ".write-test").write_text("x")
        (STATE / ".write-test").unlink()
        say(True, f"state folder {STATE} is writable")
    except OSError as e:
        say(False, f"state folder {STATE} is not writable ({e}); set CONSOLE_MODELS_HOME to a folder that is")
        todo.append("agent: set CONSOLE_MODELS_HOME to a writable folder")
    age = catalog._age_days(CAT)
    say(age <= catalog.MAX_AGE_DAYS, f"prices from {CAT.get('updated')} ({int(age)} days old; runs refresh them after "
        f"{catalog.MAX_AGE_DAYS})")
    try:  # no key: the answer is a 401, which proves the network path and certificates work
        api.Client(api_key="none", max_retries=0, timeout=15)._json("GET", "/v1/models")
        say(True, "api.anthropic.com is reachable")
    except api.APIError as e:
        reachable = e.status_code is not None
        say(reachable, "api.anthropic.com is reachable" if reachable else f"cannot reach api.anthropic.com: {e.message}")
        if not reachable:
            todo.append("user: fix the network or certificates for api.anthropic.com")
    k, where = find_key()
    say(bool(k), f"API key found in {where}" if k else f"no API key: {where}")
    if not k:
        todo.append(f"user, in their own terminal (never the agent): {run} key set   (or set {KEY_ENV})")
    else:
        todo.append(f"agent: tell the user, then run `{run} smoke`: one tiny paid call (under $0.001) that checks the key "
                    "and the balance")
    print("\nNEXT:\n" + "\n".join(f"- {t}" for t in todo))
    sys.exit(0 if k and len(todo) == 1 else 1)


def cmd_update_prices(x):
    old = catalog.load(refresh=False)
    try:
        new = catalog.validate(catalog.build(catalog.fetch(catalog.PRICING_URL), catalog.fetch(catalog.MODELS_URL)), old)
    except Exception as e:
        sys.exit(f"FAIL price update: {e}")
    changes = catalog.diff(old, new)
    if not x.dry_run:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "models.json").write_text(json.dumps(new, indent=1) + "\n")
    print("\n".join(changes) or f"prices are current ({len(new['models'])} models)")


def make_client():
    for v in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        os.environ.pop(v, None)  # the key goes to Anthropic only, whatever a proxy setup exported
    return api.Client(api_key=key(), base_url="https://api.anthropic.com", timeout=600, max_retries=2)


def strict(s):
    if isinstance(s, dict):
        s = {k: strict(v) for k, v in s.items()}
        t = s.get("type")
        if t == "object" or (isinstance(t, list) and "object" in t):
            s["additionalProperties"] = False
            s["required"] = list((s.get("properties") or {}).keys())
    elif isinstance(s, list):
        s = [strict(v) for v in s]
    return s


def tools_for(model, web, urls):
    """Server-side web tools: they run at Anthropic, no client loop. Models before Claude 4.6 get the versions
    without dynamic filtering."""
    if not (web or urls):
        return []
    new = not re.match(r"claude-(3|haiku-4|sonnet-4-[0125]|opus-4-[0125])", model)
    tools = [{"type": "web_fetch_20260209" if new else "web_fetch_20250910", "name": "web_fetch",
              "max_uses": 8 + len(urls), "max_content_tokens": 25000}]
    if web:
        tools.insert(0, {"type": "web_search_20260209" if new else "web_search_20250305", "name": "web_search",
                         "max_uses": 8})
    return tools


def base_request(x, model, messages, system, tools, cache_all=False):
    oc = {"effort": x.effort}
    if x.schema_obj:
        oc["format"] = {"type": "json_schema", "schema": x.schema_obj}
    req = {"model": model, "max_tokens": x.max_tokens, "output_config": oc, "messages": messages}
    if system:
        req["system"] = system
    if tools:
        req["tools"] = tools
    if cache_all:  # automatic caching: a follow-up within 5 minutes re-reads the conversation at 2.5-10% of the input price
        req["cache_control"] = {"type": "ephemeral"}
    return req


def stream_once(client, req, fallback, started=None):
    fb = fallback and not req["model"].startswith("claude-haiku")  # Haiku has no refusal fallback
    betas = [FALLBACK_BETA] * fb + [EFFORT_BETA] * any(m.get("role") == "system" for m in req["messages"])
    if betas:
        cm = client.beta.messages.stream(**req, betas=betas, **({"fallbacks": "default"} if fb else {}))
    else:
        cm = client.messages.stream(**req)
    with cm as st:
        if started:  # from the first event on, this request's cache entry is readable
            next(st, None)
            started()
        return st.get_final_message()


def dump(blocks):
    """Content blocks as plain dicts in wire form (by alias: a fallback block's `from`, not `from_`)."""
    return [b.model_dump(mode="json", exclude_none=True, by_alias=True) for b in blocks]


def echo_blocks(content):
    """Assistant content as it may be sent back. Before the last fallback block only text, the fallback blocks and
    server-tool calls paired with their results may go back; thinking, tool_use and anything else may not."""
    last = max((i for i, b in enumerate(content) if b.get("type") == "fallback"), default=-1)
    if last < 0:
        return content
    before = content[:last]
    answered = {b.get("tool_use_id") for b in before if b.get("tool_use_id")}
    keep = [b for b in before if b.get("type") in ("text", "fallback") or b.get("type", "").endswith("_tool_result")
            or (b.get("type") == "server_tool_use" and b.get("id") in answered)]
    return keep + content[last:]


def run_turn(client, req, fallback, started=None):
    """One assistant answer, resumed across server-tool pauses. Returns (content blocks as dicts, messages).
    When a later round fails, the exception carries the rounds already billed as .msgs."""
    content, msgs = [], []
    try:
        for _ in range(MAX_ROUNDS):
            r = req if not content else \
                dict(req, messages=req["messages"] + [{"role": "assistant", "content": echo_blocks(content)}])
            m = stream_once(client, r, fallback, started)
            started = None
            msgs.append(m)
            content = content + dump(m.content)
            if m.stop_reason != "pause_turn":
                break
    except Exception as e:
        e.msgs = msgs
        raise
    return content, msgs


def price(model, prompt_tokens=0):
    """USD per million tokens: (input, output, cache read, 5-minute write, 1-hour write); zeros when unknown."""
    return catalog.rates(CAT, model, prompt_tokens) or (0, 0, 0, 0, 0)


def attempts(m):
    """Usage of each billed attempt in one response, with the model that ran it: usage.iterations when the API
    reports them (server-tool loops, fallbacks; top-level usage then covers only the attempt that answered)."""
    u = m.usage.model_dump()
    return [dict(i, model=i.get("model") or m.model) for i in u.get("iterations") or []] or [dict(u, model=m.model)]


def tokens_of(msgs):
    """Summed token counts over every round and attempt."""
    t = {}
    for m in msgs:
        for a in attempts(m):
            for f in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                t[f] = t.get(f, 0) + (a.get(f) or 0)
    t["searches"] = sum(((m.usage.model_dump().get("server_tool_use") or {}).get("web_search_requests") or 0)
                        for m in msgs)
    return t


def turn_cost(msgs, batch=False):
    """USD for one answer: every pause_turn round and every attempt in it, each at its own model's rates. A
    fallback's declined attempt is counted in full, so after a fallback this can err high, never low."""
    usd = 0.0
    for m in msgs:
        for a in attempts(m):
            inp, out, cr = a.get("input_tokens") or 0, a.get("output_tokens") or 0, a.get("cache_read_input_tokens") or 0
            cc = a.get("cache_creation") or {}
            if "ephemeral_5m_input_tokens" in cc or "ephemeral_1h_input_tokens" in cc:
                cw5, cw1 = cc.get("ephemeral_5m_input_tokens") or 0, cc.get("ephemeral_1h_input_tokens") or 0
            else:  # no breakdown: batches write 1-hour entries, the rest 5-minute ones
                cw = a.get("cache_creation_input_tokens") or 0
                cw5, cw1 = (0, cw) if batch else (cw, 0)
            pin, pout, pread, pw5, pw1 = price(a["model"], inp + cr + cw5 + cw1)  # the prompt decides long-prompt rates
            usd += (inp * pin + cw5 * pw5 + cw1 * pw1 + cr * pread + out * pout) / 1e6 / (2 if batch else 1)
    return usd + tokens_of(msgs)["searches"] * SEARCH_USD


def served_by(msgs):
    """The fallback model that served this answer, if one did (sticky turns carry no fallback block)."""
    for m in reversed(msgs):
        if any(a.get("type") == "fallback_message" for a in attempts(m)):
            return m.model
    return None


def answer_of(content):
    """The answer's text. After a fallback mid-answer, the next model continues the partial text, so all text counts."""
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def sources_of(content):
    found = {}
    for b in content:
        for c in b.get("citations") or []:
            if c.get("url"):
                found.setdefault(c["url"], c.get("title") or "")
        res = b.get("content") if b.get("type") == "web_fetch_tool_result" else None
        if isinstance(res, dict) and res.get("url"):
            found.setdefault(res["url"], "")
    return found


def add_sources(text, content):
    extra = [(u, t) for u, t in sources_of(content).items() if u not in text]
    if not extra:
        return text
    return text.rstrip() + "\n\nAlso cited or read:\n" + "\n".join(f"- {t + ' - ' if t else ''}{u}" for u, t in extra)


def settle(x, content, msgs, batch=False):
    """Judge a finished turn: (ok, note, text, partial, usd)."""
    m = msgs[-1]
    usd = turn_cost(msgs, batch)
    text = answer_of(content)
    fb = served_by(msgs)
    via = f" via {fb}" if fb else ""
    stop = m.stop_reason
    if stop == "pause_turn":
        why = "paused during web use; rerun without --batch" if batch else f"still searching after {MAX_ROUNDS} rounds; narrow the question"
        return False, why, text, bool(text.strip()), usd
    if stop == "model_context_window_exceeded":  # input plus output filled the 1M-token window
        return False, f"filled the context window{via}: send less input", text, bool(text.strip()), usd
    if stop == "max_tokens":
        if not text.strip():
            return False, "hit max_tokens before answering: lower --effort or split the job", "", False, usd
        fix = "lower --effort or ask for less" if x.max_tokens >= MAX_OUT else "raise --max-tokens, lower --effort, or ask for less"
        return False, f"cut off at max_tokens{via}: {fix}", text, True, usd
    if stop == "refusal":
        cat = getattr(getattr(m, "stop_details", None), "category", None)
        if batch and not m.model.startswith("claude-haiku"):
            hint = "rerun without --batch to get a fallback model, or with another -m"
        else:  # Haiku has no fallback, and the same model usually refuses again
            hint = "retry with another model (-m)"
        return False, f"refused{via} (category {cat}); {hint}", "", False, usd  # a refused partial is discarded
    if stop not in ("end_turn", "stop_sequence"):
        return False, f"unexpected stop_reason {stop}", text, False, usd
    if not text.strip():
        return False, "empty answer", "", False, usd
    if x.schema_obj:
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
        except ValueError:
            return False, "answer is not valid JSON", text, True, usd
    return True, via.strip(), text, False, usd


def usage_note(msgs, secs):
    t = tokens_of(msgs)
    parts = [f"in={t['input_tokens']}", f"out={t['output_tokens']}"]
    if t["cache_creation_input_tokens"]:
        parts.append(f"cache_write={t['cache_creation_input_tokens']}")
    if t["cache_read_input_tokens"]:
        parts.append(f"cache_read={t['cache_read_input_tokens']}")
    if t["searches"]:
        parts.append(f"searches={t['searches']}")
    if secs is not None:
        parts.append(f"{secs}s")
    return " ".join(parts)


def stop_all(reason, fatal):
    halt_why.append((reason, fatal))
    halt.set()


def explain(e):
    """One-line reason for an API error; stops the run when no later call could succeed either."""
    body = getattr(e, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    msg = err.get("message") or getattr(e, "message", "") or str(e)
    status = getattr(e, "status_code", None)
    if status in (401, 402, 403) or err.get("type") == "billing_error" \
            or (err.get("details") or {}).get("error_code") == "enforced_spend_limit_reached" \
            or any(t in msg.lower() for t in ("credit balance", "spend limit")):
        stop_all(f"{status} {msg[:200]}", fatal=True)
    return f"API {status or 'connection error'}: {msg[:200]}"


def lost_turn(e, kind, model, **kw):
    """(reason, cost) for a call that raised. Rounds billed before the failure still go to the ledger."""
    why = explain(e) if isinstance(e, api.APIError) else f"{type(e).__name__}: {str(e)[:200]}"
    msgs = getattr(e, "msgs", None) or []
    usd = turn_cost(msgs) if msgs else 0.0
    if msgs:
        ledger(kind, model, usd, msgs, failed=True, **kw)
    return why, usd


def fail_exit(failed):
    fatal = [r for r, f in halt_why if f]
    if fatal:
        note(f"STOPPED: {fatal[0]}  -> tell the user; do not relaunch")
        sys.exit(2)
    if failed:
        sys.exit(1)


# ---------------------------------------------------------------- ledger, threads, cost limits

def ledger(cmd, model, usd, msgs, **kw):
    t = tokens_of(msgs)
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "cmd": cmd, "model": model, "usd": round(usd, 6),
           "in": t["input_tokens"] + t["cache_creation_input_tokens"] + t["cache_read_input_tokens"],
           "out": t["output_tokens"], "cwd": os.getcwd(), **{k: v for k, v in kw.items() if v}}
    with io_lock:
        STATE.mkdir(parents=True, exist_ok=True)
        with open(STATE / "ledger.jsonl", "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def ledger_rows():
    p = STATE / "ledger.jsonl"
    rows = []
    for line in (p.read_text().splitlines() if p.exists() else []):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def spent_today():
    day = time.strftime("%Y-%m-%d")
    return sum(r.get("usd", 0) for r in ledger_rows() if r.get("t", "").startswith(day))


def out_guess(x):
    """Output tokens one job is likely to use. Max effort thinks until it is done, so count its whole budget."""
    return x.max_tokens if x.effort == "max" else min(OUT_GUESS[x.effort], x.max_tokens)


def estimate(model, out, per_job, n=1, shared=0, web=False, urls=(), batch=False, cached=False):
    """Rough USD for n jobs of per_job input and out output tokens each, plus a shared prefix cached after the first.
    cached: the prompt is written to the cache (automatic caching), at 1.25x the input price."""
    # pages read: max_content_tokens holds a text page near 25K tokens; a PDF is not capped (500 kB is about 125K)
    fetched = (WEB_IN_GUESS if web else 0) + sum(125_000 if u.lower().split("?")[0].endswith(".pdf") else 25_000 for u in urls)
    pin, pout, pread, pw5, pw1 = price(model, per_job + shared + fetched)
    usd = n * (per_job * (pw5 if cached else pin) + fetched * pin + out * pout)
    if shared and n:
        write = pw1 if batch else pw5  # a batch keeps the shared prefix for an hour
        usd += shared * write + shared * pread * (n - 1) if n > 1 else shared * pin
    return usd / 1e6 / (2 if batch else 1) + (n * 8 * SEARCH_USD if web else 0)


def guard(x, usd, biggest, what, model):
    """Refuse calls too big for one request, or over the run's or the day's cost limit."""
    if biggest > (CAT["models"].get(model, {}).get("context") or 1_000_000) * 0.95:  # room left for the answer
        sys.exit(f"FAIL: one call would carry ~{biggest:,} input tokens, more than the model takes; narrow the "
                 "inputs (fewer folders, grep or tail the logs)")
    cap = x.max_cost if x.max_cost is not None else DEFAULTS[x.cmd][3]
    est = f"{'up to' if x.effort == 'max' else 'estimate'} ~${usd:.2f}"  # at max, the whole budget: see out_guess
    over = ""
    over = fix = ""
    if usd > cap:
        fix = "rerun with --max-cost USD"
        if price(model)[0] > price(MODELS["sonnet"])[0]:
            fix += f", or with -m sonnet (about ${usd * price(MODELS['sonnet'])[0] / price(model)[0]:.2f})"
        over = f"{est}, over the ${cap:g} limit for one {x.cmd} run"
    else:  # --max-cost raises the run's limit only: passing the daily limit takes its own OK
        today = spent_today()
        if today + usd > DAILY_CAP:
            over = f"Console spend today is ${today:.2f}; this run (~${usd:.2f}) would pass the ${DAILY_CAP:g} daily limit"
            fix = "rerun with CONSOLE_MODELS_DAILY_CAP=USD set for that command"
    note(f"{what}; {est}" + (f" (over a limit: {over})" if over and x.dry_run else ""))
    if over and not x.dry_run:
        note(f"HALTED: {over}. Ask the user; with their OK, {fix}.")
        sys.exit(3)


def new_thread_id():
    while True:
        tid = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
        if not (THREADS / f"{tid}.json").exists():
            return tid


def save_thread(req, content, msgs, tid=None, effort=None):
    """Keep the conversation so `reply` can continue it with the same system prompt and tools."""
    u = msgs[-1].usage
    with io_lock:
        THREADS.mkdir(parents=True, exist_ok=True)
        if tid is None:
            tid = new_thread_id()
            first = next((b["text"] for b in reversed(req["messages"][0]["content"]) if b.get("type") == "text"), "")
            with open(THREADS / "index.jsonl", "a") as f:
                f.write(json.dumps({"id": tid, "cwd": os.getcwd(), "t": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                    "model": req["model"], "q": " ".join(first.split())[:100]}, ensure_ascii=False) + "\n")
        th = {"id": tid, "model": req["model"], "effort": effort or req["output_config"]["effort"],
              "top_effort": req["output_config"]["effort"],
              "max_tokens": req["max_tokens"], "system": req.get("system"), "tools": req.get("tools"),
              "messages": req["messages"] + [{"role": "assistant", "content": echo_blocks(content)}],
              "in_tokens": u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0),
              "out_tokens": sum(m.usage.output_tokens for m in msgs)}
        (THREADS / f"{tid}.json").write_text(json.dumps(th, ensure_ascii=False))
    return tid


def load_thread(tid):
    if tid is None:
        idx = THREADS / "index.jsonl"
        mine = [r for r in (json.loads(l) for l in (idx.read_text().splitlines() if idx.exists() else []))
                if r.get("cwd") == os.getcwd()]
        if not mine:
            sys.exit("reply: no thread was started from this folder; give its id (printed after each answer)")
        tid = mine[-1]["id"]
        note(f"continuing thread {tid}: {mine[-1]['q'][:70]}")
    p = THREADS / f"{tid}.json"
    if not p.exists():
        sys.exit(f"reply: no thread {tid!r}")
    return json.loads(p.read_text())


# ---------------------------------------------------------------- ask, reply, review

def write_out(p, answer):
    """Write an answer to a file. A code file gets the code alone when the answer is exactly one fenced block."""
    p.parent.mkdir(parents=True, exist_ok=True)
    m = re.fullmatch(r"\s*```[\w+.-]*\n(.*?)\n```\s*", answer, re.S)
    code = m and p.suffix.lower() not in (".md", ".markdown", ".txt") and not re.search(r"^\s*```", m.group(1), re.M)
    p.write_text(m.group(1) + "\n" if code else answer)


def report_answers(x, results, show=None):
    several = len(results) > 1
    out = getattr(x, "out", None)
    failed = False
    for model, ok, why, answer, usd, tid in results:
        if several and not out:
            print(f"### {short(model)}" + (f" (thread {tid})" if tid else ""), flush=True)
        if answer and out:  # several models: answer.fable.md, answer.opus.md ...; a cut-off answer: answer.partial.md
            p = Path(out)
            p = p.with_name(f"{p.stem}.{short(model)}{p.suffix}") if several else p
            p = p if ok else p.with_name(f"{p.stem}.partial{p.suffix}")
            write_out(p, answer)
            why += f" -> {p}"
        elif answer:
            (show or print)(answer)
            sys.stdout.flush()
        follow = f' · follow up: run reply {tid} "..."' if tid else ""
        note(f"{'ok' if ok else 'FAIL'} {short(model)} {why}  ${usd:.4f}{follow}")
        failed = failed or not ok
    fail_exit(failed)


def cmd_ask(x, inp, text, system, kind="ask", show=None):
    models = list(dict.fromkeys(resolve(m) for m in x.model.split(",") if m.strip()))
    msg = {"role": "user", "content": inp.blocks + [{"type": "text", "text": with_urls(text, inp.urls)}]}
    per = inp.tokens + tok(text) + tok(system or "")
    usd = sum(estimate(m, out_guess(x), per, web=x.web, urls=inp.urls, cached=True) for m in models)
    guard(x, usd, per, f"{inp.summary()} -> {', '.join(short(m) for m in models)} {x.effort}", models[0])
    if x.dry_run:
        return
    client = make_client()

    def one(model):
        req = base_request(x, model, [msg], system, tools_for(model, x.web, inp.urls), cache_all=True)
        t0 = time.time()
        try:
            content, msgs = run_turn(client, req, x.fallback)
        except Exception as e:  # an API error, or e.g. a stream dropped mid-answer
            why, usd = lost_turn(e, kind, model)
            return model, False, why, "", usd, None
        ok, why, answer, partial, usd = settle(x, content, msgs)
        tid = save_thread(req, content, msgs) if ok or partial else None
        ledger(kind, model, usd, msgs, thread=tid)
        return model, ok, f"{why} {usage_note(msgs, int(time.time() - t0))}".strip(), answer, usd, tid

    if len(models) == 1:
        results = [one(models[0])]
    else:
        with ThreadPoolExecutor(len(models)) as pool:
            results = list(pool.map(one, models))
    report_answers(x, results, show)


def question_text(x):
    if x.file:
        return Path(x.file).read_text()
    if x.text not in (None, "-"):
        return x.text
    if "-" in x.input:
        sys.exit("ask: stdin can feed the question or one -i input, not both")
    if x.text is None and sys.stdin.isatty():
        sys.exit('ask: give the question, -f FILE, or "-" to read it from stdin')
    return sys.stdin.read()


def cmd_reply(x):
    args = list(x.args)
    if len(args) + bool(x.file) > 2:
        sys.exit('reply: give [ID] "follow-up", quoted as one argument, or [ID] -f FILE')
    tid = args.pop(0) if len(args) + bool(x.file) == 2 else None
    text = Path(x.file).read_text() if x.file else (args[0] if args else "")
    if text == "-":
        text = sys.stdin.read()
    if not text.strip():
        sys.exit("reply: give the follow-up text")
    th = load_thread(tid)
    inp = Inputs(x.input)
    if inp.urls and not any(t.get("name") == "web_fetch" for t in th.get("tools") or []):
        sys.exit("reply: this thread has no web access, so it can't read URLs; start a new `ask` with -i URL")
    x.model = resolve(x.model) if x.model else th["model"]
    now, top = th["effort"], th.get("top_effort", th["effort"])
    x.effort = x.effort or now
    x.max_tokens = x.max_tokens or max(th["max_tokens"], DEEP.get(x.effort, 0))
    msg = {"role": "user", "content": inp.blocks + [{"type": "text", "text": with_urls(text, inp.urls)}]}
    per = th.get("in_tokens", 0) + th.get("out_tokens", 0) + inp.tokens + tok(text)
    guard(x, estimate(x.model, out_guess(x), per, urls=inp.urls, cached=True), per, f"thread {th['id']} ({short(x.model)} {x.effort}); {inp.summary()}",
          x.model)
    if x.dry_run:
        return
    client = make_client()
    # A new effort goes in a system message before this turn: changing the request's own effort would make the API
    # re-bill the thread after its first answer as a fresh cache write, while this way it stays a cache read.
    turn = [{"role": "system", "content": [], "output_config": {"effort": x.effort}}] if x.effort != now else []
    req = {"model": x.model, "max_tokens": x.max_tokens, "output_config": {"effort": top},
           "messages": th["messages"] + turn + [msg], "cache_control": {"type": "ephemeral"}}
    if x.schema_obj:
        req["output_config"]["format"] = {"type": "json_schema", "schema": x.schema_obj}
    for k in ("system", "tools"):  # unchanged from the first turn: models that check their thinking history reject an edited one
        if th.get(k):
            req[k] = th[k]
    t0 = time.time()
    try:
        content, msgs = run_turn(client, req, x.fallback)
    except Exception as e:
        why, usd = lost_turn(e, "reply", x.model, thread=th["id"])
        return report_answers(x, [(x.model, False, why, "", usd, None)])
    ok, why, answer, partial, usd = settle(x, content, msgs)
    tid = save_thread(req, content, msgs, tid=th["id"], effort=x.effort) if ok or partial else None
    ledger("reply", x.model, usd, msgs, thread=th["id"])
    report_answers(x, [(x.model, ok, f"{why} {usage_note(msgs, int(time.time() - t0))}".strip(), answer, usd, tid)])


def git(*args, cwd=None, errors="surrogateescape"):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", errors=errors)
    if r.returncode:
        sys.exit(f"review: git {' '.join(args)} failed: {r.stderr.strip()[:200]}")
    return r.stdout


def git_names(*args, cwd=None):
    """File names from a git command run with -z: exact, whatever characters they contain."""
    return sorted({n for n in git(*args, "-z", cwd=cwd).split("\0") if n})


def show_findings(text):
    try:
        r = json.loads(text)
    except ValueError:
        return print(text)
    for f in r.get("findings") or []:
        print(f"{f.get('severity', '?'):6} {f.get('file')}:{f.get('line')}  {f.get('issue')}  -> {f.get('fix')}")
    print(("summary: " if r.get("findings") else "no findings: ") + (r.get("summary") or ""))


def cmd_review(x):
    top = git("rev-parse", "--show-toplevel").strip()
    has_head = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=top, capture_output=True).returncode == 0
    rev = base = x.rev or "HEAD"
    if x.rev and has_head:  # a branch: compare with where this work left it, not with whatever it has gained since
        mb = subprocess.run(["git", "merge-base", x.rev, "HEAD"], cwd=top, capture_output=True, text=True)
        base = mb.stdout.strip() or x.rev
    label = rev if base == rev else f"{rev} (merge base {base[:10]})"
    diffable = bool(x.rev) or has_head
    names = git_names("diff", "--name-only", base, cwd=top) if diffable else git_names("ls-files", cwd=top)
    new = git_names("ls-files", "--others", "--exclude-standard", cwd=top)
    files = sorted(set(names + new))

    def secret(n):
        p = Path(top) / n
        return (SECRET.search(p.name) and not n.endswith(NOT_SECRET)) or \
            (p.is_file() and p.stat().st_size < 10_000_000 and PRIVATE_KEY.search(p.read_bytes()))
    hidden = [n for n in names if secret(n)]
    diff = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", base, "--", ".",
               *[f":(exclude,literal){n}" for n in hidden], cwd=top, errors="replace") if diffable else ""
    if PRIVATE_KEY.search(diff.encode()):
        sys.exit("review: the diff contains a private key; remove it from the change (or review without it)")
    if not diff.strip() and not files:
        return print(f"nothing to review: no changes against {label}")
    inp = Inputs()
    for n in hidden:
        inp.skip("secret", Path(top) / n)
    if diff.strip():
        inp.raw("diff", f'<diff against="{label}">\n{diff}\n</diff>')
    for n in files:
        if (Path(top) / n).is_file() and n not in hidden:
            inp.add_file(Path(top) / n, named=False)
    for s in x.input:
        inp.add(s)
    schema_given = x.schema_obj is not None
    x.schema_obj = x.schema_obj or strict(REVIEW_SCHEMA)
    text = (f"Review this change: the diff against {label}, then the full current text of each changed file."
            + (f" New files, not yet tracked by git, so not in the diff: {', '.join(new)}." if new else "")
            + (f" Focus on: {x.focus}" if x.focus else ""))
    cmd_ask(x, inp, text, system_text(x, REVIEW), "review", None if schema_given else show_findings)


# ---------------------------------------------------------------- many jobs: map, jobs, research

class Job:
    def __init__(self, jid, prompt, out, att=None):
        self.id, self.prompt, self.out = jid, prompt, Path(out)
        self.blocks, self.tokens = (att.blocks, att.tokens) if att else ([], 0)  # this job's own attachment
        self.partial = self.out.with_name(jid + ".partial.md")

    def raw_path(self):
        """A new record per attempt, so `cost DIR` also counts failed tries."""
        p, n = self.out.with_name(self.id + ".raw.json"), 1
        while p.exists():
            n += 1
            p = self.out.with_name(f"{self.id}.{n}.raw.json")
        return p


class Tally:
    def __init__(self):
        self.counts, self.total = {}, 0.0

    def add(self, st, job, note_, c=0.0, extra=None):
        self.counts[st] = self.counts.get(st, 0) + 1
        self.total += c
        print(f"{st:4} {job.out}  {note_}" + (f"  ${c:.4f}" if c else ""), flush=True)
        if extra:
            print(f"     {extra}", flush=True)

    def end(self):
        done = ", ".join(f"{v} {k}" for k, v in self.counts.items()) or "nothing to do"
        print(f"total: {done}  ${self.total:.4f}", flush=True)
        fatal = [r for r, f in halt_why if f]
        if fatal:
            print(f"STOPPED: {fatal[0]}  -> tell the user; do not relaunch")
            sys.exit(2)
        if self.counts.get("held"):
            print(f"HALTED: {halt_why[0][0]}. Jobs marked 'held' did not start. Ask the user; with their OK rerun "
                  "the same command with --max-cost USD.")
            sys.exit(3)
        if halt_why:  # the last jobs reached the limit: nothing was held back
            print(f"note: {halt_why[0][0]}")
        if self.counts.get("FAIL"):
            sys.exit(1)


def split_done(jobs, t):
    todo = []
    for j in jobs:
        if j.out.exists():
            t.add("skip", j, "exists")
        else:
            todo.append(j)
    return todo


def job_request(x, j, ctx, tools, system, urls):
    content = ctx + j.blocks + [{"type": "text", "text": with_urls(j.prompt, urls)}]
    # A web job loops: each search round re-sends all it read. The API caches those rounds only when the request
    # carries a cache marker, so add one if the shared prefix has none. A job without tools makes a single pass.
    marked = any("cache_control" in b for b in ctx)
    return base_request(x, x.model, [{"role": "user", "content": content}], system, tools, cache_all=bool(tools) and not marked)


def finish_job(x, j, req, content, msgs, kind, secs=None, batch=False):
    """Write the answer, its raw record and ledger line; return (status, note, cost, extra line)."""
    ok, why, text, partial, usd = settle(x, content, msgs, batch)
    raw = {"model": msgs[-1].model, "stop_reason": msgs[-1].stop_reason, "content": content,
           "usage": [m.usage.model_dump(mode="json") for m in msgs],
           "_meta": {"cost_usd": usd, "seconds": secs, "id": j.id, "batch": batch}}
    j.raw_path().write_text(json.dumps(raw, ensure_ascii=False, indent=1))
    tid = extra = None
    if ok:
        if kind == "research":
            text = add_sources(text, content)
            tid = save_thread(req, content, msgs)
            first = next((l.strip() for l in text.splitlines() if l.strip()), "")
            extra = f'{first[:220]} · follow up: run reply {tid} "..."'
        j.out.write_text(text)
        if j.partial.exists():
            j.partial.unlink()  # left over from an earlier, cut-off attempt
    elif partial:
        j.partial.write_text(text)
        why += f"; partial answer in {j.partial}"
    ledger(kind, msgs[-1].model, usd, msgs, out=str(j.out), thread=tid)
    return ("ok" if ok else "FAIL"), f"{why} {usage_note(msgs, secs)}".strip(), usd, extra


def run_parallel(client, x, jobs, inp, kind, system):
    t = Tally()
    todo = split_done(jobs, t)
    ctx = inp.shared("5m" if len(todo) > 1 else None)
    tools = tools_for(x.model, x.web, inp.urls)
    warm = threading.Event()  # with a cached shared prefix, the first job runs alone until its answer starts
    if not (ctx and len(todo) > 1):
        warm.set()
    first = todo[0] if todo else None
    limit = x.max_cost if x.max_cost is not None else DEFAULTS[x.cmd][3]
    spent, lock = [0.0], threading.Lock()

    def one(j):
        if j is not first:
            warm.wait()
        if halt.is_set():
            return j, "held", "not started: " + halt_why[0][0], 0.0, None
        req = job_request(x, j, ctx, tools, system, inp.urls)
        t0 = time.time()
        try:
            content, msgs = run_turn(client, req, x.fallback, warm.set if j is first else None)
            res = finish_job(x, j, req, content, msgs, kind, int(time.time() - t0))
        except Exception as e:  # an API error, or e.g. a stream dropped mid-answer: fail this job, keep the others going
            why, c = lost_turn(e, kind, x.model, out=str(j.out))
            res = ("FAIL", why, c, None)
        finally:
            if j is first:
                warm.set()
        with lock:  # checked here, before this worker takes its next job
            spent[0] += res[2]
            if spent[0] >= limit:
                stop_all(f"this run reached its ${limit:g} cost limit", fatal=False)
        return (j,) + res

    with ThreadPoolExecutor(max_workers=max(1, x.jobs)) as pool:
        for f in as_completed([pool.submit(one, j) for j in todo]):
            j, st, note_, c, extra = f.result()
            t.add(st, j, note_, c, extra)
    t.end()


def batch_state(x, jobs, inp, system):
    """This batch's resume file. Its name hashes everything sent, so a changed prompt, flag or input is a new batch."""
    tools = tools_for(x.model, x.web, inp.urls)
    h = hashlib.sha1(json.dumps([x.model, x.effort, x.max_tokens, x.schema_obj, system, tools], sort_keys=True).encode())
    for b in inp.blocks:
        h.update(json.dumps(b, sort_keys=True).encode())
    for j in jobs:
        h.update(f"{j.out}\0{j.prompt}\0{inp.urls}\0{json.dumps(j.blocks)}\0".encode())
    return jobs[0].out.parent / f".batch-{h.hexdigest()[:10]}.json"


def run_batch(client, x, jobs, inp, kind, system):
    t = Tally()
    if not jobs:
        return t.end()
    tools = tools_for(x.model, x.web, inp.urls)
    state = batch_state(x, jobs, inp, system)
    todo = split_done(jobs, t)
    if not todo:
        if state.exists():
            state.unlink()
        return t.end()
    cid = {j: f"j{n}" for n, j in enumerate(jobs)}  # by position: stable across reruns of the same command
    if state.exists():
        bid = json.loads(state.read_text())["id"]
        print(f"resuming batch {bid}", flush=True)
    else:
        ctx = inp.shared("1h" if len(todo) > 1 else None)
        reqs = [{"custom_id": cid[j], "params": job_request(x, j, ctx, tools, system, inp.urls)} for j in todo]
        try:
            bid = client.messages.batches.create(requests=reqs).id
        except api.APIError as e:
            why = explain(e)
            return t.end() if halt_why else sys.exit(f"FAIL batch not created: {why}")
        state.write_text(json.dumps({"id": bid}))
        print(f"batch {bid}: {len(reqs)} job{'' if len(reqs) == 1 else 's'} at half price; usually done within 1 h, "
              "at most 24 h", flush=True)
    shown = None
    while True:
        try:
            b = client.messages.batches.retrieve(bid)
        except api.APIError as e:
            why = explain(e)
            if halt_why:
                return t.end()  # the state file stays: the same command resumes later
            print(time.strftime("%H:%M ") + f"status check failed ({why}); retrying", flush=True)
            time.sleep(POLL_SECONDS)
            continue
        n = b.request_counts
        s = f"{b.processing_status}: {n.succeeded} done, {n.errored + n.expired + n.canceled} failed, {n.processing} running"
        if s != shown:
            print(time.strftime("%H:%M ") + s, flush=True)
            shown = s
        if b.processing_status == "ended":
            break
        time.sleep(POLL_SECONDS)
    by_cid = {c: j for j, c in cid.items()}
    ctx = inp.shared(None)
    for r in client.messages.batches.results(bid):
        j = by_cid.get(r.custom_id)
        if j is None or j.out.exists():
            continue
        if r.result.type == "succeeded":
            m = r.result.message
            content = dump(m.content)
            req = job_request(x, j, ctx, tools, system, inp.urls)
            st, note_, c, extra = finish_job(x, j, req, content, [m], kind, None, batch=True)
            t.add(st, j, note_, c, extra)
        else:
            err = getattr(getattr(getattr(r.result, "error", None), "error", None), "message", "")
            t.add("FAIL", j, f"batch item {r.result.type} {err}".strip())
    state.unlink()
    t.end()


def check_unique(jobs):
    seen = {}
    for j in jobs:
        k = str(j.out).lower()  # macOS file names ignore case
        if k in seen:
            sys.exit(f"two jobs would both write {j.out} ({seen[k]!r} and {j.id!r}): give each item its own id, "
                     "or rename one prompt file")
        seen[k] = j.id
    return jobs


def run_jobs(x, jobs, inp, kind, system):
    check_unique(jobs)
    todo = [j for j in jobs if not j.out.exists()]
    sizes = [tok(j.prompt) + j.tokens for j in todo]
    avg = sum(sizes) // max(1, len(sizes)) + tok(system or "")
    usd = estimate(x.model, out_guess(x), avg, len(todo), shared=inp.tokens, web=x.web, urls=inp.urls, batch=x.batch)
    what = f"{len(jobs)} job{'' if len(jobs) == 1 else 's'}, {len(todo)} to run on {short(x.model)} {x.effort}; {inp.summary()}"
    if x.batch and todo and batch_state(x, jobs, inp, system).exists():
        note(f"{what}; resuming a batch already submitted, so nothing new is spent")
    else:
        guard(x, usd, max(sizes, default=0) + inp.tokens, what, x.model)
    if x.dry_run:
        if todo:
            ex = Path(tempfile.mkdtemp(prefix="console-api-")) / (todo[0].id + ".prompt.md")  # a dry run leaves nothing here
            parts = [b.get("text", f"[{b['type']}]") for b in inp.blocks + todo[0].blocks]
            ex.write_text("\n\n".join(parts + [with_urls(todo[0].prompt, inp.urls)]))
            note(f"first prompt written to {ex}")
        return
    for d in {j.out.parent for j in jobs}:
        d.mkdir(parents=True, exist_ok=True)
    (run_batch if x.batch else run_parallel)(make_client(), x, jobs, inp, kind, system)


def build_jobs(x):
    files = [Path(p) for p in x.prompts + ([x.prompt] if x.prompt else []) if not OWN_FILES.search(p)]
    if not files:
        sys.exit("jobs: give at least one prompt file")
    if x.out:
        if len(files) > 1:
            sys.exit("--out works with one prompt only")
        return [Job(Path(x.out).stem, files[0].read_text(), x.out)]
    suffix = ".out.json" if x.schema else ".out.md"
    return [Job(f.stem, f.read_text(), f.with_name(f.stem + suffix)) for f in files]


def load_items(paths):
    ps = []
    for a in paths:  # a quoted glob is expanded here, so 'docs/**/*.md' works in any shell
        hits = [h for h in expand(a) if h.is_file() and not (OWN_FILES.search(h.name) or RECORDS.search(h.name))] \
            if any(c in a for c in "*?[") and not Path(a).exists() else [Path(a)]  # never the runner's own outputs
        if not hits:
            sys.exit(f"map: {a} matches no file")
        ps += hits
    ps = list(dict.fromkeys(ps))  # a file matched twice is one item
    rows = None
    if len(ps) == 1 and ps[0].suffix == ".jsonl":
        rows = [json.loads(line) for line in ps[0].read_text().splitlines() if line.strip()]
    elif len(ps) == 1 and ps[0].suffix == ".json":
        data = json.loads(ps[0].read_text())
        rows = data if isinstance(data, list) else None
    if rows is not None:  # rows of a list: {{field}} per row, {{item}} the whole row
        items = []
        for n, r in enumerate(rows, 1):
            it = dict(r) if isinstance(r, dict) else {}
            it.setdefault("id", f"{n:03d}")
            it.setdefault("item", r if isinstance(r, str) else json.dumps(r, ensure_ascii=False))
            items.append(it)
        return items
    items = []  # one item per file: {{item}} is its text; a JSON object's own fields work too
    for p in ps:
        if not p.is_file():
            sys.exit(f"map: item {p} is not a file (for a folder, give dir/*)")
        if p.suffix.lower() == ".pdf" or p.suffix.lower() in IMAGES:  # sent with its job; {{item}} is the path
            att = Inputs()
            att.add_file(p, named=True)
            items.append({"id": p.stem, "item": rel(p), "name": p.name, "_att": att})
            continue
        text = p.read_text()
        it = {}
        if p.suffix == ".json":
            try:
                v = json.loads(text)
                it = v if isinstance(v, dict) else {}
            except ValueError:
                pass
        it.update(id=p.stem, item=text)
        it.setdefault("name", p.name)
        items.append(it)
    stems = [i["id"].lower() for i in items]
    for i, p in zip(items, ps):  # files that share a name (a/index.ts, b/index.ts, a.md, a.txt) go by their paths
        if stems.count(i["id"].lower()) > 1:
            i["id"] = rel(p).strip("/").replace("/", "__")
    return items


def render(tpl, it):
    missing = sorted({k for k in VAR.findall(tpl) if k not in it})
    if missing:
        sys.exit(f"map: the template uses {missing}, but item {it['id']!r} has only "
                 f"{sorted(k for k in it if not k.startswith('_'))}")

    def value(m):
        v = it[m.group(1)]
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return VAR.sub(value, tpl)


def build_map(x):
    tpl_path = Path(x.template)
    tpl = tpl_path.read_text()
    out_dir = Path(x.out_dir) if x.out_dir else tpl_path.with_name(tpl_path.stem + "-out")
    suffix = ".out.json" if x.schema else ".out.md"
    jobs = []
    for it in load_items(x.items):
        jid = re.sub(r"[^\w.-]", "_", str(it["id"]))[:100]
        jobs.append(Job(jid, render(tpl, it), out_dir / (jid + suffix), it.get("_att")))
    return jobs


def build_research(x):
    qs = list(x.questions) + ([l.strip() for l in Path(x.file).read_text().splitlines() if l.strip()] if x.file else [])
    if not qs:
        sys.exit("research: give one or more questions, or -f FILE with one per line")
    out_dir = Path(x.out_dir or "research-out")
    jobs, seen = [], set()
    for n, q in enumerate(qs, 1):
        jid = re.sub(r"[^\w]+", "-", q.lower()).strip("-")[:60] or f"q{n}"
        while jid.lower() in seen:
            jid += f"-{n}"
        seen.add(jid.lower())
        jobs.append(Job(jid, q, out_dir / f"{jid}.out.md"))
    return jobs


# ---------------------------------------------------------------- collect, cost, smoke

def cmd_collect(x):
    rows = []
    fields = x.fields.split(",") if x.fields else None
    for p in sorted(Path(x.dir).glob("*.out.*")):
        jid, kind = p.name.rsplit(".out.", 1)
        if kind == "json":
            v = json.loads(p.read_text())
            if fields and isinstance(v, dict):
                v = {f: v.get(f) for f in fields}
            rows.append({"id": jid, **{k: w for k, w in v.items() if k != "id"}} if isinstance(v, dict)
                        else {"id": jid, "value": v})
        else:
            rows.append({"id": jid, "text": p.read_text()})
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    if x.out:
        Path(x.out).write_text(text)
        print(f"{len(rows)} answers -> {x.out}")
    else:
        print(text, end="")


def cmd_cost(x):
    if x.dirs:
        files = [f for d in x.dirs for f in Path(d).rglob("*.raw.json")]
        usd = sum(json.loads(f.read_text()).get("_meta", {}).get("cost_usd", 0) for f in files)
        return print(f"{len(files)} answers, total ${usd:.4f}")
    rows = ledger_rows()
    if not rows:
        return print("no calls recorded yet")
    today = time.strftime("%Y-%m-%d")
    week = time.strftime("%Y-%m-%d", time.localtime(time.time() - 6 * 86400))
    tot = lambda rs: f"${sum(r.get('usd', 0) for r in rs):.2f} ({len(rs)} calls)"
    recent = [r for r in rows if r.get("t", "")[:10] >= week]
    print(f"today {tot([r for r in rows if r.get('t', '')[:10] == today])} · last 7 days {tot(recent)} · "
          f"all time {tot(rows)} · daily limit ${DAILY_CAP:g}")
    by = {}
    for r in recent:
        k = f"{r.get('cmd')}/{short(r.get('model', '?'))}"
        by[k] = by.get(k, 0) + r.get("usd", 0)
    if by:
        print("last 7 days: " + ", ".join(f"{k} ${v:.2f}" for k, v in sorted(by.items(), key=lambda kv: -kv[1])))


def cmd_smoke(x):
    if x.dry_run:
        return note(f"smoke: would send one tiny call to {short(x.model)}, under $0.001")
    client = make_client()
    try:
        m = client.messages.create(model=x.model, max_tokens=64, output_config={"effort": "low"},
                                   messages=[{"role": "user", "content": "Say ok"}])
    except api.APIError as e:
        note(f"FAIL {explain(e)}")
        fail_exit(True)
    ledger("smoke", x.model, turn_cost([m]), [m])
    print(f"smoke ok: the key works and {x.model} answers")


# ---------------------------------------------------------------- command line

def parse():
    api = argparse.ArgumentParser(add_help=False)
    api.add_argument("-m", "--model", help="fable, opus, sonnet, haiku or a model id (ask and review: a comma list)")
    api.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    api.add_argument("--max-tokens", type=int, metavar="N", help="cap on output tokens, thinking included")
    api.add_argument("-i", "--input", action="append", default=[], metavar="PATH",
                     help="file, folder, glob, - (stdin), PDF, image or URL; repeatable")
    api.add_argument("--context", action="append", dest="input", default=[], help=argparse.SUPPRESS)
    api.add_argument("--schema", metavar="FILE", help="JSON Schema file: the answer is JSON (made strict for you)")
    api.add_argument("--system", metavar="TEXT", help="replace the built-in system prompt: text, @file, or none")
    api.add_argument("--web", action="store_true", help="let the model search and read the web ($10 per 1,000 searches)")
    api.add_argument("--no-fallback", dest="fallback", action="store_false", help="don't retry a refusal on another model")
    api.add_argument("--max-cost", type=float, metavar="USD", help="cost limit for this run (default $10, or CONSOLE_MODELS_RUN_CAP); the daily limit is CONSOLE_MODELS_DAILY_CAP")
    api.add_argument("--dry-run", action="store_true", help="show the inputs and the cost estimate; no API call")
    many = argparse.ArgumentParser(add_help=False)
    many.add_argument("-j", "--jobs", type=int, default=5, help="jobs at once (default 5)")
    many.add_argument("--batch", action="store_true",
                      help="Message Batches API: half price, done within 24 h (usually 1 h); rerun resumes")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask", parents=[api], help="consult a model; prints the answer")
    a.add_argument("text", nargs="?", help='the question, or "-" for stdin')
    a.add_argument("-f", "--file", help="read the question from FILE")
    a.add_argument("--out", help="write the answer to OUT instead of stdout")
    r = sub.add_parser("reply", parents=[api], help="continue a thread")
    r.add_argument("args", nargs="*", metavar="[ID] TEXT")
    r.add_argument("-f", "--file", help="read the follow-up from FILE")
    v = sub.add_parser("review", parents=[api], help="independent review of git changes")
    v.add_argument("rev", nargs="?", help="compare the working tree with REV (default HEAD: uncommitted changes)")
    v.add_argument("--focus", help="what to look at hardest")
    s = sub.add_parser("research", parents=[api, many], help="web research, one cited report per question")
    s.add_argument("questions", nargs="*")
    s.add_argument("-f", "--file", help="questions, one per line")
    s.add_argument("--out-dir", help="default: research-out")
    m = sub.add_parser("map", parents=[api, many], help="one job per item, from a template")
    m.add_argument("template", help="prompt with {{field}} placeholders")
    m.add_argument("items", nargs="+", help="a .jsonl file, a .json list, or one file per item")
    m.add_argument("--out-dir", help="default: <template name>-out next to the template")
    j = sub.add_parser("jobs", parents=[api, many], help="one job per prompt file")
    j.add_argument("prompts", nargs="*")
    j.add_argument("--prompt", help=argparse.SUPPRESS)  # old form: --prompt job.md --out job.json
    j.add_argument("--out", help=argparse.SUPPRESS)
    c = sub.add_parser("collect", help="answers in DIR as JSON lines")
    c.add_argument("dir")
    c.add_argument("--fields", help="comma-separated fields to keep from JSON answers")
    c.add_argument("--out", help="write to OUT instead of stdout")
    k = sub.add_parser("cost", help="spend from the ledger, or *.raw.json under DIRs")
    k.add_argument("dirs", nargs="*")
    sub.add_parser("smoke", parents=[api], help="one tiny call: key and balance OK?")
    ky = sub.add_parser("key", help="store, check or delete the API key in the system keychain")
    ky.add_argument("action", choices=("set", "check", "delete"))
    sub.add_parser("doctor", help="free setup checks; says what the user or agent still has to do")
    up = sub.add_parser("update-prices", help="refresh prices and models from Anthropic's pricing page")
    up.add_argument("--dry-run", action="store_true", help="show changes, write nothing")

    argv = sys.argv[1:]
    if argv and argv[0] not in SUBCOMMANDS + ("-h", "--help"):
        if not (argv[0].startswith("--prompt") or Path(argv[0]).is_file()):
            sys.exit(f"FAIL unknown command {argv[0]!r}: use one of {', '.join(c for c in SUBCOMMANDS if c != 'jobs')}, jobs")
        argv = ["jobs"] + argv  # old forms: run.py a.md b.md / run.py --prompt job.md --out job.json
    x = p.parse_args(argv)
    d = DEFAULTS.get(x.cmd)
    if d:
        if x.cmd != "reply":
            x.model = x.model or d[0]
            x.effort = x.effort or d[1]
            x.max_tokens = x.max_tokens or max(d[2], DEEP.get(x.effort, 0))
        if x.model and "," in x.model and x.cmd not in ("ask", "review"):
            p.error("several models (-m a,b) work with ask and review only")
        if x.model and "," not in x.model:
            x.model = resolve(x.model)
        for m in (x.model or "").split(","):
            if m.strip() and price(resolve(m))[0] == 0:
                p.error(f"no prices known for {m.strip()}, so no cost limit could stop it: use fable, opus, sonnet "
                        "or haiku, or a model listed on the pricing page (run `run update-prices` for new ones)")
        try:
            x.schema_obj = strict(json.loads(Path(x.schema).read_text())) if x.schema else None
        except (OSError, ValueError) as e:
            sys.exit(f"FAIL --schema {x.schema}: {e}")
    return x


def main():
    x = parse()
    if x.cmd == "key":
        return cmd_key(x)
    if x.cmd == "update-prices":
        return cmd_update_prices(x)
    if x.cmd == "doctor":
        return cmd_doctor(x)
    if x.cmd == "cost":
        return cmd_cost(x)
    if x.cmd == "collect":
        return cmd_collect(x)
    if x.cmd == "smoke":
        return cmd_smoke(x)
    if x.cmd == "ask":
        return cmd_ask(x, Inputs(x.input), question_text(x), system_text(x, CONSULT))
    if x.cmd == "reply":
        return cmd_reply(x)
    if x.cmd == "review":
        return cmd_review(x)
    if x.cmd == "research":
        x.web = True
        return run_jobs(x, build_research(x), Inputs(x.input), "research", system_text(x, RESEARCH))
    jobs = build_jobs(x) if x.cmd == "jobs" else build_map(x)
    run_jobs(x, jobs, Inputs(x.input), "map", system_text(x, None))


if __name__ == "__main__":
    main()
