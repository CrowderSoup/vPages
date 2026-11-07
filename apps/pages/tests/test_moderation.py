import base64
import hashlib
from urllib.parse import urlparse

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client, override_settings

from apps.pages import moderation, services
from apps.pages.models import ModerationEvent, PageReport, Project, ProjectFile, Upload
from apps.pages.moderation import (
    HiveCsam,
    ModerationBlock,
    Vision,
    apply_block,
    sniff_media,
    verdict_from_csam,
    verdict_from_vision,
    verdict_from_visual,
)
from apps.users.models import User

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 16


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def _png_page():
    return [
        {"path": "index.html", "text": "<h1>Hi</h1>"},
        {"path": "a.png", "content_base64": base64.b64encode(PNG).decode()},
    ]


def _publish_blocked(alice, files):
    with pytest.raises(ModerationBlock) as caught:
        try:
            with transaction.atomic():
                services.publish(alice, "hello", files, "public")
        except ModerationBlock as exc:
            apply_block(exc)
            raise
    return caught.value


@override_settings(MODERATION_REQUIRED=True)
def test_plain_html_publishes_when_scanning_is_required(alice):
    project = services.publish(alice, "hello", [{"path": "index.html", "text": "<h1>Hi</h1>"}], "public")
    assert project.files.count() == 1


@override_settings(MODERATION_REQUIRED=True)
def test_an_image_without_a_scanner_is_refused_and_not_stored(alice):
    with pytest.raises(ModerationBlock, match="can't be published yet") as caught:
        services.publish(alice, "hello", _png_page(), "public")
    assert "sexual" not in caught.value.public_message
    assert not Project.objects.exists()
    assert not ProjectFile.objects.exists()


@override_settings(MODERATION_REQUIRED=True)
def test_a_sexual_image_is_not_stored_and_an_illegal_one_suspends(alice, monkeypatch):
    monkeypatch.setattr(moderation, "decide", lambda media: "sexual")
    blocked = _publish_blocked(alice, _png_page())
    assert "sexual images" in blocked.public_message
    assert "hash" not in blocked.public_message.lower()
    assert "ncmec" not in blocked.public_message.lower()
    alice.refresh_from_db()
    assert alice.is_active
    assert not Project.objects.exists()
    assert ModerationEvent.objects.get().action == "refused"

    monkeypatch.setattr(moderation, "decide", lambda media: "illegal")
    with override_settings(MODERATION_EMAIL="ops@example.com"):
        blocked = _publish_blocked(alice, _png_page())
    alice.refresh_from_db()
    assert not alice.is_active
    assert not Project.objects.exists()
    assert ModerationEvent.objects.filter(kind="illegal", action="suspended").exists()
    assert blocked.sha256 == hashlib.sha256(PNG).hexdigest()
    assert mail.outbox[-1].to == ["ops@example.com"]
    assert PNG not in mail.outbox[-1].body.encode()
    assert "ncmec" not in mail.outbox[-1].body.lower()


@override_settings(MODERATION_REQUIRED=True)
def test_a_data_uri_inside_html_is_scanned(alice, monkeypatch):
    seen = []

    def capture(media):
        seen.append(media.data)
        return "sexual"

    monkeypatch.setattr(moderation, "decide", capture)
    html = '<h1>Hi</h1><img src="data:image/png;base64,' + base64.b64encode(PNG).decode() + '">'
    blocked = _publish_blocked(alice, [{"path": "index.html", "text": html}])
    assert seen == [PNG]
    assert blocked.sha256 == hashlib.sha256(PNG).hexdigest()
    assert not ProjectFile.objects.exists()


@override_settings(MODERATION_REQUIRED=True)
def test_video_is_refused_until_a_scanner_accepts_it(alice):
    files = [
        {"path": "index.html", "text": "<h1>Hi</h1>"},
        {"path": "clip.webm", "content_base64": base64.b64encode(WEBM).decode()},
    ]
    with pytest.raises(ModerationBlock, match="can't be published yet"):
        services.publish(alice, "hello", files, "public")
    assert not ProjectFile.objects.exists()


@override_settings(MODERATION_REQUIRED=True)
def test_upload_of_an_illegal_image_is_not_stored(alice, monkeypatch):
    monkeypatch.setattr(moderation, "decide", lambda media: "illegal")
    slot = services.create_upload(alice)
    response = Client().put(urlparse(slot["url"]).path, data=PNG, content_type="application/octet-stream")
    assert response.status_code == 400
    assert b"sexual images" in response.content
    assert b"hash" not in response.content.lower()
    assert b"ncmec" not in response.content.lower()
    assert Upload.objects.get(pk=slot["id"]).storage_key == ""
    alice.refresh_from_db()
    assert not alice.is_active


@override_settings(MODERATION_REQUIRED=True)
def test_a_picture_that_is_refused_is_not_saved(alice, monkeypatch):
    monkeypatch.setattr(moderation, "decide", lambda media: "sexual")
    client = Client()
    client.force_login(alice)
    client.post(
        "/_profile",
        {"display_name": "Ada", "bio": "Hi", "picture": SimpleUploadedFile("me.png", PNG, content_type="image/png")},
    )
    alice.refresh_from_db()
    assert alice.picture_key == ""
    assert alice.display_name == ""
    assert alice.is_active
    page = client.get("/_profile")
    assert b"sexual images" in page.content
    assert b"hash" not in page.content.lower()


def test_hive_ignores_the_test_hash_set_and_posts_the_bytes(monkeypatch):
    captured = {}

    def fake_post(url, body, headers):
        captured["url"] = url
        captured["body"] = body
        captured["headers"] = headers
        return {
            "status": [
                {
                    "status": {"code": 200, "message": "SUCCESS"},
                    "response": {"output": _hash_output("test")},
                }
            ]
        }

    monkeypatch.setattr(moderation, "_post", fake_post)
    assert HiveCsam("test-key").scan(sniff_media(PNG)) is None
    assert captured["url"] == moderation.HIVE_SYNC_URL
    assert b'name="media"' in captured["body"]
    assert PNG in captured["body"]
    assert b"test-key" not in captured["body"]
    assert captured["headers"]["authorization"] == "token test-key"


def test_csam_and_nudity_decisions():
    assert verdict_from_csam(_hash_output("ncmec")) == "illegal"
    assert verdict_from_csam(_hash_output("test")) is None
    assert verdict_from_csam({"file": {"reasons": ["csam"], "classifierPrediction": None}, "hashes": []}) == "illegal"
    assert verdict_from_csam({"file": {"reasons": [], "classifierPrediction": {"csam_classifier": {"pornography": 0.95, "csam": 0.01, "other": 0.04}}}, "hashes": []}) == "sexual"
    assert verdict_from_visual({"classes": [{"class": "general_nsfw", "score": 0.9}, {"class": "general_suggestive", "score": 0.99}]}) == "sexual"
    assert verdict_from_visual({"classes": [{"class": "general_nsfw", "score": 0.89}]}) is None
    assert verdict_from_vision({"responses": [{"safeSearchAnnotation": {"adult": "VERY_LIKELY", "racy": "UNLIKELY"}}]}) == "sexual"
    assert verdict_from_vision({"responses": [{"safeSearchAnnotation": {"adult": "POSSIBLE", "racy": "VERY_LIKELY"}}]}) is None


def test_vision_sends_the_image_and_keeps_the_key_out_of_the_url(monkeypatch):
    captured = {}

    def fake_post(url, body, headers):
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = body
        return {"responses": [{"safeSearchAnnotation": {"adult": "LIKELY"}}]}

    monkeypatch.setattr(moderation, "_post", fake_post)
    assert Vision("vision-key").scan(sniff_media(PNG)) == "sexual"
    assert captured["url"] == moderation.VISION_URL
    assert "vision-key" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == "vision-key"
    assert b"SAFE_SEARCH_DETECTION" in captured["body"]
    assert b"vision-key" not in captured["body"]


@override_settings(MODERATION_REQUIRED=True, VISION_API_KEY="vision-key")
def test_a_nudity_scanner_alone_does_not_open_publishing(monkeypatch):
    monkeypatch.setattr(
        moderation,
        "_post",
        lambda url, body, headers: {"responses": [{"safeSearchAnnotation": {"adult": "VERY_UNLIKELY"}}]},
    )
    assert moderation.decide(sniff_media(PNG)) == "unchecked"


@override_settings(MODERATION_REQUIRED=True, HIVE_CSAM_API_KEY="csam-key")
def test_a_clean_hash_scan_allows_the_image(monkeypatch):
    monkeypatch.setattr(
        moderation,
        "_post",
        lambda url, body, headers: {
            "status": [
                {
                    "status": {"code": 200, "message": "SUCCESS"},
                    "response": {
                        "output": {
                            "file": {
                                "reasons": [],
                                "classifierPrediction": {"csam_classifier": {"csam": 0.0, "pornography": 0.01, "other": 0.99}},
                            },
                            "hashes": [],
                        }
                    },
                }
            ]
        },
    )
    assert moderation.decide(sniff_media(PNG)) is None


@override_settings(MODERATION_REQUIRED=True, HIVE_CSAM_API_KEY="csam-key")
def test_a_scanner_outage_refuses_the_image_and_leaves_the_account_active(alice, monkeypatch):
    def boom(url, body, headers):
        raise moderation.ScanFailed("network")

    monkeypatch.setattr(moderation, "_post", boom)
    with pytest.raises(ModerationBlock, match="right now") as caught:
        services.publish(alice, "hello", _png_page(), "public")
    assert not caught.value.suspend
    alice.refresh_from_db()
    assert alice.is_active
    assert not Project.objects.exists()
    assert not ModerationEvent.objects.exists()


def test_a_refused_upload_is_deleted(alice, monkeypatch):
    slot = services.create_upload(alice)
    stored = Client().put(urlparse(slot["url"]).path, data=PNG, content_type="application/octet-stream")
    assert stored.status_code == 200
    upload = Upload.objects.get(pk=slot["id"])
    key = upload.storage_key
    assert key
    monkeypatch.setattr(moderation, "decide", lambda media: "sexual")
    with override_settings(MODERATION_REQUIRED=True):
        _publish_blocked(alice, [{"path": "index.html", "upload_id": slot["id"]}])
    upload.refresh_from_db()
    assert upload.storage_key == ""
    with pytest.raises(FileNotFoundError):
        services.get_store().get(key)
    alice.refresh_from_db()
    assert alice.is_active


@override_settings(MODERATION_REQUIRED=True)
def test_too_many_inlined_images_are_refused(alice, monkeypatch):
    monkeypatch.setattr(moderation, "MAX_EMBEDDED", 0)
    html = '<h1>Hi</h1><img src="data:image/png;base64,' + base64.b64encode(PNG).decode() + '">'
    with pytest.raises(ModerationBlock, match="can't be published yet"):
        services.publish(alice, "hello", [{"path": "index.html", "text": html}], "public")
    assert not Project.objects.exists()


def test_reports_stay_on_vpages_and_the_honeypot_is_dropped(db):
    client = Client()
    bad = client.post("/_report", {"url": "https://evil.test/x", "note": "no"})
    assert bad.status_code == 400
    assert PageReport.objects.count() == 0
    ok = client.post("/_report", {"url": "http://alice.testserver/hello/", "note": "please look"})
    assert ok.status_code == 200
    assert b"Thanks" in ok.content
    assert PageReport.objects.get().url == "http://alice.testserver/hello/"
    assert PageReport.objects.get().note == "please look"
    client.post("/_report", {"url": "http://alice.testserver/hello/", "note": "spam", "company": "acme"})
    assert PageReport.objects.count() == 1
    assert client.get("/_report?url=https://evil.test/").status_code == 200
    assert b"evil.test" not in client.get("/_report?url=https://evil.test/").content
    prefilled = client.get("/_report?url=http://alice.testserver/hello/")
    assert 'value="http://alice.testserver/hello/"' in prefilled.content.decode()
    # Three attempts already happened above. Eight in an hour is the cap.
    for _ in range(5):
        assert client.post("/_report", {"url": "http://alice.testserver/hello/"}).status_code == 200
    limited = client.post("/_report", {"url": "http://alice.testserver/hello/"})
    assert limited.status_code == 400
    assert PageReport.objects.count() == 6


def _hash_output(hash_set: str) -> dict:
    return {
        "file": {"fileType": "image", "reasons": ["matched"], "classifierPrediction": None},
        "hashes": [
            {
                "hashType": "saferhashv0",
                "reasons": ["matched"],
                "sources": [{"hashSet": hash_set, "matches": []}],
            }
        ],
    }
