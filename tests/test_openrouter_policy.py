"""
OpenRouter model policy tests.

Verifies that the model policy in AGENTS.md is actually applicable on OpenRouter:

  1. (offline) AGENTS.md task->model table parses and matches the expected policy.
  2. (catalog)  Every model ID exists in the OpenRouter catalog and supports tool calling.
  3. (live)     A request for each model is served by that same model (no silent
                substitution / downgrade) and tool calling works end to end.

Usage:
    python3 -m unittest -v tests/test_openrouter_policy.py

Live tests need OPENROUTER_API_KEY (or ANTHROPIC_AUTH_TOKEN) in the environment;
without it they are skipped. Each live call is capped at a few tokens.
Stdlib only: no pip install required.
"""

import json
import os
import re
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

API = "https://openrouter.ai/api/v1"
AGENTS_MD = Path(__file__).resolve().parent.parent / "AGENTS.md"
API_KEY = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")

# The policy we expect AGENTS.md to declare. If AGENTS.md changes, this test fails
# on purpose so the change is noticed and reviewed.
EXPECTED_POLICY = {
    "Simple code changes": "qwen/qwen4-35b-a3b",
    "Test writing": "qwen/qwen3.6-35b-a3b",
    "Refactoring": "anthropic/claude-sonnet-4.6",
    "Architecture design": "anthropic/claude-sonnet-4.6",
    "Code review": "anthropic/claude-sonnet-4.6",
}

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


# ---------------------------------------------------------------- helpers

def parse_policy(md_text: str) -> dict:
    """Extract {task: model_id} from the markdown table in AGENTS.md."""
    policy = {}
    for line in md_text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 3:
            continue
        m = re.fullmatch(r"`([^`]+)`", cells[2])
        if m:
            policy[cells[0]] = m.group(1)
    return policy


def http(method: str, path: str, body: dict | None = None, auth: bool = False, timeout=90):
    headers = {"Content-Type": "application/json", "X-Title": "model-policy-tests"}
    if auth:
        headers["Authorization"] = f"Bearer {API_KEY}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{method} {path} -> HTTP {e.code}: {e.read().decode()[:500]}")


def same_model(requested: str, served: str) -> bool:
    """OpenRouter may return a dated/variant slug (e.g. '...-20260101' or ':free')."""
    base = served.split(":")[0]
    return base == requested or base.startswith(requested + "-")


_catalog = None


def catalog() -> dict:
    global _catalog
    if _catalog is None:
        _catalog = {m["id"]: m for m in http("GET", "/models")["data"]}
    return _catalog


def policy_models() -> list:
    return sorted(set(parse_policy(AGENTS_MD.read_text()).values()))


# ---------------------------------------------------------------- tests

class TestPolicyFile(unittest.TestCase):
    """Offline: AGENTS.md declares the expected policy."""

    def test_agents_md_matches_expected_policy(self):
        self.assertEqual(parse_policy(AGENTS_MD.read_text()), EXPECTED_POLICY)

    def test_advanced_tasks_use_sonnet(self):
        policy = parse_policy(AGENTS_MD.read_text())
        for task in ("Refactoring", "Architecture design", "Code review"):
            self.assertEqual(policy[task], "anthropic/claude-sonnet-4.6", task)


class TestCatalog(unittest.TestCase):
    """Public catalog: models exist and can do tool calling (needed by agents)."""

    def test_models_exist(self):
        for model in policy_models():
            with self.subTest(model=model):
                self.assertIn(model, catalog(), f"{model} not in OpenRouter catalog")

    def test_models_support_tools(self):
        for model in policy_models():
            with self.subTest(model=model):
                m = catalog().get(model)
                if m is None:
                    self.skipTest(f"{model} missing (reported by test_models_exist)")
                params = m.get("supported_parameters") or []
                self.assertIn("tools", params, f"{model} does not advertise tool calling")


@unittest.skipUnless(API_KEY, "set OPENROUTER_API_KEY to run live tests")
class TestLiveRouting(unittest.TestCase):
    """Live: the model we ask for is the model that answers."""

    def chat(self, model, **extra):
        body = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the single word: OK"}],
            "max_tokens": 16,
            "temperature": 0,
            **extra,
        }
        return http("POST", "/chat/completions", body, auth=True)

    def test_no_silent_model_substitution(self):
        for model in policy_models():
            with self.subTest(model=model):
                resp = self.chat(model)
                served = resp.get("model", "")
                self.assertTrue(
                    same_model(model, served),
                    f"requested {model} but OpenRouter served {served}",
                )
                print(f"\n  {model:32} -> served by {served} via {resp.get('provider')}")

    def test_generation_record_matches(self):
        """Cross-check with OpenRouter's billing record (what Activity shows)."""
        model = policy_models()[0]
        gen_id = self.chat(model)["id"]
        for _ in range(10):  # record appears with a short delay
            time.sleep(2)
            try:
                rec = http("GET", f"/generation?id={gen_id}", auth=True)["data"]
                break
            except AssertionError:
                continue
        else:
            self.fail(f"generation {gen_id} not found")
        self.assertTrue(same_model(model, rec["model"]), rec["model"])

    def test_tool_calling_works(self):
        for model in policy_models():
            with self.subTest(model=model):
                resp = http("POST", "/chat/completions", {
                    "model": model,
                    "messages": [{"role": "user", "content": "What is the weather in Istanbul?"}],
                    "tools": [WEATHER_TOOL],
                    "tool_choice": "required",
                    "max_tokens": 200,
                    "provider": {"require_parameters": True},
                }, auth=True)
                calls = resp["choices"][0]["message"].get("tool_calls") or []
                self.assertTrue(calls, f"{model} returned no tool call")
                self.assertEqual(calls[0]["function"]["name"], "get_weather")
                args = json.loads(calls[0]["function"]["arguments"])
                self.assertIn("istanbul", args.get("city", "").lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
