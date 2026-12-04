from datetime import timedelta

import pytest

from promotion_engine.core import PolicyError, PublishingError
from promotion_engine.ledger_db import PromoDatabase
from promotion_engine.network import PromoNetwork
from tests.test_intake import NOW, png


def _body(digest, **extra):
    body = {
        "title": "시험 상품",
        "text": "시험 채널에만 표시",
        "link_url": "https://example.org/lab",
        "creative_sha": digest,
        "operator_approved": True,
        "starts_at": NOW.isoformat(),
        "ends_at": (NOW + timedelta(hours=2)).isoformat(),
        "position": "middle",
        "width_px": 120,
        "height_px": 80,
        "quality": {"passed": True, "hangul": True, "damage": False},
    }
    body.update(extra)
    return body


def test_lab_interval_expiry_restart_and_isolation(tmp_path):
    db = PromoDatabase(tmp_path / "promo.db")
    network = PromoNetwork(db)
    network.seed_lab()
    first, first_digest = png((20, 30, 40))
    posted = network.deliver("dapanda", "replica-lab", _body(first_digest), first, NOW)
    assert posted["status"] == "live"
    second, second_digest = png((50, 60, 70))
    with pytest.raises(PolicyError, match="interval"):
        network.deliver("dapanda", "replica-lab", _body(second_digest, title="교체 전"), second, NOW + timedelta(seconds=1))
    replaced = network.deliver("dapanda", "replica-lab", _body(second_digest, title="교체 후"), second, NOW + timedelta(seconds=4))
    assert network.get_item("dapanda", posted["item_id"])["status"] == "replaced"
    assert network.feed("replica-lab", NOW + timedelta(seconds=4))["items"][0]["item_id"] == replaced["item_id"]
    with pytest.raises(PolicyError, match="duplicate"):
        network.deliver("dapanda", "replica-lab", _body(second_digest), second, NOW + timedelta(seconds=8))
    with pytest.raises(PermissionError):
        network.deliver("other-shop", "replica-lab", _body(first_digest), first, NOW + timedelta(seconds=8))
    short, short_digest = png((1, 2, 3))
    expiring = network.deliver(
        "dapanda", "replica-lab",
        _body(short_digest, starts_at=(NOW + timedelta(seconds=20)).isoformat(), ends_at=(NOW + timedelta(seconds=30)).isoformat()),
        short, NOW + timedelta(seconds=10),
    )
    assert expiring["status"] == "scheduled"
    assert network.feed("replica-lab", NOW + timedelta(seconds=10))["items"] == []
    assert network.feed("replica-lab", NOW + timedelta(seconds=20))["items"][0]["item_id"] == expiring["item_id"]
    assert network.feed("replica-lab", NOW + timedelta(seconds=31))["items"] == []
    reloaded = PromoNetwork(PromoDatabase(tmp_path / "promo.db"))
    assert reloaded.get_item("dapanda", replaced["item_id"])["status"] == "replaced"
    assert reloaded.get_item("dapanda", expiring["item_id"])["status"] == "expired"
    assert reloaded.feed("replica-lab", NOW + timedelta(seconds=20))["items"] == []
    reloaded.db.set_emergency(True)
    stopped = PromoNetwork(PromoDatabase(tmp_path / "promo.db"))
    assert stopped.feed("replica-lab", NOW)["items"] == []
    with pytest.raises(PublishingError, match="emergency"):
        stopped.deliver("dapanda", "replica-lab", _body(first_digest, title="정지 후"), first, NOW + timedelta(hours=5))
    own = network.feed("replica-own", NOW)
    assert own["items"] == []
