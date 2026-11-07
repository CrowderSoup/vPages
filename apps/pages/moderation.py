"""Refuse images before they are stored.

A hash match or a CSAM classifier suspends the account. Other sexual
images are refused and the account stays. The publisher hears the same
sentence either way. This module does not file a report with NCMEC; the
scanner's own account does that when the provider is set up for it.

The block has to be recorded by the caller after the publish transaction
has ended. Recording it inside that transaction rolls the suspension back
with the refused publish.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction

from apps.pages.models import ModerationEvent, Upload
from apps.pages.storage import get_store

logger = logging.getLogger(__name__)

REFUSAL = "This file can't be published. vPages doesn't host sexual images."
PICTURE_REFUSAL = "This picture can't be saved. vPages doesn't host sexual images."
UNCHECKED = "This file can't be published yet."
UNAVAILABLE = "Images can't be published right now."

# Hive's own starting point for a positive visual class.
THRESHOLD = 0.9
HIVE_SYNC_URL = "https://api.thehive.ai/api/v2/task/sync"
VISION_URL = "https://vision.googleapis.com/v1/images:annotate"
MAX_EMBEDDED = 40
SCAN_TIMEOUT = 20

_CSAM_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp", "video/mp4"}
_VISUAL_MIME = _CSAM_MIME | {"video/webm"}
_VISION_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_ADULT_BLOCK = {"LIKELY", "VERY_LIKELY"}
_MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "video/mp4": "mp4",
    "video/webm": "webm",
}
_B64_CHARS = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
_SPACE = {9, 10, 13, 32}


class ScanFailed(Exception):
    """The scanner did not return a decision. Nothing is stored."""


class ModerationBlock(Exception):
    """A file must not be stored. The caller records this after its transaction ends."""

    def __init__(self, *, user_id: int, path: str, sha256: str, kind: str, suspend: bool, drop_keys: list[str], public_message: str):
        super().__init__(public_message)
        self.user_id = user_id
        self.path = path
        self.sha256 = sha256
        self.kind = kind
        self.suspend = suspend
        self.drop_keys = drop_keys
        self.public_message = public_message


@dataclass(frozen=True)
class Media:
    data: bytes
    kind: str
    mime: str


class TooManyImages(Exception):
    pass


def sniff_media(data: bytes) -> Media | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return Media(data, "image", "image/png")
    if data.startswith(b"\xff\xd8\xff"):
        return Media(data, "image", "image/jpeg")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return Media(data, "image", "image/gif")
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return Media(data, "image", "image/webp")
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return Media(data, "video", "video/webm")
    if data.startswith(b"\x00\x00\x01\x00"):
        return Media(data, "image", "image/x-icon")
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"avif", b"avis"}:
            return Media(data, "image", "image/avif")
        if brand in {b"heic", b"heix", b"heif", b"mif1", b"msf1"}:
            return Media(data, "image", "image/heic")
        if brand in {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"dash", b"M4V ", b"mp4v"}:
            return Media(data, "video", "video/mp4")
        return Media(data, "video", "application/octet-stream")
    return None


def iter_media(data: bytes) -> list[Media]:
    """The file itself when it is an image or video, plus raster images inlined in text."""
    sniffed = sniff_media(data)
    if sniffed is not None:
        return [sniffed]
    if b"data:image/" not in data.lower():
        return []
    return _embedded_images(data, 0)


def _embedded_images(raw: bytes, depth: int) -> list[Media]:
    if depth > 2:
        return []
    haystack = raw.lower()
    found: list[Media] = []
    cursor = 0
    marker = b"data:image/"
    while True:
        at = haystack.find(marker, cursor)
        if at < 0:
            break
        header_end = haystack.find(b";base64,", at, at + 80)
        if header_end < 0:
            cursor = at + len(marker)
            continue
        mime = haystack[at + len(b"data:") : header_end]
        blob_at = header_end + len(b";base64,")
        encoded, cursor = _read_base64(raw, blob_at)
        if len(encoded) < 16:
            continue
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        if mime == b"image/svg+xml":
            found.extend(_embedded_images(decoded, depth + 1))
        else:
            media = sniff_media(decoded)
            if media is not None:
                found.append(media)
        if len(found) > MAX_EMBEDDED:
            raise TooManyImages()
    return found


def _read_base64(raw: bytes, start: int) -> tuple[bytes, int]:
    chars = bytearray()
    limit = start + settings.MAX_FILE_BYTES * 2
    index = start
    while index < len(raw) and index < limit:
        char = raw[index]
        if char in _B64_CHARS:
            chars.append(char)
        elif char not in _SPACE:
            break
        index += 1
    return bytes(chars), index


def review_bytes(user, path: str, data: bytes, *, drop_key: str = "", refusal: str = REFUSAL) -> None:
    """Raise ModerationBlock when this file must not be stored. No network when scanning is off."""
    if not settings.MODERATION_REQUIRED and not providers():
        return
    try:
        medias = iter_media(data)
    except TooManyImages:
        medias = []
        _raise_block(user, path, data, "unchecked", False, drop_key, UNCHECKED, refusal)
    if not medias:
        return
    seen: set[str] = set()
    for media in medias:
        digest = hashlib.sha256(media.data).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        verdict = decide(media)
        if verdict is None:
            continue
        _raise_block(user, path, media.data, verdict, verdict == "illegal", drop_key, _message_for(verdict, refusal), refusal)


def _message_for(verdict: str, refusal: str) -> str:
    if verdict in {"unchecked"}:
        return UNCHECKED
    if verdict == "unavailable":
        return UNAVAILABLE
    return refusal


def _raise_block(user, path: str, data: bytes, kind: str, suspend: bool, drop_key: str, message: str, refusal: str) -> None:
    text = message
    if path == "picture":
        text = {UNCHECKED: "This picture can't be saved yet.", UNAVAILABLE: "This picture can't be saved right now."}.get(message, message)
    elif path != "upload" and message in {refusal, UNCHECKED, UNAVAILABLE}:
        text = f"{path}: {message}"
    raise ModerationBlock(
        user_id=user.pk,
        path=path[:240],
        sha256=hashlib.sha256(data).hexdigest() if data else "",
        kind=kind,
        suspend=suspend,
        drop_keys=[drop_key] if drop_key else [],
        public_message=text,
    )


def decide(media: Media) -> str | None:
    """'illegal', 'sexual', 'unchecked', 'unavailable', or None when the file may be stored."""
    usable = [provider for provider in providers() if provider.accepts(media)]
    if not usable:
        if settings.MODERATION_REQUIRED or providers():
            return "unchecked"
        return None
    try:
        for provider in usable:
            verdict = provider.scan(media)
            if verdict in {"illegal", "sexual"}:
                return verdict
    except ScanFailed:
        logger.warning("image scan failed")
        return "unavailable"
    if settings.MODERATION_REQUIRED and not any(provider.covers_illegal for provider in usable):
        return "unchecked"
    return None


def providers() -> list:
    found = []
    if settings.HIVE_CSAM_API_KEY:
        found.append(HiveCsam(settings.HIVE_CSAM_API_KEY))
    if settings.HIVE_VISUAL_API_KEY:
        found.append(HiveVisual(settings.HIVE_VISUAL_API_KEY))
    if settings.VISION_API_KEY:
        found.append(Vision(settings.VISION_API_KEY))
    return found


class HiveCsam:
    """Thorn hash match and CSAM classifier via Hive's combined model. Bytes go in the request."""

    covers_illegal = True

    def __init__(self, key: str):
        self.key = key

    def accepts(self, media: Media) -> bool:
        return media.mime in _CSAM_MIME

    def scan(self, media: Media) -> str | None:
        verdicts = [verdict_from_csam(item) for item in _outputs(_hive_post(self.key, media))]
        if "illegal" in verdicts:
            return "illegal"
        if "sexual" in verdicts:
            return "sexual"
        return None


class HiveVisual:
    """Nudity scores from Hive's visual model. general_nsfw at or above 0.9 is refused."""

    covers_illegal = False

    def __init__(self, key: str):
        self.key = key

    def accepts(self, media: Media) -> bool:
        return media.mime in _VISUAL_MIME

    def scan(self, media: Media) -> str | None:
        verdicts = [verdict_from_visual(item) for item in _outputs(_hive_post(self.key, media))]
        if "sexual" in verdicts:
            return "sexual"
        return None


class Vision:
    """Google SafeSearch. adult LIKELY or VERY_LIKELY is refused. racy alone is not."""

    covers_illegal = False

    def __init__(self, key: str):
        self.key = key

    def accepts(self, media: Media) -> bool:
        return media.mime in _VISION_MIME

    def scan(self, media: Media) -> str | None:
        body = json.dumps(
            {
                "requests": [
                    {
                        "image": {"content": base64.b64encode(media.data).decode("ascii")},
                        "features": [{"type": "SAFE_SEARCH_DETECTION"}],
                    }
                ]
            }
        ).encode()
        payload = _post(
            VISION_URL,
            body,
            {"content-type": "application/json", "x-goog-api-key": self.key},
        )
        return verdict_from_vision(payload)


def _hive_post(key: str, media: Media) -> dict:
    body, content_type = _multipart(media)
    return _post(
        HIVE_SYNC_URL,
        body,
        {"authorization": f"token {key}", "accept": "application/json", "content-type": content_type},
    )


def verdict_from_csam(output) -> str | None:
    """Ignore Thorn's test hash set. A real match or a csam score suspends. pornography refuses."""
    if isinstance(output, list):
        verdicts = [verdict_from_csam(item) for item in output]
        if "illegal" in verdicts:
            return "illegal"
        if "sexual" in verdicts:
            return "sexual"
        return None
    if not isinstance(output, dict):
        raise ScanFailed("shape")
    if _non_test_match(output):
        return "illegal"
    file_info = output.get("file") or {}
    reasons = _words(file_info.get("reasons"))
    if "csam" in reasons:
        return "illegal"
    prediction = ((file_info.get("classifierPrediction") or {}).get("csam_classifier") or {})
    if _score(prediction.get("csam")) >= THRESHOLD:
        return "illegal"
    if _score(prediction.get("pornography")) >= THRESHOLD:
        return "sexual"
    return None


def _non_test_match(output: dict) -> bool:
    file_info = output.get("file") or {}
    file_matched = "matched" in _words(file_info.get("reasons"))
    hashes = output.get("hashes") or []
    if file_matched and not hashes:
        return True
    real = False
    for item in hashes:
        if not isinstance(item, dict):
            continue
        if not file_matched and "matched" not in _words(item.get("reasons")):
            continue
        sources = item.get("sources") or []
        if not sources:
            return True
        for source in sources:
            if not isinstance(source, dict):
                continue
            if str(source.get("hashSet") or "").lower() != "test":
                real = True
    return real


def verdict_from_visual(output) -> str | None:
    frames = output if isinstance(output, list) else [output]
    best = 0.0
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        for item in frame.get("classes") or []:
            if isinstance(item, dict) and item.get("class") == "general_nsfw":
                best = max(best, _score(item.get("score")))
    if best >= THRESHOLD:
        return "sexual"
    return None


def verdict_from_vision(payload: dict) -> str | None:
    responses = payload.get("responses")
    if not isinstance(responses, list) or not responses:
        raise ScanFailed("shape")
    first = responses[0]
    if not isinstance(first, dict) or first.get("error"):
        raise ScanFailed("shape")
    adult = str((first.get("safeSearchAnnotation") or {}).get("adult") or "").upper()
    if adult in _ADULT_BLOCK:
        return "sexual"
    return None


def _outputs(payload: dict) -> list:
    rows = payload.get("status")
    if not isinstance(rows, list) or not rows:
        raise ScanFailed("missing status")
    outputs = []
    for row in rows:
        if not isinstance(row, dict):
            raise ScanFailed("shape")
        state = row.get("status") or {}
        code = str(state.get("code", ""))
        message = str(state.get("message", "")).upper()
        if code not in {"0", "200"} and message != "SUCCESS":
            raise ScanFailed("not success")
        output = (row.get("response") or {}).get("output")
        if output is None:
            raise ScanFailed("missing output")
        outputs.append(output)
    return outputs


def _words(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).lower() for item in value]


def _score(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _multipart(media: Media) -> tuple[bytes, str]:
    boundary = "vpages" + secrets.token_hex(16)
    ext = _MIME_EXT.get(media.mime, "bin")
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="media"; filename="file.{ext}"\r\n'
        f"Content-Type: {media.mime}\r\n\r\n"
    ).encode()
    body = head + media.data + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ScanFailed("redirect")


_OPENER = urllib.request.build_opener(_NoRedirect)


def _post(url: str, body: bytes, headers: dict) -> dict:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=SCAN_TIMEOUT) as response:
            raw = response.read(2_000_000)
    except ScanFailed:
        raise
    except urllib.error.HTTPError as exc:
        raise ScanFailed(str(exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ScanFailed("network") from None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise ScanFailed("json") from None
    if not isinstance(payload, dict):
        raise ScanFailed("shape")
    return payload


def apply_block(block: ModerationBlock) -> None:
    """Persist the refusal. Call this only after the publish transaction has exited."""
    action = ""
    user = None
    if block.kind in {"sexual", "illegal"}:
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().filter(pk=block.user_id).first()
            if user is not None:
                action = "refused"
                if block.suspend:
                    action = "suspended"
                    if user.is_active:
                        user.is_active = False
                        user.save(update_fields=["is_active"])
                ModerationEvent.objects.create(
                    user=user,
                    sha256=block.sha256,
                    path=block.path,
                    kind=block.kind,
                    action=action,
                )
        _delete_keys(block.drop_keys)
    if action == "suspended" and user is not None:
        _notify_operator(user, block)


def _delete_keys(keys: list[str]) -> None:
    keys = [key for key in keys if key]
    if not keys:
        return
    Upload.objects.filter(storage_key__in=keys).update(storage_key="", size=None, sha256="")
    store = get_store()
    for key in keys:
        try:
            store.delete(key)
        except Exception:
            logger.warning("could not delete a refused upload")


def _notify_operator(user, block: ModerationBlock) -> None:
    recipients = operator_emails()
    if not recipients:
        return
    try:
        send_mail(
            subject="vPages suspended a publisher",
            message=(
                f"{user.handle} was suspended. A file was refused before it was stored.\n"
                f"Path: {block.path}\n"
                f"SHA-256: {block.sha256}\n"
                "The file is not included. Check the image scanner's account for the report it sends on a match.\n"
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
        )
    except Exception:
        logger.warning("could not email the suspension")


def operator_emails() -> list[str]:
    configured = (settings.MODERATION_EMAIL or "").strip()
    if configured:
        return [configured]
    return list(
        get_user_model()
        .objects.filter(handle__in=settings.ADMIN_HANDLES)
        .exclude(email="")
        .values_list("email", flat=True)
    )
