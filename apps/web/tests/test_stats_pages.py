import re
from datetime import timedelta

import pytest
from django.test import Client

from apps.pages import services
from apps.pages.models import Project
from apps.stats import counting
from apps.stats.models import DIRECT, DayPage, DayReferrer, DayTotal, Hit
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def sam(db):
    return User.objects.create_user("sam", email="sam@example.com", handle="sam")


def _seed(alice, slug="hello", visibility="public"):
    services.publish(alice, slug, [{"path": "index.html", "text": "hi"}], visibility, title="Trail notes")
    project = Project.objects.get(owner=alice, slug=slug)
    today = counting.today()
    day = today - timedelta(days=2)
    DayTotal.objects.create(owner=alice, project=project, day=day, views=40, visits=20)
    DayTotal.objects.create(owner=alice, project=None, day=day, views=40, visits=20)
    DayPage.objects.create(project=project, day=day, path="/hardrock.html", views=40, visits=20)
    DayReferrer.objects.create(owner=alice, project=project, day=day, host="news.ycombinator.com", views=30, visits=15)
    Hit.objects.create(owner=alice, project=project, day=today, path="/", visitor="a", referrer=DIRECT)
    return project


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _no_inline_styles(body: str):
    # The dashboard CSP has no 'unsafe-inline' for styles.
    assert not re.search(r"\sstyle=", body), "a style attribute would be blocked by the CSP"


def test_dashboard_cards_show_the_last_30_days(alice):
    _seed(alice)
    services.publish(alice, "fresh", [{"path": "index.html", "text": "hi"}], "public")
    body = _client(alice).get("/").content.decode()
    assert 'href="/projects/hello/stats/"' in body
    assert "<b>41</b>" in body and "<b>21</b>" in body
    assert 'class="spark"' in body
    assert "No visits in the last 30 days" in body  # fresh
    _no_inline_styles(body)


def test_project_stats_page(alice):
    _seed(alice)
    response = _client(alice).get("/projects/hello/stats/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Trail notes" in body
    assert "alice.testserver/hello/" in body
    assert '<a href="?range=30d" aria-current="true">30 days</a>' in body
    assert '<div class="big">41</div>' in body
    assert "/hardrock.html" in body
    assert "news.ycombinator.com" in body
    assert "Direct or unknown" in body
    assert 'data-days="' in body
    assert "Private project" not in body
    _no_inline_styles(body)


def test_ranges_and_a_bad_range(alice):
    _seed(alice)
    client = _client(alice)
    week = client.get("/projects/hello/stats/?range=7d").content.decode()
    assert '<a href="?range=7d" aria-current="true">7 days</a>' in week
    assert week.count(";") == 6  # seven days in data-days
    bad = client.get("/projects/hello/stats/?range=12mo")
    assert bad.status_code == 200
    assert '<a href="?range=30d" aria-current="true">' in bad.content.decode()


def test_a_private_project_says_why_its_numbers_are_small(alice):
    _seed(alice, visibility="private")
    services.set_visibility(alice, "hello", "private", ["mom@example.com", "sis@example.com"])
    body = _client(alice).get("/projects/hello/stats/").content.decode()
    assert "Private project" in body
    assert "the 2 people it's shared with" in body


def test_a_project_with_no_visits_has_an_empty_chart(alice):
    services.publish(alice, "fresh", [{"path": "index.html", "text": "hi"}], "public")
    body = _client(alice).get("/projects/fresh/stats/").content.decode()
    assert "No visits yet" in body
    assert "data-days" not in body


def test_a_former_slug_redirects_keeping_the_range(alice):
    _seed(alice)
    services.set_project(alice, "hello", slug="notes")
    response = _client(alice).get("/projects/hello/stats/?range=7d")
    assert response.status_code == 302
    assert response["Location"] == "/projects/notes/stats/?range=7d"


def test_only_the_owner_sees_stats(alice, sam):
    _seed(alice, visibility="private")
    services.set_visibility(alice, "hello", "private", ["sam@example.com"])
    assert _client(sam).get("/projects/hello/stats/").status_code == 404
    assert Client().get("/projects/hello/stats/").status_code == 302  # to log in
    user_host = _client(alice).get("/projects/hello/stats/", HTTP_HOST="alice.testserver")
    assert user_host.status_code == 404
