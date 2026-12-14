from datetime import date, timedelta

import pytest
from django.test import Client

from apps.pages import services
from apps.pages.access import VIEWER_COOKIE, viewer_cookie_value
from apps.pages.models import ProjectFile
from apps.stats import counting
from apps.stats.bots import BOT_PATTERNS, is_bot, is_prefetch
from apps.stats.models import DIRECT, DayPage, DayReferrer, DayTotal, Hit, StatsSalt
from apps.stats.rollup import RETENTION_DAYS, rollup
from apps.users.models import User

HOST = "alice.testserver"
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0"
SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.1 Mobile/15E148 Safari/604.1"


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch):
    monkeypatch.setattr(counting, "_salt_cache", {})
    monkeypatch.setattr(counting, "_rollup_checked", None)


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery", email="avery@example.com", handle="avery")


def _publish(owner, slug="hello", visibility="public"):
    files = [
        {"path": "index.html", "text": "<h1>Hi</h1>"},
        {"path": "gear.html", "text": "<p>gear</p>"},
        {"path": "app.css", "text": "body{}"},
        {"path": "docs/index.html", "text": "<p>docs</p>"},
    ]
    return services.publish(owner, slug, files, visibility)


def _get(client, path, ua=FIREFOX, host=HOST, ip="203.0.113.7", **extra):
    if ua is not None:
        extra["HTTP_USER_AGENT"] = ua
    return client.get(path, HTTP_HOST=host, REMOTE_ADDR=ip, **extra)


def _viewer(client, user, slug="hello"):
    client.cookies[VIEWER_COOKIE] = viewer_cookie_value(user, user.handle, slug)


# --- what counts ---------------------------------------------------------------


def test_an_html_page_counts_as_a_view(alice):
    _publish(alice)
    assert _get(Client(), "/hello/").status_code == 200
    hit = Hit.objects.get()
    assert (hit.owner_id, hit.path, hit.referrer, hit.day) == (alice.pk, "/", DIRECT, counting.today())
    assert len(hit.visitor) == 16


def test_paths_are_named_as_the_url_names_them(alice):
    _publish(alice)
    client = Client()
    _get(client, "/hello/gear.html")
    _get(client, "/hello/docs/")
    assert sorted(Hit.objects.values_list("path", flat=True)) == ["/docs/", "/gear.html"]


def test_a_304_counts(alice):
    _publish(alice)
    etag = f'"{ProjectFile.objects.get(path="index.html").sha256}"'
    assert _get(Client(), "/hello/", HTTP_IF_NONE_MATCH=etag).status_code == 304
    assert Hit.objects.count() == 1


def test_assets_head_redirects_and_404s_do_not_count(alice):
    _publish(alice)
    client = Client()
    assert _get(client, "/hello/app.css").status_code == 200
    assert client.head("/hello/", HTTP_HOST=HOST, HTTP_USER_AGENT=FIREFOX).status_code == 200
    assert _get(client, "/hello").status_code == 302
    assert _get(client, "/hello/docs").status_code == 302
    assert _get(client, "/hello/missing.html").status_code == 404
    assert Hit.objects.count() == 0


@pytest.mark.parametrize("header", ["HTTP_SEC_PURPOSE", "HTTP_PURPOSE"])
def test_prefetches_do_not_count(alice, header):
    _publish(alice)
    _get(Client(), "/hello/", **{header: "prefetch"})
    assert Hit.objects.count() == 0


@pytest.mark.parametrize(
    "ua",
    [
        None,
        "",
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
        "facebookexternalhit/1.1",
        "curl/8.11.0",
        "python-requests/2.32",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0 Safari/537.36",
    ],
)
def test_bots_do_not_count(alice, ua):
    _publish(alice)
    _get(Client(), "/hello/", ua=ua)
    assert Hit.objects.count() == 0


@pytest.mark.parametrize("pattern", BOT_PATTERNS)
def test_every_bot_pattern_matches_any_case(pattern):
    assert is_bot(f"Something {pattern.upper()} 1.0")


@pytest.mark.parametrize("ua", [FIREFOX, SAFARI])
def test_browsers_are_not_bots(ua):
    assert not is_bot(ua)


def test_prerender_is_a_prefetch():
    assert is_prefetch({"Sec-Purpose": "prefetch;prerender"})
    assert not is_prefetch({})


def test_a_private_page_counts_only_after_access(alice, avery):
    _publish(alice, visibility="private")
    client = Client()
    assert _get(client, "/hello/").status_code == 302  # to sign in
    _viewer(client, avery)  # not on the allowlist
    client.cookies[VIEWER_COOKIE] = viewer_cookie_value(avery, "alice", "hello")
    assert _get(client, "/hello/").status_code == 404
    assert Hit.objects.count() == 0
    owner = Client()
    _viewer(owner, alice)
    assert _get(owner, "/hello/").status_code == 200
    assert Hit.objects.count() == 1


# --- visits --------------------------------------------------------------------


def test_one_browser_on_one_day_is_one_visitor(alice):
    _publish(alice)
    client = Client()
    _get(client, "/hello/")
    _get(client, "/hello/gear.html")
    _get(client, "/hello/", ip="198.51.100.4")
    _get(client, "/hello/", ua=SAFARI)
    visitors = list(Hit.objects.order_by("id").values_list("visitor", flat=True))
    assert visitors[0] == visitors[1]
    assert len(set(visitors)) == 3


def test_the_same_browser_hashes_differently_on_another_day_and_another_site(alice):
    day = date(2026, 12, 14)
    same = counting.visitor_hash(day, "alice", "203.0.113.7", FIREFOX)
    assert counting.visitor_hash(day, "alice", "203.0.113.7", FIREFOX) == same
    assert counting.visitor_hash(day + timedelta(days=1), "alice", "203.0.113.7", FIREFOX) != same
    assert counting.visitor_hash(day, "avery", "203.0.113.7", FIREFOX) != same


def test_one_salt_per_day_shared_by_every_process(alice):
    day = date(2026, 12, 14)
    first = counting.salt_for(day)
    counting._salt_cache.clear()  # another worker
    assert counting.salt_for(day) == first
    assert StatsSalt.objects.count() == 1


def test_no_ip_or_user_agent_is_stored_anywhere():
    for model in (Hit, DayTotal, DayPage, DayReferrer, StatsSalt):
        names = {f.name for f in model._meta.get_fields()}
        assert not names & {"ip", "ip_address", "user_agent", "ua", "remote_addr"}, model


# --- referrers -----------------------------------------------------------------


def test_referrers_are_hosts_without_www(alice):
    _publish(alice)
    client = Client()
    _get(client, "/hello/", HTTP_REFERER="https://www.News.YCombinator.com/item?id=1")
    _get(client, "/hello/", HTTP_REFERER="https://alice.testserver/other/")  # same site
    _get(client, "/hello/", HTTP_REFERER="http://testserver/_auth/accept")  # the sign-in hop
    _get(client, "/hello/", HTTP_REFERER="not a url")
    assert list(Hit.objects.order_by("id").values_list("referrer", flat=True)) == [
        "news.ycombinator.com",
        None,
        DIRECT,
        DIRECT,
    ]


# --- never at the page's expense ------------------------------------------------


def test_a_failing_stats_write_still_serves_the_page(alice, monkeypatch):
    _publish(alice)

    def boom(*args, **kwargs):
        raise RuntimeError("database on fire")

    monkeypatch.setattr(Hit.objects, "create", boom)
    response = _get(Client(), "/hello/")
    assert response.status_code == 200
    assert b"<h1>Hi</h1>" in response.getvalue()
    assert Hit.objects.count() == 0


def test_a_counted_view_costs_one_more_write(alice, django_assert_max_num_queries):
    _publish(alice)
    client = Client()
    _get(client, "/hello/")  # salt made, rollup checked
    # The project and its files, then the hit (inside a savepoint).
    with django_assert_max_num_queries(5):
        assert _get(client, "/hello/").status_code == 200


# --- rollup --------------------------------------------------------------------


def _hit(owner, project, day, path="/", visitor="v1", referrer=DIRECT):
    return Hit.objects.create(owner=owner, project=project, day=day, path=path, visitor=visitor, referrer=referrer)


def test_rollup_folds_closed_days_and_forgets_their_hits_and_salt(alice):
    hello = _publish(alice)
    notes = _publish(alice, "notes")
    from apps.pages.models import Project

    hello, notes = Project.objects.get(slug="hello"), Project.objects.get(slug="notes")
    d = date(2026, 12, 13)
    today = d + timedelta(days=1)
    counting.salt_for(d)
    counting.salt_for(today)
    # One browser reads three pages across two projects; another reads one.
    _hit(alice, hello, d, "/", "a", "news.ycombinator.com")
    _hit(alice, hello, d, "/gear.html", "a", None)
    _hit(alice, notes, d, "/", "a", None)
    _hit(alice, hello, d, "/", "b", DIRECT)
    _hit(alice, hello, today, "/", "c")

    assert rollup(today) == [d]

    site = DayTotal.objects.get(owner=alice, project=None, day=d)
    assert (site.views, site.visits) == (4, 2)
    h = DayTotal.objects.get(project=hello, day=d)
    assert (h.views, h.visits) == (3, 2)
    n = DayTotal.objects.get(project=notes, day=d)
    assert (n.views, n.visits) == (1, 1)
    pages = {(p.path, p.views, p.visits) for p in DayPage.objects.filter(project=hello, day=d)}
    assert pages == {("/", 2, 2), ("/gear.html", 1, 1)}
    site_refs = {(r.host, r.views, r.visits) for r in DayReferrer.objects.filter(project=None, day=d)}
    assert site_refs == {("news.ycombinator.com", 1, 1), (DIRECT, 1, 1)}
    assert DayReferrer.objects.filter(project=hello, day=d).count() == 2
    assert not DayReferrer.objects.filter(project=notes).exists()  # only internal links

    assert list(Hit.objects.values_list("day", flat=True)) == [today]
    assert list(StatsSalt.objects.values_list("day", flat=True)) == [today]

    # Again: nothing to do, nothing changes.
    assert rollup(today) == []
    assert DayTotal.objects.filter(day=d).count() == 3


def test_rollup_drops_rows_past_retention(alice):
    _publish(alice)
    from apps.pages.models import Project

    hello = Project.objects.get(slug="hello")
    today = date(2026, 12, 14)
    old = today - timedelta(days=RETENTION_DAYS + 1)
    kept = today - timedelta(days=RETENTION_DAYS)
    for day in (old, kept):
        DayTotal.objects.create(owner=alice, project=hello, day=day, views=1, visits=1)
    rollup(today)
    assert list(DayTotal.objects.values_list("day", flat=True)) == [kept]


def test_the_first_view_of_a_day_folds_the_days_before(alice):
    _publish(alice)
    from apps.pages.models import Project

    hello = Project.objects.get(slug="hello")
    _hit(alice, hello, counting.today() - timedelta(days=1))
    _get(Client(), "/hello/")
    assert DayTotal.objects.filter(project=hello).count() == 1
    assert Hit.objects.filter(day__lt=counting.today()).count() == 0


def test_a_renamed_project_keeps_its_history(alice):
    _publish(alice)
    _get(Client(), "/hello/")
    services.set_project(alice, "hello", slug="notes")
    rollup(counting.today() + timedelta(days=1))
    total = DayTotal.objects.get(project__slug="notes")
    assert total.views == 1


def test_deleting_a_project_deletes_its_stats(alice):
    _publish(alice)
    _get(Client(), "/hello/")
    token = services.make_delete_token(alice, "hello")
    services.delete_project(alice, "hello", token)
    assert Hit.objects.count() == 0


def test_a_late_hit_adds_to_a_folded_day_instead_of_replacing_it(alice):
    _publish(alice)
    from apps.pages.models import Project

    hello = Project.objects.get(slug="hello")
    d = date(2026, 12, 13)
    _hit(alice, hello, d, "/", "a")
    _hit(alice, hello, d, "/", "b")
    rollup(d + timedelta(days=1))
    _hit(alice, hello, d, "/", "c")  # a worker whose clock was a moment behind
    rollup(d + timedelta(days=1))
    total = DayTotal.objects.get(project=hello, day=d)
    assert (total.views, total.visits) == (3, 3)
    assert DayPage.objects.get(project=hello, day=d).views == 3
    assert DayReferrer.objects.get(project=hello, day=d).views == 3


@pytest.mark.parametrize("peak, top", [(0, 4), (3, 4), (5, 6), (9, 10), (11, 20), (23, 40), (67, 80), (101, 200), (672, 800), (1500, 2000)])
def test_chart_tops_are_round_and_halve_cleanly(peak, top):
    from apps.stats.charts import nice_top

    assert nice_top(peak) == top
