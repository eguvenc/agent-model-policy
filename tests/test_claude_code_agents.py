"""
Claude Code subagent routing tests.

  1. (offline) Each .claude/agents/*.md declares the model AGENTS.md assigns to its task.
  2. (e2e)     Runs the real `claude` CLI through a local recording proxy placed in
               front of OpenRouter, asks it to use each subagent, and checks which
               model IDs Claude Code actually sent. This answers the question
               "does `model: qwen/...` in a subagent really reach OpenRouter?".

Usage:
    python3 -m unittest -v tests/test_claude_code_agents.py

    # e2e (costs a little; needs the claude CLI and a key):
    RUN_E2E=1 OPENROUTER_API_KEY=sk-or-... python3 -m unittest -v tests/test_claude_code_agents.py
    # only some agents:
    E2E_AGENTS=simple-coder,test-writer RUN_E2E=1 ...
"""

import sys
import tempfile
import json
import os
import re
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from cost_proxy import CostProxy  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / ".claude" / "agents"
API_KEY = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")

# agent -> task row in AGENTS.md section 2
AGENT_TASK = {
    "simple-coder": "Simple code changes",
    "test-writer": "Test writing",
    "refactoring-agent": "Refactoring",
    "architect": "Architecture design",
    "code-reviewer": "Code review",
}


def frontmatter(path: Path) -> dict:
    m = re.match(r"---\n(.*?)\n---", path.read_text(), re.S)
    assert m, f"{path.name}: missing frontmatter"
    return dict(
        (k.strip(), v.strip())
        for k, v in (line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    )


def policy() -> dict:
    out = {}
    for line in (ROOT / "AGENTS.md").read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and (m := re.fullmatch(r"`([^`]+)`", cells[2])):
            out[cells[0]] = m.group(1)
    return out


# ---------------------------------------------------------------- tests

class TestAgentDefinitions(unittest.TestCase):

    def test_every_agent_exists(self):
        for agent in AGENT_TASK:
            self.assertTrue((AGENTS_DIR / f"{agent}.md").is_file(), agent)

    def test_agent_models_match_policy(self):
        pol = policy()
        for agent, task in AGENT_TASK.items():
            with self.subTest(agent=agent):
                fm = frontmatter(AGENTS_DIR / f"{agent}.md")
                self.assertEqual(fm.get("name"), agent)
                self.assertEqual(fm.get("model"), pol[task])

    def test_code_reviewer_is_read_only(self):
        tools = frontmatter(AGENTS_DIR / "code-reviewer.md").get("tools", "")
        self.assertNotIn("Edit", tools)
        self.assertNotIn("Write", tools)

    def test_claude_md_imports_policy(self):
        self.assertIn("@AGENTS.md", (ROOT / "CLAUDE.md").read_text())


@unittest.skipUnless(os.environ.get("RUN_E2E") and API_KEY and shutil.which("claude"),
                     "set RUN_E2E=1 and OPENROUTER_API_KEY, and install the claude CLI")
class TestClaudeCodeRouting(unittest.TestCase):

    def run_agent(self, agent: str) -> list:
        proxy = CostProxy(("127.0.0.1", 0), Path(tempfile.mkdtemp()) / "costs.jsonl")
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        env = {
            **os.environ,
            "ANTHROPIC_BASE_URL": proxy.url + "/api",
            "ANTHROPIC_AUTH_TOKEN": API_KEY,
            "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_MODEL": "anthropic/claude-sonnet-4.6",
        }
        prompt = (f"Use the {agent} subagent with this exact task: "
                  "'Reply with the single word OK. Do not use any tools.' "
                  "Then output its answer and nothing else.")
        try:
            r = subprocess.run(["claude", "-p", prompt], cwd=ROOT, env=env,
                               capture_output=True, text=True, timeout=300)
        finally:
            proxy.shutdown()
        print(f"\n  {agent}: models sent = {sorted(set(proxy.models))}")
        self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        return proxy.models

    def test_subagents_reach_openrouter_with_policy_model(self):
        only = os.environ.get("E2E_AGENTS")
        agents = only.split(",") if only else list(AGENT_TASK)
        for agent in agents:
            with self.subTest(agent=agent):
                expected = frontmatter(AGENTS_DIR / f"{agent}.md")["model"]
                sent = self.run_agent(agent)
                self.assertIn(expected, sent,
                              f"{agent} should call {expected}; Claude Code sent {sorted(set(sent))}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
