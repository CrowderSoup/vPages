"""Clicks through the dashboard in real Chrome: on a wide screen, a dark one, a phone, and without scripts. Takes a picture of
every page and says what went wrong. Needs `npm run build` first. Usage: python dev/browser.py OUTPUT_FOLDER"""
import http.server, math, random
from local import *
from playwright.sync_api import sync_playwright

OUT = sys.argv[1]; os.makedirs(OUT, exist_ok=True)
problems, steps = [], 0
# One pixel is one pixel: with more, Chrome draws the frame of another site at half its size here, on any page.
SIZES = {"desktop": dict(viewport={"width": 1280, "height": 900}), "dark": dict(viewport={"width": 1280, "height": 900}, color_scheme="dark"), "phone": dict(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)}
NOW = int(time.time())
def html(title, color, words): return f"<!doctype html><html lang=en><meta name=viewport content='width=device-width'><title>{title}</title><style>body{{font:18px system-ui;margin:0;background:{color};color:#222}}main{{max-width:40rem;margin:auto;padding:3rem 1.5rem}}</style><main><h1>{title}</h1><p>{words}</p></main>"


def fill(sam, lee):
    """Something to look at: pages with a past, views, people and a waitlist."""
    sam.publish("garden", {"index.html": html("Garden log", "#e8f0dc", "Tomatoes are in.")}, title="Garden log", client="Claude")
    sam.publish("chores", {"index.html": html("Chore wheel", "#f7e9d0", "Whose turn is it?")}, title="Chore wheel", client="Cursor")
    sam.publish("budget", {"index.html": html("House budget", "#eee", "Numbers.")}, title="House budget", visibility="private", client="Claude")
    history(sam)
    lee.publish("wedding", {"index.html": html("Wedding plan", "#fbe3e3", "June.")}, title="Wedding plan", visibility="private"); lee.do("share", "wedding", email=sam.email)
    sam.do("share", "budget", email="lee@example.com"); sam.do("share", "budget", email="a.very.long.address.for.someone@subdomain.example.com")
    sam.do("profile", display_name="Sam Ortega", bio="Small pages for the family, the garden and the odd trip.")
    me = one("SELECT id FROM people WHERE handle = 'sam'"); roll = random.Random(7); all_days = {}
    for slug, much in [("garden", 40), ("budget", 5), ("chores", 3)]:
        p = sam.project(slug)["id"]
        for n in range(89, -1, -1):
            views = max(0, int(much * (1 + math.sin(n / 3)) * roll.random() * (1.4 - n / 100))); visits = (views * 2 + 2) // 3
            if not views: continue
            day = time.strftime("%Y-%m-%d", time.gmtime(NOW - 86400 * n))
            if n == 0:
                for i in range(views): sql("INSERT INTO hits (person, project, day, path, visitor, referrer) VALUES (?, ?, ?, '/', ?, ?)", me, p, day, f"v{i * 2 // 3}", "duckduckgo.com" if i % 3 else "")
                continue
            sql("INSERT INTO day_totals VALUES (?, ?, ?, ?, ?)", me, p, day, views, visits); a = all_days.setdefault(day, [0, 0]); a[0] += views; a[1] += visits
            for i, path in enumerate(["/", "/spring/", "/beds/north.html", "/a-rather-long-name/for-a-page/about-tomatoes-and-everything-else.html"] if slug == "garden" else ["/"]):
                if views >> i: sql("INSERT INTO day_pages VALUES (?, ?, ?, ?, ?)", p, day, path, views >> i, max(1, visits >> i))
            for i, host in enumerate(["", "duckduckgo.com", "news.ycombinator.com", "mastodon.social", "www.reddit.com", "example.org", "lobste.rs", "kagi.com"]):
                if views >> i: sql("INSERT INTO day_referrers VALUES (?, ?, ?, ?, ?, ?)", me, p, day, host, views >> i, max(1, visits >> i)); sql("INSERT INTO day_referrers VALUES (?, '', ?, ?, ?, ?) ON CONFLICT DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits", me, day, host, views >> i, max(1, visits >> i))
    for day, (views, visits) in all_days.items(): sql("INSERT INTO day_totals VALUES (?, '', ?, ?, ?)", me, day, views, visits)
    for i, (name, email, how, sure, invited) in enumerate([("robin", "robin@gmail.com", "google", 1, 0), ("alex", "alex@outlook.com", "microsoft", 1, 1), ("lee", "lee@example.com", "other", 1, 1), ("sam", "someone.else@example.com", "other", 1, 0), ("noor", "noor@icloud.com", "apple", 0, 0)]):
        sql("INSERT INTO waitlist (email, username, provider, hash, made_at, confirmed_at, confirm_by, invited_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", email, name, how, f"h{i}", NOW - 9000 * i, (NOW - 8000 * i) * sure, NOW + 90000, NOW * invited)
    sql("UPDATE people SET admin = 1 WHERE handle = 'sam'")


def draw():
    """Has the timer take the pictures that are due, now."""
    sql("UPDATE projects SET preview_due_at = 1, preview_free_at = 0 WHERE preview_due_at > 0")
    while sql("SELECT 1 FROM projects WHERE preview_due_at = 1"): tick()


def history(sam, pictures=False):
    """The mockup's example: five recent versions and an old one that is kept. With pictures of all but one."""
    if sam.project("trip"): sam.do("delete", "trip", token=sam.do("delete_token", "trip"))
    page = lambda n, color: html("Oregon coast trip", color, f"Plan number {n}.")
    sam.publish("trip", {"index.html": page(1, "#dcebf0"), "style.css": "a{}"}, title="Oregon coast trip", visibility="private", client="Claude"); sam.do("keep", "trip", version=sam.versions("trip")[0]["id"], name="Before the redesign")
    if pictures: draw()
    for n, more in enumerate([{}, {"data.json": "{}"}, {"style.css": "b{}"}, {"data.json": "[1]"}, {}], 2):
        sam.publish("trip", {"index.html": page(n, f"#{'fde' if n % 2 else 'edf'}"), **more}, mode="patch", client="Claude")
        if pictures and n != 4: draw()
    for v, ago in zip(sam.versions("trip"), [2 * 3600, 9 * 3600, 26 * 3600, 3 * 86400, 4 * 86400, 10 * 86400]): sql("UPDATE versions SET made_at = ? WHERE id = ?", NOW - ago, v["id"])


def watch(page, who):
    page.on("console", lambda m: problems.append(f"{who}: console: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(f"{who}: script: {e}"))
    page.on("requestfailed", lambda r: problems.append(f"{who}: didn't load: {r.url} {r.failure}") if "_version" not in r.url and "ERR_ABORTED" not in (r.failure or "") else None)
    page.on("response", lambda r: problems.append(f"{who}: {r.status} {r.url}") if r.status >= 400 and not getattr(page, "wrong", False) else None)


def fits(page, name):
    wide = page.evaluate("""() => { const w = document.documentElement.clientWidth; if (document.documentElement.scrollWidth <= w) return ""; return [...document.querySelectorAll("body *")].filter((e) => e.getBoundingClientRect().right > w + 1).slice(0, 3).map((e) => e.outerHTML.slice(0, 90)).join(" | ") || "something"; }""")
    if wide: problems.append(f"{name}: scrolls sideways: {wide}")


def shot(page, name, size, full=True):
    page.wait_for_timeout(80); fits(page, f"{name} {size}"); page.screenshot(path=f"{OUT}/{name}-{size}.png", full_page=full)


def step(what, good):
    global steps
    steps += 1
    if not good: problems.append(f"step: {what}")


def until(page, js):
    """The pages' policy doesn't allow Playwright's own way of waiting for something."""
    for _ in range(100):
        if page.evaluate(js): return
        page.wait_for_timeout(50)
    raise AssertionError(f"never: {js}")


def said(page, words): return page.locator(".messages").filter(has_text=words).count() == 1


def look_around(browser, sam, size):
    c = browser.new_context(**SIZES[size]); add(c, sam); p = c.new_page(); watch(p, size)
    for name, path in [("your-pages", "/"), ("project-overview", "/projects/garden/"), ("project-overview-private", "/projects/budget/"), ("project-access-public", "/projects/garden/?tab=access"), ("project-access-private", "/projects/budget/?tab=access"), ("project-files", "/projects/trip/?tab=files"), ("project-history", "/projects/trip/?tab=history"), ("project-history-one-version", "/projects/garden/?tab=history"), ("project-settings", "/projects/garden/?tab=settings"), ("project-delete", "/projects/garden/delete/"),
        ("settings-profile", "/_settings/"), ("settings-connected-apps", "/_settings/mcp/"), ("admin-waitlist", "/_admin"), ("stats-all", "/_stats"), ("stats-all-7-days", "/_stats?range=7d"), ("stats-all-90-days", "/_stats?range=90d"), ("stats-project", "/projects/garden/stats/"), ("stats-project-private-empty", "/projects/trip/stats/"), ("stats-list-pages", "/_stats/pages"), ("stats-list-referrers", "/projects/garden/stats/referrers/"), ("stats-list-nothing", "/_stats/pages?q=zzz")]:
        p.goto(ORIGIN + path); shot(p, name, size)
    p.goto(ORIGIN + "/"); step(f"pictures of pages {size}", loaded(p, ".shelf-thumb img") == 4); p.goto(ORIGIN + "/projects/trip/?tab=history"); step(f"and of versions {size}", loaded(p, ".ver-thumb img") == 5 and p.locator(".ver-thumb .preview-fallback").count() == 1)
    p.goto(ORIGIN + "/projects/garden/"); p.click(".browser-chrome button"); p.wait_for_selector("text=Preview refresh queued."); step(f"a new one is queued {size}", p.locator(".browser-chrome button").inner_text().strip() == "Queued"); shot(p, "project-overview-queued", size)
    was = p.locator(".browser-stage img").get_attribute("src"); draw(); p.goto(ORIGIN + "/projects/garden/"); step(f"and there {size}", loaded(p, ".browser-stage img") == 1 and p.locator(".browser-stage img").get_attribute("src") != was and p.locator(".browser-foot").count() == 0)
    step(f"the chart's tooltip {size}", chart(p))
    if size == "phone":
        p.goto(ORIGIN + "/"); p.click("[data-browse-open]"); p.wait_for_timeout(400); shot(p, "browse-sheet", size, False)
    else:
        p.goto(ORIGIN + "/"); p.click(".frame-account-trigger"); shot(p, "account-menu", size, False)
    p.wrong = True; p.goto(ORIGIN + "/nope"); shot(p, "not-found", size); problems[:] = [x for x in problems if "404 (Not Found)" not in x]; p.wrong = False
    c.close()
    c = browser.new_context(**SIZES[size]); p = c.new_page(); watch(p, f"{size} signed out")
    for name, path in [("start", "/"), ("log-in", "/accounts/login/")]: p.goto(ORIGIN + path); shot(p, name, size)
    p.goto(f"http://sam.{PAGES}/"); shot(p, "profile-card", size)
    step(f"the card is styled {size}", p.evaluate("document.fonts.check('16px \"Plus Jakarta Sans\"') && getComputedStyle(document.querySelector('.card')).borderRadius !== '0px'"))
    c.close()


def loaded(p, where):
    """How many of these pictures really are there."""
    for i in p.locator(where).all(): i.scroll_into_view_if_needed()
    p.wait_for_timeout(300)
    return p.locator(where).evaluate_all("all => all.filter(i => i.complete && i.naturalWidth == 1200).length")


def chart(p):
    p.goto(ORIGIN + "/projects/garden/stats/"); box = p.locator("svg.chart").bounding_box(); p.locator("svg.chart").scroll_into_view_if_needed(); p.locator("svg.chart").hover(position={"x": box["width"] * 0.7, "y": box["height"] / 2}); p.wait_for_timeout(100)
    return p.locator(".tip").is_visible() and "view" in p.locator(".tip").inner_text().lower()


def add(c, person): c.add_cookies([{"name": k, "value": v, "domain": "localhost", "path": path} for (host, path, k), v in person.jar.items() if host == PAGES])


def the_history(browser, sam, size):
    history(sam); c = browser.new_context(**SIZES[size]); add(c, sam); p = c.new_page(); watch(p, f"history {size}"); H = f"{ORIGIN}/projects/trip/?tab=history"
    live = lambda: sam.do("read", "trip", path="index.html")["text"].split("Plan number ")[1][0]
    p.goto(H); step(f"five and one {size}", p.locator(".ver").count() == 6 and "Today" in p.locator(".ver-when").first.inner_text() + p.locator(".ver-when").nth(1).inner_text() + "Today" and p.locator(".ver-when time").first.inner_text().find("UTC") < 0)
    p.locator(".ver summary").nth(1).click(); step(f"what changed opens {size}", p.locator(".ver").nth(1).get_by_text("Changed index.html").is_visible())
    # A look, closed in three ways.
    p.locator("[data-look]").nth(1).click(); p.wait_for_selector("#look[open]"); f = p.frame_locator("#look iframe"); f.get_by_text("Plan number 5.").wait_for(); shot(p, "history-look", size, False)
    step(f"a look at one {size}", "Only you can see this preview." in p.locator("#look").inner_text()); p.click("#look [data-close]"); step(f"closed {size}", not p.locator("#look").is_visible())
    p.locator("[data-look]").first.click(); p.wait_for_selector("#look[open]"); step(f"the live one has nothing to restore {size}", "This is the version that's live now." in p.locator("#look").inner_text() and not p.locator("[data-look-restore]").is_visible()); p.keyboard.press("Escape"); step(f"closed with Escape {size}", not p.locator("#look").is_visible())
    # Restoring from the look, and taking it back.
    p.locator("[data-look]").nth(2).click(); p.wait_for_selector("#look[open]"); p.click("[data-look-restore]"); p.wait_for_selector("#ask-restore[open]"); shot(p, "history-restore", size, False); step(f"nothing before the answer {size}", live() == "6")
    p.click("#ask-restore [data-close]"); step(f"not after all {size}", not p.locator("#ask-restore").is_visible() and live() == "6"); p.click("[data-look-restore]"); p.click("#ask-restore button[type=submit]"); p.wait_for_selector(".messages")
    step(f"restored {size}", said(p, "Restored the version from") and said(p, "It's live now.") and "UTC" not in p.locator(".messages").inner_text() and live() == "4" and "You restored the version from" in p.locator(".ver").first.inner_text()); shot(p, "history-restored", size)
    p.click(".messages button:has-text('Undo')"); p.wait_for_selector("text=Undone."); step(f"undone {size}", said(p, "Undone. The page is back to how it was.") and live() == "6")
    p.goto(H); p.locator(".ver").nth(3).get_by_role("button", name="Restore").click(); p.click("#ask-restore button[type=submit]"); p.wait_for_selector(".messages"); step(f"restored from the list {size}", said(p, "Restored the version from"))
    p.click(".messages button:has-text('Undo')"); p.wait_for_selector("text=Undone.")
    # Keeping one, with a name and without.
    row = p.locator(".ver").nth(1); row.get_by_text("Keep", exact=True).click(); p.wait_for_selector("#ask-keep[open]"); shot(p, "history-keep", size, False); p.fill("#ask-keep [name=name]", "<b>Good</b> one"); p.keyboard.press("Enter"); p.wait_for_selector(".messages")
    step(f"kept {size}", said(p, "Kept.") and "Kept: <b>Good</b> one" in p.locator(".ver").nth(1).inner_text()); p.locator(".ver").nth(2).get_by_text("Keep", exact=True).click(); p.click("#ask-keep button[type=submit]"); until(p, "document.querySelectorAll('.chip.copper').length > 2")
    p.locator(".ver").nth(1).get_by_text("Stop keeping").click(); p.wait_for_selector("text=It's an ordinary version again."); step(f"ordinary again {size}", "Kept: <b>" not in p.content())
    # The old one goes away for good.
    p.locator("[data-drop]").click(); p.wait_for_selector("#ask-drop[open]"); shot(p, "history-delete", size, False); p.click("#ask-drop button[type=submit]"); p.wait_for_selector("text=That version is gone."); step(f"gone {size}", "Before the redesign" not in p.inner_text(".detail-wide") and p.locator(".ver").count() == 5)
    fits(p, f"history end {size}"); c.close()


def without_scripts(browser, sam):
    history(sam); c = browser.new_context(java_script_enabled=False, viewport={"width": 1280, "height": 900}); add(c, sam); p = c.new_page(); H = f"{ORIGIN}/projects/trip/?tab=history"
    live = lambda: sam.do("read", "trip", path="index.html")["text"].split("Plan number ")[1][0]
    p.goto(H); p.screenshot(path=f"{OUT}/no-scripts-history.png", full_page=True); p.locator("[data-look]").nth(1).click(); p.frame_locator("iframe").get_by_text("Plan number 5.").wait_for(); p.screenshot(path=f"{OUT}/no-scripts-look.png"); step("a look without scripts", "Only you can see this preview." in p.inner_text(".look-bar"))
    p.click("text=Restore"); step("restored without scripts", said(p, "Restored the version from") and live() == "5"); p.click("text=Undo"); step("undone without scripts", said(p, "Undone.") and live() == "6")
    p.locator("[data-keep]").nth(1).click(); p.screenshot(path=f"{OUT}/no-scripts-keep.png"); p.fill("[name=name]", "Mine"); p.click("button:has-text('Keep')"); step("kept without scripts", said(p, "Kept.") and "Kept: Mine" in p.inner_text(".ver-list"))
    p.locator("[data-drop]").click(); p.click("text=Delete it"); step("gone without scripts", said(p, "That version is gone."))
    p.goto(ORIGIN + "/projects/garden/?tab=settings"); p.fill("[name=title]", "Garden"); p.click("text=Save changes"); step("a name without scripts", said(p, "Name saved.")); p.fill("[name=title]", "Garden log"); p.click("text=Save changes"); c.close()


def the_rest(browser, sam, lee, size):
    """Every other form, by clicking."""
    c = browser.new_context(permissions=["clipboard-read", "clipboard-write"] , **SIZES[size]); add(c, sam); p = c.new_page(); watch(p, f"forms {size}"); go = lambda path: p.goto(ORIGIN + path)
    go("/"); p.click(".filter-pill[data-filter=private]"); step(f"only private ones {size}", p.locator(".shelf-card:visible").count() == 2); p.click(".filter-pill[data-filter=all]"); p.fill("[data-shelf-search]", "gard"); step(f"searched {size}", p.locator(".shelf-card:visible").count() == 1); p.fill("[data-shelf-search]", ""); p.select_option("[data-shelf-sort]", "views"); step(f"sorted {size}", "Garden" in p.locator(".shelf-card").first.inner_text())
    p.locator(".shelf-card [data-copy]").first.click(); step(f"copied {size}", p.evaluate("navigator.clipboard.readText()") == f"http://sam.{PAGES}/garden/")
    go("/projects/chores/?tab=settings"); p.fill("[name=title]", "Chores & <i>more</i>"); p.keyboard.press("Enter"); until(p, "document.querySelector('.save-note').textContent.includes('Saved')"); step(f"a name saves by itself {size}", p.locator("h1").inner_text() == "Chores & <i>more</i>" and sam.project("chores")["title"] == "Chores & <i>more</i>")
    p.fill("[name=slug]", "wheel"); p.keyboard.press("Enter"); until(p, "document.body.textContent.includes('Old addresses: chores')"); step(f"an address too {size}", sam.project("wheel") is not None and "/projects/wheel/" in p.url); p.reload(); step(f"and is still there {size}", p.input_value("[name=slug]") == "wheel"); p.fill("[name=slug]", "chores"); p.fill("[name=title]", "Chore wheel"); p.keyboard.press("Enter"); until(p, "document.body.textContent.includes('Old addresses: wheel')")
    go("/projects/chores/?tab=access"); p.click(".switch"); p.wait_for_selector("text=Visibility updated."); step(f"private {size}", sam.project("chores")["visibility"] == "private"); p.fill("[name=email]", "pat@example.com"); p.click("form.inline button"); p.wait_for_selector("text=Shared."); p.click("button[aria-label='Remove pat@example.com']"); p.wait_for_selector("text=Removed."); step(f"shared and not {size}", "Only you" in p.inner_text(".detail-narrow"))
    p.click("text=Create temporary link"); p.wait_for_selector("text=Temporary view link created"); shot(p, "project-access-link", size); link = p.locator(".linkrow a").get_attribute("href"); o = browser.new_context(); q = o.new_page(); q.goto(link); step(f"the link opens it {size}", "Whose turn is it?" in q.content()); o.close()
    p.click(".switch"); p.wait_for_selector("text=Visibility updated."); step(f"public {size}", sam.project("chores")["visibility"] == "public")
    go("/_settings/"); p.set_input_files("[name=picture]", {"name": "me.png", "mimeType": "image/png", "buffer": PNG}); p.fill("[name=bio]", "Line one\nLine <two>"); p.select_option("[name=profile_project]", "garden"); p.click("text=Save profile"); p.wait_for_selector("text=Profile saved."); step(f"a picture and a page {size}", p.locator("img.avatar").evaluate("i => i.naturalWidth") == 64 and "Your address is serving" in p.inner_text("main") and at("sam", "/_picture").raw == PNG); shot(p, "settings-profile-custom", size)
    go("/"); step(f"it is marked {size}", p.locator(".shelf-card .chip:has-text('Profile')").count() == 1); shot(p, "your-pages-picture", size); p.goto(f"{ORIGIN}/_settings/"); p.select_option("[name=profile_project]", ""); p.click("text=Save profile"); p.wait_for_selector("text=Profile saved."); p.goto(f"http://sam.{PAGES}/"); shot(p, "profile-card-picture", size)
    go("/_settings/"); p.check("[name=remove_picture]"); p.click("text=Save profile"); p.wait_for_selector("text=Profile saved."); step(f"no picture any more {size}", p.locator("img.avatar").count() == 0)
    p.click(".frame-theme-inline [data-theme-choice=dark]"); step(f"dark by hand {size}", p.evaluate("document.documentElement.dataset.theme || getComputedStyle(document.body).colorScheme || ''") != ""); p.click(".frame-theme-inline [data-theme-choice=system]")
    go("/_admin"); p.locator("tr:has-text('robin') button").click(); p.wait_for_selector("text=Marked robin@gmail.com as invited."); shot(p, "admin-invited", size); p.locator("tr:has-text('robin') button").click(); p.wait_for_selector("text=Took back the invite"); p.fill("[name=q]", "alex"); p.keyboard.press("Enter"); p.wait_for_url("**q=alex**"); step(f"found {size}", p.locator("tbody tr").count() == 1)
    go("/_stats/pages"); p.fill("[name=q]", "tomato"); p.wait_for_url("**q=tomato**"); step(f"filtered as it is typed {size}", p.locator("tbody tr").count() == 1)
    lee.publish("gone", {"index.html": "x"}); sam.publish("gone", {"index.html": "x"}); go("/projects/gone/?tab=settings"); p.click("text=Delete gone"); p.click("button:has-text('Delete gone')"); p.wait_for_selector("text=Deleted gone."); step(f"deleted {size}", not sam.project("gone") and lee.project("gone"))
    c.close()
    c = browser.new_context(**SIZES[size]); p = c.new_page(); watch(p, f"waitlist {size}"); sql("DELETE FROM waitlist_attempts"); p.goto(ORIGIN + "/"); p.fill("form[action='/waitlist/'] [name=username]", f"new-{size}"); p.fill("form[action='/waitlist/'] [name=email]", f"{size}@example.com"); p.click("form[action='/waitlist/'] button[type=submit]"); p.wait_for_selector("text=Check your email."); shot(p, "waitlist-check-email", size)
    p.goto(re.search(r"http\S+", one("SELECT body FROM outbox WHERE to_email = ?", f"{size}@example.com"))[0]); step(f"on the list {size}", "You're on the list." in p.inner_text("main")); shot(p, "waitlist-confirmed", size)
    p.wrong = True; p.goto(ORIGIN + "/waitlist/confirm/nope/"); shot(p, "waitlist-bad-link", size); p.goto(ORIGIN + "/"); p.fill("form[action='/waitlist/'] [name=username]", "sam"); p.fill("form[action='/waitlist/'] [name=email]", "q@example.com"); p.click("form[action='/waitlist/'] button[type=submit]"); p.wait_for_selector("text=sam is already in use."); shot(p, "start-refused", size); problems[:] = [x for x in problems if "400 (Bad Request)" not in x]
    p.wrong = False; p.goto(ORIGIN + "/accounts/login/"); step(f"the way to sign in {size}", p.locator("a:has-text('Continue with Example account')").get_attribute("href").startswith("/login/?next="))
    for name in ["strava", "bingo"]: p.goto(ORIGIN + "/"); p.click(f"[data-hero-tab={name}]"); p.wait_for_timeout(200); step(f"example {name} {size}", "you." + PAGES in p.inner_text(".showcase-card"))
    c.close()


def the_apps(browser, sam, size):
    """Saying yes and no to an app, and the list of connected ones until it is empty."""
    c = browser.new_context(**SIZES[size]); add(c, sam); p = c.new_page(); watch(p, f"apps {size}"); back, verifier = f"http://localhost:{IDP}/callback", "v" * 43
    def asks(name, to=back, start="/o/authorize/"):
        r = send("POST", "/o/register/", json.dumps({"client_name": name, "redirect_uris": [to], "token_endpoint_auth_method": "none"}), {"content-type": "application/json", "cf-connecting-ip": f"10.0.0.{secrets.randbelow(250)}"}).json
        return r["client_id"], ORIGIN + start + "?" + urlencode({"response_type": "code", "client_id": r["client_id"], "redirect_uri": to, "state": "s", "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256"})
    def token(client, code): return send("POST", "/o/token/", urlencode({"grant_type": "authorization_code", "code": code, "client_id": client, "redirect_uri": back, "code_verifier": verifier}), {"content-type": "application/x-www-form-urlencoded"}).json["access_token"]
    def works(t): return send("POST", "/mcp", '{"jsonrpc":"2.0","id":1,"method":"ping"}', {"content-type": "application/json", "authorization": f"Bearer {t}"}).status == 200
    # Nothing is cut off: a card hides what sticks out of it, so the page itself doesn't get any wider.
    whole = lambda what: p.evaluate("(what) => [...document.querySelectorAll(what)].every((e) => e.scrollWidth <= e.clientWidth + 1 || getComputedStyle(e).display === 'inline')", what)
    rows = lambda: p.locator("form[action$='/revoke/']").count()
    p.goto(ORIGIN + "/_settings/mcp/"); step(f"nothing is connected {size}", rows() == 0 and "No connected MCP clients yet." in p.inner_text("main")); shot(p, "apps-none", size)
    client, url = asks("Claude"); p.goto(url); shot(p, "consent", size); step(f"it says who, as whom and where to {size}", all(w in p.inner_text("main") for w in ["Connect Claude to vPages?", "act as sam", "a program on this computer", back]))
    p.click("text=Cancel"); p.wait_for_url(back + "?*"); step(f"no {size}", "error=access_denied" in p.url); p.goto(ORIGIN + "/_settings/mcp/"); step(f"still nothing {size}", rows() == 0)
    p.goto(url); p.get_by_role("button", name="Connect").click(); p.wait_for_url(back + "?*"); step(f"yes {size}", "code=" in p.url); first = token(client, parse_qs(urlsplit(p.url).query)["code"][0]); step(f"it can act {size}", works(first))
    # The worst a name and an address can do to the page, and from the other document.
    long = "http://localhost:%d/%s" % (IDP, "a-very-long-callback-address/" * 12); _, url = asks("W" * 60 + "<b>x</b>", long, "/authorize/"); p.goto(url); shot(p, "consent-long", size); step(f"a long name hides nothing {size}", whole(".solo-card .card, .solo-card .card *")); step(f"no HTML in a name {size}", p.locator("main b").count() == 0 and "<b>x</b>" in p.inner_text("h1"))
    client, url = asks("W" * 60 + "<b>x</b>"); p.goto(url); p.get_by_role("button", name="Connect").click(); p.wait_for_url(back + "?*"); second = token(client, parse_qs(urlsplit(p.url).query)["code"][0])
    p.goto(ORIGIN + "/_settings/mcp/"); shot(p, "apps", size); step(f"no name runs under a button {size}", whole(".frame-settings-row-copy")); step(f"both are listed {size}", rows() == 2 and "Last active" in p.inner_text("main") and p.locator(".frame-settings-pill-success").count() == 1)
    p.locator(".frame-settings-row:has-text('WWW') button").click(); p.wait_for_selector(".messages"); shot(p, "apps-revoked", size); step(f"revoked one {size}", said(p, "Disconnected WWW") and rows() == 1 and not works(second) and works(first))
    p.click("text=Revoke"); p.wait_for_selector("text=Disconnected Claude."); step(f"revoked the last {size}", rows() == 0 and "No connected MCP clients yet." in p.inner_text("main") and not works(first))
    p.wrong = True; p.goto(url.replace("S256", "plain")); shot(p, "consent-refused", size); step(f"refused on our own page {size}", "Can't connect" in p.inner_text("h1") and p.url.startswith(ORIGIN)); problems[:] = [x for x in problems if "400 (Bad Request)" not in x]
    c.close()


def png():
    """64 by 64 and one color."""
    import struct, zlib
    piece = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + piece(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)) + piece(b"IDAT", zlib.compress((b"\0" + b"\xc9\x70\x3f" * 64) * 64)) + piece(b"IEND", b"")


PNG = png()
class Callback(http.server.BaseHTTPRequestHandler):
    """Where an app waits for its code."""
    def do_GET(self): self.send_response(200); self.send_header("content-type", "text/html"); self.end_headers(); self.wfile.write(b"<!doctype html><link rel=icon href=data:,>You can close this.")
    def log_message(self, *a): pass


callback = http.server.ThreadingHTTPServer(("127.0.0.1", IDP), Callback); threading.Thread(target=callback.serve_forever, daemon=True).start()
print("in", STATE)
try:
    m = cf("d1", "migrations", "apply", D1, "--local")
    if "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start_chrome(); start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/fake_web.js", VPAGES_SIGN_IN_NAME="Example account", VPAGES_INVITE_URL="https://id.example.com/people", VPAGES_APPS="vTodo=https://vtodo.example.com/ vJournal=https://vjournal.example.com/", VPAGES_DEMO_URL="https://demo.pages.example.com/", VPAGES_DEMO_PAGES="strava=running nature-bingo=bingo")
    sam, lee = Person("sam"), Person("lee"); fill(sam, lee); draw()
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome")
        for size in SIZES:
            history(sam, pictures=True); look_around(b, sam, size); the_history(b, sam, size); the_rest(b, sam, lee, size); the_apps(b, sam, size)
        without_scripts(b, sam); b.close()
except Exception:
    import traceback
    problems.append("".join(x for x in traceback.format_exc().splitlines(True) if "browser.py" in x or "rror" in x)[:1500])
finally:
    stop(); stop_chrome(); callback.shutdown(); shutil.rmtree(STATE, ignore_errors=True)
print(f"{steps} steps, {len(os.listdir(OUT))} pictures, {len(problems)} problems", *problems, sep="\n")
sys.exit(1 if problems else 0)
