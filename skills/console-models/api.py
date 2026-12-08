"""A small Anthropic API client on the Python standard library: streaming Messages, plain Messages and Message
Batches, which is all run.py uses. Its shape follows the official SDK's (client.messages.stream(...),
client.beta.messages.stream(..., betas=[...]), client.messages.batches.create(...)), so nothing needs installing.
"""
import json, random, time, urllib.error, urllib.request

API_VERSION = "2023-06-01"
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}
USER_AGENT = "clawd-credits/0.2 (python-urllib)"


class APIError(Exception):
    """Any failed call. status_code is None for connection errors; body is the decoded error JSON when there is one."""

    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.message, self.status_code, self.body = message, status_code, body


class Obj:
    """A response object: attribute access over the JSON the API returned (missing fields read as None)."""

    def __init__(self, data):
        self._d = data

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _wrap(self._d.get(name))

    def __getitem__(self, k):
        return _wrap(self._d[k])

    def model_dump(self, mode=None, exclude_none=False, by_alias=None):
        return _drop_none(self._d) if exclude_none else json.loads(json.dumps(self._d))

    def __repr__(self):
        return f"Obj({self._d!r})"


def _wrap(v):
    if isinstance(v, dict):
        return Obj(v)
    if isinstance(v, list):
        return [_wrap(i) for i in v]
    return v


def _drop_none(v):
    if isinstance(v, dict):
        return {k: _drop_none(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_drop_none(x) for x in v]
    return v


class Client:
    def __init__(self, api_key, base_url="https://api.anthropic.com", timeout=600, max_retries=2):
        self.api_key, self.base_url, self.timeout, self.max_retries = api_key, base_url.rstrip("/"), timeout, max_retries
        self.messages = _Messages(self, [])
        self.beta = type("Beta", (), {})()
        self.beta.messages = _Messages(self, None)

    # ---------------------------------------------------------------- HTTP

    def _open(self, method, path, body=None, betas=None, url=None):
        """The open response, after retrying what the API marks as worth retrying."""
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "user-agent": USER_AGENT,
                   "content-type": "application/json", "accept": "application/json"}
        if betas:
            headers["anthropic-beta"] = ",".join(betas)
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url or self.base_url + path, data=data, headers=headers, method=method)
            try:
                return urllib.request.urlopen(req, timeout=self.timeout)
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                try:
                    err = json.loads(raw)
                except ValueError:
                    err = None
                should = e.headers.get("x-should-retry")
                retry = should == "true" or (should != "false" and e.code in RETRY_STATUS)
                if not retry or attempt == self.max_retries:
                    msg = ((err or {}).get("error") or {}).get("message") if isinstance(err, dict) else None
                    raise APIError(msg or raw[:300] or e.reason, e.code, err) from None
                _sleep(attempt, e.headers.get("retry-after"))
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if attempt == self.max_retries:
                    reason = getattr(e, "reason", e)
                    hint = " (if this is a certificate error on macOS, run Install Certificates.command for your Python)" \
                        if "CERTIFICATE" in str(reason).upper() else ""
                    raise APIError(f"connection error: {reason}{hint}") from None
                _sleep(attempt, None)

    def _json(self, method, path, body=None, betas=None):
        with self._open(method, path, body, betas) as r:
            return json.loads(r.read().decode("utf-8"))


def _sleep(attempt, retry_after):
    try:
        wait = min(float(retry_after), 60) if retry_after else None
    except ValueError:
        wait = None
    time.sleep(wait if wait is not None else min(0.5 * 2 ** attempt, 8) * (0.75 + random.random() / 2))


class _Messages:
    def __init__(self, client, betas):
        self._c, self._fixed = client, betas
        self.batches = _Batches(client)

    def _split(self, kw):
        betas = kw.pop("betas", None) or self._fixed or None
        return kw, betas

    def create(self, **kw):
        body, betas = self._split(dict(kw))
        return Obj(self._c._json("POST", "/v1/messages", body, betas))

    def stream(self, **kw):
        body, betas = self._split(dict(kw))
        body["stream"] = True
        return _Stream(self._c, body, betas)


class _Stream:
    """Server-sent events folded into one message, as the SDK's get_final_message() returns it."""

    def __init__(self, client, body, betas):
        self._c, self._body, self._betas = client, body, betas
        self._resp, self._msg, self._json_parts = None, None, {}

    def __enter__(self):
        self._resp = self._c._open("POST", "/v1/messages", self._body, self._betas)
        self._events = self._read()
        return self

    def __exit__(self, *exc):
        if self._resp:
            self._resp.close()
        return False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._events)

    def get_final_message(self):
        for _ in self._events:
            pass
        if self._msg is None:
            raise APIError("the stream ended before a message started")
        return Obj(self._msg)

    def _read(self):
        data = []
        for raw in self._resp:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and data:
                ev = json.loads("\n".join(data))
                data = []
                self._apply(ev)
                yield ev
                if ev.get("type") == "message_stop":
                    return

    def _apply(self, ev):
        t = ev.get("type")
        if t == "error":
            err = ev.get("error") or {}
            raise APIError(err.get("message") or "stream error", None, ev)
        if t == "message_start":
            self._msg = ev["message"]
            self._msg.setdefault("content", [])
        elif t == "content_block_start":
            blocks = self._msg["content"]
            while len(blocks) <= ev["index"]:
                blocks.append(None)
            blocks[ev["index"]] = dict(ev["content_block"])
        elif t == "content_block_delta":
            b, d = self._msg["content"][ev["index"]], ev["delta"]
            kind = d.get("type")
            if kind == "input_json_delta":
                self._json_parts.setdefault(ev["index"], []).append(d.get("partial_json", ""))
            elif kind == "citations_delta":
                b.setdefault("citations", None)
                b["citations"] = (b["citations"] or []) + [d["citation"]]
            elif kind and kind.endswith("_delta"):  # text_delta, thinking_delta, signature_delta, ...
                field = kind[:-len("_delta")]
                b[field] = (b.get(field) or "") + (d.get(field) or "")
        elif t == "content_block_stop":
            parts = self._json_parts.pop(ev["index"], None)
            if parts is not None:
                s = "".join(parts)
                self._msg["content"][ev["index"]]["input"] = json.loads(s) if s else {}
        elif t == "message_delta":
            for k, v in (ev.get("delta") or {}).items():
                self._msg[k] = v
            for k, v in (ev.get("usage") or {}).items():
                if v is not None:
                    self._msg.setdefault("usage", {})[k] = v


class _Batches:
    def __init__(self, client):
        self._c = client

    def create(self, requests):
        return Obj(self._c._json("POST", "/v1/messages/batches", {"requests": requests}))

    def retrieve(self, batch_id):
        return Obj(self._c._json("GET", f"/v1/messages/batches/{batch_id}"))

    def results(self, batch_id):
        url = self.retrieve(batch_id).results_url
        if not url:
            raise APIError("the batch has no results yet")
        with self._c._open("GET", None, url=url) as r:
            for line in r:
                if line.strip():
                    yield Obj(json.loads(line))
