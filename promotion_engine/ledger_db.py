"""SQLite ledger. No network, no card data, and no live payment."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from promotion_engine.core import PolicyError

REGIONS = (
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종",
    "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주",
)
SURVEY_TARGETS = {
    "전국 홍보 사이트": 100,
    "지역별 홍보 게시판": 170,
    "업종별 전문 게시판": 100,
    "SNS 및 콘텐츠 채널": 30,
    "제휴 및 자체 홈페이지": 50,
    "광고·상품 홍보 사이트": 50,
}


def classify_venue(row: dict, now: datetime | None = None) -> str:
    """Automatic posting needs an official interface, account permission, and a current policy."""
    if row.get("posting_forbidden"):
        return "forbidden"
    expires = str(row.get("policy_expires_at") or "")
    if expires and now is not None and expires <= now.isoformat():
        return "hold"
    if not row.get("policy_confirmed") or not str(row.get("policy_url") or "").startswith("https://"):
        return "hold"
    if not row.get("policy_source") or not row.get("policy_checked_at"):
        return "hold"
    account = bool(row.get("account_permission")) and bool(row.get("permission_verified")) and bool(row.get("ads_allowed"))
    official = account and bool(row.get("official_interface")) and row.get("method") in {"official_api", "direct"}
    fee = row.get("fee_type")
    if fee == "free":
        return "free_auto" if official else ("free_manual" if account else "hold")
    if fee == "paid":
        return "paid_auto" if official and row.get("method") == "official_api" else ("paid_manual" if account else "hold")
    return "hold"


def candidate_identity(row: dict) -> str:
    return "|".join(
        [
            str(row.get("record_kind") or "survey"),
            str(row.get("kind") or ""),
            str(row.get("region") or ""),
            str(row.get("name") or row.get("candidate_id") or ""),
        ]
    ).casefold()


def candidate_address_key(row: dict) -> str:
    if row.get("record_kind") != "survey":
        return ""
    return str(row.get("policy_url") or "").strip().lower().rstrip("/")


class PromoDatabase:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = root / "promo.db"
        self._schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS businesses (
                    business_id TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS budgets (
                    business_id TEXT PRIMARY KEY,
                    ceiling_krw INTEGER NOT NULL,
                    spent_krw INTEGER NOT NULL,
                    reserved_krw INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS budget_entries (
                    entry_key TEXT PRIMARY KEY,
                    business_id TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    amount_krw INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS venues (
                    channel_id TEXT PRIMARY KEY,
                    body TEXT NOT NULL,
                    disposition TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS campaigns (
                    campaign_id TEXT PRIMARY KEY,
                    business_id TEXT NOT NULL,
                    fingerprint TEXT UNIQUE,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schedules (
                    schedule_id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    business_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    creative_sha TEXT NOT NULL,
                    run_at TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    business_id TEXT,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    candidate_id TEXT PRIMARY KEY,
                    identity_key TEXT NOT NULL UNIQUE,
                    address_key TEXT,
                    body TEXT NOT NULL,
                    disposition TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS candidates_address
                    ON candidates(address_key) WHERE address_key IS NOT NULL AND address_key != '';
                CREATE TABLE IF NOT EXISTS board_posts (
                    post_id TEXT PRIMARY KEY,
                    business_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    creative_sha TEXT NOT NULL,
                    title TEXT NOT NULL,
                    copy_text TEXT NOT NULL,
                    fee_type TEXT NOT NULL,
                    price_krw INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payment_key TEXT,
                    payment_receipt TEXT,
                    published_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    repeat_hours INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS network_sites (
                    site_id TEXT PRIMARY KEY,
                    owner_business_id TEXT NOT NULL,
                    site_kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    interval_hours INTEGER NOT NULL,
                    allowed_scope TEXT NOT NULL,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS network_grants (
                    grant_id TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    source_business_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    allowed_scope TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS network_items (
                    item_id TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    business_id TEXT NOT NULL,
                    creative_sha TEXT NOT NULL,
                    title TEXT NOT NULL,
                    copy_text TEXT NOT NULL,
                    link_url TEXT NOT NULL,
                    position TEXT NOT NULL,
                    width_px INTEGER NOT NULL,
                    height_px INTEGER NOT NULL,
                    sort_order INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    starts_at TEXT NOT NULL,
                    ends_at TEXT NOT NULL,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS venue_surveys (
                    venue_id TEXT PRIMARY KEY,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manual_packets (
                    packet_id TEXT PRIMARY KEY,
                    business_id TEXT NOT NULL,
                    venue_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    copy_text TEXT NOT NULL,
                    creative_sha TEXT NOT NULL,
                    official_url TEXT NOT NULL,
                    result_url TEXT,
                    expires_at TEXT NOT NULL,
                    next_repost_at TEXT,
                    status TEXT NOT NULL
                );
                """
            )
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('emergency_stop', '0')")

    def audit(self, business_id: str, action: str, detail: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit(business_id, action, detail) VALUES (?, ?, ?)",
                (business_id, action, detail),
            )

    def ensure_business(self, business_id: str, ceiling_krw: int = 0) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO businesses(business_id) VALUES (?)", (business_id,))
            conn.execute(
                "INSERT OR IGNORE INTO budgets(business_id, ceiling_krw, spent_krw, reserved_krw) VALUES (?, ?, 0, 0)",
                (business_id, ceiling_krw),
            )

    def set_ceiling(self, business_id: str, ceiling_krw: int) -> None:
        if ceiling_krw < 0:
            raise PolicyError("budget must not be negative")
        self.ensure_business(business_id, 0)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT ceiling_krw FROM budgets WHERE business_id=?", (business_id,)).fetchone()
            if ceiling_krw < row["ceiling_krw"]:
                conn.execute("ROLLBACK")
                raise PolicyError("approved budget cannot shrink during an open campaign")
            conn.execute("UPDATE budgets SET ceiling_krw=? WHERE business_id=?", (ceiling_krw, business_id))
            conn.execute("COMMIT")

    def budget(self, business_id: str) -> dict:
        self.ensure_business(business_id, 0)
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM budgets WHERE business_id=?", (business_id,)).fetchone()
        return dict(row)

    def reserve(self, business_id: str, key: str, amount: int) -> None:
        if amount < 0:
            raise PolicyError("invalid reservation")
        self.ensure_business(business_id, 0)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute("SELECT entry_type FROM budget_entries WHERE entry_key=?", (key,)).fetchone()
                if existing:
                    raise PolicyError("duplicate budget reservation")
                row = conn.execute(
                    "SELECT ceiling_krw, spent_krw, reserved_krw FROM budgets WHERE business_id=?",
                    (business_id,),
                ).fetchone()
                available = row["ceiling_krw"] - row["spent_krw"] - row["reserved_krw"]
                if amount > available:
                    raise PolicyError("insufficient approved budget")
                conn.execute(
                    "UPDATE budgets SET reserved_krw = reserved_krw + ? WHERE business_id=?",
                    (amount, business_id),
                )
                conn.execute(
                    "INSERT INTO budget_entries(entry_key, business_id, entry_type, amount_krw) VALUES (?, ?, 'reserve', ?)",
                    (key, business_id, amount),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def settle(self, business_id: str, key: str, amount: int) -> str:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                reserved = conn.execute(
                    "SELECT amount_krw FROM budget_entries WHERE entry_key=? AND entry_type='reserve'",
                    (key,),
                ).fetchone()
                done = conn.execute(
                    "SELECT entry_type FROM budget_entries WHERE entry_key LIKE ? AND entry_type IN ('settle', 'release', 'refund')",
                    (key + ":%",),
                ).fetchone()
                if reserved is None or done is not None or reserved["amount_krw"] != amount:
                    raise PolicyError("reservation cannot be settled")
                conn.execute(
                    "UPDATE budgets SET reserved_krw = reserved_krw - ?, spent_krw = spent_krw + ? WHERE business_id=?",
                    (amount, amount, business_id),
                )
                conn.execute(
                    "INSERT INTO budget_entries(entry_key, business_id, entry_type, amount_krw) VALUES (?, ?, 'settle', ?)",
                    (key + ":settle", business_id, amount),
                )
                receipt = "MOCKPAY-" + key[:16]
                conn.execute("COMMIT")
                return receipt
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def release(self, business_id: str, key: str) -> None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                reserved = conn.execute(
                    "SELECT amount_krw FROM budget_entries WHERE entry_key=? AND entry_type='reserve'",
                    (key,),
                ).fetchone()
                done = conn.execute(
                    "SELECT 1 FROM budget_entries WHERE entry_key LIKE ? AND entry_type IN ('settle', 'release', 'refund')",
                    (key + ":%",),
                ).fetchone()
                if reserved is None or done is not None:
                    raise PolicyError("reservation cannot be released")
                conn.execute(
                    "UPDATE budgets SET reserved_krw = reserved_krw - ? WHERE business_id=?",
                    (reserved["amount_krw"], business_id),
                )
                conn.execute(
                    "INSERT INTO budget_entries(entry_key, business_id, entry_type, amount_krw) VALUES (?, ?, 'release', ?)",
                    (key + ":release", business_id, reserved["amount_krw"]),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def refund(self, business_id: str, key: str) -> None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                settled = conn.execute(
                    "SELECT amount_krw FROM budget_entries WHERE entry_key=? AND entry_type='settle'",
                    (key + ":settle",),
                ).fetchone()
                already = conn.execute(
                    "SELECT 1 FROM budget_entries WHERE entry_key=? AND entry_type='refund'",
                    (key + ":refund",),
                ).fetchone()
                if settled is None or already is not None:
                    raise PolicyError("mock settlement cannot be refunded")
                conn.execute(
                    "UPDATE budgets SET spent_krw = spent_krw - ? WHERE business_id=?",
                    (settled["amount_krw"], business_id),
                )
                conn.execute(
                    "INSERT INTO budget_entries(entry_key, business_id, entry_type, amount_krw) VALUES (?, ?, 'refund', ?)",
                    (key + ":refund", business_id, settled["amount_krw"]),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def assert_price_within_approval(self, business_id: str, price_krw: int) -> None:
        row = self.budget(business_id)
        remaining = row["ceiling_krw"] - row["spent_krw"] - row["reserved_krw"]
        if price_krw > remaining:
            raise PolicyError("cost exceeds approved budget")

    def emergency(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='emergency_stop'").fetchone()
        return row["value"] == "1"

    def set_emergency(self, stopped: bool) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE meta SET value=? WHERE key='emergency_stop'", ("1" if stopped else "0",))

    def upsert_venue(self, row: dict) -> str:
        body = dict(row)
        disposition = classify_venue(body)
        body["disposition"] = disposition
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO venues(channel_id, body, disposition) VALUES (?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET body=excluded.body, disposition=excluded.disposition",
                (body["channel_id"], json.dumps(body, ensure_ascii=False), disposition),
            )
        return disposition

    def venues(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT body FROM venues ORDER BY channel_id").fetchall()
        return [json.loads(row["body"]) for row in rows]

    def campaigns(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT body FROM campaigns").fetchall()
        return [json.loads(row["body"]) for row in rows]

    def save_campaign(self, record: dict) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO campaigns(campaign_id, business_id, fingerprint, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(campaign_id) DO UPDATE SET body=excluded.body",
                (record["campaign_id"], record["business_id"], record["fingerprint"], json.dumps(record, ensure_ascii=False)),
            )

    def add_schedule(self, rows: list[dict]) -> None:
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO schedules(schedule_id, campaign_id, business_id, channel_id, creative_sha, run_at, status) "
                "VALUES (:schedule_id, :campaign_id, :business_id, :channel_id, :creative_sha, :run_at, :status)",
                rows,
            )

    def claim_due(self, now_iso: str, business_id: str | None = None) -> list[dict]:
        claimed = []
        with self.connect() as conn:
            query = "SELECT * FROM schedules WHERE status='scheduled' AND run_at<=? "
            args: list[object] = [now_iso]
            if business_id:
                query += "AND business_id=? "
                args.append(business_id)
            query += "ORDER BY run_at"
            due = conn.execute(query, args).fetchall()
            for row in due:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    updated = conn.execute(
                        "UPDATE schedules SET status='posted' WHERE schedule_id=? AND status='scheduled'",
                        (row["schedule_id"],),
                    )
                    if updated.rowcount == 1:
                        claimed.append(dict(row))
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
        return claimed

    def cancel_open_schedules(self) -> int:
        with self.connect() as conn:
            updated = conn.execute("UPDATE schedules SET status='cancelled' WHERE status='scheduled'")
            return updated.rowcount

    def insert_candidate(self, row: dict, *, ignore: bool = False) -> dict:
        body = dict(row)
        body["disposition"] = classify_venue(body)
        identity = candidate_identity(body)
        address = candidate_address_key(body)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT body FROM candidates WHERE candidate_id=? OR identity_key=? OR (? != '' AND address_key=?)",
                    (body["candidate_id"], identity, address, address),
                ).fetchone()
                if existing is not None:
                    if ignore:
                        conn.execute("ROLLBACK")
                        return json.loads(existing["body"])
                    raise PolicyError("duplicate venue")
                conn.execute(
                    "INSERT INTO candidates(candidate_id, identity_key, address_key, body, disposition) VALUES (?, ?, ?, ?, ?)",
                    (body["candidate_id"], identity, address, json.dumps(body, ensure_ascii=False), body["disposition"]),
                )
                conn.execute("COMMIT")
            except PolicyError:
                conn.execute("ROLLBACK")
                raise
            except sqlite3.IntegrityError as error:
                conn.execute("ROLLBACK")
                if ignore:
                    return self.candidate(body["candidate_id"])
                raise PolicyError("duplicate venue") from error
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return body

    def candidates(self, record_kind: str | None = None) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT body FROM candidates ORDER BY candidate_id").fetchall()
        found = [json.loads(row["body"]) for row in rows]
        if record_kind is None:
            return found
        return [row for row in found if row.get("record_kind") == record_kind]

    def candidate(self, candidate_id: str) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT body FROM candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        if row is None:
            raise PolicyError("venue not found")
        return json.loads(row["body"])

    def update_candidate(self, candidate_id: str, changes: dict, now: datetime | None = None) -> dict:
        body = self.candidate(candidate_id)
        body.update(changes)
        body["candidate_id"] = candidate_id
        body["disposition"] = classify_venue(body, now)
        with self.connect() as conn:
            conn.execute(
                "UPDATE candidates SET body=?, disposition=? WHERE candidate_id=?",
                (json.dumps(body, ensure_ascii=False), body["disposition"], candidate_id),
            )
        return body

    def active_post(self, business_id: str, candidate_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM board_posts WHERE business_id=? AND candidate_id=? AND status='active'",
                (business_id, candidate_id),
            ).fetchone()
        return dict(row) if row else None

    def insert_post(self, row: dict) -> None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                active = conn.execute(
                    "SELECT post_id FROM board_posts WHERE business_id=? AND candidate_id=? AND status='active'",
                    (row["business_id"], row["candidate_id"]),
                ).fetchone()
                if active is not None:
                    raise PolicyError("duplicate or early repost")
                conn.execute(
                    "INSERT INTO board_posts(post_id, business_id, candidate_id, creative_sha, title, copy_text, fee_type, price_krw, status, payment_key, payment_receipt, published_at, expires_at, repeat_hours) "
                    "VALUES (:post_id, :business_id, :candidate_id, :creative_sha, :title, :copy_text, :fee_type, :price_krw, :status, :payment_key, :payment_receipt, :published_at, :expires_at, :repeat_hours)",
                    row,
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def post(self, post_id: str) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM board_posts WHERE post_id=?", (post_id,)).fetchone()
        if row is None:
            raise PolicyError("post not found")
        return dict(row)

    def set_post_status(self, post_id: str, status: str, payment_receipt: str | None = None) -> dict:
        with self.connect() as conn:
            if payment_receipt is None:
                conn.execute("UPDATE board_posts SET status=? WHERE post_id=?", (status, post_id))
            else:
                conn.execute(
                    "UPDATE board_posts SET status=?, payment_receipt=? WHERE post_id=?",
                    (status, payment_receipt, post_id),
                )
        return self.post(post_id)

    def expire_posts(self, now_iso: str) -> int:
        with self.connect() as conn:
            updated = conn.execute(
                "UPDATE board_posts SET status='expired' WHERE status='active' AND expires_at<=?",
                (now_iso,),
            )
        return updated.rowcount

    def survey(self) -> dict:
        venues = self.venues()
        acquired = [
            row for row in venues
            if row.get("policy_confirmed") and row.get("address") not in {None, "", "local-mock"}
        ]
        return {
            "goal": sum(SURVEY_TARGETS.values()),
            "acquired": len(acquired),
            "targets": dict(SURVEY_TARGETS),
            "regions": [{"region": name, "found": 0} for name in REGIONS],
            "hold": sum(1 for row in venues if row.get("disposition") == "hold"),
            "note": "500곳은 조사 목표이며 확보 실적이 아닙니다.",
        }
