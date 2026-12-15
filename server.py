#!/usr/bin/env python3
"""Vera bot — HTTP server for the magicpin AI Challenge judge harness.

Zero dependencies (Python 3.9+ stdlib). Run:
    python server.py            # listens on 0.0.0.0:8080
    PORT=9000 python server.py

Endpoints: GET /v1/healthz, GET /v1/metadata, POST /v1/context, POST /v1/tick,
           POST /v1/reply, POST /v1/teardown
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vera.store import Store, SCOPES  # noqa: E402
from vera.reply import handle_reply   # noqa: E402

STORE = Store()

METADATA = {
    "team_name": os.environ.get("VERA_TEAM_NAME", "Team Vera"),
    "team_members": [m.strip() for m in os.environ.get("VERA_TEAM_MEMBERS", "Yogesh Kumar").split(",")],
    "model": "deterministic-rules-v1 (no LLM at runtime)",
    "approach": ("Deterministic composer: per-trigger-kind strategies over a provenance-checked fact layer "
                 "(merchant vs peer stats, digest, seasonal beats, live offers, history). One best signal per "
                 "recipient per tick; rule-based reply router for auto-reply, intent transition, opt-out and off-topic."),
    "contact_email": os.environ.get("VERA_CONTACT_EMAIL", "yogesh.kumar.ug23@nsut.ac.in"),
    "version": "1.0.0",
    "submitted_at": "2026-12-15T00:00:00Z",
}


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Handler(BaseHTTPRequestHandler):
    server_version = "VeraBot/1.0"

    def log_message(self, fmt, *args):  # quiet by default
        if os.environ.get("VERA_LOG"):
            super().log_message(fmt, *args)

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self):
        p = self.path.split("?")[0].rstrip("/")
        if p == "/v1/healthz":
            return self._send(200, {"status": "ok", "uptime_seconds": int(time.time() - STORE.started),
                                    "contexts_loaded": STORE.counts()})
        if p == "/v1/metadata":
            return self._send(200, METADATA)
        if p == "":
            return self._send(200, {"status": "ok", "service": "vera-bot"})
        return self._send(404, {"error": "not_found"})

    def do_HEAD(self):
        p = self.path.split("?")[0].rstrip("/")
        self.send_response(200 if p in ("/v1/healthz", "/v1/metadata", "") else 404)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()

    def do_POST(self):
        p = self.path.split("?")[0].rstrip("/")
        try:
            body = self._body()
        except Exception:
            return self._send(400, {"accepted": False, "reason": "invalid_json"})
        try:
            if p == "/v1/context":
                return self._context(body)
            if p == "/v1/tick":
                actions = STORE.plan_tick(body.get("now"), body.get("available_triggers") or [])
                return self._send(200, {"actions": actions})
            if p == "/v1/reply":
                with STORE.lock:
                    return self._send(200, handle_reply(STORE, body))
            if p == "/v1/teardown":
                STORE.reset()
                return self._send(200, {"ok": True})
        except Exception as e:  # never 500 the judge: degrade to a safe response
            traceback.print_exc()
            if p == "/v1/tick":
                return self._send(200, {"actions": []})
            if p == "/v1/reply":
                return self._send(200, {"action": "wait", "wait_seconds": 1800, "rationale": f"internal error: {type(e).__name__}"})
            return self._send(400, {"accepted": False, "reason": "error", "details": str(e)})
        return self._send(404, {"error": "not_found"})

    def _context(self, body):
        scope, cid, ver, payload = body.get("scope"), body.get("context_id"), body.get("version"), body.get("payload")
        if scope not in SCOPES:
            return self._send(400, {"accepted": False, "reason": "invalid_scope", "details": f"scope must be one of {SCOPES}"})
        if not cid or not isinstance(payload, dict):
            return self._send(400, {"accepted": False, "reason": "invalid_payload", "details": "context_id and object payload required"})
        try:
            ver = int(ver)
        except (TypeError, ValueError):
            return self._send(400, {"accepted": False, "reason": "invalid_version"})
        ok, cur = STORE.put(scope, cid, ver, payload)
        if not ok:
            return self._send(409, {"accepted": False, "reason": "stale_version", "current_version": cur})
        return self._send(200, {"accepted": True, "ack_id": f"ack_{cid}_v{ver}", "stored_at": _now_iso()})


def main():
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Vera bot listening on http://0.0.0.0:{port}/v1/*", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
