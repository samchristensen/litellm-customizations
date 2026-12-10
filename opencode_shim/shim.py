#!/usr/bin/env python3
"""
opencode-shim: the upstream of LiteLLM's OpenCode pass-through routes (config.yaml pass_through_endpoints).
For OpenCode APIs LiteLLM can't translate natively: video jobs (xAI, OpenRouter formats) and decisions (System One).

    client --(LiteLLM virtual key)--> LiteLLM /opencode/<route>...  [auth: true, per-key allowed_passthrough_routes]
           --> opencode-shim:8080/<route>...  --(OPENCODE_API_KEY)--> opencode.ai/inference/<route>...

LiteLLM authenticates the caller and enforces key/team budgets, but it can't price a pass-through
request itself. It records the cost a target reports in the x-litellm-response-cost response header,
so this shim adds that header, per route (ROUTES[...]["billing"]):
  "job"      (videos) job created -> 0 (job id + model remembered); job polled and finished ->
             usage.opencode.list_cost (or usage.cost), once per job; later polls 0
  "response" (decisions) every successful response -> its usage.opencode.list_cost (or usage.cost)
  "none"     (live voice signalling) -> 0; the call's audio minutes are billed upstream only
It also names the model in x-litellm-upstream-model so spend logs show which model ran.

To add another OpenCode API: add a ROUTES entry here + a pass_through_endpoints entry in config.yaml
+ grant the path to keys (metadata.allowed_passthrough_routes). See CUSTOMIZATIONS.md.

OpenRouter-route results link to opencode.ai (...videos/<id>/content), which needs the OpenCode key.
Those links are rewritten to PUBLIC_BASE_URL/opencode/openrouter/api/v1/videos/..., i.e. back through
LiteLLM with the caller's own key; clients that send their key to the provider's own origin (OpenCode,
the litellm-media MCP server) download them directly.

Only the routes below are served. Standard library only.
"""

from __future__ import annotations

import http.client
import http.server
import json
import logging
import os
import re
import sqlite3
import threading
import urllib.parse

UPSTREAM = os.environ.get("UPSTREAM_BASE", "https://opencode.ai/inference").rstrip("/")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://llm.tail0288b2.ts.net").rstrip("/")
API_KEY = os.environ.get("OPENCODE_API_KEY", "")
DB_PATH = os.environ.get("SHIM_DB", "/data/jobs.sqlite3")
PORT = int(os.environ.get("PORT", "8080"))
TIMEOUT = 120

# upstream path prefix (under UPSTREAM) -> path LiteLLM exposes it at, and how it is billed
ROUTES = {
    "/xai/v1/videos": {"public": "/opencode/xai/v1/videos", "billing": "job"},
    "/openrouter/api/v1/videos": {"public": "/opencode/openrouter/api/v1/videos", "billing": "job"},
    "/systemone/v1/systemone": {"public": "/opencode/systemone/v1/systemone", "billing": "response"},
    # live voice: WebRTC signalling only (SDP offer -> answer); audio then flows client <-> OpenCode directly,
    # and its per-minute cost is only known upstream, so it is logged at $0 (not covered by LiteLLM budgets)
    "/openai/v1/live/sessions": {"public": "/opencode/openai/v1/live/sessions", "billing": "none"},
}
FINISHED = {"done", "completed"}
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host", "content-length", "authorization", "x-api-key",
              "x-goog-api-key", "accept-encoding"}

log = logging.getLogger("opencode-shim")


class Jobs:
    """job id -> model, and which jobs were already charged (survives restarts)."""

    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.execute("create table if not exists jobs (id text primary key, model text, "
                        "charged integer not null default 0, created text default current_timestamp)")

    def remember(self, job_id: str, model: str | None) -> None:
        with self.lock:
            self.db.execute("insert or ignore into jobs (id, model) values (?, ?)", (job_id, model))

    def model(self, job_id: str) -> str | None:
        with self.lock:
            row = self.db.execute("select model from jobs where id = ?", (job_id,)).fetchone()
        return row[0] if row else None

    def charge_once(self, job_id: str, model: str | None) -> bool:
        """True exactly once per job: the caller should report its cost now."""
        with self.lock:
            self.db.execute("insert or ignore into jobs (id, model) values (?, ?)", (job_id, model))
            cur = self.db.execute("update jobs set charged = 1 where id = ? and charged = 0", (job_id,))
            return cur.rowcount == 1


def split_route(path: str) -> tuple[str, str] | None:
    """'/xai/v1/videos/abc?x' -> ('/xai/v1/videos', '/abc?x'); None for anything else."""
    for prefix in ROUTES:
        if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
            return prefix, path[len(prefix):]
    return None


def job_id_of(rest: str) -> str | None:
    m = re.match(r"^/([^/?]+)", rest)
    return urllib.parse.unquote(m.group(1)) if m and m.group(1) not in ("generations", "edits", "extensions") else None


def job_cost(body: dict) -> float | None:
    usage = body.get("usage") or {}
    for value in ((usage.get("opencode") or {}).get("list_cost"), usage.get("cost")):
        if isinstance(value, (int, float)):
            return float(value)
    return None


def rewrite_urls(body: dict, prefix: str) -> dict:
    upstream_prefix = UPSTREAM + prefix
    public_prefix = PUBLIC_BASE_URL + ROUTES[prefix]["public"]
    urls = body.get("unsigned_urls")
    if isinstance(urls, list):
        body["unsigned_urls"] = [u.replace(upstream_prefix, public_prefix, 1) if isinstance(u, str) else u for u in urls]
    return body


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    jobs: Jobs

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, b'{"ok":true}', {"content-type": "application/json"})
        self.forward()

    def do_POST(self):
        self.forward()

    def reply(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, status: int, message: str) -> None:
        self.reply(status, json.dumps({"error": {"message": message}}).encode(),
                   {"content-type": "application/json", "x-litellm-response-cost": "0"})

    def forward(self) -> None:
        route = split_route(self.path)
        if route is None:
            return self.error(404, "opencode-shim serves only its configured routes")
        prefix, rest = route
        length = int(self.headers.get("content-length") or 0)
        req_body = self.rfile.read(length) if length else b""

        target = urllib.parse.urlsplit(UPSTREAM + self.path)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP and not k.lower().startswith("x-litellm")}
        headers["authorization"] = f"Bearer {API_KEY}"
        conn = http.client.HTTPSConnection(target.netloc, timeout=TIMEOUT) if target.scheme == "https" \
            else http.client.HTTPConnection(target.netloc, timeout=TIMEOUT)
        try:
            conn.request(self.command, target.path + (f"?{target.query}" if target.query else ""), body=req_body or None, headers=headers)
            resp = conn.getresponse()
            ctype = resp.getheader("content-type", "")
            out_headers = {k: v for k, v in resp.getheaders() if k.lower() not in HOP_BY_HOP}
            out_headers["x-litellm-response-cost"] = "0"

            if "application/json" not in ctype:  # video bytes: stream them through
                self.send_response(resp.status)
                for k, v in out_headers.items():
                    self.send_header(k, v)
                clen = resp.getheader("content-length")
                if clen:
                    self.send_header("content-length", clen)
                else:
                    self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                while chunk := resp.read(256 * 1024):
                    if clen:
                        self.wfile.write(chunk)
                    else:
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                if not clen:
                    self.wfile.write(b"0\r\n\r\n")
                return

            raw = resp.read()
            body = None
            try:
                body = json.loads(raw)
            except ValueError:
                pass
            if isinstance(body, dict) and resp.status < 400:
                body = self.account(prefix, rest, req_body, body, out_headers)
                raw = json.dumps(body).encode()
            self.reply(resp.status, raw, out_headers)
        except (OSError, http.client.HTTPException) as e:
            log.warning("upstream error for %s: %s", self.path, e)
            self.error(502, f"upstream error: {e}")
        finally:
            conn.close()

    def account(self, prefix: str, rest: str, req_body: bytes, body: dict, out_headers: dict) -> dict:
        model = None
        if ROUTES[prefix]["billing"] == "none":
            try:
                req = json.loads(req_body or b"{}")
                model = (req.get("session") or {}).get("model") or req.get("model")
            except (ValueError, AttributeError):
                pass
        elif ROUTES[prefix]["billing"] == "response":  # every answer carries its own cost
            try:
                model = json.loads(req_body or b"{}").get("model")
            except ValueError:
                pass
            model = body.get("model") or model
            cost = job_cost(body)
            if cost is not None:
                out_headers["x-litellm-response-cost"] = repr(cost)
            usage = body.get("usage") or {}
            tokens = sum(v for v in (usage.get("input_tokens"), usage.get("output_tokens")) if isinstance(v, int))
            if tokens:
                out_headers["x-litellm-total-tokens"] = str(tokens)
        elif self.command == "POST":  # job created
            try:
                model = json.loads(req_body or b"{}").get("model")
            except ValueError:
                pass
            job = body.get("request_id") or body.get("id")
            if isinstance(job, str):
                self.jobs.remember(job, model)
        else:
            job = job_id_of(rest)
            if job and not rest.split("?")[0].endswith("/content"):
                model = body.get("model") or self.jobs.model(job)
                status = str(body.get("status", "")).lower()
                cost = job_cost(body)
                if status in FINISHED and cost is not None and self.jobs.charge_once(job, model):
                    out_headers["x-litellm-response-cost"] = repr(cost)
                    log.info("charged job %s (%s): $%s", job, model, cost)
        if model:
            out_headers["x-litellm-upstream-model"] = str(model)[:200]
        return rewrite_urls(body, prefix)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not API_KEY:
        raise SystemExit("OPENCODE_API_KEY is not set")
    Handler.jobs = Jobs(DB_PATH)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log.info("opencode-shim on :%s -> %s (public %s)", PORT, UPSTREAM, PUBLIC_BASE_URL)
    server.serve_forever()


if __name__ == "__main__":
    main()
