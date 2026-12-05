from datetime import timedelta
from pathlib import Path

import pytest

from promotion_engine.core import PolicyError, PublishingError
from promotion_engine.ledger_db import PromoDatabase
from promotion_engine.network import PRECISE_TARGET, PromoNetwork
from tests.test_intake import NOW, png

ROOT = Path(__file__).resolve().parents[1]


def _payload(digest, **extra):
    body = {
        "title": "겨울 외투",
        "text": "복제본에만 보이는 시험 문구",
        "link_url": "https://example.org/item",
        "creative_sha": digest,
        "operator_approved": True,
        "starts_at": NOW.isoformat(),
        "ends_at": (NOW + timedelta(days=7)).isoformat(),
        "position": "middle",
        "width_px": 320,
        "height_px": 180,
        "sort_order": 1,
        "scope": "의류",
        "quality": {"passed": True, "hangul": True, "damage": False},
    }
    body.update(extra)
    return body


def test_a_venue_cannot_be_marked_postable(tmp_path):
    from promotion_engine.network import _venue

    forced = _venue(venue_id="unchecked", name="미확인", postable=True, account_permission=True)
    assert forced["postable"] is False
    assert forced["account_permission"] is False
    report = PromoNetwork(PromoDatabase(tmp_path)).report()
    assert report["postable"] == 0


def test_precise_survey_is_not_acquisition(tmp_path):
    report = PromoNetwork(PromoDatabase(tmp_path)).report()
    assert report["precise_target"] == PRECISE_TARGET == 20
    assert report["surveyed"] == 20
    assert report["policy_checked"] == 19
    assert report["postable"] == 0
    assert report["acquired"] == 0
    assert report["goal"] == 500
    assert report["live_sites"] == 0
    assert report["next_stage_target"] == 100
    assert report["next_stage_started"] is False
    assert len(report["not_surveyed"]) == 1
    modes = {row["venue_id"]: row["support_mode"] for row in report["venues"]}
    assert modes["kakao-channel"] == "blocked"
    assert modes["naver-smartplace"] == "hold"
    assert modes["line-official"] == "manual"
    assert all(row["postable"] is False for row in report["venues"])
    assert all(row["policy_url"].startswith("https://") for row in report["venues"])
    assert all(row["policy_checked_at"] for row in report["venues"] if row["policy_checked"])


def test_replica_delivery_schedule_replace_expire_and_delete(tmp_path):
    network = PromoNetwork(PromoDatabase(tmp_path))
    raw, digest = png((12, 34, 56))
    with pytest.raises(PolicyError, match="operator approval"):
        network.deliver("dapanda", "replica-own", _payload(digest, operator_approved=False), raw, NOW)
    item = network.deliver("dapanda", "replica-own", _payload(digest), raw, NOW)
    assert network.feed("replica-own", NOW)["items"][0]["title"] == "겨울 외투"
    assert network.media(item["item_id"]).startswith(b"\x89PNG")
    later, later_digest = png((7, 8, 9))
    with pytest.raises(PolicyError, match="interval"):
        network.deliver("dapanda", "replica-own", _payload(later_digest), later, NOW + timedelta(hours=1))
    with pytest.raises(PolicyError, match="duplicate"):
        network.deliver("dapanda", "replica-own", _payload(digest), raw, NOW + timedelta(hours=25))
    replaced = network.deliver("dapanda", "replica-own", _payload(later_digest, title="교체 전단"), later, NOW + timedelta(hours=25))
    assert network.get_item("dapanda", item["item_id"])["status"] == "replaced"
    assert network.feed("replica-own", NOW + timedelta(hours=25))["items"][0]["item_id"] == replaced["item_id"]
    scheduled_raw, scheduled_digest = png((3, 3, 3))
    scheduled = network.deliver(
        "dapanda", "replica-own",
        _payload(scheduled_digest, starts_at=(NOW + timedelta(days=40)).isoformat(), ends_at=(NOW + timedelta(days=41)).isoformat()),
        scheduled_raw, NOW + timedelta(days=3),
    )
    assert scheduled["status"] == "scheduled"
    assert network.feed("replica-own", NOW + timedelta(days=3))["items"] == []
    short_raw, short_digest = png((4, 4, 4))
    short = network.deliver(
        "dapanda", "replica-own",
        _payload(short_digest, starts_at=(NOW + timedelta(days=50)).isoformat(), ends_at=(NOW + timedelta(days=50, hours=2)).isoformat()),
        short_raw, NOW + timedelta(days=50),
    )
    assert network.feed("replica-own", NOW + timedelta(days=50, hours=3))["items"] == []
    assert network.get_item("dapanda", short["item_id"])["status"] == "expired"
    network.delete_item("dapanda", replaced["item_id"])
    assert network.feed("replica-own", NOW + timedelta(hours=25))["items"] == []


def test_affiliate_scope_termination_and_emergency(tmp_path):
    db = PromoDatabase(tmp_path)
    network = PromoNetwork(db)
    raw, digest = png((11, 22, 33))
    with pytest.raises(PermissionError):
        network.deliver("other-shop", "replica-affiliate", _payload(digest, scope="의류"), raw, NOW)
    with pytest.raises(PermissionError):
        network.deliver("dapanda", "replica-affiliate", _payload(digest, scope="식품"), raw, NOW)
    posted = network.deliver("dapanda", "replica-affiliate", _payload(digest), raw, NOW)
    with pytest.raises(PermissionError):
        network.get_item("other-shop", posted["item_id"])
    network.terminate("partner-shop", "replica-affiliate")
    assert network.feed("replica-affiliate", NOW)["items"] == []
    raw2, digest2 = png((9, 9, 1))
    with pytest.raises(PolicyError, match="not accepting"):
        network.deliver("dapanda", "replica-affiliate", _payload(digest2), raw2, NOW + timedelta(days=2))
    db.set_emergency(True)
    stopped = PromoNetwork(db)
    with pytest.raises(PublishingError, match="emergency stop"):
        stopped.deliver("dapanda", "replica-own", _payload(digest2), raw2, NOW)


def test_manual_support_records_operator_url_without_posting(tmp_path):
    network = PromoNetwork(PromoDatabase(tmp_path))
    packet = network.prepare_manual("dapanda", "instagram", {"title": "준비 제목", "text": "준비 문구", "creative_sha": "ab" * 32}, NOW)
    assert packet["official_url"].startswith("https://developers.facebook.com/")
    assert packet["result_url"] is None
    recorded = network.record_manual_result("dapanda", packet["packet_id"], "https://example.org/operator-posted", NOW)
    assert recorded["external_post"] is False
    assert recorded["next_repost_at"]
    with pytest.raises(PermissionError):
        network.record_manual_result("other-shop", packet["packet_id"], "https://example.org/other", NOW)
    with pytest.raises(PolicyError, match="not available"):
        network.prepare_manual("dapanda", "kakao-channel", {"title": "금지", "text": "금지", "creative_sha": "cd" * 32}, NOW)
    with pytest.raises(PolicyError, match="not available"):
        network.prepare_manual("dapanda", "naver-smartplace", {"title": "보류", "text": "보류", "creative_sha": "ef" * 32}, NOW)


def test_slot_stylesheet_does_not_restyle_the_page():
    css = (ROOT / "homepage_module" / "promo-slot.css").read_text(encoding="utf-8")
    assert "body" not in css
    assert "[data-arkaon-promo]" in css
    own = (ROOT / "homepage_module" / "own.html").read_text(encoding="utf-8")
    assert "이번 주 매장 안내" in own
    assert 'data-site="replica-own"' in own
