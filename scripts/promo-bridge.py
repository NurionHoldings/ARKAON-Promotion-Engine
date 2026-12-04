"""Local promotion intake. Separate from the image bridge on port 4183."""
from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("ARKAON_PROMO_STATE") or ROOT / "state")
sys.path.insert(0, str(ROOT))

from promotion_engine.core import PolicyError, PublishingError  # noqa: E402
from promotion_engine.finder import PromotionFinder  # noqa: E402
from promotion_engine.intake import PromoDesk  # noqa: E402
from promotion_engine.lab_guard import assert_lab  # noqa: E402
from promotion_engine.network import PromoNetwork  # noqa: E402
HOST = "127.0.0.1"
PORT = int(os.environ.get("ARKAON_PROMO_PORT") or 4184)
ALLOWED_ORIGIN = "http://127.0.0.1:4173"
TOKEN_PATH = STATE / "promo-token.txt"
MAX_BODY = 48_000_000
TOKEN = ""
if os.environ.get("ARKAON_PROMO_LAB") == "1":
    assert_lab(PORT, STATE, ROOT / "state")
DESK = PromoDesk(STATE / "promo-desk")
FINDER = PromotionFinder(DESK.store.db)
NETWORK = PromoNetwork(DESK.store.db)


def authorize(origin: str | None, token: str | None, client_host: str, path: str = "") -> str | None:
    allowed = {ALLOWED_ORIGIN}
    if path.startswith("/finder") or path.startswith("/replicas") or path.startswith("/module") or path.startswith("/network"):
        allowed.add(f"http://{HOST}:{PORT}")
    if origin and origin not in allowed:
        return "origin"
    if not origin and client_host != "127.0.0.1":
        return "origin"
    public_read = path in {"/finder", "/finder/report"} or path.startswith("/replicas") or path.startswith("/module") or path.startswith("/network/sites") or path.startswith("/network/media") or path == "/network/report"
    lab_post = os.environ.get("ARKAON_PROMO_LAB") == "1" and path == "/network/items"
    if (public_read or lab_post) and client_host == "127.0.0.1":
        return None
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
        path = urlparse(self.path).path
        reason = authorize(self.headers.get("Origin"), self.headers.get("X-Arkaon-Local-Token"), self.client_address[0], path)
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
        path = urlparse(self.path).path
        if not self._guard():
            return
        if path == "/finder":
            self._html()
            return
        if path == "/finder/report":
            self._send(200, FINDER.report())
            return
        if path == "/network/report":
            self._send(200, NETWORK.report())
            return
        if path == "/replicas/own":
            self._file("text/html; charset=utf-8", ROOT / "homepage_module" / "own.html")
            return
        if path == "/replicas/affiliate":
            self._file("text/html; charset=utf-8", ROOT / "homepage_module" / "affiliate.html")
            return
        if path == "/replicas/lab":
            self._file("text/html; charset=utf-8", ROOT / "homepage_module" / "lab.html")
            return
        if path == "/module/NanumGothic.ttf":
            self._file("font/ttf", ROOT / "homepage_module" / "NanumGothic.ttf")
            return
        if path == "/module/promo-slot.css":
            self._file("text/css; charset=utf-8", ROOT / "homepage_module" / "promo-slot.css")
            return
        if path == "/module/promo-slot.js":
            self._file("text/javascript; charset=utf-8", ROOT / "homepage_module" / "promo-slot.js")
            return
        parts = [item for item in path.split("/") if item]
        if len(parts) == 4 and parts[:2] == ["network", "sites"] and parts[3] == "feed":
            self._send(200, NETWORK.feed(parts[2], datetime.now(timezone.utc)))
            return
        if len(parts) == 3 and parts[:2] == ["network", "media"]:
            self._media(parts[2])
            return
        if len(parts) == 3 and parts[0] == "finder" and parts[1] == "posts":
            self._post_lookup(parts[2])
            return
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
        if path == "/network/items":
            self._network_deliver(str(business or ""), payload)
            return
        if path == "/network/emergency" and os.environ.get("ARKAON_PROMO_LAB") == "1":
            NETWORK.db.set_emergency(True)
            self._send(200, {"emergency_stop": True, "production": False})
            return
        if path == "/network/manual":
            self._network_manual(str(business or ""), payload)
            return
        parts = [item for item in path.split("/") if item]
        if len(parts) == 4 and parts[:2] == ["network", "manual"] and parts[3] == "result":
            self._network_result(str(business or ""), parts[2], payload)
            return
        if len(parts) == 4 and parts[:2] == ["network", "sites"] and parts[3] == "terminate":
            self._network_terminate(str(business or ""), parts[2])
            return
        if path == "/finder/candidates":
            self._finder_register(payload)
            return
        if path == "/finder/posts":
            self._finder_publish(str(business or ""), payload)
            return
        parts = [item for item in path.split("/") if item]
        if len(parts) == 4 and parts[0] == "finder" and parts[1] == "posts" and parts[3] == "delete":
            self._finder_delete(str(business or ""), parts[2])
            return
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

    def _finder_register(self, payload: dict) -> None:
        try:
            self._send(200, FINDER.register(payload))
        except (PolicyError, PublishingError, ValueError) as error:
            self._send(400, {"error": str(error)})

    def _finder_publish(self, business: str, payload: dict) -> None:
        try:
            body = FINDER.publish(
                business,
                str(payload.get("candidate_id") or ""),
                str(payload.get("creative_sha") or ""),
                str(payload.get("title") or ""),
                str(payload.get("text") or ""),
                datetime.now(timezone.utc),
                operator_approved=bool(payload.get("operator_approved")),
            )
        except (PolicyError, PublishingError, ValueError) as error:
            self._send(400, {"error": str(error), "posting_approved": False})
            return
        self._send(200, body)

    def _finder_delete(self, business: str, post_id: str) -> None:
        try:
            self._send(200, FINDER.delete_post(business, post_id))
        except PermissionError:
            self._send(403, {"error": "business isolation"})
        except (PolicyError, PublishingError, ValueError) as error:
            self._send(400, {"error": str(error)})

    def _post_lookup(self, post_id: str) -> None:
        business = self.headers.get("X-Arkaon-Business") or ""
        try:
            self._send(200, FINDER.get_post(business, post_id))
        except PermissionError:
            self._send(403, {"error": "business isolation"})
        except PolicyError as error:
            self._send(404, {"error": str(error)})

    def _network_deliver(self, business: str, payload: dict) -> None:
        import base64
        try:
            image = base64.b64decode(str(payload.get("png_base64") or ""), validate=True)
            body = NETWORK.deliver(business, str(payload.get("site_id") or ""), payload, image, datetime.now(timezone.utc))
        except (PolicyError, PublishingError, ValueError, PermissionError) as error:
            status = 403 if isinstance(error, PermissionError) else 400
            self._send(status, {"error": str(error), "posting_approved": False})
            return
        self._send(200, body)

    def _network_manual(self, business: str, payload: dict) -> None:
        try:
            body = NETWORK.prepare_manual(business, str(payload.get("venue_id") or ""), payload, datetime.now(timezone.utc))
        except (PolicyError, PublishingError, ValueError, PermissionError) as error:
            status = 403 if isinstance(error, PermissionError) else 400
            self._send(status, {"error": str(error)})
            return
        self._send(200, body)

    def _network_result(self, business: str, packet_id: str, payload: dict) -> None:
        try:
            body = NETWORK.record_manual_result(business, packet_id, str(payload.get("result_url") or ""), datetime.now(timezone.utc))
        except (PolicyError, PublishingError, ValueError, PermissionError) as error:
            status = 403 if isinstance(error, PermissionError) else 400
            self._send(status, {"error": str(error)})
            return
        self._send(200, body)

    def _network_terminate(self, business: str, site_id: str) -> None:
        try:
            body = NETWORK.terminate(business, site_id)
        except (PolicyError, PermissionError) as error:
            status = 403 if isinstance(error, PermissionError) else 400
            self._send(status, {"error": str(error)})
            return
        self._send(200, body)

    def _media(self, item_id: str) -> None:
        try:
            data = NETWORK.media(item_id)
        except PolicyError as error:
            self._send(404, {"error": str(error)})
            return
        self._bytes("image/png", data)

    def _file(self, content_type: str, path: Path) -> None:
        self._bytes(content_type, path.read_bytes())

    def _bytes(self, content_type: str, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _html(self) -> None:
        page = (ROOT / "finder" / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> None:
    global TOKEN
    if os.environ.get("ARKAON_PROMO_LAB") == "1":
        assert_lab(PORT, STATE, ROOT / "state")
        NETWORK.seed_lab()
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN = secrets.token_hex(16)
    TOKEN_PATH.write_text(TOKEN, encoding="utf-8")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Promotion bridge listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
