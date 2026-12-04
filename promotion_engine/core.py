"""No-network promotion planning and mock payment/publication engine.

No real platform adapter or payment gateway is imported here. This module never
creates an HTTP request. Real payments and public posting are prohibited.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from typing import Mapping
from uuid import uuid4


class PolicyError(ValueError):
    """A requested action violates budget or channel policy."""


class PublishingError(RuntimeError):
    """An operation is not permitted in the current safety mode."""


class FeeType(str, Enum):
    FREE = "free"
    PAID = "paid"


class PostMethod(str, Enum):
    MOCK = "mock"
    OFFICIAL_API = "official_api"
    MANUAL = "manual"


@dataclass(frozen=True)
class Channel:
    channel_id: str
    region: str
    category: str
    fee_type: FeeType
    price_krw: int
    repeat_hours: int
    policy_url: str
    permission_verified: bool
    ads_allowed: bool
    method: PostMethod = PostMethod.MOCK

    def validate(self) -> None:
        if not self.channel_id or not self.policy_url.startswith("https://"):
            raise PolicyError("channel policy URL and ID required")
        if not self.permission_verified or not self.ads_allowed:
            raise PolicyError("explicit advertising permission required")
        if self.repeat_hours < 1:
            raise PolicyError("repeat interval must be >= 1 hour")
        if self.price_krw < 0:
            raise PolicyError("negative cost")
        if (self.fee_type is FeeType.FREE) != (self.price_krw == 0):
            raise PolicyError("free channels must cost zero, paid channels must cost > 0")
        if self.method is not PostMethod.MOCK:
            raise PublishingError("only local mock channel adapters are allowed")


@dataclass(frozen=True)
class Creative:
    creative_id: str
    approved: bool
    sha256_hex: str

    def validate(self) -> None:
        if not self.creative_id or not self.approved or len(self.sha256_hex) != 64:
            raise PolicyError("creative must be approved and have SHA256 digest")
        try:
            bytes.fromhex(self.sha256_hex)
        except ValueError as exc:
            raise PolicyError("invalid SHA256") from exc


@dataclass
class Ledger:
    ceiling_krw: int = 0
    spent_krw: int = 0
    reserved_krw: int = 0
    entries: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.ceiling_krw < 0:
            raise PolicyError("budget must not be negative")

    @property
    def available_krw(self) -> int:
        return self.ceiling_krw - self.spent_krw - self.reserved_krw

    def reserve(self, key: str, amount: int) -> None:
        if amount < 0 or amount > self.available_krw:
            raise PolicyError("insufficient approved budget")
        if any(e["key"] == key for e in self.entries):
            raise PolicyError("duplicate budget reservation")
        self.reserved_krw += amount
        self.entries.append({"key": key, "type": "reserve", "amount_krw": amount})

    def settle(self, key: str, amount: int) -> None:
        if amount < 0 or not any(e["key"] == key and e["type"] == "reserve" for e in self.entries):
            raise PolicyError("unknown reservation")
        if any(e["key"] == key and e["type"] in {"settle", "release"} for e in self.entries):
            raise PolicyError("reservation already finalized")
        expected = next(e["amount_krw"] for e in self.entries if e["key"] == key)
        if expected != amount:
            raise PolicyError("settlement amount mismatch")
        self.reserved_krw -= amount
        self.spent_krw += amount
        self.entries.append({"key": key, "type": "settle", "amount_krw": amount})

    def release(self, key: str) -> None:
        row = next((e for e in self.entries if e["key"] == key and e["type"] == "reserve"), None)
        if row is None or any(e["key"] == key and e["type"] in {"settle", "release"} for e in self.entries):
            raise PolicyError("reservation cannot be released")
        self.reserved_krw -= row["amount_krw"]
        self.entries.append({"key": key, "type": "release", "amount_krw": row["amount_krw"]})


class PaymentSimulator:
    """Only fake transactions: never accepts card numbers or external credentials."""

    def charge(self, reservation_id: str, amount_krw: int) -> str:
        if not reservation_id or amount_krw <= 0:
            raise PolicyError("invalid simulated payment")
        return "MOCKPAY-" + sha256(f"{reservation_id}:{amount_krw}".encode()).hexdigest()[:16]


class MockPublisher:
    """Only fake post IDs. No HTTP clients, no requests, no live platform tokens."""

    def publish(self, creative: Creative, channel: Channel, now: datetime) -> str:
        return "MOCKPOST-" + sha256(
            f"{creative.sha256_hex}:{channel.channel_id}:{now.isoformat()}".encode()
        ).hexdigest()[:16]


@dataclass
class Engine:
    ledger: Ledger
    payment: PaymentSimulator = field(default_factory=PaymentSimulator)
    publisher: MockPublisher = field(default_factory=MockPublisher)
    hold: bool = True
    stopped: bool = False
    records: list[dict] = field(default_factory=list)
    previous_post: dict[tuple[str, str], datetime] = field(default_factory=dict)

    def emergency_stop(self) -> None:
        self.stopped = True

    def plan(self, creative: Creative, channel: Channel, now: datetime, *, duration_days: int = 30) -> list[datetime]:
        creative.validate()
        channel.validate()
        if duration_days not in {7, 30, 90}:
            raise PolicyError("simulation duration must be 7, 30, or 90 days")
        if now.tzinfo is None:
            raise PolicyError("timezone-aware timestamps required")
        current = now
        end = now + timedelta(days=duration_days)
        result = []
        last = self.previous_post.get((creative.creative_id, channel.channel_id))
        if last and current < last + timedelta(hours=channel.repeat_hours):
            current = last + timedelta(hours=channel.repeat_hours)
        while current < end:
            result.append(current)
            current += timedelta(hours=channel.repeat_hours)
            if len(result) > 720:
                raise PolicyError("simulation event limit")
        return result

    def simulate(self, creative: Creative, channel: Channel, now: datetime, *,
                 operator_approved: bool = False, idempotency_key: str | None = None) -> Mapping[str, str | int]:
        if self.stopped:
            raise PublishingError("emergency stop")
        if not self.hold:
            raise PublishingError("production mode unsupported; PRODUCT_IMPLEMENT_HOLD cannot be lifted here")
        creative.validate()
        channel.validate()
        if now.tzinfo is None:
            raise PolicyError("timezone-aware timestamp required")
        key = (creative.creative_id, channel.channel_id)
        previous = self.previous_post.get(key)
        if previous and now < previous + timedelta(hours=channel.repeat_hours):
            raise PolicyError("channel repeat interval not elapsed")
        if channel.fee_type is FeeType.PAID and not operator_approved:
            raise PolicyError("paid budget requires explicit operator approval")
        operation_id = idempotency_key or str(uuid4())
        if any(r["operation_id"] == operation_id for r in self.records):
            raise PolicyError("duplicate operation")
        receipt = "FREE"
        if channel.fee_type is FeeType.PAID:
            self.ledger.reserve(operation_id, channel.price_krw)
        try:
            if channel.fee_type is FeeType.PAID:
                receipt = self.payment.charge(operation_id, channel.price_krw)
            post_id = self.publisher.publish(creative, channel, now)
            if channel.fee_type is FeeType.PAID:
                self.ledger.settle(operation_id, channel.price_krw)
        except Exception:
            if channel.fee_type is FeeType.PAID:
                self.ledger.release(operation_id)
            raise
        record = {
            "operation_id": operation_id,
            "creative_id": creative.creative_id,
            "channel_id": channel.channel_id,
            "time": now.isoformat(),
            "price_krw": channel.price_krw,
            "payment_receipt": receipt,
            "post_id": post_id,
            "status": "SIMULATED_ONLY",
        }
        self.records.append(record)
        self.previous_post[key] = now
        return record

    def live_publish(self, *_args: object, **_kwargs: object) -> None:
        raise PublishingError("external publishing is disabled by PRODUCT_IMPLEMENT_HOLD")

    def live_payment(self, *_args: object, **_kwargs: object) -> None:
        raise PublishingError("external payment is disabled by PRODUCT_IMPLEMENT_HOLD")
