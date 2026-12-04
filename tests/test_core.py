from datetime import datetime, timedelta, timezone

import pytest

from promotion_engine.core import (
    Channel, Creative, Engine, FeeType, Ledger, PolicyError, PostMethod,
    PublishingError, MockPublisher,
)

NOW = datetime(2026, 12, 4, 9, tzinfo=timezone.utc)
CREATIVE = Creative("flyer-01", True, "a" * 64)


def channel(*, paid=False, verified=True, hours=24, method=PostMethod.MOCK):
    return Channel(
        "local-01", "전국", "의류", FeeType.PAID if paid else FeeType.FREE,
        5000 if paid else 0, hours, "https://example.org/policy",
        verified, True, method,
    )


def test_free_post_simulation_stays_local_and_zero_cost():
    engine = Engine(Ledger())
    record = engine.simulate(CREATIVE, channel(), NOW)
    assert record["status"] == "SIMULATED_ONLY"
    assert record["payment_receipt"] == "FREE"
    assert engine.ledger.spent_krw == 0
    assert record["post_id"].startswith("MOCKPOST-")


def test_paid_requires_approval_and_budget():
    engine = Engine(Ledger(ceiling_krw=5000))
    with pytest.raises(PolicyError, match="approval"):
        engine.simulate(CREATIVE, channel(paid=True), NOW)
    record = engine.simulate(CREATIVE, channel(paid=True), NOW, operator_approved=True)
    assert record["payment_receipt"].startswith("MOCKPAY-")
    assert engine.ledger.spent_krw == 5000
    assert engine.ledger.available_krw == 0


def test_budget_exceeded_blocked():
    engine = Engine(Ledger(ceiling_krw=4999))
    with pytest.raises(PolicyError, match="budget"):
        engine.simulate(CREATIVE, channel(paid=True), NOW, operator_approved=True)


def test_no_double_post_inside_channel_window():
    engine = Engine(Ledger())
    engine.simulate(CREATIVE, channel(hours=24), NOW)
    with pytest.raises(PolicyError, match="repeat"):
        engine.simulate(CREATIVE, channel(hours=24), NOW + timedelta(hours=1))
    assert len(engine.plan(CREATIVE, channel(), NOW + timedelta(hours=1))) == 29


def test_reject_unverified_or_live_adapter():
    engine = Engine(Ledger())
    with pytest.raises(PolicyError, match="permission"):
        engine.simulate(CREATIVE, channel(verified=False), NOW)
    with pytest.raises(PublishingError, match="mock"):
        engine.simulate(CREATIVE, channel(method=PostMethod.OFFICIAL_API), NOW)


def test_refuse_live_payment_and_publishing_even_if_hold_is_disabled():
    engine = Engine(Ledger())
    with pytest.raises(PublishingError):
        engine.live_publish()
    with pytest.raises(PublishingError):
        engine.live_payment()
    engine.hold = False
    with pytest.raises(PublishingError):
        engine.simulate(CREATIVE, channel(), NOW)


def test_reject_unapproved_creative_and_duplicate_idempotency_key():
    engine = Engine(Ledger())
    with pytest.raises(PolicyError):
        engine.simulate(Creative("x", False, "a" * 64), channel(), NOW)
    engine.simulate(CREATIVE, channel(), NOW, idempotency_key="once")
    with pytest.raises(PolicyError):
        engine.simulate(CREATIVE, channel(), NOW + timedelta(days=1), idempotency_key="once")


def test_failed_mock_publish_releases_reserved_budget():
    class BrokenPublisher(MockPublisher):
        def publish(self, creative, channel, now):
            raise RuntimeError("fake publish failure")

    engine = Engine(Ledger(ceiling_krw=10000), publisher=BrokenPublisher())
    with pytest.raises(RuntimeError, match="fake publish"):
        engine.simulate(CREATIVE, channel(paid=True), NOW, operator_approved=True)
    assert engine.ledger.spent_krw == 0
    assert engine.ledger.reserved_krw == 0
    assert engine.ledger.available_krw == 10000


def test_30_day_schedule_and_no_mutation():
    engine = Engine(Ledger())
    slots = engine.plan(CREATIVE, channel(hours=24), NOW)
    assert len(slots) == 30
    assert engine.records == []
    assert engine.ledger.spent_krw == 0
