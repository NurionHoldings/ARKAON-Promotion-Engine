"""Own-site and affiliate replicas, plus a documented venue survey. No external posting."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from promotion_engine.core import PolicyError, PublishingError

CHECKED_AT = "2026-12-04T06:30:00+00:00"
PRECISE_TARGET = 20


def _venue(**fields) -> dict:
    base = {
        "fee_type": "organic",
        "price_krw": None,
        "account_permission": False,
        "official_interface": False,
        "policy_checked": True,
        "support_mode": "manual",
        "postable": False,
        "observed_limit": "",
        "policy_checked_at": CHECKED_AT,
    }
    base.update(fields)
    base["postable"] = False
    base["account_permission"] = False
    return base


PRECISE_SURVEY = (
    _venue(
        venue_id="naver-blog",
        name="네이버 블로그",
        support_mode="manual",
        official_interface=False,
        policy_url="https://developers.naver.com/notice/article/7527",
        official_page="https://developers.naver.com/notice/article/7527",
        note="로그인 방식 글쓰기 오픈 API는 2020-05-06에 종료됐다. 자동 게시는 하지 않고, 운영자가 네이버 화면에서 직접 올리는 준비만 한다.",
    ),
    _venue(
        venue_id="naver-cafe",
        name="네이버 카페",
        official_interface=True,
        policy_url="https://developers.naver.com/products/login/cafe/cafe.md",
        official_page="https://developers.naver.com/docs/login/cafe-api/cafe-api.md",
        observed_limit="계정당 글쓰기 200건/일. 상품게시판은 API 입력 불가.",
        note="글쓰기 API는 있으나 앱 권한, 카페 회원, 게시판 번호가 없다. 상품게시판은 명세에서 제외돼 자동 게시하지 않는다.",
    ),
    _venue(
        venue_id="instagram",
        name="인스타그램",
        official_interface=True,
        policy_url="https://developers.facebook.com/documentation/instagram-platform/content-publishing",
        official_page="https://developers.facebook.com/documentation/instagram-platform/content-publishing",
        observed_limit="문서상 API 게시 24시간 100건. 우리 승인 한도가 아니다.",
        note="전문 계정과 앱 권한이 필요하다. 우리 계정 권한은 없다.",
    ),
    _venue(
        venue_id="facebook-page",
        name="페이스북 페이지",
        official_interface=True,
        policy_url="https://developers.facebook.com/docs/graph-api/reference/page/feed/",
        official_page="https://developers.facebook.com/docs/graph-api/reference/page/feed/",
        observed_limit="예약 게시는 요청 시각 기준 10분 후부터 30일 이내.",
        note="pages_manage_posts와 페이지의 CREATE_CONTENT 권한이 필요하다. 우리 페이지 권한은 없다.",
    ),
    _venue(
        venue_id="threads",
        name="스레드",
        official_interface=True,
        policy_url="https://developers.facebook.com/documentation/threads/overview",
        official_page="https://developers.facebook.com/documentation/threads/overview",
        observed_limit="문서상 API 게시 24시간 250건. 우리 승인 한도가 아니다.",
        note="threads_content_publish 권한이 필요하다. 우리 계정 권한은 없다.",
    ),
    _venue(
        venue_id="meta-ads",
        name="Meta 광고",
        fee_type="paid",
        support_mode="paid_manual",
        official_interface=True,
        policy_url="https://developers.facebook.com/docs/marketing-api/get-started/authorization",
        official_page="https://developers.facebook.com/docs/marketing-api/get-started/authorization",
        note="ads_management 권한과 앱 심사가 필요하다. 우리 앱 권한은 없고 비용을 청구하지 않는다.",
    ),
    _venue(
        venue_id="google-ads",
        name="Google Ads",
        fee_type="paid",
        support_mode="paid_manual",
        official_interface=True,
        policy_url="https://developers.google.com/google-ads/api/docs/api-policy/access-levels",
        official_page="https://developers.google.com/google-ads/api/docs/api-policy/access-levels",
        note="공식 API는 Google Cloud 프로젝트 접근 권한이 필요하다. 우리 프로젝트 권한은 없다.",
    ),
    _venue(
        venue_id="naver-search-ads",
        name="네이버 검색광고",
        fee_type="paid",
        support_mode="paid_manual",
        official_interface=True,
        policy_url="https://ads.naver.com/adguide/terms",
        official_page="https://naver.github.io/searchad-apidoc/",
        note="2026-11-04 시행 약관을 확인했다. API는 광고주 본인 광고 관리용이며 우리 라이선스는 없다.",
    ),
    _venue(
        venue_id="kakao-moment",
        name="카카오모먼트",
        fee_type="paid",
        support_mode="paid_manual",
        official_interface=True,
        policy_url="https://developers.kakao.com/docs/en/kakaomoment/common",
        official_page="https://developers.kakao.com/docs/en/kakaomoment/common",
        note="카카오가 허용한 광고주·대행사와 비즈니스 인증이 필요하다. 우리 권한은 없다.",
    ),
    _venue(
        venue_id="youtube",
        name="YouTube",
        official_interface=True,
        policy_url="https://developers.google.com/youtube/data/guides/quota_and_compliance_audits",
        official_page="https://developers.google.com/youtube/terms/api-services-terms-of-service",
        observed_limit="기본 할당은 videos.insert 하루 100건. 우리 프로젝트 할당이 아니다.",
        note="업로드 API와 약관이 있다. Google Cloud 프로젝트와 계정 승인은 없다.",
    ),
    _venue(
        venue_id="tiktok",
        name="TikTok",
        support_mode="manual",
        official_interface=True,
        policy_url="https://developers.tiktok.com/docs/en/content-sharing-guidelines",
        official_page="https://developers.tiktok.com/docs/en/content-sharing-guidelines",
        observed_limit="문서상 계정 하루 약 15건, 미심사 클라이언트는 비공개와 24시간 5명 제한.",
        note="팀이 관리하는 계정에 올리는 유틸리티는 공식 가이드의 허용 용도가 아니다. API로 게시하지 않는다.",
    ),
    _venue(
        venue_id="tistory",
        name="티스토리",
        official_interface=False,
        policy_url="https://notice.tistory.com/2664",
        official_page="https://notice.tistory.com/2664",
        note="오픈 API는 2024년 2월까지 순차 종료됐다. 자동 글쓰기는 하지 않는다.",
    ),
    _venue(
        venue_id="google-business-profile",
        name="Google 비즈니스 프로필",
        official_interface=True,
        policy_url="https://developers.google.com/my-business/content/posts-data",
        official_page="https://developers.google.com/my-business/content/posts-data",
        note="소식 API는 있으나 상품 게시물 작성은 문서에서 제외돼 있다. 매장 소유 권한은 없다.",
    ),
    _venue(
        venue_id="karrot-ads",
        name="당근 광고",
        fee_type="paid",
        support_mode="paid_manual",
        official_interface=True,
        policy_url="https://business.daangn.com/terms/ads",
        official_page="https://business.daangn.com/terms/ads",
        note="운영정책은 2026-11-05부터 시행된다. 심사 전 집행과 제공되지 않은 접속 방식은 허용되지 않는다. 우리 광고 계정은 없다.",
    ),
    _venue(
        venue_id="kakao-channel",
        name="카카오톡 채널",
        support_mode="blocked",
        policy_url="https://business.kakao.com/terms.html",
        official_page="https://business.kakao.com/terms.html",
        note="채널 API의 user key는 마케팅 발송에 쓸 수 없다고 약관에 적혀 있다. 홍보 문구 자동 발송은 하지 않는다.",
    ),
    _venue(
        venue_id="linkedin",
        name="링크드인",
        official_interface=True,
        policy_url="https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/posts-api?view=li-lms-2026-09",
        official_page="https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/posts-api?view=li-lms-2026-09",
        note="조직 게시에는 w_organization_social과 회사 페이지 역할이 필요하다. 우리 역할은 없다.",
    ),
    _venue(
        venue_id="pinterest",
        name="핀터레스트",
        official_interface=True,
        policy_url="https://developers.pinterest.com/docs/work-with-organic-content-and-users/create-boards-and-pins/",
        official_page="https://developers.pinterest.com/docs/work-with-organic-content-and-users/create-boards-and-pins/",
        note="pins:write 권한이 필요하다. 우리 앱 토큰은 없다.",
    ),
    _venue(
        venue_id="naver-smartplace",
        name="네이버 스마트플레이스",
        policy_checked=False,
        support_mode="hold",
        policy_url="https://help.naver.com/service/30026/category/5928?lang=ko",
        official_page="https://help.naver.com/service/30026/category/5928?lang=ko",
        note="사업주 고객센터에 새소식·공지 항목이 있다. 이번에 받은 화면에서는 게시 기간과 비용을 확인하지 못해 보류한다.",
    ),
    _venue(
        venue_id="naver-band",
        name="네이버 밴드",
        official_interface=True,
        policy_url="https://developers.band.us/develop/guide/api",
        official_page="https://developers.band.us/develop/guide/api",
        note="2026-12-04에 공식 오픈 API 안내를 확인했다. 앱 등록과 접근 권한이 필요하다. 우리 앱 등록은 없어 자동 게시하지 않는다.",
    ),
    _venue(
        venue_id="line-official",
        name="LINE 공식 계정",
        official_interface=True,
        policy_url="https://developers.line.biz/en/docs/messaging-api/overview/",
        official_page="https://developers.line.biz/en/docs/messaging-api/overview/",
        note="2026-12-04에 Messaging API 개요를 확인했다. 공식 계정과 채널이 필요하다. 우리 계정은 없다. 무료 한도와 국가별 유료 플랜이 있다고 적혀 있으나 원화 가격은 이 페이지에서 확인하지 않았다. 메시지를 보내지 않는다.",
    ),
)
NOT_SURVEYED = (
    {"name": "X", "reason": "docs.x.com 공식 본문을 이번 조사에서 받지 못했다."},
)


class PromoNetwork:
    def __init__(self, db):
        self.db = db
        self._seed()

    def _seed(self) -> None:
        sites = (
            ("replica-own", "dapanda", "own", "active", 24, "자체", "로컬 복제 홈페이지"),
            ("replica-affiliate", "partner-shop", "affiliate", "active", 24, "의류", "로컬 제휴 복제 홈페이지"),
        )
        with self.db.connect() as conn:
            for site_id, owner, kind, status, interval, scope, name in sites:
                conn.execute(
                    "INSERT OR IGNORE INTO network_sites(site_id, owner_business_id, site_kind, status, interval_hours, allowed_scope, body) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (site_id, owner, kind, status, interval, scope, json.dumps({"name": name, "replica": True}, ensure_ascii=False)),
                )
            conn.execute(
                "INSERT OR IGNORE INTO network_grants(grant_id, site_id, source_business_id, status, allowed_scope) "
                "VALUES ('grant-dapanda-partner', 'replica-affiliate', 'dapanda', 'active', '의류')"
            )
            for row in PRECISE_SURVEY:
                conn.execute(
                    "INSERT OR IGNORE INTO venue_surveys(venue_id, body) VALUES (?, ?)",
                    (row["venue_id"], json.dumps(row, ensure_ascii=False)),
                )

    def report(self) -> dict:
        with self.db.connect() as conn:
            rows = [json.loads(item["body"]) for item in conn.execute("SELECT body FROM venue_surveys ORDER BY venue_id")]
        checked = [row for row in rows if row.get("policy_checked")]
        return {
            "precise_target": PRECISE_TARGET,
            "surveyed": len(rows),
            "policy_checked": len(checked),
            "postable": 0,
            "acquired": 0,
            "goal": 500,
            "next_stage_target": 100,
            "next_stage_started": False,
            "own_replicas": 1,
            "affiliate_replicas": 1,
            "live_sites": 0,
            "ad_spend_krw": 0,
            "not_surveyed": list(NOT_SURVEYED),
            "venues": rows,
            "note": "500곳은 조사 목표다. 정밀 조사 건수는 확보 실적이 아니며 게시 가능 장소는 0곳이다.",
        }

    def deliver(self, business_id: str, site_id: str, payload: dict, image: bytes, now: datetime) -> dict:
        if self.db.emergency():
            raise PublishingError("emergency stop")
        if not payload.get("operator_approved"):
            raise PolicyError("operator approval required")
        quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
        if quality.get("passed") is not True or quality.get("hangul") is not True or quality.get("damage"):
            raise PolicyError("quality approval required")
        site = self._site(site_id)
        if site["status"] != "active":
            raise PolicyError("site is not accepting posts")
        self._authorize(business_id, site, str(payload.get("scope") or ""))
        title = str(payload.get("title") or "").strip()
        text = str(payload.get("text") or "").strip()
        link = str(payload.get("link_url") or "")
        if not title or not text or not link.startswith("https://"):
            raise PolicyError("title, text, and https link required")
        if not image.startswith(b"\x89PNG"):
            raise PolicyError("png required")
        if now.utcoffset() is None:
            raise PolicyError("timezone-aware timestamp required")
        declared = str(payload.get("creative_sha") or "")
        if len(declared) != 64 or any(char not in "0123456789abcdefABCDEF" for char in declared):
            raise PolicyError("file hash mismatch")
        digest = sha256(image).hexdigest()
        if digest != declared.lower():
            raise PolicyError("file hash mismatch")
        starts = datetime.fromisoformat(str(payload.get("starts_at") or now.isoformat()))
        ends = datetime.fromisoformat(str(payload["ends_at"]))
        if starts.utcoffset() is None or ends.utcoffset() is None:
            raise PolicyError("timezone-aware timestamp required")
        if ends <= starts:
            raise PolicyError("posting period required")
        position = str(payload.get("position") or "middle")
        if position not in {"top", "middle", "bottom"}:
            raise PolicyError("unknown position")
        width = int(payload.get("width_px") or 0)
        height = int(payload.get("height_px") or 0)
        if width < 1 or height < 1:
            raise PolicyError("slot size required")
        item_id = sha256(f"{site_id}:{digest}:{uuid4()}".encode()).hexdigest()[:24]
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                active = conn.execute(
                    "SELECT item_id, creative_sha, published_at FROM network_items WHERE site_id=? AND status='live'",
                    (site_id,),
                ).fetchall()
                if any(row["creative_sha"] == digest for row in active):
                    raise PolicyError("duplicate post")
                if active:
                    latest = max(row["published_at"] for row in active)
                    if now < datetime.fromisoformat(latest) + self._interval(site):
                        raise PolicyError("replacement interval has not elapsed")
                    conn.execute("UPDATE network_items SET status='replaced' WHERE site_id=? AND status='live'", (site_id,))
                status = "scheduled" if starts > now else "live"
                conn.execute(
                    "INSERT INTO network_items(item_id, site_id, business_id, creative_sha, title, copy_text, link_url, position, width_px, height_px, sort_order, status, starts_at, ends_at, published_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item_id, site_id, business_id, digest, title[:120], text[:2000], link, position,
                        width, height, int(payload.get("sort_order") or 1), status, starts.isoformat(), ends.isoformat(), now.isoformat(),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        folder = self.db.root / "network-media"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{item_id}.png").write_bytes(image)
        return self.get_item(business_id, item_id)

    def feed(self, site_id: str, now: datetime) -> dict:
        if self.db.emergency():
            return {"site_id": site_id, "items": [], "stopped": True}
        site = self._site(site_id)
        if site["status"] != "active":
            return {"site_id": site_id, "items": [], "stopped": True}
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE network_items SET status='live' WHERE site_id=? AND status='scheduled' AND starts_at<=?",
                (site_id, now.isoformat()),
            )
            conn.execute(
                "UPDATE network_items SET status='expired' WHERE site_id=? AND status='live' AND ends_at<=?",
                (site_id, now.isoformat()),
            )
            rows = conn.execute(
                "SELECT * FROM network_items WHERE site_id=? AND status='live' AND starts_at<=? ORDER BY sort_order, published_at",
                (site_id, now.isoformat()),
            ).fetchall()
        return {
            "site_id": site_id,
            "replica": True,
            "stopped": False,
            "items": [
                {
                    "item_id": row["item_id"],
                    "title": row["title"],
                    "text": row["copy_text"],
                    "link_url": row["link_url"],
                    "position": row["position"],
                    "width_px": row["width_px"],
                    "height_px": row["height_px"],
                    "sort_order": row["sort_order"],
                    "image_url": f"/network/media/{row['item_id']}",
                }
                for row in rows
            ],
        }

    def media(self, item_id: str) -> bytes:
        path = self.db.root / "network-media" / f"{item_id}.png"
        if not path.exists():
            raise PolicyError("media not found")
        return path.read_bytes()

    def get_item(self, business_id: str, item_id: str) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM network_items WHERE item_id=?", (item_id,)).fetchone()
        if row is None:
            raise PolicyError("item not found")
        if row["business_id"] != business_id and self._site(row["site_id"])["owner_business_id"] != business_id:
            raise PermissionError("business isolation")
        return dict(row)

    def delete_item(self, business_id: str, item_id: str) -> dict:
        self.get_item(business_id, item_id)
        with self.db.connect() as conn:
            conn.execute("UPDATE network_items SET status='deleted' WHERE item_id=?", (item_id,))
        return self.get_item(business_id, item_id)

    def terminate(self, owner_business_id: str, site_id: str) -> dict:
        site = self._site(site_id)
        if site["owner_business_id"] != owner_business_id:
            raise PermissionError("business isolation")
        with self.db.connect() as conn:
            conn.execute("UPDATE network_sites SET status='terminated' WHERE site_id=?", (site_id,))
            conn.execute("UPDATE network_grants SET status='terminated' WHERE site_id=?", (site_id,))
            conn.execute("UPDATE network_items SET status='stopped' WHERE site_id=? AND status IN ('live', 'scheduled')", (site_id,))
        return self._site(site_id)

    def prepare_manual(self, business_id: str, venue_id: str, payload: dict, now: datetime) -> dict:
        venue = self._venue(venue_id)
        if venue["support_mode"] == "blocked" or not venue.get("policy_checked"):
            raise PolicyError("manual posting support is not available")
        title = str(payload.get("title") or "").strip()
        text = str(payload.get("text") or "").strip()
        digest = str(payload.get("creative_sha") or "")
        if not title or not text or len(digest) != 64:
            raise PolicyError("prepared title, text, and creative required")
        expires = now + timedelta(days=int(payload.get("retention_days") or 7))
        packet_id = sha256(f"{business_id}:{venue_id}:{digest}:{uuid4()}".encode()).hexdigest()[:24]
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO manual_packets(packet_id, business_id, venue_id, title, copy_text, creative_sha, official_url, result_url, expires_at, next_repost_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, 'prepared')",
                (packet_id, business_id, venue_id, title[:120], text[:2000], digest, venue["official_page"], expires.isoformat()),
            )
        return self._packet(business_id, packet_id)

    def record_manual_result(self, business_id: str, packet_id: str, result_url: str, now: datetime) -> dict:
        packet = self._packet(business_id, packet_id)
        if packet["status"] != "prepared":
            raise PolicyError("result already recorded")
        if not str(result_url).startswith("https://"):
            raise PolicyError("operator result URL required")
        if datetime.fromisoformat(packet["expires_at"]) <= now:
            raise PolicyError("packet expired")
        next_at = datetime.fromisoformat(packet["expires_at"]) + timedelta(days=1)
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE manual_packets SET result_url=?, next_repost_at=?, status='recorded' WHERE packet_id=?",
                (result_url, next_at.isoformat(), packet_id),
            )
        stored = self._packet(business_id, packet_id)
        stored["external_post"] = False
        return stored

    def seed_lab(self) -> None:
        """A separate test channel. It does not change the 24-hour replicas."""
        body = json.dumps({"name": "시험 채널", "replica": True, "interval_seconds": 3, "production": False}, ensure_ascii=False)
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO network_sites(site_id, owner_business_id, site_kind, status, interval_hours, allowed_scope, body) "
                "VALUES ('replica-lab', 'dapanda', 'own', 'active', 24, '시험', ?)",
                (body,),
            )

    def _interval(self, site: dict) -> timedelta:
        try:
            body = json.loads(site.get("body") or "{}")
        except json.JSONDecodeError:
            body = {}
        if "interval_seconds" in body:
            return timedelta(seconds=int(body["interval_seconds"]))
        return timedelta(hours=int(site["interval_hours"]))

    def _site(self, site_id: str) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM network_sites WHERE site_id=?", (site_id,)).fetchone()
        if row is None:
            raise PolicyError("site not found")
        return dict(row)

    def _authorize(self, business_id: str, site: dict, scope: str) -> None:
        if site["site_kind"] == "own":
            if site["owner_business_id"] != business_id:
                raise PermissionError("business isolation")
            return
        with self.db.connect() as conn:
            grant = conn.execute(
                "SELECT * FROM network_grants WHERE site_id=? AND source_business_id=? AND status='active'",
                (site["site_id"], business_id),
            ).fetchone()
        if grant is None or scope not in grant["allowed_scope"]:
            raise PermissionError("affiliate scope denied")

    def _venue(self, venue_id: str) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT body FROM venue_surveys WHERE venue_id=?", (venue_id,)).fetchone()
        if row is None:
            raise PolicyError("venue not found")
        return json.loads(row["body"])

    def _packet(self, business_id: str, packet_id: str) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM manual_packets WHERE packet_id=?", (packet_id,)).fetchone()
        if row is None:
            raise PolicyError("packet not found")
        if row["business_id"] != business_id:
            raise PermissionError("business isolation")
        return dict(row)
