# vPages analytics: v1 spec

Status: design agreed, not built. Mockups: `docs/analytics/mockups/index.html`. Open the file in a browser. `static` is a symlink to the app's real stylesheets.

## What it is

Views and visits for every published project. vPages counts them on the server while it serves the page. Nothing is added to anyone's pages: no script, no cookie, no consent banner. Owners see the numbers in the dashboard and on two stats pages, and agents read them with a `stats` MCP tool.

## Decisions

| | Decision |
|---|---|
| Where counting happens | In `apps/web/views.serve`, on the server. No beacon. A CDN in front later would need a beacon or the CDN's logs. That's out of scope here. |
| What counts as a view | One GET that serves an HTML document (`text/html`) with a 200 or a 304. CSS, JS, images, HEAD requests, redirects and 404s don't count. |
| Visit | One browser on one UTC day: a site, a project and a page each count it once a day. Someone who comes back tomorrow is a second visit. The UI says "visits", never "visitors". |
| The owner's own views | They count. The dashboard cookie stays host-only, so a user subdomain can't tell the owner from anyone else. The stats pages say so. |
| Private projects | Counted and shown, with a note that only shared viewers can visit. |
| Ranges | 7, 30 and 90 days, each compared with the period before it. |
| Not in v1 | Countries, devices and browsers. |
| Dashboard card | Option A: a strip with views, visits, change and a 30-day sparkline. It links to the project's stats page. |
| Site-wide page | Yes. "Stats" in the sidebar and bottom bar, next to Pages. |
| "All pages" and "All referrers" | Open the full list, site-wide or per project. |

## Counting

### Which requests count

Count a request in `serve` only when all of these hold:

- `request.method == "GET"`
- The response is the file (200) or `HttpResponseNotModified` (304), and `stored.content_type` starts with `text/html`.
- For a private project, the viewer passed `can_view`. Count after the access check, never before.
- It isn't a prefetch: `Sec-Purpose` or `Purpose` contains `prefetch`. Prerenders count when they're shown, which we can't see, so we don't count those either.
- It isn't a bot. Skip when the `User-Agent` is missing, or matches (case-insensitive) `bot|crawl|spider|slurp|preview|fetch|monitor|curl|wget|httpie|python-|go-http|java/|okhttp|axios|node-fetch|headless|lighthouse|facebookexternalhit|embedly|whatsapp|telegram`. Keep the pattern in one place (`apps/stats/bots.py`) with a test per entry.

Known undercounts, accepted:

- Public pages are sent with `Cache-Control: public, max-age=60`. A reload or a return within 60 seconds may be served from the browser cache and never reach us.
- The back/forward cache.

Neither matters at this scale. Both are explained by "counted on the server" in the note on the stats pages.

### Who is a visit

```
visitor = HMAC-SHA256(day_salt, f"{handle}\n{client_ip}\n{user_agent}")[:16]  (hex)
```

- `client_ip` uses the same rule as `apps/waitlist/services.client_ip`. Move that function somewhere shared rather than copying it.
- `day_salt` is 32 random bytes, one per UTC day, kept in the `StatsSalt` table. It's created the first time that day needs it, with `get_or_create` so both uvicorn workers agree. It's deleted once that day is rolled up (see below). After that, nobody can work out which IP and user agent made a hash, including us.
- Including `handle` means the same browser hashes differently on two people's sites.
- The IP and the user agent are never stored.

### Referrers

- Store only the host of `Referer`, lower-cased and with `www.` removed.
- A Referer from the same host (`<handle>.vpages.site`) is internal navigation. The view counts but no referrer row is written. Public pages send `Referrer-Policy: same-origin`, so every internal click has one.
- No Referer at all means `host = ""`, shown as "Direct or unknown".
- Private projects show mostly "Direct or unknown". The first view goes through the sign-in redirect on `vpages.site`, which drops the original Referer. Say so in the private notice rather than trying to recover it.

### Writing a hit

`serve` already holds a pooled DB connection for the project lookup, and releases it before streaming. Write the hit there, before `_release_db_connections()`: one `INSERT` into `Hit`, on the same connection. The 304 path writes too.

That's one write per HTML view. Measure it with the existing `/mcp` and serving profiling (`observability/profiling.py`). If it shows up, move to an in-process buffer that a lifespan task flushes with `bulk_create` every 10 seconds. Don't start with the buffer: it can lose hits on deploy, and it would break the "shows up within a minute" promise on the empty state for a quiet worker.

A failed stats write must never fail the page. Wrap it, log it to Sentry, and serve the file.

## Data model

New app `apps/stats`. Every row is tied to a project and deleted with it (`on_delete=CASCADE`). Rows are keyed by project id, so a slug rename keeps its history.

```python
class StatsSalt(models.Model):
    day = models.DateField(primary_key=True)
    secret = models.BinaryField()

class Hit(models.Model):                       # today and yesterday only
    project = models.ForeignKey(Project, CASCADE)
    owner = models.ForeignKey(User, CASCADE)   # denormalised for site totals
    day = models.DateField()                   # UTC
    path = models.CharField(max_length=240)    # "/" or "/gear.html", query string dropped
    visitor = models.CharField(max_length=16)
    referrer = models.CharField(max_length=253, blank=True)
    class Meta:
        indexes = [models.Index(fields=["owner", "day"]), models.Index(fields=["project", "day"])]

class DayTotal(models.Model):                  # one per (owner, day) and per (owner, project, day)
    owner = models.ForeignKey(User, CASCADE)
    project = models.ForeignKey(Project, CASCADE, null=True)   # null = the whole site
    day = models.DateField()
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()

class DayPage(models.Model):
    project = models.ForeignKey(Project, CASCADE)
    day = models.DateField()
    path = models.CharField(max_length=240)
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()

class DayReferrer(models.Model):
    owner = models.ForeignKey(User, CASCADE)
    project = models.ForeignKey(Project, CASCADE, null=True)   # null = the whole site
    day = models.DateField()
    host = models.CharField(max_length=253, blank=True)
    views = models.PositiveIntegerField()
    visits = models.PositiveIntegerField()
```

Each rollup table gets a unique constraint on its key. The constraints with a nullable `project` use `nulls_distinct=False` on Postgres, or two partial constraints.

Visits are counted separately at each level: one browser reading three pages of two projects is 3 page visits, 2 project visits and 1 site visit. That's why the site totals are stored and not added up from the projects.

### Rollup, with no scheduler

The app has no cron. It handles expired uploads lazily (`services._purge_expired`), and the rollup works the same way:

- `stats.rollup()` rolls up every closed UTC day that still has `Hit` rows. In one transaction for each day: group the hits with `COUNT(*)` and `COUNT(DISTINCT visitor)`, add them onto that day's rollup rows (normally there are none; a hit that lands after its day was folded, from a worker whose clock is a moment behind, adds on rather than replacing), then delete that day's `Hit` rows and its `StatsSalt`.
- It's called at the start of every stats read: the stats pages, the dashboard and the `stats` tool. A `pg_try_advisory_xact_lock` stops two workers doing it at once. A worker that doesn't get the lock reads anyway: yesterday's numbers are still in `Hit` and get merged in (below).
- Reads take closed days from the rollup tables, and add today (plus any day not rolled up yet) live from `Hit` with the same `GROUP BY`.
- On SQLite in dev and tests, skip the advisory lock.

Retention: delete rollup rows older than 400 days during the rollup. The 90-day view with its comparison needs 180 days. The rest is room for a 12-month range later, without a migration.

## Pages

All server-rendered with the vSuite frame and only the existing tokens. The new CSS is in `docs/analytics/mockups/mock.css`, everything below the "mockup chrome" block. It moves into `static/web/app.css`.

### Dashboard (`/`)

Each project card gets the strip between the facts line and the link row: 30-day views, visits, change and a sparkline, linking to the project's stats. A project with no visits in 30 days says "No visits yet. Views show up here within a minute." One query, a `DayTotal` read for every project the owner has, plus today from `Hit`.

### Site stats (`/_stats`, sidebar "Stats")

- A range switch: `?range=7d|30d|90d`, default `30d`. Links, not JS.
- Tiles: Views, Visits (each with the change from the period before), and Busiest day, naming the project that drove it.
- The daily chart: bars for views, a line for visits, today faded. The SVG is rendered on the server. `app.js` adds the hover tooltip.
- A projects table: sparkline, views, visits and change, busiest first, each row linking to the project's stats. On a phone each row shows the title, views and change.
- Top 6 pages (prefixed with the project) and top 6 referrers, each with an "All …" link.
- The "How these are counted" note.

### Project stats (`/projects/<slug>/stats/`)

The same layout without the projects table. The busiest-day tile shows its views and visits. Private projects get the notice. A project with no visits gets the empty chart. A former slug redirects, as it does for the other `projects/<slug>/` routes.

### Full lists

`/_stats/pages`, `/_stats/referrers`, `/projects/<slug>/stats/pages/`, `/projects/<slug>/stats/referrers/`

- The same range switch.
- Columns: rank, page or referrer, views, visits, share. Click Views or Visits to sort (`?sort=views|visits`). Pages default to views, referrers to visits.
- A filter box (`?q=`): a GET form, so it works without JS. `app.js` can debounce it.
- 50 rows, then "Show 50 more" (`?limit=100`, and so on). No hard cap.
- A page links to the live page in a new tab.
- On a phone, rank and share are hidden.

## MCP: `stats`

Read-only (`READ_ONLY` annotations). Owners only: a project shared with you has no stats for you.

Arguments:

```
project  id, slug, or former slug. Omit for every project you own.
range    "7d" | "30d" | "90d", default "30d"
from_date, to_date  YYYY-MM-DD, instead of range, within the last 400 days
daily    bool, default true: per-day rows
```

With a project: `project`, `range` (`from`, `to`, `timezone: "UTC"`, `today_partial`), `totals`, `previous`, `change`, `busiest_day`, `daily`, `top_pages` (10), `top_referrers` (10, `host: null` for direct), `stats_url`.

Without one: `range`, `totals`, `previous`, and `projects`, a list of `{id, slug, title, views, visits, change}`, busiest first.

Add one sentence to `INSTRUCTIONS`: "Use `stats` for views and visits of your own projects: a visit is one browser on one UTC day."

## Tests

- **What counts:** an HTML 200 counts. A 304 counts. HEAD, CSS, a redirect, a 404 and a prefetch don't. A private project counts only after access. A bot UA doesn't count, and each pattern has its own test.
- **Visits:** the same IP and UA on the same day is one visit, on the next day two. The same browser on two handles gives different hashes. No IP or UA is stored anywhere (assert on the table's columns).
- **Referrers:** same-host referrers write no referrer row. A missing Referer gives `""`. `www.` is stripped.
- **Rollup:** closed days move to the rollup tables, and their `Hit` rows and salt are deleted. Rolling up again changes nothing. Live and rolled-up reads agree. Rows older than 400 days are deleted.
- **Levels:** one browser on three pages of two projects gives 3 / 2 / 1 visits.
- **Slug rename:** a renamed project keeps its history.
- **A failing stats write** still serves the page.
- **`stats` tool:** shape and defaults. Someone else's project and a shared project both give a not-found.
- **Pages:** each route renders for the owner and is a 404 for anyone else. Filter, sort and limit work.

## Build order

1. `apps/stats`: models, counting in `serve`, rollup, tests. Ship it and let data pile up.
2. The `stats` MCP tool.
3. The dashboard strip and the project stats page.
4. The site stats page, the full lists, and Stats in the sidebar and bottom bar.
