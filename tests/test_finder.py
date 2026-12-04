import threading
from datetime import timedelta

import pytest

from promotion_engine.core import PolicyError, PublishingError
from promotion_engine.finder import PromotionFinder
from promotion_engine.intake import PromoDesk
from promotion_engine.ledger_db import PromoDatabase, classify_venue
from tests.test_intake import NOW

SHA = "ab" * 32
OTHER = "cd" * 32


def test_survey_candidates_are_not_acquired(tmp_path):
    finder = PromotionFinder(PromoDatabase(tmp_path))
    report = finder.report()
    assert report["goal"] == 500
    assert report["confirmed"] == 0
    assert report["postable"] == 0
    assert report["acquired"] == 0
    assert len(report["regions"]) == 17
    assert [item["found"] for item in report["stages"]] == [0, 0, 0, 0]
    by_id = {row["candidate_id"]: row for row in report["candidates"]}
    assert by_id["naver-blog"]["disposition"] == "forbidden"
    assert by_id["naver-blog"]["policy_url"].startswith("https://developers.naver.com/")
    assert by_id["instagram"]["disposition"] == "hold"
    assert by_id["instagram"]["account_permission"] is False
    assert all(row["record_kind"] == "fixture" for row in report["local_connectors"])
    with pytest.raises(PublishingError, match="external posting"):
        finder.publish("dapanda", "instagram", SHA, "제목", "문구", NOW)


def test_duplicate_venue_and_missing_policy_are_blocked(tmp_path):
    finder = PromotionFinder(PromoDatabase(tmp_path), allow_virtual=True)
    with pytest.raises(PolicyError, match="duplicate"):
        finder.register({"candidate_id": "instagram-copy", "name": "인스타그램", "kind": "sns", "region": "전국"})
    virtual = {
        "candidate_id": "virtual-board",
        "fee_type": "free",
        "price_krw": 0,
        "method": "direct",
        "official_interface": True,
        "policy_url": "https://example.org/virtual-policy",
        "policy_source": "",
        "policy_checked_at": NOW.isoformat(),
        "policy_confirmed": True,
        "permission_verified": True,
        "account_permission": True,
        "ads_allowed": True,
    }
    stored = finder.register_virtual(virtual)
    assert stored["disposition"] == "hold"
    with pytest.raises(PolicyError, match="not approved"):
        finder.publish("dapanda", "virtual-board", SHA, "제목", "문구", NOW)
    assert finder.report()["acquired"] == 0


def test_local_post_requery_delete_expiry_and_repost(tmp_path):
    finder = PromotionFinder(PromoDatabase(tmp_path))
    posted = finder.publish("dapanda", "local-homepage", SHA, "다판다", "로컬 시험 문구", NOW)
    assert posted["external_post"] is False
    assert (tmp_path / "homepage-outbox" / f"{posted['post_id']}.json").exists()
    again = finder.get_post("dapanda", posted["post_id"])
    assert again["title"] == "다판다"
    with pytest.raises(PermissionError):
        finder.get_post("other", posted["post_id"])
    with pytest.raises(PolicyError, match="duplicate"):
        finder.publish("dapanda", "local-homepage", OTHER, "다른 제목", "다른 문구", NOW + timedelta(hours=1))
    finder.delete_post("dapanda", posted["post_id"])
    assert not (tmp_path / "homepage-outbox" / f"{posted['post_id']}.json").exists()
    reposted = finder.publish("dapanda", "local-mock-board", SHA, "다시", "재게시", NOW + timedelta(hours=2))
    finder.expire_due(NOW + timedelta(days=31))
    assert finder.get_post("dapanda", reposted["post_id"])["status"] == "expired"
    follow = finder.publish("dapanda", "local-mock-board", SHA, "만료 후", "다시 게시", NOW + timedelta(days=32))
    assert follow["post_id"] != reposted["post_id"]


def test_paid_mock_stays_reconciled_and_free_survives(tmp_path):
    db = PromoDatabase(tmp_path)
    finder = PromotionFinder(db)
    db.set_ceiling("dapanda", 1000)
    db.update_candidate("local-paid-board", {"price_krw": 6000})
    with pytest.raises(PolicyError, match="approved budget"):
        finder.publish("dapanda", "local-paid-board", SHA, "견적", "초과", NOW, operator_approved=True)
    db.update_candidate("local-paid-board", {"price_krw": 1000})
    with pytest.raises(PublishingError, match="mock payment failed"):
        finder.publish("dapanda", "local-paid-board", SHA, "실패", "환불", NOW, operator_approved=True, fail_before_settle=True)
    assert db.budget("dapanda")["spent_krw"] == 0
    assert db.budget("dapanda")["reserved_krw"] == 0
    paid = finder.publish("dapanda", "local-paid-board", SHA, "모의", "게시", NOW, operator_approved=True)
    assert paid["payment_receipt"].startswith("MOCKPAY-")
    free = finder.publish("dapanda", "local-mock-board", OTHER, "무료", "계속", NOW)
    assert free["fee_type"] == "free"
    with pytest.raises(PolicyError, match="approved budget"):
        finder.publish("dapanda", "local-paid-board", OTHER, "추가", "차단", NOW + timedelta(days=2), operator_approved=True)
    assert finder.reconcile("dapanda")["matched"] is True
    finder.refund_post("dapanda", paid["post_id"])
    assert db.budget("dapanda")["spent_krw"] == 0
    assert finder.reconcile("dapanda")["matched"] is True
    assert finder.publish("dapanda", "local-homepage", SHA, "무료 유지", "예산 없음", NOW + timedelta(days=3))["fee_type"] == "free"


def test_restart_concurrency_and_emergency_stop(tmp_path):
    finder = PromotionFinder(PromoDatabase(tmp_path))
    posted = finder.publish("dapanda", "local-mock-board", SHA, "저장", "재시작", NOW)
    reopened = PromotionFinder(PromoDatabase(tmp_path))
    assert reopened.get_post("dapanda", posted["post_id"])["creative_sha"] == SHA
    finder.delete_post("dapanda", posted["post_id"])
    results = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        try:
            fresh = PromotionFinder(PromoDatabase(tmp_path))
            fresh.publish("dapanda", "local-mock-board", SHA, "동시", "한 건", NOW + timedelta(days=1))
            results.append("ok")
        except PolicyError:
            results.append("blocked")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["blocked", "ok"]
    desk = PromoDesk(tmp_path)
    desk.store.db.set_emergency(True)
    stopped = PromotionFinder(PromoDatabase(tmp_path))
    with pytest.raises(PublishingError, match="emergency stop"):
        stopped.publish("dapanda", "local-mock-board", OTHER, "정지", "차단", NOW + timedelta(days=2))


def test_policy_expiry_removes_automatic_permission():
    row = {
        "fee_type": "free",
        "method": "direct",
        "official_interface": True,
        "policy_url": "https://example.org/virtual-policy",
        "policy_source": "virtual-test",
        "policy_checked_at": NOW.isoformat(),
        "policy_confirmed": True,
        "permission_verified": True,
        "account_permission": True,
        "ads_allowed": True,
        "policy_expires_at": (NOW + timedelta(days=1)).isoformat(),
    }
    assert classify_venue(row, NOW) == "free_auto"
    assert classify_venue(row, NOW + timedelta(days=1)) == "hold"
