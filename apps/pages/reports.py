"""A public report link. The form lives on the parent host, not on the published page."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.html import escape

from apps.pages.moderation import operator_emails
from apps.pages.models import PageReport, ReportAttempt

logger = logging.getLogger(__name__)

NOTE_MAX = 1000
IP_LIMIT = 8
IP_WINDOW = timedelta(hours=1)
_BODY = re.compile(br"</body\s*>", re.IGNORECASE)


def report_form_url(page_url: str) -> str:
    return f"{settings.PUBLIC_URL}/_report?{urlencode({'url': page_url})}"


def with_report_link(body: bytes, page_url: str) -> bytes:
    href = escape(report_form_url(page_url))
    snippet = f'\n<p><a href="{href}">Report this page</a></p>\n'.encode()
    matches = list(_BODY.finditer(body))
    if not matches:
        return body + snippet
    at = matches[-1].start()
    return body[:at] + snippet + body[at:]


def clean_report_url(raw: str) -> str:
    text = (raw or "").strip()
    if not text or len(text) > 500:
        raise ValidationError("Enter a vPages address.")
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower().rstrip(".")
    parent = (settings.PARENT_HOST or "").lower()
    one_label = host.endswith("." + parent) and host.count(".") == parent.count(".") + 1
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or not (host == parent or one_label):
        raise ValidationError("Enter a vPages address.")
    if "\\" in parsed.path or "\x00" in parsed.path:
        raise ValidationError("Enter a vPages address.")
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme}://{host}{path}{query}"


def submit_report(ip: str, url: str, note: str, honeypot: str) -> None:
    if _limited(ip):
        raise ValidationError("Too many reports from here. Try again later.")
    if honeypot:
        return
    cleaned = clean_report_url(url)
    text = (note or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\x00" in text:
        raise ValidationError("The note can't include a null character.")
    if len(text) > NOTE_MAX:
        raise ValidationError(f"Keep the note under {NOTE_MAX} characters.")
    PageReport.objects.create(url=cleaned, note=text)
    _notify(cleaned, text)


def _limited(ip: str) -> bool:
    now = timezone.now()
    ReportAttempt.objects.filter(created_at__lt=now - IP_WINDOW).delete()
    if ReportAttempt.objects.filter(ip=ip, created_at__gte=now - IP_WINDOW).count() >= IP_LIMIT:
        return True
    ReportAttempt.objects.create(ip=ip)
    return False


def _notify(url: str, note: str) -> None:
    recipients = operator_emails()
    if not recipients:
        return
    try:
        send_mail(
            subject="vPages page report",
            message=f"URL: {url}\n\n{note}\n",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
        )
    except Exception:
        logger.warning("could not email a page report")
