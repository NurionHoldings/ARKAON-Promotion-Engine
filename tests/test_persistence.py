import threading
from datetime import timedelta

import pytest

from promotion_engine.core import PolicyError
from promotion_engine.intake import PromoDesk
from promotion_engine.ledger_db import REGIONS, classify_venue
from tests.test_intake import NOW, package, png
import base64


def test_budget_survives_restart(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path, channels=["local-paid-mock"], mode="paid", budget=1000, approved=True)
    raw, digest = png((8, 8, 8))
    body["files"] = [{"channel_id": "local-paid-mock", "sha256": digest, "png_base64": base64.b64encode(raw).decode()}]
    receipt = desk.receive(body, NOW)
    assert receipt["results"][0]["payment_receipt"].startswith("MOCKPAY-")
    reopened = PromoDesk(tmp_path)
    assert reopened.store.db.budget("dapanda")["spent_krw"] == 1000
    assert reopened.get("dapanda", receipt["campaign_id"])["campaign_id"] == receipt["campaign_id"]


def test_two_simultaneous_reservations_approve_only_one(tmp_path):
    desk = PromoDesk(tmp_path)
    desk.store.db.set_ceiling("dapanda", 100000)
    errors = []
    barrier = threading.Barrier(2)

    def attempt(key):
        barrier.wait()
        try:
            desk.store.db.reserve("dapanda", key, 70000)
        except PolicyError as error:
            errors.append(str(error))

    threads = [threading.Thread(target=attempt, args=(key,)) for key in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(errors) == 1
    assert desk.store.db.budget("dapanda")["reserved_krw"] == 70000
    assert desk.store.db.budget("other-co")["reserved_krw"] == 0


def test_refund_returns_the_mock_settlement(tmp_path):
    desk = PromoDesk(tmp_path)
    desk.store.db.set_ceiling("dapanda", 1000)
    desk.store.db.reserve("dapanda", "pay-1", 1000)
    desk.store.db.settle("dapanda", "pay-1", 1000)
    desk.store.db.refund("dapanda", "pay-1")
    assert desk.store.db.budget("dapanda")["spent_krw"] == 0
    with pytest.raises(PolicyError):
        desk.store.db.refund("dapanda", "pay-1")


def test_price_above_approval_is_blocked(tmp_path):
    desk = PromoDesk(tmp_path)
    desk.store.db.set_ceiling("dapanda", 5000)
    with pytest.raises(PolicyError, match="approved budget"):
        desk.store.db.assert_price_within_approval("dapanda", 6000)


def test_due_worker_is_single_and_stops_at_period_end(tmp_path):
    desk = PromoDesk(tmp_path)
    receipt = desk.receive(package(tmp_path), NOW)
    assert desk.run_due(NOW) == []
    barrier = threading.Barrier(2)
    found = []

    def run():
        barrier.wait()
        found.extend(desk.run_due(NOW + timedelta(hours=24)))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 1
    assert desk.run_due(NOW + timedelta(days=30))
    assert desk.run_due(NOW + timedelta(days=31)) == []
    desk.stop("dapanda", receipt["campaign_id"])
    assert desk.run_due(NOW + timedelta(days=10)) == []
    restarted = PromoDesk(tmp_path)
    assert restarted.engine.stopped is True
    raw, digest = png((4, 5, 6))
    fresh = package(tmp_path, text="다른 문구")
    fresh["files"] = [{"channel_id": "a4", "sha256": digest, "png_base64": base64.b64encode(raw).decode()}]
    held = restarted.receive(fresh, NOW + timedelta(days=40))
    assert held["status"] == "STOPPED"
    assert held["results"][0]["post_id"] is None


def test_survey_goal_is_not_counted_as_acquisition(tmp_path):
    assert len(REGIONS) == 17
    held = classify_venue({"fee_type": "paid", "policy_confirmed": False, "policy_url": "", "method": "mock"})
    assert held == "hold"
    desk = PromoDesk(tmp_path)
    report = desk.store.db.survey()
    assert report["goal"] == 500
    assert report["acquired"] == 0
    assert len(report["regions"]) == 17
