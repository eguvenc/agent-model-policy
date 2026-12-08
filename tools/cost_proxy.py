#!/usr/bin/env python3
"""
OpenRouter policy & cost proxy.

Sits between Claude Code (or any client) and OpenRouter and:

  * logs every request with its real cost (from OpenRouter's /generation endpoint),
    the agent that made it and whether the agent asked for escalation;
  * enforces the model allowlist taken from AGENTS.md (blocks, or only warns);
  * enforces optional daily / monthly USD budgets;
  * asks OpenRouter to route tool-using Qwen requests only to providers that
    support every parameter sent (provider.require_parameters).

    python3 tools/cost_proxy.py --daily-budget 5 --monthly-budget 60
    export ANTHROPIC_BASE_URL=http://127.0.0.1:8787/api

or just use bin/claude-or, which starts the proxy and Claude Code together.
Summarise the log with tools/cost_report.py. Stdlib only.
The API key is taken from the forwarded request and is never logged.
"""

import argparse
import http.server
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOP = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding"}
GEN_ID = re.compile(rb'"id"\s*:\s*"(gen-[^"]+)"')
HEAD_LIMIT = 256 * 1024          # enough for the generation id and the reply's opening
ESCALATION_MARKER = "ESCALATE:"  # agents start their reply with this (see AGENTS.md)
TOOL_PARAM_PREFIXES = ("qwen/",)


# ---------------------------------------------------------------- policy files

def policy_models(agents_md: Path) -> set:
    """Model IDs from the task table in AGENTS.md."""
    models = set()
    for line in agents_md.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and (m := re.fullmatch(r"`([^`]+)`", cells[2])):
            models.add(m.group(1))
    return models


def agent_fingerprints(agents_dir: Path) -> dict:
    """{first line of each agent's system prompt: agent name}."""
    out = {}
    for f in sorted(agents_dir.glob("*.md")):
        m = re.match(r"---\n(.*?)\n---\n(.*)", f.read_text(), re.S)
        if not m:
            continue
        name = re.search(r"^name:\s*(\S+)", m.group(1), re.M)
        first = next((l.strip() for l in m.group(2).splitlines() if l.strip()), None)
        if name and first:
            out[first] = name.group(1)
    return out


# ---------------------------------------------------------------- response parsing

def reply_text(raw: bytes) -> str:
    """Assistant text from an Anthropic/OpenAI response, streamed (SSE) or not."""
    text = []

    def take(obj):
        if not isinstance(obj, dict):
            return
        d = obj.get("delta") or {}
        if isinstance(d, dict) and d.get("text"):
            text.append(d["text"])                                   # Anthropic stream
        for block in obj.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                text.append(block.get("text", ""))                   # Anthropic body
        for ch in obj.get("choices") or []:
            part = (ch.get("delta") or ch.get("message") or {}).get("content")
            if isinstance(part, str):
                text.append(part)                                    # OpenAI

    s = raw.decode("utf-8", "replace")
    if s.lstrip().startswith("{"):
        try:
            take(json.loads(s))
        except ValueError:
            pass
    else:
        for line in s.splitlines():
            if line.startswith("data:"):
                try:
                    take(json.loads(line[5:].strip()))
                except ValueError:
                    pass
    return "".join(text)


def auth_header(headers) -> str | None:
    if headers.get("Authorization"):
        return headers["Authorization"]
    if headers.get("x-api-key"):
        return "Bearer " + headers["x-api-key"]
    return None


# ---------------------------------------------------------------- server

class CostProxy(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, log_path: Path, *, upstream="https://openrouter.ai",
                 allowed: set | None = None, enforce=True,
                 daily_budget: float | None = None, monthly_budget: float | None = None,
                 agents: dict | None = None, require_tool_params=True, gen_delay=1.0):
        super().__init__(addr, Handler)
        self.log_path = Path(log_path)
        self.upstream = upstream.rstrip("/")
        self.allowed = allowed
        self.enforce = enforce
        self.daily_budget = daily_budget
        self.monthly_budget = monthly_budget
        self.agents = agents or {}
        self.require_tool_params = require_tool_params
        self.gen_delay = gen_delay
        self.models = []  # requested models, for tests
        self.lock = threading.Lock()
        self.spent = {}   # "YYYY-MM-DD" / "YYYY-MM" -> USD
        self.warned = set()
        if self.log_path.exists():
            for line in self.log_path.read_text().splitlines():
                try:
                    r = json.loads(line)
                    self._add_spent(r["ts"], r.get("cost_usd") or 0)
                except (ValueError, KeyError):
                    pass

    @property
    def url(self):
        return f"http://{self.server_address[0]}:{self.server_address[1]}"

    def _add_spent(self, ts: str, cost: float):
        for key in (ts[:10], ts[:7]):
            self.spent[key] = self.spent.get(key, 0.0) + cost

    def budget_error(self) -> str | None:
        now = datetime.now(timezone.utc).isoformat()
        for key, limit, label in ((now[:10], self.daily_budget, "daily"),
                                  (now[:7], self.monthly_budget, "monthly")):
            if limit is None:
                continue
            spent = self.spent.get(key, 0.0)
            if spent >= limit:
                return f"{label} OpenRouter budget of ${limit:.2f} reached (${spent:.4f} spent)"
            if spent >= 0.8 * limit and (key, label) not in self.warned:
                self.warned.add((key, label))
                print(f"[cost-proxy] warning: {label} budget 80% used "
                      f"(${spent:.4f} of ${limit:.2f})", file=sys.stderr)
        return None

    def agent_for(self, body: dict) -> str:
        system = json.dumps(body.get("system", ""))
        if not body.get("system"):  # OpenAI format keeps it in messages
            system = json.dumps([m for m in body.get("messages", []) if m.get("role") == "system"])
        for fingerprint, name in self.agents.items():
            if json.dumps(fingerprint)[1:-1] in system:
                return name
        return "main"

    def write(self, record: dict):
        with self.lock:
            if record.get("cost_usd"):
                self._add_spent(record["ts"], record["cost_usd"])
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a") as f:
                f.write(json.dumps(record) + "\n")

    def fetch_generation(self, gen_id: str, auth: str, attempts=8) -> dict | None:
        req = urllib.request.Request(f"{self.upstream}/api/v1/generation?id={gen_id}",
                                     headers={"Authorization": auth})
        for i in range(attempts):
            time.sleep(self.gen_delay * (1 + i))
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read())["data"]
            except (OSError, KeyError, ValueError):  # URLError, resets, timeouts
                continue
        return None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reject(self, status: int, kind: str, message: str):
        payload = json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _forward(self):
        srv = self.server
        started = time.monotonic()
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
        parsed = None
        if body:
            try:
                parsed = json.loads(body)
            except ValueError:
                pass
        requested = parsed.get("model") if isinstance(parsed, dict) else None

        record = None
        if requested:
            srv.models.append(requested)
            record = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "requested_model": requested,
                "agent": srv.agent_for(parsed),
                "path": self.path.split("?")[0],
            }
            if srv.allowed is not None and requested not in srv.allowed:
                record["policy_violation"] = True
                msg = f"model {requested} is not allowed by AGENTS.md"
                print(f"[cost-proxy] {'blocked' if srv.enforce else 'warning'}: {msg}", file=sys.stderr)
                if srv.enforce:
                    srv.write({**record, "status": 403, "blocked": "policy", "cost_usd": None})
                    return self._reject(403, "permission_error", msg)
            if err := srv.budget_error():
                srv.write({**record, "status": 429, "blocked": "budget", "cost_usd": None})
                return self._reject(429, "rate_limit_error", err)
            if (srv.require_tool_params and parsed.get("tools")
                    and requested.startswith(TOOL_PARAM_PREFIXES)):
                provider = parsed.setdefault("provider", {})
                if isinstance(provider, dict):
                    provider.setdefault("require_parameters", True)
                    body = json.dumps(parsed).encode()
                    record["require_parameters"] = True

        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        req = urllib.request.Request(srv.upstream + self.path, data=body, headers=headers,
                                     method=self.command)
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            resp = e
        except OSError as e:  # URLError, resets, timeouts
            return self._reject(502, "api_error", f"upstream unreachable: {e}")

        self.send_response(resp.status)
        for k, v in resp.headers.items():
            if k.lower() not in HOP | {"content-encoding"}:
                self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()

        head = b""
        try:
            while chunk := resp.read1(8192):
                if len(head) < HEAD_LIMIT:
                    head += chunk
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            resp.close()

        if record is None:  # model listings etc.: free, nothing to log
            return
        m = GEN_ID.search(head)
        text = reply_text(head).lstrip()
        record.update(
            generation_id=m.group(1).decode() if m else None,
            status=resp.status,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        if text.startswith(ESCALATION_MARKER):
            reason = text[len(ESCALATION_MARKER):].strip()
            record["escalation"] = reason.splitlines()[0][:200] if reason else "unspecified"
        threading.Thread(target=self._finish, args=(record, auth_header(self.headers)),
                         daemon=True).start()

    def _finish(self, record, auth):
        srv = self.server
        gen = None
        if record["generation_id"] and auth:
            gen = srv.fetch_generation(record["generation_id"], auth)
        if gen:
            record.update(
                model=gen.get("model"),
                provider=gen.get("provider_name"),
                tokens_prompt=gen.get("tokens_prompt"),
                tokens_completion=gen.get("tokens_completion"),
                cost_usd=gen.get("total_cost"),
            )
        else:
            record["cost_usd"] = None  # failed request or record not found
        srv.write(record)

    do_GET = do_POST = _forward


def main():
    p = argparse.ArgumentParser(description="OpenRouter policy & cost proxy")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--log", default=str(ROOT / "logs" / "openrouter-costs.jsonl"))
    p.add_argument("--policy", default=str(ROOT / "AGENTS.md"),
                   help="AGENTS.md whose task table is the model allowlist")
    p.add_argument("--agents-dir", default=str(ROOT / ".claude" / "agents"))
    p.add_argument("--warn-only", action="store_true",
                   help="log models outside the policy instead of blocking them")
    p.add_argument("--allow", action="append", default=[], metavar="MODEL",
                   help="extra allowed model ID (repeatable)")
    p.add_argument("--daily-budget", type=float, help="USD per UTC day")
    p.add_argument("--monthly-budget", type=float, help="USD per UTC month")
    p.add_argument("--no-require-parameters", action="store_true",
                   help="do not add provider.require_parameters to tool-using Qwen requests")
    a = p.parse_args()

    allowed = policy_models(Path(a.policy)) | set(a.allow)
    srv = CostProxy((a.host, a.port), Path(a.log), allowed=allowed, enforce=not a.warn_only,
                    daily_budget=a.daily_budget, monthly_budget=a.monthly_budget,
                    agents=agent_fingerprints(Path(a.agents_dir)),
                    require_tool_params=not a.no_require_parameters)
    print(f"cost proxy on {srv.url}, logging to {a.log}")
    print(f"allowed models ({'warn only' if a.warn_only else 'enforced'}): {', '.join(sorted(allowed))}")
    if a.daily_budget or a.monthly_budget:
        print(f"budget: daily {a.daily_budget or '-'} / monthly {a.monthly_budget or '-'} USD")
    print(f"export ANTHROPIC_BASE_URL={srv.url}/api", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
