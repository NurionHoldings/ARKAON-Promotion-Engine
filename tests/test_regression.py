from datetime import timedelta, timezone

import pytest

from promotion_engine.core import PolicyError
from promotion_engine.finder import PromotionFinder
from promotion_engine.ledger_db import PromoDatabase
from promotion_engine.network import PromoNetwork
from tests.test_intake import NOW, png

SHA = "ab" * 32


def test_invalid_hash_case_and_naive_time_are_rejected(tmp_path):
    finder = PromotionFinder(PromoDatabase(tmp_path))
    with pytest.raises(PolicyError, match="creative"):
        finder.publish("dapanda", "local-mock-board", "z" * 64, "제목", "문구", NOW)
    with pytest.raises(PolicyError, match="timezone"):
        finder.publish("dapanda", "local-mock-board", SHA, "제목", "문구", NOW.replace(tzinfo=None))
    posted = finder.publish("dapanda", "local-mock-board", SHA.upper(), "제목", "문구", NOW)
    assert posted["creative_sha"] == SHA


def test_quality_failure_is_not_approved(tmp_path):
    desk = __import__("promotion_engine.intake", fromlist=["PromoDesk"]).PromoDesk(tmp_path)
    body = __import__("tests.test_intake", fromlist=["package"]).package(tmp_path, text="외투")
    body["quality"] = {"passed": False, "hangul": False, "damage": True}
    receipt = desk.receive(body, NOW)
    assert receipt["status"] == "HELD_QUALITY"
    assert receipt["posting_approved"] is False
    network = PromoNetwork(PromoDatabase(tmp_path / "network"))
    raw, digest = png((1, 2, 3))
    with pytest.raises(PolicyError, match="quality"):
        network.deliver("dapanda", "replica-own", {
            "title": "보류",
            "text": "품질 미달",
            "link_url": "https://example.org/item",
            "creative_sha": digest,
            "operator_approved": True,
            "starts_at": NOW.isoformat(),
            "ends_at": (NOW + timedelta(days=1)).isoformat(),
            "position": "middle",
            "width_px": 80,
            "height_px": 40,
            "quality": {"passed": False, "hangul": False, "damage": False},
        }, raw, NOW)


def test_replica_rejects_mismatched_hash_and_naive_schedule(tmp_path):
    network = PromoNetwork(PromoDatabase(tmp_path))
    raw, digest = png((9, 8, 7))
    body = {
        "title": "해시",
        "text": "불일치",
        "link_url": "https://example.org/item",
        "creative_sha": "0" * 64,
        "operator_approved": True,
        "starts_at": NOW.isoformat(),
        "ends_at": (NOW + timedelta(days=1)).isoformat(),
        "position": "middle",
        "width_px": 120,
        "height_px": 80,
        "sort_order": 1,
        "quality": {"passed": True, "hangul": True, "damage": False},
    }
    with pytest.raises(PolicyError, match="hash"):
        network.deliver("dapanda", "replica-own", body, raw, NOW)
    naive = NOW.replace(tzinfo=None)
    body["creative_sha"] = digest
    body["starts_at"] = naive.isoformat()
    with pytest.raises(PolicyError, match="timezone"):
        network.deliver("dapanda", "replica-own", body, raw, NOW)
    body["starts_at"] = NOW.isoformat()
    accepted = network.deliver("dapanda", "replica-own", {**body, "creative_sha": digest.upper()}, raw, NOW)
    assert accepted["creative_sha"] == digest
    assert accepted["published_at"].endswith("+00:00") or accepted["published_at"].endswith("Z")
    assert NOW.tzinfo == timezone.utc
