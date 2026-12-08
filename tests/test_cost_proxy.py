"""
Tests for tools/cost_proxy.py against a fake OpenRouter (no network, no key).

    python3 -m unittest -v tests/test_cost_proxy.py
"""

import http.server
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from cost_proxy import (CostProxy, agent_fingerprints, policy_models,  # noqa: E402
                        reply_text)

QWEN = "qwen/qwen4-35b-a3b"
SONNET = "anthropic/claude-sonnet-4.6"


class FakeOpenRouter(http.server.ThreadingHTTPServer):
    """Streams an Anthropic-style SSE reply whose text arrives in small pieces."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Fake)
        self.bodies = []
        self.reply_pieces = ["O", "K"]


class _Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.server.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        events = [{"type": "message_start", "message": {"id": "gen-123", "model": "x"}}]
        events += [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}}
                   for t in self.server.reply_pieces]
        out = "".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):  # /api/v1/generation?id=...
        out = json.dumps({"data": {"model": QWEN, "provider_name": "Fake", "tokens_prompt": 10,
                                   "tokens_completion": 2, "total_cost": 0.5}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class ProxyTest(unittest.TestCase):

    def setUp(self):
        self.fake = FakeOpenRouter()
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.log = Path(tempfile.mkdtemp()) / "costs.jsonl"
        self.proxy = None

    def tearDown(self):
        if self.proxy:
            self.proxy.shutdown()
            self.proxy.server_close()
        self.fake.shutdown()
        self.fake.server_close()

    def start(self, **kw):
        kw.setdefault("allowed", {QWEN, SONNET})
        self.proxy = CostProxy(("127.0.0.1", 0), self.log, upstream=self.fake.url_root,
                               agents=agent_fingerprints(ROOT / ".claude" / "agents"),
                               gen_delay=0.01, **kw)
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()

    def send(self, body: dict) -> int:
        req = urllib.request.Request(self.proxy.url + "/api/v1/messages",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "x-api-key": "sk-test"})
        try:
            with urllib.request.urlopen(req) as r:
                r.read()
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def records(self, n=1) -> list:
        for _ in range(300):
            if self.log.exists() and len(self.log.read_text().splitlines()) >= n:
                return [json.loads(l) for l in self.log.read_text().splitlines()]
            time.sleep(0.01)
        self.fail("no log record written")


FakeOpenRouter.url_root = property(lambda s: f"http://127.0.0.1:{s.server_address[1]}")


class TestLogging(ProxyTest):

    def test_logs_cost_tokens_and_agent(self):
        self.start()
        system = (ROOT / ".claude/agents/simple-coder.md").read_text().split("---", 2)[2]
        self.assertEqual(self.send({"model": QWEN, "system": system, "messages": []}), 200)
        r = self.records()[0]
        self.assertEqual(r["agent"], "simple-coder")
        self.assertEqual(r["generation_id"], "gen-123")
        self.assertEqual((r["model"], r["cost_usd"], r["tokens_prompt"]), (QWEN, 0.5, 10))
        self.assertNotIn("sk-test", self.log.read_text())

    def test_main_session_is_labelled_main(self):
        self.start()
        self.send({"model": SONNET, "system": [{"type": "text", "text": "You are Claude Code"}]})
        self.assertEqual(self.records()[0]["agent"], "main")

    def test_escalation_split_across_stream_events(self):
        self.start()
        self.fake.reply_pieces = ["ESC", "ALATE", ": touches auth", " middleware\nmore"]
        self.send({"model": QWEN, "messages": []})
        self.assertEqual(self.records()[0]["escalation"], "touches auth middleware")

    def test_no_escalation_on_normal_reply(self):
        self.start()
        self.send({"model": QWEN, "messages": []})
        self.assertNotIn("escalation", self.records()[0])


class TestPolicy(ProxyTest):

    def test_blocks_model_outside_policy(self):
        self.start()
        self.assertEqual(self.send({"model": "openai/gpt-5", "messages": []}), 403)
        self.assertEqual(self.fake.bodies, [])  # never reached OpenRouter
        r = self.records()[0]
        self.assertEqual((r["blocked"], r["policy_violation"]), ("policy", True))

    def test_warn_only_forwards_and_flags(self):
        self.start(enforce=False)
        self.assertEqual(self.send({"model": "openai/gpt-5", "messages": []}), 200)
        self.assertTrue(self.records()[0]["policy_violation"])

    def test_allowlist_comes_from_agents_md(self):
        self.assertEqual(policy_models(ROOT / "AGENTS.md"),
                         {QWEN, "qwen/qwen3.6-35b-a3b", SONNET})


class TestBudget(ProxyTest):

    def test_blocks_when_daily_budget_spent(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.log.write_text(json.dumps({"ts": now, "requested_model": QWEN, "cost_usd": 2.0}) + "\n")
        self.start(daily_budget=2.0)
        self.assertEqual(self.send({"model": QWEN, "messages": []}), 429)
        self.assertEqual(self.fake.bodies, [])

    def test_spend_accumulates_until_budget(self):
        self.start(daily_budget=0.9)  # each fake request costs 0.5
        self.assertEqual(self.send({"model": QWEN, "messages": []}), 200)
        self.records(1)
        self.assertEqual(self.send({"model": QWEN, "messages": []}), 200)
        self.records(2)
        self.assertEqual(self.send({"model": QWEN, "messages": []}), 429)

    def test_old_spend_does_not_count(self):
        self.log.write_text(json.dumps({"ts": "2020-01-01T00:00:00+00:00",
                                        "requested_model": QWEN, "cost_usd": 99}) + "\n")
        self.start(daily_budget=1, monthly_budget=1)
        self.assertEqual(self.send({"model": QWEN, "messages": []}), 200)


class TestRequireParameters(ProxyTest):

    def test_added_for_qwen_with_tools(self):
        self.start()
        self.send({"model": QWEN, "messages": [], "tools": [{"name": "x"}]})
        self.assertEqual(self.fake.bodies[0]["provider"], {"require_parameters": True})

    def test_not_added_without_tools_or_for_sonnet(self):
        self.start()
        self.send({"model": QWEN, "messages": []})
        self.send({"model": SONNET, "messages": [], "tools": [{"name": "x"}]})
        self.assertTrue(all("provider" not in b for b in self.fake.bodies))

    def test_existing_provider_settings_kept(self):
        self.start()
        self.send({"model": QWEN, "tools": [{"name": "x"}], "provider": {"order": ["A"]}})
        self.assertEqual(self.fake.bodies[0]["provider"],
                         {"order": ["A"], "require_parameters": True})


class TestReplyText(unittest.TestCase):

    def test_formats(self):
        self.assertEqual(reply_text(b'{"content":[{"type":"text","text":"hi"}]}'), "hi")
        self.assertEqual(reply_text(b'{"choices":[{"message":{"content":"hi"}}]}'), "hi")
        self.assertEqual(reply_text(b'data: {"choices":[{"delta":{"content":"h"}}]}\n\n'
                                    b'data: {"choices":[{"delta":{"content":"i"}}]}\n\n'
                                    b'data: [DONE]\n'), "hi")


if __name__ == "__main__":
    unittest.main(verbosity=2)
