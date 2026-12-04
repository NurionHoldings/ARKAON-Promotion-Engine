"""Survey ledger and local mock posting. No external network calls."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from promotion_engine.core import PolicyError, PublishingError
from promotion_engine.ledger_db import REGIONS, SURVEY_TARGETS, classify_venue

CHECKED_AT = "2026-12-04T06:10:00+00:00"
STAGES = (
    {"stage": 1, "goal": 20, "scope": "자체 홈페이지·제휴 채널·주요 플랫폼"},
    {"stage": 2, "goal": 100, "scope": "전국 단위 및 업종별 홍보 채널"},
    {"stage": 3, "goal": 300, "scope": "지역별 홍보 게시장소"},
    {"stage": 4, "goal": 500, "scope": "전체 후보 확장 및 중복 정리"},
)
LOCAL_CONNECTORS = {"local-mock-board", "local-homepage"}


def _row(**fields) -> dict:
    base = {
        "region": "전국",
        "fee_type": "free",
        "price_krw": 0,
        "method": "manual",
        "record_kind": "survey",
        "policy_url": "",
        "policy_source": "",
        "policy_checked_at": "",
        "policy_confirmed": False,
        "policy_expires_at": "",
        "permission_verified": False,
        "account_permission": False,
        "ads_allowed": False,
        "official_interface": False,
        "posting_forbidden": False,
        "repeat_hours": 24,
        "retention_days": 30,
        "connector": "",
    }
    base.update(fields)
    return base


CATALOG = (
    _row(
        candidate_id="owned-homepage",
        name="자체 운영 홈페이지",
        kind="owned",
        method="direct",
        note="운영 주소와 게시 권한이 확인되지 않았다. 자동 게시 대상이 아니다.",
    ),
    _row(
        candidate_id="affiliate-homepage",
        name="제휴업체 홈페이지",
        kind="owned",
        method="manual",
        note="제휴 승인과 게시 권한이 확인되지 않았다.",
    ),
    _row(
        candidate_id="naver-blog",
        name="네이버 블로그",
        kind="sns",
        policy_url="https://developers.naver.com/notice/article/7527",
        policy_source="https://developers.naver.com/notice/article/7527",
        policy_checked_at=CHECKED_AT,
        posting_forbidden=True,
        note="로그인 방식 블로그 글쓰기 오픈 API는 2020-05-06에 종료됐다. 계정 권한은 없고 자동 게시는 하지 않는다.",
    ),
    _row(
        candidate_id="instagram",
        name="인스타그램",
        kind="sns",
        method="official_api",
        official_interface=True,
        policy_url="https://developers.facebook.com/documentation/instagram-platform/content-publishing",
        policy_source="https://developers.facebook.com/documentation/instagram-platform/content-publishing",
        policy_checked_at=CHECKED_AT,
        note="공식 콘텐츠 게시 API가 있으나 전문 계정과 앱 권한, 계정 소유자 승인이 필요하다. 우리 계정 권한은 확인되지 않았다.",
    ),
    _row(
        candidate_id="facebook",
        name="페이스북",
        kind="sns",
        note="공식 페이지 게시 정책은 이번 조사에서 확인하지 못했다.",
    ),
    _row(
        candidate_id="regional-board",
        name="지역 홍보 게시판",
        kind="regional",
        region="미정",
        note="지역별 게시 정책을 확인하지 못했다.",
    ),
    _row(
        candidate_id="industry-board",
        name="업종별 전문 게시판",
        kind="industry",
        note="업종별 게시 정책을 확인하지 못했다.",
    ),
    _row(
        candidate_id="naver-search-ads",
        name="네이버 검색광고",
        kind="nationwide",
        fee_type="paid",
        method="official_api",
        official_interface=True,
        policy_url="https://ads.naver.com/adguide/terms",
        policy_source="https://naver.github.io/searchad-apidoc/",
        policy_checked_at=CHECKED_AT,
        note="네이버애즈 이용약관은 2026-11-04 시행본을 확인했다. 검색광고 API는 광고주 본인의 광고 관리용이며 우리 라이선스는 없다.",
    ),
    _row(
        candidate_id="google-ads",
        name="Google Ads",
        kind="nationwide",
        fee_type="paid",
        method="official_api",
        official_interface=True,
        policy_url="https://developers.google.com/google-ads/api/docs/api-policy/access-levels",
        policy_source="https://support.google.com/adspolicy/answer/6169371?hl=en",
        policy_checked_at=CHECKED_AT,
        note="공식 API는 Google Cloud 프로젝트 접근 권한이 필요하다. 문서에는 개발자 토큰이 2026-09-09에 종료된다고 적혀 있다. 우리 프로젝트 권한은 없다.",
    ),
    _row(
        candidate_id="meta-ads",
        name="Meta 광고",
        kind="nationwide",
        fee_type="paid",
        method="official_api",
        official_interface=True,
        policy_url="https://developers.facebook.com/docs/marketing-api/get-started/authorization",
        policy_source="https://developers.facebook.com/docs/marketing-api/get-started/authorization",
        policy_checked_at=CHECKED_AT,
        note="Marketing API는 ads_management 권한과 앱 심사가 필요하다. 우리 앱 권한은 없고 호출하지 않는다.",
    ),
)
LOCAL = (
    _row(
        candidate_id="local-mock-board",
        name="로컬 모의 게시판",
        kind="owned",
        record_kind="fixture",
        connector="local-mock-board",
        address="local-mock",
        method="mock",
        policy_url="https://example.org/local-mock-policy",
        policy_source="local-mock",
        policy_checked_at=CHECKED_AT,
        policy_confirmed=True,
        permission_verified=True,
        ads_allowed=True,
        note="시험용 로컬 모의 게시이며 외부 게시가 아니다.",
    ),
    _row(
        candidate_id="local-homepage",
        name="로컬 홈페이지 모의함",
        kind="owned",
        record_kind="fixture",
        connector="local-homepage",
        address="local-mock",
        method="mock",
        policy_url="https://example.org/local-homepage-policy",
        policy_source="local-mock",
        policy_checked_at=CHECKED_AT,
        policy_confirmed=True,
        permission_verified=True,
        ads_allowed=True,
        note="자체 홈페이지 연결을 로컬 파일로만 시험한다. 외부 전송은 없다.",
    ),
    _row(
        candidate_id="local-paid-board",
        name="로컬 유료 모의 게시판",
        kind="owned",
        record_kind="fixture",
        connector="local-mock-board",
        address="local-mock",
        fee_type="paid",
        price_krw=1000,
        method="mock",
        policy_url="https://example.org/local-paid-policy",
        policy_source="local-mock",
        policy_checked_at=CHECKED_AT,
        policy_confirmed=True,
        permission_verified=True,
        ads_allowed=True,
        note="모의 결제만 기록한다. 실제 청구는 없다.",
    ),
)


def seed_catalog(db) -> None:
    for row in CATALOG + LOCAL:
        db.insert_candidate(row, ignore=True)


class PromotionFinder:
    def __init__(self, db, *, allow_virtual: bool = False):
        self.db = db
        self.allow_virtual = allow_virtual
        seed_catalog(db)

    def report(self) -> dict:
        survey = self.db.candidates("survey")
        postable = [row for row in survey if row.get("disposition") in {"free_auto", "paid_auto"}]
        confirmed = [row for row in survey if row.get("policy_confirmed") and row.get("account_permission")]
        return {
            "goal": sum(SURVEY_TARGETS.values()),
            "confirmed": len(confirmed),
            "postable": len(postable),
            "acquired": len(postable),
            "unverified": len(survey) - len(postable),
            "targets": dict(SURVEY_TARGETS),
            "stages": [{"stage": item["stage"], "goal": item["goal"], "found": 0, "scope": item["scope"]} for item in STAGES],
            "regions": [{"region": name, "found": 0} for name in REGIONS],
            "candidates": [_public_candidate(row) for row in survey],
            "local_connectors": [_public_candidate(row) for row in self.db.candidates("fixture")],
            "note": "500곳은 조사 목표이며 확보 실적이 아니다. 아래 후보는 게시 승인이 아니다.",
        }

    def register(self, row: dict) -> dict:
        if row.get("record_kind") not in {None, "", "survey"}:
            raise PolicyError("only survey candidates can be registered")
        body = dict(row)
        body["record_kind"] = "survey"
        if not body.get("candidate_id") or not body.get("name"):
            raise PolicyError("candidate id and name required")
        return self.db.insert_candidate(body)

    def register_virtual(self, row: dict) -> dict:
        if not self.allow_virtual:
            raise PolicyError("virtual test data is not a posting destination")
        body = dict(row)
        body["record_kind"] = "virtual"
        body.setdefault("name", body["candidate_id"])
        body.setdefault("kind", "nationwide")
        body.setdefault("region", "전국")
        return self.db.insert_candidate(body)

    def update_policy(self, candidate_id: str, changes: dict, now: datetime) -> dict:
        return self.db.update_candidate(candidate_id, changes, now)

    def publish(
        self,
        business_id: str,
        candidate_id: str,
        creative_sha: str,
        title: str,
        text: str,
        now: datetime,
        *,
        operator_approved: bool = False,
        fail_before_settle: bool = False,
    ) -> dict:
        if self.db.emergency():
            raise PublishingError("emergency stop")
        if len(creative_sha) != 64 or any(char not in "0123456789abcdefABCDEF" for char in creative_sha) or not title.strip() or not text.strip():
            raise PolicyError("creative, title, and text required")
        creative_sha = creative_sha.lower()
        if now.utcoffset() is None:
            raise PolicyError("timezone-aware timestamp required")
        venue = self.db.candidate(candidate_id)
        disposition = classify_venue(venue, now)
        self._permit(venue, disposition)
        fee = str(venue.get("fee_type") or "free")
        price = int(venue.get("price_krw") or 0)
        if fee == "paid":
            if price <= 0:
                raise PolicyError("quote required")
            if not operator_approved:
                raise PolicyError("operator approval required")
            self.db.assert_price_within_approval(business_id, price)
        elif price != 0:
            raise PolicyError("free channels must cost zero")
        post_id = sha256(f"{business_id}:{candidate_id}:{creative_sha}:{uuid4()}".encode()).hexdigest()[:24]
        payment_key = f"board:{post_id}"
        expires = now + timedelta(days=int(venue.get("retention_days") or 30))
        record = {
            "post_id": post_id,
            "business_id": business_id,
            "candidate_id": candidate_id,
            "creative_sha": creative_sha,
            "title": title.strip()[:200],
            "copy_text": text.strip()[:4000],
            "fee_type": fee,
            "price_krw": price,
            "status": "active",
            "payment_key": payment_key if fee == "paid" else None,
            "payment_receipt": None,
            "published_at": now.isoformat(),
            "expires_at": expires.isoformat(),
            "repeat_hours": int(venue.get("repeat_hours") or 24),
        }
        reserved = False
        settled = False
        inserted = False
        try:
            if fee == "paid":
                self.db.reserve(business_id, payment_key, price)
                reserved = True
                if fail_before_settle:
                    raise PublishingError("mock payment failed")
            self.db.insert_post(record)
            inserted = True
            if fee == "paid":
                receipt = self.db.settle(business_id, payment_key, price)
                settled = True
                record = self.db.set_post_status(post_id, "active", payment_receipt=receipt)
            self._write_homepage(venue, record if isinstance(record, dict) else self.db.post(post_id))
        except Exception:
            if settled:
                self.db.refund(business_id, payment_key)
            elif reserved:
                self.db.release(business_id, payment_key)
            if inserted:
                self.db.set_post_status(post_id, "cancelled")
                self._remove_homepage(post_id)
            raise
        stored = record if isinstance(record, dict) and record.get("post_id") else self.db.post(post_id)
        stored["record_kind"] = venue.get("record_kind")
        stored["external_post"] = False
        return stored

    def get_post(self, business_id: str, post_id: str) -> dict:
        row = self.db.post(post_id)
        if row["business_id"] != business_id:
            raise PermissionError("business isolation")
        row["external_post"] = False
        return row

    def delete_post(self, business_id: str, post_id: str) -> dict:
        row = self.get_post(business_id, post_id)
        if row["status"] not in {"active", "expired"}:
            raise PolicyError("post cannot be deleted")
        self._remove_homepage(post_id)
        return self.db.set_post_status(post_id, "deleted")

    def expire_due(self, now: datetime) -> int:
        return self.db.expire_posts(now.isoformat())

    def refund_post(self, business_id: str, post_id: str) -> dict:
        row = self.get_post(business_id, post_id)
        if row["fee_type"] != "paid" or not row["payment_key"] or not row["payment_receipt"]:
            raise PolicyError("nothing to refund")
        self.db.refund(business_id, row["payment_key"])
        self._remove_homepage(post_id)
        return self.db.set_post_status(post_id, "refunded")

    def reconcile(self, business_id: str) -> dict:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM board_posts WHERE business_id=? AND fee_type='paid'", (business_id,)).fetchall()
        posted = sum(row["price_krw"] for row in rows if row["payment_receipt"] and row["status"] in {"active", "expired", "deleted"})
        ledger = self.db.budget(business_id)
        return {"posted_krw": posted, "spent_krw": ledger["spent_krw"], "matched": posted == ledger["spent_krw"]}

    def _permit(self, venue: dict, disposition: str) -> None:
        kind = venue.get("record_kind")
        if kind == "fixture" and venue.get("connector") in LOCAL_CONNECTORS:
            return
        if kind == "virtual":
            if not self.allow_virtual or disposition not in {"free_auto", "paid_auto"}:
                raise PolicyError("venue is not approved for automatic posting")
            return
        if kind == "survey":
            raise PublishingError("external posting is not enabled")
        raise PolicyError("venue is not approved for automatic posting")

    def _write_homepage(self, venue: dict, post: dict) -> None:
        if venue.get("connector") != "local-homepage":
            return
        folder = self.db.root / "homepage-outbox"
        folder.mkdir(parents=True, exist_ok=True)
        payload = {
            "post_id": post["post_id"],
            "title": post["title"],
            "text": post.get("copy_text") or post.get("text"),
            "creative_sha": post["creative_sha"],
            "external_post": False,
        }
        (folder / f"{post['post_id']}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _remove_homepage(self, post_id: str) -> None:
        path = self.db.root / "homepage-outbox" / f"{post_id}.json"
        if path.exists():
            path.unlink()


def _public_candidate(row: dict) -> dict:
    keys = (
        "candidate_id", "name", "kind", "region", "fee_type", "price_krw", "method",
        "disposition", "policy_url", "policy_source", "policy_checked_at", "policy_confirmed",
        "official_interface", "account_permission", "posting_forbidden", "note", "record_kind",
    )
    return {key: row.get(key) for key in keys}
