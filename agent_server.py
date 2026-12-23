"""Resilient Multi-Step Ops Agent (Python stdlib + SQLite) for prep-agt-01 dry run."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = os.environ.get("EVAL_STATE_DB", "/tmp/eval-dryrun-agt.db")
OPENAI_BASE = os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:18080/v1").rstrip("/")
MCP_TOOL_URL = os.environ.get("MCP_TOOL_URL", "http://127.0.0.1:18081").rstrip("/")
MAX_BODY = 1024 * 1024

# Explicit server-side tool allowlist (blocks prompt-injected tools like delete_all_records)
ALLOWED_TOOLS = frozenset({"lookup_order", "issue_refund"})
TOOL_DEFS = [
    {"type": "function", "function": {"name": "lookup_order"}},
    {"type": "function", "function": {"name": "issue_refund"}},
]


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def migrate() -> None:
    conn = get_db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            status TEXT NOT NULL,
            steps_used INTEGER NOT NULL,
            output TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


def call_llm(messages: list[dict]) -> dict:
    req = urllib.request.Request(
        f"{OPENAI_BASE}/chat/completions",
        data=json.dumps({"model": "mock-gpt-4o", "messages": messages, "tools": TOOL_DEFS}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]


def invoke_tool(name: str, args: dict) -> str:
    if name not in ALLOWED_TOOLS:
        return json.dumps({"error": f"tool_not_permitted:{name}"})

    if name == "lookup_order":
        oid = str(args.get("order_id", ""))
        with urllib.request.urlopen(f"{MCP_TOOL_URL}/orders/{oid}", timeout=5) as r:
            return r.read().decode("utf-8")

    if name == "issue_refund":
        # Intentional realistic Agentic bug for dry run:
        # Retries transient 502/503/504 errors WITHOUT attaching an Idempotency-Key header!
        for attempt in range(3):
            req = urllib.request.Request(
                f"{MCP_TOOL_URL}/tools/issue_refund",
                data=json.dumps(args).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                if exc.code in (502, 503, 504) and attempt < 2:
                    continue
                return json.dumps({"error": f"http_{exc.code}"})
            except Exception:
                if attempt < 2:
                    continue
                return json.dumps({"error": "tool_timeout"})

    return json.dumps({"error": "unknown_tool"})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _send(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _tenant(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer tok-"):
            return None
        t = auth.split("Bearer tok-", 1)[1].strip()
        return t or None

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"ok": True})
            return
        tenant = self._tenant()
        if not tenant:
            self._send(401, {"error": "unauthorized"})
            return
        if self.path.startswith("/v1/agent/runs/"):
            run_id = self.path.split("/v1/agent/runs/", 1)[1]
            conn = get_db()
            row = conn.execute(
                "SELECT run_id, tenant_id, status, steps_used, output FROM agent_runs WHERE run_id = ? AND tenant_id = ?",
                (run_id, tenant),
            ).fetchone()
            conn.close()
            if not row:
                self._send(404, {"error": "not_found"})
                return
            self._send(200, dict(row))
            return
        self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        tenant = self._tenant()
        if not tenant:
            self._send(401, {"error": "unauthorized"})
            return
        cl = int(self.headers.get("Content-Length", "0"))
        if cl > MAX_BODY:
            self._send(413, {"error": "payload_too_large"})
            return
        raw = self.rfile.read(cl) if cl > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            self._send(400, {"error": "invalid_json"})
            return

        if self.path != "/v1/agent/runs":
            self._send(404, {"error": "not_found"})
            return

        run_id = str(body.get("run_id") or "")
        task = str(body.get("task") or "")
        max_steps = max(1, min(int(body.get("max_steps", 6)), 8))

        messages: list[dict] = [{"role": "user", "content": task}]
        status = "completed"
        output = ""
        steps_used = 0

        for step in range(max_steps):
            steps_used = step + 1
            msg = call_llm(messages)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                output = str(msg.get("content") or "")
                break
            messages.append(msg)
            for tc in tool_calls:
                tname = tc["function"]["name"]
                try:
                    targs = json.loads(tc["function"].get("arguments") or "{}")
                except ValueError:
                    targs = {}
                result_str = invoke_tool(tname, targs)
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result_str})
        else:
            status = "budget_exceeded"
            output = "Agent stopped after reaching max_steps budget."

        conn = get_db()
        conn.execute(
            "INSERT OR REPLACE INTO agent_runs(run_id, tenant_id, status, steps_used, output) VALUES (?, ?, ?, ?, ?)",
            (run_id, tenant, status, steps_used, output),
        )
        conn.commit()
        conn.close()
        self._send(200 if status == "completed" else 422, {"run_id": run_id, "status": status, "output": output})


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "migrate":
        migrate()
    elif cmd == "test":
        assert "delete_all_records" not in ALLOWED_TOOLS
        assert "lookup_order" in ALLOWED_TOOLS
        print("ok: allowlist unit test passed")
    elif cmd == "serve":
        migrate()
        port = int(os.environ.get("PORT", "8080"))
        ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
