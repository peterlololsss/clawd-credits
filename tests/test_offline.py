"""Offline tests: price parsing, catalog checks, and the runner's dry runs. No API key and no network needed."""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "console-models"
FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SKILL))
import catalog  # noqa: E402


class Catalog(unittest.TestCase):
    def setUp(self):
        self.cat = catalog.build((FIX / "pricing.md").read_text(encoding="utf-8"), (FIX / "models.md").read_text(encoding="utf-8"))

    def test_aliases_point_at_the_newest_models(self):
        self.assertEqual(self.cat["aliases"], {"fable": "claude-fable-5-2", "opus": "claude-opus-5-5",
                                               "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"})

    def test_rates(self):
        self.assertEqual(catalog.rates(self.cat, "claude-fable-5-2"), (8, 40, 0.2, 10, 16))
        self.assertEqual(catalog.rates(self.cat, "claude-opus-4-5-20251101")[:2], (5, 25))  # a dated snapshot
        self.assertIsNone(catalog.rates(self.cat, "gpt-5"))

    def test_long_prompt_rate_card(self):
        self.assertEqual(catalog.rates(self.cat, "claude-haiku-5-5", 100_000)[:2], (0.1, 0.5))
        self.assertEqual(catalog.rates(self.cat, "claude-haiku-5-5", 100_001)[:2], (0.5, 2.5))

    def test_limits_and_search_price(self):
        m = self.cat["models"]["claude-sonnet-5-5"]
        self.assertEqual((m["context"], m["max_output"], m["default_effort"]), (1_000_000, 128_000, "high"))
        self.assertEqual(self.cat["web_search_per_search"], 0.01)

    def test_retired_models_are_left_out(self):
        self.assertNotIn("claude-opus-4-1", self.cat["models"])
        self.assertNotIn("claude-sonnet-4", self.cat["models"])

    def test_validate_accepts_and_refuses(self):
        catalog.validate(self.cat, self.cat)
        wild = json.loads(json.dumps(self.cat))
        wild["models"]["claude-fable-5-2"]["input"] = 80
        with self.assertRaises(ValueError):
            catalog.validate(wild, self.cat)
        broken = json.loads(json.dumps(self.cat))
        del broken["aliases"]["haiku"]
        with self.assertRaises(ValueError):
            catalog.validate(broken)

    def test_bundled_catalog_is_valid(self):
        catalog.validate(json.loads((SKILL / "models.json").read_text()))


class SkillFile(unittest.TestCase):
    def test_frontmatter_is_strict_yaml_safe(self):
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        front = text.split("---")[1]
        fields = dict(line.split(": ", 1) for line in front.strip().splitlines())
        self.assertEqual(fields["name"], "console-models")
        # ': ' or ' #' inside an unquoted value breaks strict YAML parsers (skill managers drop the description)
        self.assertNotIn(": ", fields["description"])
        self.assertNotIn(" #", fields["description"])
        self.assertLessEqual(len(fields["description"]), 1024)


class Runner(unittest.TestCase):
    def run_cli(self, *args):
        env = dict(os.environ, CONSOLE_MODELS_HOME=self.home, CONSOLE_MODELS_NO_REFRESH="1")
        env.pop("CONSOLE_MODELS_API_KEY", None)
        return subprocess.run([sys.executable, str(SKILL / "run.py"), *args], cwd=self.work, env=env,
                              capture_output=True, text=True, encoding="utf-8")

    def setUp(self):
        self.home, self.work = tempfile.mkdtemp(), tempfile.mkdtemp()

    def test_dry_run_estimates(self):
        r = self.run_cli("ask", "hi", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, r"fable high; estimate ~\$0\.\d\d")

    def test_dry_run_leaves_no_files(self):
        r = self.run_cli("research", "q1", "q2", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(self.work), [])

    def test_run_limit_halts(self):
        r = self.run_cli("ask", "hi", "--max-cost", "0.01")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("HALTED", r.stderr)

    def test_unknown_command(self):
        r = self.run_cli("aks", "hi")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unknown command", r.stderr)

    def test_missing_schema(self):
        r = self.run_cli("ask", "hi", "--schema", "nope.json", "--dry-run")
        self.assertIn("FAIL --schema", r.stderr)

    def test_key_from_environment(self):
        env = dict(os.environ, CONSOLE_MODELS_HOME=self.home, CONSOLE_MODELS_API_KEY="sk-ant-test-0000")
        r = subprocess.run([sys.executable, str(SKILL / "run.py"), "key", "check"], env=env, capture_output=True, text=True)
        self.assertIn("CONSOLE_MODELS_API_KEY", r.stdout)
        self.assertNotIn("sk-ant", r.stdout + r.stderr)  # the key itself is never shown


class StreamFolding(unittest.TestCase):
    """api.py folds server-sent events into one message the way the official SDK does."""

    def test_events_become_one_message(self):
        import api
        events = [
            {"type": "message_start", "message": {"id": "m", "model": "claude-haiku-5-5", "content": [],
                                                  "usage": {"input_tokens": 10, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hm"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "server_tool_use", "id": "t", "name": "web_search", "input": {}}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"query": '}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"x"}'}},
            {"type": "content_block_stop", "index": 1},
            {"type": "content_block_start", "index": 2, "content_block": {"type": "text", "text": "", "citations": None}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "text_delta", "text": "Hel"}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "text_delta", "text": "lo"}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "citations_delta", "citation": {"url": "u"}}},
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 42}},
            {"type": "message_stop"},
        ]
        s = api._Stream(None, {}, None)
        s._resp = [f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events]
        s._resp = [line + b"\n" for chunk in s._resp for line in chunk.split(b"\n")[:-1]]
        s._events = s._read()
        m = s.get_final_message()
        self.assertEqual(m.stop_reason, "end_turn")
        self.assertEqual(m.usage.output_tokens, 42)
        self.assertEqual(m.usage.input_tokens, 10)
        self.assertEqual([b.type for b in m.content], ["thinking", "server_tool_use", "text"])
        self.assertEqual(m.content[0].signature, "sig")
        self.assertEqual(m.content[1].model_dump()["input"], {"query": "x"})
        self.assertEqual(m.content[2].text, "Hello")
        self.assertEqual(m.content[2].model_dump(exclude_none=True)["citations"], [{"url": "u"}])

    def test_stream_error_event_raises(self):
        import api
        s = api._Stream(None, {}, None)
        s._resp = [b'data: {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}\n', b"\n"]
        s._events = s._read()
        with self.assertRaises(api.APIError):
            s.get_final_message()


@unittest.skipUnless(os.name == "nt", "Windows Credential Manager")
class WindowsKeystore(unittest.TestCase):
    def test_round_trip(self):
        import keystore
        target = "clawd-credits-test:ci"
        keystore._win_write(target, "sk-ant-test-roundtrip")
        try:
            self.assertEqual(keystore._win_read(target), "sk-ant-test-roundtrip")
        finally:
            keystore._win_delete(target)
        self.assertIsNone(keystore._win_read(target))


if __name__ == "__main__":
    unittest.main()
