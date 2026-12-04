"""Local promotion intake. Separate from the image bridge on port 4183."""
from __future__ import annotations

import json
import secrets
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from promotion_engine.core import PolicyError, PublishingError  # noqa: E402
from promotion_engine.intake import PromoDesk  # noqa: E402
HOST = "127.0.0.1"
PORT = 4184
ALLOWED_ORIGIN = "http://127.0.0.1:4173"
TOKEN_PATH = ROOT / "state" / "promo-token.txt"
MAX_BODY = 48_000_000
TOKEN = ""
DESK = PromoDesk(ROOT / "state" / "promo-desk")


def authorize(origin: str | None, token: str | None, client_host: str) -> str | None:
    if origin and origin != ALLOWED_ORIGIN:
        return "origin"
    if not origin and client_host != "127.0.0.1":
        return "origin"
    if not token or token != TOKEN:
        return "token"
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self) -> bool:
        reason = authorize(self.headers.get("Origin"), self.headers.get("X-Arkaon-Local-Token"), self.client_address[0])
        if reason == "origin":
            self._send(403, {"error": "origin"})
            return False
        if reason == "token":
            self._send(401, {"error": "token"})
            return False
        return True

    def do_OPTIONS(self) -> None:  # noqa: N802
        origin = self.headers.get("Origin")
        if origin and origin != ALLOWED_ORIGIN:
            self._send(403, {"error": "origin"})
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Arkaon-Local-Token, X-Arkaon-Business")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard():
            return
        path = urlparse(self.path).path
        parts = [item for item in path.split("/") if item]
        if len(parts) != 2 or parts[0] != "campaigns":
            self._send(404, {"error": "not found"})
            return
        self._lookup(parts[1])

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            self._send(400, {"error": "invalid body"})
            return
        raw = self.rfile.read(length)
        if not self._guard():
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        business = self.headers.get("X-Arkaon-Business") or payload.get("business_id")
        if path == "/campaigns":
            payload["business_id"] = business
            self._receive(payload)
            return
        parts = [item for item in path.split("/") if item]
        if len(parts) == 3 and parts[0] == "campaigns" and parts[2] == "stop":
            self._stop(str(business), parts[1])
            return
        self._send(404, {"error": "not found"})

    def _receive(self, payload: dict) -> None:
        try:
            body = DESK.receive(payload, datetime.now(timezone.utc))
        except (PolicyError, PublishingError, ValueError) as error:
            self._send(400, {"error": str(error), "posting_approved": False})
            return
        self._send(200, body)

    def _lookup(self, campaign_id: str) -> None:
        business = self.headers.get("X-Arkaon-Business") or ""
        try:
            body = DESK.get(business, campaign_id)
        except PermissionError:
            self._send(403, {"error": "business isolation"})
            return
        except PolicyError as error:
            self._send(404, {"error": str(error)})
            return
        self._send(200, body)

    def _stop(self, business: str, campaign_id: str) -> None:
        try:
            body = DESK.stop(business, campaign_id)
        except PermissionError:
            self._send(403, {"error": "business isolation"})
            return
        except PolicyError as error:
            self._send(404, {"error": str(error)})
            return
        self._send(200, body)

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> None:
    global TOKEN
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN = secrets.token_hex(16)
    TOKEN_PATH.write_text(TOKEN, encoding="utf-8")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Promotion bridge listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
