# agent-model-policy

An open-source, task-based model selection and routing policy for AI coding agents using OpenRouter.

Cheap models do routine work; Claude Sonnet 4.6 does the work where quality matters. With this setup, Claude Code sends each task to the model the policy assigns to it. A local proxy blocks models outside the policy, enforces a budget and logs what every request cost.

| Task                | Agent               | OpenRouter model              |
| ------------------- | ------------------- | ----------------------------- |
| Simple code changes | `simple-coder`      | `qwen/qwen4-35b-a3b`          |
| Test writing        | `test-writer`       | `qwen/qwen3.6-35b-a3b`        |
| Refactoring         | `refactoring-agent` | `anthropic/claude-sonnet-4.6` |
| Architecture design | `architect`         | `anthropic/claude-sonnet-4.6` |
| Code review         | `code-reviewer`     | `anthropic/claude-sonnet-4.6` |

The main Claude Code session runs on Sonnet 4.6. It classifies each task, delegates it to the matching subagent, and reviews what comes back. The full rules are in [AGENTS.md](AGENTS.md). The problems this project addresses and its requirements are described in [REQUIREMENTS.md](REQUIREMENTS.md).

> **Not yet verified end to end.** Whether Claude Code passes the full OpenRouter model ID in a subagent's `model:` field through to OpenRouter has not been confirmed. Run the end-to-end test in [Verify the setup](#4-verify-the-setup) before you rely on the Qwen agents.

## What's in the repo

```
AGENTS.md                         the policy: task → model, escalation and delegation rules
CLAUDE.md                         imports AGENTS.md so Claude Code loads it
.claude/agents/*.md               the five subagents, each pinned to its model
.claude/settings.json             model defaults and the test hook (shared, holds no key)
.claude/hooks/run-tests.sh        runs your tests when a subagent finishes
bin/claude-or                     starts the proxy and Claude Code together
tools/cost_proxy.py               policy, budget and cost-logging proxy in front of OpenRouter
tools/cost_report.py              cost by model, by agent and by day, plus escalations
install.sh                        installs all of the above into another project
tests/                            policy, proxy and routing tests
```

Requirements: [Claude Code](https://code.claude.com), an [OpenRouter](https://openrouter.ai) API key and Python 3.10 or later. Everything uses only the Python standard library.

## 1. Install into your project

```bash
git clone <this repo> agent-model-policy
agent-model-policy/install.sh /path/to/your-project
```

`install.sh` keeps whatever your project already has:

- Files that exist and differ from ours are left alone. Pass `--force` to overwrite them.
- In `.claude/settings.json`, our env vars and hook are added and every other setting is kept.
- `@AGENTS.md` is appended to `CLAUDE.md` and `logs/` to `.gitignore`, unless they are already there.

You can run it again to update.

## 2. Start Claude Code

```bash
export OPENROUTER_API_KEY=sk-or-...      # put this in your shell profile, never in the repo
cd /path/to/your-project
bin/claude-or                            # takes any claude arguments, e.g. bin/claude-or -p "..."
```

`bin/claude-or` starts the proxy in the background if it isn't already running, points Claude Code at it and starts `claude`. The proxy keeps running after Claude Code exits; its output goes to `logs/proxy.log`. In Claude Code, run `/agents` to check that the five agents are listed.

To set budgets or other proxy options, see [Proxy options](#proxy-options):

```bash
export AGENT_POLICY_PROXY_ARGS="--daily-budget 5 --monthly-budget 60"
```

### What `.claude/settings.json` sets

- The main session and the `sonnet` alias use `anthropic/claude-sonnet-4.6`.
- The `haiku` alias uses `qwen/qwen4-35b-a3b`. Claude Code calls this alias for small background jobs such as titles and summaries, so they run on the cheap model and stay inside the policy.
- After any subagent that changed files finishes, the hook runs your test suite (section 3).

## 3. Daily use

Work as usual; the main session delegates on its own. You can also name the agent:

```
Use the test-writer agent to add unit tests for src/invoices/service.ts
Use the code-reviewer agent to review the current diff
```

| What happens                         | How it works                                                                                                                                                                                                                                       |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A Qwen agent hits something too hard | It starts its reply with `ESCALATE: <reason>`, and the main session hands the task to a Sonnet agent. The proxy counts these.                                                                                                                      |
| A subagent finishes after editing    | `.claude/hooks/run-tests.sh` runs your tests. If they fail, the output goes back to the subagent, and it must fix the tests or escalate before it can finish. Read-only agents and runs that changed no files are skipped.                        |
| A model outside `AGENTS.md` is asked | The proxy refuses it with HTTP 403 and logs it. Run the proxy with `--warn-only` to only log it.                                                                                                                                                   |
| The budget is used up                | The proxy refuses further requests with HTTP 429. It warns in `logs/proxy.log` when 80% of the budget is used.                                                                                                                                    |
| A Qwen request uses tools            | The proxy adds `provider.require_parameters: true` to the request, so that OpenRouter sends it only to a provider that supports tool calling. Not yet confirmed: whether OpenRouter's Anthropic-format endpoint (`/api/v1/messages`) honours this field. |

Not every request is delegated. One-line edits stay in the main session, because the round trip would cost more than doing the edit.

The hook detects the test command from `package.json`, `composer.json`, `go.mod`, `Cargo.toml`, a pytest config or `tests/test_*.py`. To choose the command yourself, set `AGENT_POLICY_TEST_CMD="npm run test:unit"`. To turn the hook off, set `AGENT_POLICY_SKIP_TESTS=1`.

### Costs

```bash
python3 tools/cost_report.py                  # everything in logs/openrouter-costs.jsonl
python3 tools/cost_report.py --since 2026-12-01
```

```
model                                  reqs     in tok   out tok     cost $  share
anthropic/claude-sonnet-4.6              41     812300     40120     3.0412    93%
qwen/qwen4-35b-a3b                       58     640200     51800     0.2210     7%

agent                  reqs     cost $  share  escalated
main                     35     2.6100    80%          0
refactoring-agent         6     0.4312    13%          0
simple-coder             40     0.1500     5%          3
test-writer              18     0.0710     2%          0
```

The figures above are made up, to show the format.

Each request is one line in `logs/openrouter-costs.jsonl`:

- time
- agent
- requested model, and the model and provider that actually answered
- tokens in and out
- cost in USD, as billed by OpenRouter (taken from its `/generation` endpoint, not estimated)
- escalation reason, when there is one

Each line is written a second or two after its response ends. The API key is never logged.

The agent is recognised by the first line of its prompt in `.claude/agents/`. Requests from the main session, and from any agent not found that way, are counted as `main`. A high `escalated` count for an agent means its tasks are too hard for its model: change the policy for that kind of task.

### Proxy options

`tools/cost_proxy.py` takes these options. When you use `bin/claude-or`, pass them in `AGENT_POLICY_PROXY_ARGS`.

| Option                          | Default                       | Purpose                                                 |
| ------------------------------- | ----------------------------- | ------------------------------------------------------- |
| `--port`                        | `8787` (`AGENT_POLICY_PORT`)  | port to listen on                                       |
| `--daily-budget`, `--monthly-budget` | none                     | USD limits per UTC day / month                          |
| `--warn-only`                   | off                           | log models outside the policy instead of blocking them |
| `--allow MODEL`                 |                               | allow another model ID; repeat for more                |
| `--policy`, `--agents-dir`      | `AGENTS.md`, `.claude/agents` | where the allowlist and the agent prompts are read from |
| `--no-require-parameters`       | off                           | don't add `provider.require_parameters`                |
| `--log`                         | `logs/openrouter-costs.jsonl` | cost log file                                          |

The proxy reads the allowlist and the agent prompts when it starts. After you change `AGENTS.md` or an agent file, stop the proxy (`pkill -f cost_proxy.py`); `bin/claude-or` starts a fresh one the next time you run it.

## 4. Verify the setup

```bash
# Free, no key needed: policy file, agents, proxy (against a fake OpenRouter), model catalog
python3 -m unittest discover -s tests -v
```

```bash
# Live, a fraction of a cent: each model is served by itself, and tool calling works
OPENROUTER_API_KEY=sk-or-... python3 -m unittest -v tests/test_openrouter_policy.py
```

```bash
# End to end through Claude Code: which model IDs Claude Code really sends for each agent
E2E_AGENTS=simple-coder,test-writer RUN_E2E=1 OPENROUTER_API_KEY=sk-or-... \
  python3 -m unittest -v tests/test_claude_code_agents.py
```

### If the end-to-end test fails

If Claude Code sends only `anthropic/...` model IDs for a Qwen agent, it is not passing the full ID in the agent's `model:` field through to OpenRouter. In that case, set `model: haiku` in the agent's file. The `haiku` alias already maps to `qwen/qwen4-35b-a3b`. Claude Code has only three model aliases, so in this mode the two Qwen agents may have to share one model.

## Changing the policy

1. Edit the table in `AGENTS.md` and the `model:` field of the matching agent in `.claude/agents/`.
2. Update `EXPECTED_POLICY` in `tests/test_openrouter_policy.py`. That test fails on purpose when the policy changes, so the change gets reviewed.
3. Run the tests, and restart the proxy so that it reads the new allowlist.

To add a task type:

1. Add a row to the table in `AGENTS.md`.
2. Add an agent file whose `description` says when to use it.
3. Add the agent to `AGENT_TASK` in `tests/test_claude_code_agents.py`.
4. Run the tests.
