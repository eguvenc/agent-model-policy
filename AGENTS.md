# AI Model Selection Policy

## 1. General Rules

- All LLM requests must be routed through OpenRouter.
- Model selection must follow the task-based policy defined below.
- Prefer cost-efficient models whenever they can reliably complete the task.
- Use Claude Sonnet 4.6 for tasks requiring advanced reasoning, architectural understanding, or critical code analysis.
- Do not switch models without a valid task-based reason.
- Never silently downgrade a task to a less capable model when quality or correctness may be affected.

## 2. Task-Based Model Assignment

| Task                | Model             | OpenRouter Model ID           |
| ------------------- | ----------------- | ----------------------------- |
| Simple code changes | Qwen4 35B A3B     | `qwen/qwen4-35b-a3b`          |
| Test writing        | Qwen3.6 35B A3B   | `qwen/qwen3.6-35b-a3b`        |
| Refactoring         | Claude Sonnet 4.6 | `anthropic/claude-sonnet-4.6` |
| Architecture design | Claude Sonnet 4.6 | `anthropic/claude-sonnet-4.6` |
| Code review         | Claude Sonnet 4.6 | `anthropic/claude-sonnet-4.6` |

## 3. Task Classification

Before starting a task, classify its complexity:

### Simple Tasks — Qwen4 35B A3B

- Small bug fixes
- Minor UI adjustments
- Simple CRUD operations
- Basic configuration changes
- Straightforward code modifications
- Documentation updates

### Testing Tasks — Qwen3.6 35B A3B

- Unit test creation
- Integration test creation
- API test implementation
- Test coverage improvements
- Test case generation

### Advanced Tasks — Claude Sonnet 4.6

- Refactoring across multiple modules
- Database schema and migration design
- Backend/frontend architectural changes
- Complex debugging
- Security-sensitive code changes
- Performance optimization
- Code review and quality assessment
- API and system architecture design

## 4. Escalation Rules

- If a Qwen model cannot solve a task reliably, escalate it to Claude Sonnet 4.6.
- If a task initially classified as simple reveals architectural complexity, switch to Claude Sonnet 4.6.
- Security-sensitive changes must always use Claude Sonnet 4.6.
- If a task involves multiple interconnected components, evaluate whether advanced reasoning is required before implementation.

## 5. Execution Rules

- Keep the selected model consistent throughout a task unless escalation is necessary.
- Do not use expensive models for routine operations.
- Always run relevant tests after code modifications.
- Model selection does not replace code validation.
- Never consider generated code correct without verification.

## 6. Project-Specific Priority

For the ConfIDent project, prioritize:

1. Code correctness and maintainability.
2. Security and data integrity.
3. Compatibility with the existing architecture.
4. Test coverage.
5. API consistency.
6. Efficient token usage and cost optimization.

The objective is to achieve high coding quality while minimizing OpenRouter API costs.
## 7. Agent Delegation (Claude Code)

The main session runs on Claude Sonnet 4.6 and delegates to the subagents in `.claude/agents/`:

| Task                       | Agent               |
| -------------------------- | ------------------- |
| Simple code changes        | `simple-coder`      |
| Unit and integration tests | `test-writer`       |
| Refactoring                | `refactoring-agent` |
| Architecture design        | `architect`         |
| Code review                | `code-reviewer`     |

- Delegate to the designated agent; do not do simple-coder work on Sonnet.
- Do not delegate trivial one-line edits: the delegation round-trip costs more than doing it directly.
- Security-sensitive work never goes to a Qwen agent.
- A Qwen agent that cannot do a task reliably begins its final reply with `ESCALATE: <reason>`.
  Hand that task to the appropriate Sonnet agent. The cost proxy counts these, per agent.
- The main agent reviews and validates every agent's output and owns the final result.
