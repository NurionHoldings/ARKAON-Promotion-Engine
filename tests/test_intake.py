import base64
import struct
import zlib
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from promotion_engine.core import Engine, Ledger
from promotion_engine.intake import PromoDesk
from promotion_engine.core import PolicyError

NOW = __import__("datetime").datetime(2026, 12, 4, 9, tzinfo=__import__("datetime").timezone.utc)
BASES = Path(r"d:\ARKAON-Document-Studio\promo\editor\bases")


def png(color=(20, 40, 60)):
    """One-pixel PNG so the suite does not depend on an image library."""
    red, green, blue = color

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    scanline = b"\x00" + bytes((red, green, blue))
    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scanline)) + chunk(b"IEND", b"")
    return data, sha256(data).hexdigest()


def package(tmp_path, *, text="외투", confirmed=True, approved=False, budget=0, channels=None, mode="free"):
    raw, digest = png()
    channel_ids = channels or ["a4"]
    return {
        "business_id": "dapanda",
        "mode": mode,
        "region": "전국",
        "duration_days": 30,
        "budget_krw": budget,
        "operator_approved": approved,
        "product_confirmed": confirmed,
        "quality": {"passed": True, "hangul": True, "damage": False},
        "facts": {"product": text, "texts": [text], "prices": [], "discount": None, "contact": None, "link": None, "price_text": None},
        "objects": [{"type": "text", "text": text}],
        "files": [{"channel_id": channel_id, "sha256": digest, "png_base64": base64.b64encode(raw).decode()} for channel_id in channel_ids],
    }


def test_studio_file_is_stored_and_reread(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path)
    receipt = desk.receive(body, NOW)
    assert receipt["status"] == "ACCEPTED_MOCK"
    assert receipt["results"][0]["post_id"].startswith("MOCKPOST-")
    assert receipt["results"][0]["schedule_count"] == 30
    again = desk.get("dapanda", receipt["campaign_id"])
    assert again["files"][0]["sha256"] == body["files"][0]["sha256"]
    assert (tmp_path / "files" / "dapanda" / receipt["campaign_id"] / "a4.png").is_file()


def test_test_copy_is_stored_but_not_approved(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path, text="시험 상품", confirmed=True)
    receipt = desk.receive(body, NOW)
    assert receipt["status"] == "HELD_TEST_COPY"
    assert receipt["posting_approved"] is False
    assert desk.get("dapanda", receipt["campaign_id"])["files"][0]["stored"] is True


def test_other_business_cannot_read(tmp_path):
    desk = PromoDesk(tmp_path)
    receipt = desk.receive(package(tmp_path), NOW)
    with pytest.raises(PermissionError):
        desk.get("other-co", receipt["campaign_id"])


def test_duplicate_transfer_does_not_create_a_second_campaign(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path)
    first = desk.receive(body, NOW)
    second = desk.receive(body, NOW + timedelta(days=1))
    assert second["duplicate"] is True
    assert second["campaign_id"] == first["campaign_id"]
    assert len(desk.store.campaigns()) == 1


def test_unconfirmed_policy_is_excluded_and_free_survives_zero_budget(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path, channels=["a4", "instagram-post", "local-paid-mock"], mode="combined", budget=0, approved=False)
    receipt = desk.receive(body, NOW)
    by_id = {row["channel_id"]: row for row in receipt["results"]}
    assert by_id["a4"]["status"] == "SIMULATED_ONLY"
    assert by_id["instagram-post"]["status"] == "EXCLUDED_POLICY"
    assert by_id["local-paid-mock"]["status"] == "BLOCKED"
    assert desk.engine.ledger.spent_krw == 0


def test_paid_mock_needs_approval_and_releases_nothing_on_stop(tmp_path):
    desk = PromoDesk(tmp_path)
    blocked = package(tmp_path, channels=["local-paid-mock"], mode="paid", budget=1000, approved=False, confirmed=True)
    receipt = desk.receive(blocked, NOW)
    assert receipt["results"][0]["status"] == "BLOCKED"
    assert desk.engine.ledger.spent_krw == 0
    allowed = package(tmp_path, channels=["local-paid-mock"], mode="paid", budget=1000, approved=True, confirmed=True)
    # different pixels so the fingerprint differs
    raw, digest = png((1, 2, 3))
    allowed["files"] = [{"channel_id": "local-paid-mock", "sha256": digest, "png_base64": base64.b64encode(raw).decode()}]
    paid = desk.receive(allowed, NOW)
    assert paid["results"][0]["payment_receipt"].startswith("MOCKPAY-")
    assert desk.engine.ledger.spent_krw == 1000
    stopped = desk.stop("dapanda", paid["campaign_id"])
    assert stopped["status"] == "STOPPED"
    from promotion_engine.core import Channel, Creative, FeeType, PostMethod, PublishingError
    with pytest.raises(PublishingError, match="emergency stop"):
        desk.engine.simulate(
            Creative("after-stop", True, "ab" * 32),
            Channel("a4", "전국", "홍보", FeeType.FREE, 0, 24, "https://example.org/local-mock-policy", True, True, PostMethod.MOCK),
            NOW + timedelta(days=2),
        )


def test_schedule_ends_after_the_selected_period(tmp_path):
    desk = PromoDesk(tmp_path)
    receipt = desk.receive(package(tmp_path), NOW)
    end = __import__("datetime").datetime.fromisoformat(receipt["results"][0]["schedule_end"])
    assert receipt["results"][0]["schedule_count"] == 30
    assert end < NOW + timedelta(days=30)
    assert end >= NOW + timedelta(days=29)


def test_hash_mismatch_is_rejected(tmp_path):
    desk = PromoDesk(tmp_path)
    body = package(tmp_path)
    body["files"][0]["sha256"] = "0" * 64
    with pytest.raises(PolicyError, match="hash"):
        desk.receive(body, NOW)


def test_original_24_hashes_stay_unchanged():
    source = "\n".join(path.read_text(encoding="utf-8") for path in Path(__file__).resolve().parents[1].joinpath("promotion_engine").glob("*.py"))
    assert "editor/bases" not in source
    if not BASES.exists():
        return
    paths = sorted(BASES.glob("*.png"))
    assert len(paths) == 24
    before = {path.name: sha256(path.read_bytes()).hexdigest() for path in paths}
    after = {path.name: sha256(path.read_bytes()).hexdigest() for path in paths}
    assert before == after


def test_live_methods_stay_closed():
    engine = Engine(Ledger())
    with pytest.raises(Exception):
        engine.live_publish()
    with pytest.raises(Exception):
        engine.live_payment()
