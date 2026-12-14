from datetime import timedelta

import pytest

from apps.pages.models import Project
from apps.stats import counting
from apps.stats.models import DIRECT, DayPage, DayReferrer, DayTotal, Hit
from apps.users.models import User

from .conftest import McpError


@pytest.fixture
def alice(transactional_db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def avery(transactional_db):
    return User.objects.create_user("avery", email="avery@example.com", handle="avery")


def _hit(project, day, path="/", visitor="a", referrer=DIRECT):
    Hit.objects.create(owner_id=project.owner_id, project=project, day=day, path=path, visitor=visitor, referrer=referrer)


def _seed(client):
    client.call("publish", project="plan", files=[{"path": "index.html", "text": "x"}], visibility="public", title="The plan")
    client.call("publish", project="quiet", files=[{"path": "index.html", "text": "x"}], visibility="private")
    plan = Project.objects.get(slug="plan")
    today = counting.today()
    # Folded days: 3 days ago and 40 days ago (the period before a 30-day range).
    for day, views, visits in ((today - timedelta(days=3), 5, 3), (today - timedelta(days=40), 2, 2)):
        DayTotal.objects.create(owner_id=plan.owner_id, project=plan, day=day, views=views, visits=visits)
        DayTotal.objects.create(owner_id=plan.owner_id, project=None, day=day, views=views, visits=visits)
        DayPage.objects.create(project=plan, day=day, path="/", views=views, visits=visits)
        DayReferrer.objects.create(owner_id=plan.owner_id, project=plan, day=day, host="news.ycombinator.com", views=views, visits=visits)
    # Today, still live.
    _hit(plan, today, "/gear.html", "a", "news.ycombinator.com")
    _hit(plan, today, "/gear.html", "a", None)
    _hit(plan, today, "/", "b", DIRECT)
    return plan


def test_stats_for_one_project(alice, connect):
    client = connect(alice)
    _seed(client)
    found = client.call("stats", project="plan")
    assert found["project"]["slug"] == "plan"
    assert found["project"]["title"] == "The plan"
    assert found["range"]["days"] == 30
    assert found["range"]["timezone"] == "UTC"
    assert found["range"]["today_partial"] is True
    assert found["totals"] == {"views": 8, "visits": 5}
    assert found["previous"] == {"views": 2, "visits": 2}
    assert found["change"] == 3.0
    assert found["busiest_day"]["views"] == 5
    assert len(found["daily"]) == 30
    assert found["daily"][-1] == {"date": counting.today().isoformat(), "views": 3, "visits": 2}
    assert found["top_pages"][0] == {"path": "/", "views": 6, "visits": 4}
    assert found["top_pages"][1] == {"path": "/gear.html", "views": 2, "visits": 1}
    assert found["top_referrers"][0] == {"host": "news.ycombinator.com", "visits": 4, "views": 6}
    assert found["top_referrers"][1] == {"host": None, "visits": 1, "views": 1}


def test_stats_for_every_project(alice, connect):
    client = connect(alice)
    _seed(client)
    found = client.call("stats", range="7d", daily=False)
    assert "daily" not in found
    assert found["range"]["days"] == 7
    assert found["totals"] == {"views": 8, "visits": 5}
    assert [p["slug"] for p in found["projects"]] == ["plan", "quiet"]
    assert found["projects"][0]["views"] == 8
    assert found["projects"][1] == {
        "id": found["projects"][1]["id"],
        "slug": "quiet",
        "title": "",
        "visibility": "private",
        "views": 0,
        "visits": 0,
        "change": None,
    }


def test_a_former_slug_and_the_id_both_work(alice, connect):
    client = connect(alice)
    plan = _seed(client)
    client.call("set_project", project="plan", slug="notes")
    assert client.call("stats", project="plan")["project"]["slug"] == "notes"
    assert client.call("stats", project=str(plan.id))["totals"]["views"] == 8


def test_from_and_to(alice, connect):
    client = connect(alice)
    _seed(client)
    today = counting.today()
    found = client.call("stats", project="plan", from_date=(today - timedelta(days=3)).isoformat(), to_date=(today - timedelta(days=1)).isoformat())
    assert found["range"]["days"] == 3
    assert found["range"]["today_partial"] is False
    assert found["totals"] == {"views": 5, "visits": 3}
    with pytest.raises(McpError, match="400 days"):
        client.call("stats", from_date=(today - timedelta(days=401)).isoformat())
    with pytest.raises(McpError, match="range is one of"):
        client.call("stats", range="12mo")


def test_only_your_own_projects_have_stats(alice, avery, connect):
    owner = connect(alice)
    _seed(owner)
    owner.call("set_visibility", project="quiet", visibility="private", allowlist=["avery@example.com"])
    other = connect(avery)
    with pytest.raises(McpError, match="No project"):
        other.call("stats", project="quiet")
    with pytest.raises(McpError, match="No project"):
        other.call("stats", project="plan")
    assert other.call("stats")["projects"] == []


def test_reading_stats_folds_finished_days(alice, connect):
    client = connect(alice)
    plan = _seed(client)
    _hit(plan, counting.today() - timedelta(days=1), "/", "z")
    found = client.call("stats", project="plan")
    assert found["totals"]["views"] == 9
    assert not Hit.objects.filter(day__lt=counting.today()).exists()
    assert DayTotal.objects.get(project=plan, day=counting.today() - timedelta(days=1)).views == 1
