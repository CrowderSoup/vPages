"""Sidebar section collapse state, driven in a real browser (scheme.js + app.js).

Skips cleanly when Playwright or its Chromium build is not installed.
"""

import json

import pytest
from django.conf import settings as django_settings
from django.test import Client

from apps.users.models import User
from apps.pages import services

sync_api = pytest.importorskip("playwright.sync_api")

STATE_KEY = "vpages-sidebar-sections"
SECTION = 'details.frame-section[data-sidebar-section="{}"]'


@pytest.fixture(scope="module")
def browser():
    # Playwright's sync API keeps an event loop running on this thread, which
    # trips Django's async-safety check for ORM calls in the tests themselves.
    with pytest.MonkeyPatch.context() as mp, sync_api.sync_playwright() as pw:
        mp.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
        try:
            browser = pw.chromium.launch()
        except Exception as exc:  # browser binary missing or unusable
            pytest.skip(f"Chromium is not available for Playwright: {exc}")
        yield browser
        browser.close()


@pytest.fixture
def site(live_server, settings):
    # The live server answers on localhost; treat it as the parent host.
    settings.PARENT_HOST = "localhost"
    return live_server.url.replace("127.0.0.1", "localhost")


def login(browser, site, user):
    client = Client()
    client.force_login(user)
    context = browser.new_context(base_url=site)
    context.add_cookies(
        [
            {
                "name": django_settings.SESSION_COOKIE_NAME,
                "value": client.cookies[django_settings.SESSION_COOKIE_NAME].value,
                "domain": "localhost",
                "path": "/",
                "secure": True,  # required by the __Host- prefix; localhost counts as secure
            }
        ]
    )
    return context


def eventually(page, script, expected):
    # wait_for_function evals strings, which the app's CSP (no unsafe-eval) forbids.
    for _ in range(50):
        value = page.evaluate(script)
        if value == expected:
            return value
        page.wait_for_timeout(20)
    return value


def section_state(page, key):
    return page.evaluate(
        """(selector) => {
            const d = document.querySelector(selector);
            const body = d.querySelector(':scope > :not(summary)');
            return {open: d.open, visible: body.checkVisibility()};
        }""",
        SECTION.format(key),
    )


@pytest.fixture
def alice(transactional_db):
    user = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    services.publish(user, "blog", [{"path": "index.html", "text": "hi"}], "public", title="My Blog")
    services.publish(user, "notes", [{"path": "index.html", "text": "shh"}], "private", title="Secret Notes")
    return user


def test_collapsed_section_persists_across_navigation(browser, site, alice):
    context = login(browser, site, alice)
    page = context.new_page()
    page.goto("/")
    assert section_state(page, "private") == {"open": True, "visible": True}

    page.click(SECTION.format("private") + " > summary")
    saved = eventually(page, f"localStorage.getItem('{STATE_KEY}')", json.dumps({"private": False}))
    assert json.loads(saved) == {"private": False}

    page.goto("/_stats")
    assert section_state(page, "private") == {"open": False, "visible": False}
    assert section_state(page, "public") == {"open": True, "visible": True}
    # app.js has synced and dropped the pre-paint attribute.
    assert page.evaluate("document.documentElement.dataset.sidebarCollapsed") is None
    context.close()


def test_precollapsed_section_expands_in_one_click_without_app_js(browser, site, alice):
    context = login(browser, site, alice)
    context.add_init_script(f"localStorage.setItem('{STATE_KEY}', JSON.stringify({{private: false}}))")
    page = context.new_page()
    page.route("**/web/app.js*", lambda route: route.abort())
    page.goto("/")

    # Looks collapsed before (and without) app.js.
    assert section_state(page, "private")["visible"] is False

    summary = SECTION.format("private") + " > summary"
    page.click(summary)
    assert section_state(page, "private") == {"open": True, "visible": True}
    page.click(summary)
    assert section_state(page, "private") == {"open": False, "visible": False}
    page.click(summary)
    assert section_state(page, "private") == {"open": True, "visible": True}
    context.close()


def test_empty_state_hint_ignores_saved_public_collapse(browser, site, transactional_db):
    user = User.objects.create_user("bob", email="bob@example.com", handle="bob")
    context = login(browser, site, user)
    context.add_init_script(f"localStorage.setItem('{STATE_KEY}', JSON.stringify({{public: false}}))")
    page = context.new_page()
    page.goto("/")
    assert eventually(page, "document.documentElement.dataset.sidebarCollapsed ?? null", None) is None
    assert page.locator("#sidebar .empty-tab").is_visible()
    context.close()
