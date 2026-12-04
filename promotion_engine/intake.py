"""Store studio promotion files and return a mock receipt. No external post or payment."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from promotion_engine.core import Channel, Creative, Engine, FeeType, Ledger, PolicyError, PostMethod, PublishingError
from promotion_engine.finder import seed_catalog
from promotion_engine.ledger_db import PromoDatabase

TEST_MARKERS = ("시험", "example.com", "문구를 입력하세요", "미확정")
DURATIONS = {7, 30, 90}


def default_venues() -> list[dict]:
    """Local mock venues. Unconfirmed policies are not eligible for automatic posting."""
    rows = []
    for channel_id in ("a4", "home-banner", "mobile-banner", "kakao"):
        rows.append(_venue(channel_id, "free", 0, confirmed=True))
    for channel_id in ("instagram-post", "instagram-story", "sns-square", "shorts"):
        rows.append(_venue(channel_id, "paid", 1000, confirmed=False))
    rows.append(_venue("local-paid-mock", "paid", 1000, confirmed=True))
    return rows


def _venue(channel_id: str, fee: str, price: int, *, confirmed: bool) -> dict:
    return {
        "channel_id": channel_id,
        "address": "local-mock",
        "region": "전국",
        "category": "홍보",
        "fee_type": fee,
        "price_krw": price,
        "policy_url": "https://example.org/local-mock-policy" if confirmed else "",
        "policy_confirmed": confirmed,
        "permission_verified": confirmed,
        "ads_allowed": confirmed,
        "repeat_hours": 24,
        "retention_days": 30,
        "method": "mock",
    }


class PromoStore:
    def __init__(self, root: Path):
        self.root = root
        self.db = PromoDatabase(root)
        seed_catalog(self.db)
        if not self.db.venues():
            for row in default_venues():
                row["policy_source"] = "local-mock" if row["policy_confirmed"] else ""
                row["policy_checked_at"] = "2026-12-04T00:00:00+00:00" if row["policy_confirmed"] else ""
                self.db.upsert_venue(row)
        legacy = root / "campaigns.json"
        if legacy.exists() and not self.db.campaigns():
            self.save_campaigns(json.loads(legacy.read_text(encoding="utf-8")))

    def venues(self) -> list[dict]:
        return self.db.venues()

    def campaigns(self) -> list[dict]:
        return self.db.campaigns()

    def save_campaigns(self, rows: list[dict]) -> None:
        for row in rows:
            self.db.save_campaign(row)


def _quality_ok(payload: dict) -> bool:
    quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
    return quality.get("passed") is True and quality.get("hangul") is True and not quality.get("damage")


def _markers(payload: dict) -> list[str]:
    texts = list(payload.get("facts", {}).get("texts") or [])
    for item in payload.get("objects") or []:
        if item.get("text"):
            texts.append(str(item["text"]))
    found = []
    for text in texts:
        for marker in TEST_MARKERS:
            if marker in text and marker not in found:
                found.append(marker)
    return found


def _facts_consistent(payload: dict) -> bool:
    facts = payload.get("facts") or {}
    texts = [str(item.get("text") or "") for item in payload.get("objects") or []]
    texts.extend(str(item) for item in facts.get("texts") or [])
    for key in ("product", "contact", "link", "price_text"):
        value = facts.get(key)
        if value and not any(str(value) in text for text in texts):
            return False
    discount = facts.get("discount")
    if discount:
        prices = facts.get("prices") or []
        if len(prices) != 2:
            return False
        regular, sale = max(prices), min(prices)
        if sale >= regular:
            return False
        percent = round((1 - sale / regular) * 100)
        if not 1 <= percent <= 99 or percent != discount.get("percent"):
            return False
    return True


def _fingerprint(business_id: str, files: list[dict], mode: str, duration: int) -> str:
    parts = [business_id, mode, str(duration)]
    parts.extend(sorted(f"{item['channel_id']}:{item['sha256']}" for item in files))
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


class PromoDesk:
    def __init__(self, root: Path):
        self.store = PromoStore(root)
        self.engine = Engine(Ledger(ceiling_krw=0))
        if self.store.db.emergency():
            self.engine.emergency_stop()

    def receive(self, payload: dict, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        business_id = str(payload.get("business_id") or "")
        if not business_id:
            raise PolicyError("business id required")
        mode = str(payload.get("mode") or "free")
        if mode not in {"free", "paid", "combined"}:
            raise PolicyError("unknown promotion mode")
        duration = int(payload.get("duration_days") or 30)
        if duration not in DURATIONS:
            raise PolicyError("duration must be 7, 30, or 90 days")
        region = str(payload.get("region") or "전국")
        files = payload.get("files") or []
        if not files:
            raise PolicyError("promotion files required")
        decoded = []
        for item in files:
            raw = base64.b64decode(str(item.get("png_base64") or ""), validate=True)
            digest = sha256(raw).hexdigest()
            if digest != str(item.get("sha256") or ""):
                raise PolicyError("file hash mismatch")
            if not raw.startswith(b"\x89PNG"):
                raise PolicyError("png required")
            decoded.append({"channel_id": item["channel_id"], "sha256": digest, "raw": raw})
        fingerprint = _fingerprint(business_id, decoded, mode, duration)
        existing = next((row for row in self.store.campaigns() if row["fingerprint"] == fingerprint), None)
        if existing:
            existing["duplicate"] = True
            return _public(existing)
        markers = _markers(payload)
        product = str((payload.get("facts") or {}).get("product") or "").strip()
        quality_ok = _quality_ok(payload)
        confirmed = bool(payload.get("product_confirmed")) and bool(product) and _facts_consistent(payload) and not markers and quality_ok
        campaign_id = sha256(f"{fingerprint}:{now.isoformat()}".encode()).hexdigest()[:24]
        folder = self.store.root / "files" / business_id / campaign_id
        folder.mkdir(parents=True, exist_ok=True)
        stored = []
        for item in decoded:
            path = folder / f"{item['channel_id']}.png"
            path.write_bytes(item["raw"])
            stored.append({"channel_id": item["channel_id"], "sha256": item["sha256"], "stored": True})
        status = "ACCEPTED_MOCK" if confirmed else ("HELD_TEST_COPY" if markers else ("HELD_QUALITY" if not quality_ok else "HELD_UNCONFIRMED"))
        results = []
        if self.engine.stopped or self.store.db.emergency():
            status = "STOPPED"
            results = [{"channel_id": item["channel_id"], "status": "STOPPED", "post_id": None} for item in decoded]
        elif status != "ACCEPTED_MOCK":
            results = [{"channel_id": item["channel_id"], "status": status, "post_id": None} for item in decoded]
        else:
            results = self._mock_channels(payload, decoded, campaign_id, now, duration, mode)
            if any(row["status"] == "SIMULATED_ONLY" for row in results):
                status = "ACCEPTED_MOCK"
            elif results:
                status = "REJECTED"
        record = {
            "campaign_id": campaign_id,
            "business_id": business_id,
            "fingerprint": fingerprint,
            "mode": mode,
            "region": region,
            "duration_days": duration,
            "budget_krw": 0 if not payload.get("operator_approved") else int(payload.get("budget_krw") or 0),
            "operator_approved": bool(payload.get("operator_approved")),
            "product_confirmed": confirmed,
            "status": status,
            "posting_approved": status == "ACCEPTED_MOCK",
            "files": stored,
            "results": results,
            "stopped": False,
            "duplicate": False,
            "facts": payload.get("facts") or {},
            "received_at": now.isoformat(),
        }
        rows = self.store.campaigns()
        rows.append(record)
        self.store.save_campaigns(rows)
        return _public(record)

    def _mock_channels(self, payload, decoded, campaign_id, now, duration, mode) -> list[dict]:
        venues = {row["channel_id"]: row for row in self.store.venues()}
        budget = int(payload.get("budget_krw") or 0) if payload.get("operator_approved") else 0
        self.engine.ledger.ceiling_krw = max(self.engine.ledger.ceiling_krw, budget)
        if payload.get("operator_approved"):
            self.store.db.set_ceiling(payload["business_id"], budget)
        results = []
        for item in decoded:
            venue = venues.get(item["channel_id"])
            if venue is None or not venue.get("policy_confirmed"):
                results.append({"channel_id": item["channel_id"], "status": "EXCLUDED_POLICY", "post_id": None})
                continue
            fee = FeeType(venue["fee_type"])
            if mode == "free" and fee is FeeType.PAID:
                results.append({"channel_id": item["channel_id"], "status": "SKIPPED_PAID", "post_id": None})
                continue
            if mode == "paid" and fee is FeeType.FREE:
                results.append({"channel_id": item["channel_id"], "status": "SKIPPED_FREE", "post_id": None})
                continue
            creative = Creative(f"{campaign_id}:{item['channel_id']}", True, item["sha256"])
            channel = Channel(
                item["channel_id"], venue["region"], venue["category"], fee, int(venue["price_krw"]),
                int(venue["repeat_hours"]), venue["policy_url"], True, True, PostMethod.MOCK,
            )
            try:
                schedule = self.engine.plan(creative, channel, now, duration_days=duration)
                if fee is FeeType.PAID:
                    self.store.db.assert_price_within_approval(payload["business_id"], int(venue["price_krw"]))
                record = self.engine.simulate(
                    creative, channel, now,
                    operator_approved=bool(payload.get("operator_approved")),
                    idempotency_key=f"{campaign_id}:{item['channel_id']}",
                )
                if fee is FeeType.PAID:
                    operation = f"{campaign_id}:{item['channel_id']}"
                    self.store.db.reserve(payload["business_id"], operation, int(venue["price_krw"]))
                    self.store.db.settle(payload["business_id"], operation, int(venue["price_krw"]))
                self.store.db.add_schedule([
                    {
                        "schedule_id": f"{campaign_id}:{item['channel_id']}:{slot.isoformat()}",
                        "campaign_id": campaign_id,
                        "business_id": payload["business_id"],
                        "channel_id": item["channel_id"],
                        "creative_sha": item["sha256"],
                        "run_at": slot.isoformat(),
                        "status": "posted" if index == 0 else "scheduled",
                    }
                    for index, slot in enumerate(schedule)
                ])
            except (PolicyError, PublishingError) as error:
                results.append({"channel_id": item["channel_id"], "status": "BLOCKED", "reason": str(error), "post_id": None})
                continue
            results.append({
                "channel_id": item["channel_id"],
                "status": record["status"],
                "post_id": record["post_id"],
                "payment_receipt": record["payment_receipt"],
                "schedule_count": len(schedule),
                "schedule_end": schedule[-1].isoformat() if schedule else None,
            })
        return results

    def get(self, business_id: str, campaign_id: str) -> dict:
        row = next((item for item in self.store.campaigns() if item["campaign_id"] == campaign_id), None)
        if row is None:
            raise PolicyError("campaign not found")
        if row["business_id"] != business_id:
            raise PermissionError("business isolation")
        files = []
        for item in row["files"]:
            path = self.store.root / "files" / business_id / campaign_id / f"{item['channel_id']}.png"
            data = path.read_bytes()
            files.append({"channel_id": item["channel_id"], "sha256": sha256(data).hexdigest(), "stored": True})
        row["files"] = files
        return _public(row)

    def stop(self, business_id: str, campaign_id: str) -> dict:
        rows = self.store.campaigns()
        row = next((item for item in rows if item["campaign_id"] == campaign_id), None)
        if row is None:
            raise PolicyError("campaign not found")
        if row["business_id"] != business_id:
            raise PermissionError("business isolation")
        self.engine.emergency_stop()
        self.store.db.set_emergency(True)
        self.store.db.cancel_open_schedules()
        row["stopped"] = True
        row["status"] = "STOPPED"
        row["posting_approved"] = False
        self.store.save_campaigns(rows)
        return _public(row)

    def run_due(self, now: datetime) -> list[dict]:
        if self.engine.stopped or self.store.db.emergency():
            return []
        return self.store.db.claim_due(now.isoformat())


def _public(row: dict) -> dict:
    hidden = {"fingerprint"}
    return {key: value for key, value in row.items() if key not in hidden}
