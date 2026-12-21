# vPages

A static site host with an MCP server, part of the vSuite family alongside vTodo and vJournal. Someone tells any MCP-connected agent "publish this to vPages" and gets `https://<handle>.vpages.site/<project>/`, and other agents can read files directly or open private pages in a browser without logging in.

The handle comes from the first sign-in. Callers never pass it. Pocket ID people get it from Pocket ID. An invited Google sign-in gets the username the waitlist is holding. Each person has their own subdomain so one person's pages cannot read another's. The landing page and the dashboard stay on `vpages.site`.

## What v1 does

- **vSuite UI:** Shares the vSuite design tokens, typography (`Plus Jakarta Sans` + `Literata`), light/dark/auto theme switcher, app switcher (`VTODO_URL`, `VJOURNAL_URL`), and responsive sidebar/bottombar frame vendored from vJournal via `scripts/vsuite_theme.py`.
- **Landing page:** Pocket ID login, Google for an invited email, and a waitlist (username, email, confirmation link, honeypot, rate limit). Confirming the email holds that username. Joining does not create a site. The sign-in provider is inferred from the email domain. The Google button appears only when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set.
- **Dashboard, once you are logged in:** Copy a project URL, open it, edit the title and slug, change public/private, share a private project by email, browse private projects shared with you, or delete a project in two steps. No uploader. The same page explains how to connect any remote MCP client to `{PUBLIC_URL}/mcp`. Name, bio, and picture for `https://<handle>.vpages.site/` are edited at `/_profile`. That public page lists public projects only, by title. A public project can take over that address instead: pick it under **Profile page** in `/_profile`, or call `set_profile`. It is then served at `/` (its `/<slug>/` address redirects there, and root paths like `/style.css` resolve from it unless another project owns that first path segment, which `publish` and renaming warn about). `/_profile.json` on the subdomain returns the live name, bio, picture path and public projects for such a page to read. Making that project private, deleting it, or deactivating the account goes back to the default card.
- **Waitlist review:** `/_admin`, accessible only to handles in `ADMIN_HANDLES` (default `crowdersoup`). Other logins get a 404. The queue searches username or email and filters by confirmed, waiting, invited, signed in, and collision.
- **MCP tools on `/mcp`:** `create_upload`, `publish`, `list`, `read_file`, `create_view_link`, `set_project`, `set_visibility`, `get_profile`, `set_profile`, `delete`, `stats`.
  - `get_profile` and `set_profile` read and change the display name, bio, and profile page (`profile_project`, by id or slug; `""` clears it). Projects carry `is_profile`, and the profile project's `url` is the root address.
  - `list` returns both `projects` (yours) and `shared` (private projects other people shared with your email).
  - `read_file` reads a file directly from any project you own or have shared access to (`id`, `slug`, former slug, or `owner/slug`), returning text inline or a short-lived (120s) signed `download_url` for large/binary files.
  - `create_view_link` mints a short-lived signed browser handoff URL (default 120 seconds, 10–600s allowed) for any private project you can view, setting a project-path-scoped `vpages_view` cookie (1-hour lifetime) without needing a human login or exposing your parent session.
  - `stats` returns views and visits for one of your projects (daily rows, top pages, top referrers) or for all of them, over `7d`, `30d` or `90d`, or `from_date`/`to_date` within 400 days, compared with the period before. Owners only.
  - `delete` returns a confirm token first. `publish` sets visibility only when creating a project. Each project has a stable `id`, `title`, and `slug`; former slugs still resolve and redirect.
- **Stats:** every view of an HTML page is counted on the server as it is served (`apps/stats`). Nothing is added to the page: no script, no cookie. A visit is one browser on one UTC day, from a hash keyed by a salt that is deleted once its day is rolled up, so IP addresses and user agents are never stored. Bots, link previews and prefetches are left out. Finished days are folded into daily tables lazily, with no scheduler (`manage.py stats_rollup` does it by hand). Each dashboard card shows its last 30 days, linking to `/projects/<slug>/stats/` (7, 30 or 90 days: totals, a daily chart, top pages and referrers). **Stats** in the sidebar is `/_stats`, every project together. "All pages" and "All referrers" open the full lists, site-wide or per project, with a filter, sorting by views or visits, and 50 rows at a time. Charts are SVG drawn on the server, because the CSP allows no inline styles. Design and mockups: `docs/analytics/`.
- A file that is already on disk is uploaded with `create_upload`, then `curl -T` to the returned URL, then `{path, upload_id}` in `publish`. `text` and `content_base64` are for short files composed in the tool call. `publish` mode `patch` updates only the files you send; `replace` is the default and drops the rest. `list` and `publish` return `bytes` and `sha256` for each file.
- Files are static. A project must include `index.html`. Private projects are served by this app after a host-only cookie on that project path. The dashboard session cookie is never scoped at `.vpages.site`.

## Run

```sh
uv sync
cp .env.example .env
uv run python manage.py migrate
uv run uvicorn config.asgi:application --reload
```

Tests: `uv run pytest`.

Pocket ID has to be configured (`POCKET_ID_URL`, client id, secret) before that login works. Google sign-in needs `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Add those two names to the Kamal secret list once the client exists. The waitlist email uses the Resend SMTP settings in `.env`. With the console backend, the confirmation link is printed instead of sent.

## Security

MCP clients register their own OAuth 2.1 + PKCE client via dynamic client registration (`/o/register/`). Allowed redirect URIs are HTTPS callbacks with a real host, loopback HTTP callbacks (`localhost`, `127.0.0.1`, `[::1]` on any port/path), and allowed desktop app schemes (`cursor:`, `vscode:`, `vscode-insiders:`, `windsurf:`, `claude:`, `antigravity:`, `zed:`, `raycast:`). Non-loopback HTTP, fragments, userinfo, and unsafe schemes are rejected. Refresh tokens do not rotate, with a 120-second overlap window for replaced access tokens so concurrent agents never revoke each other's grant. The HTML form for creating OAuth clients by hand is off. Django admin requires both staff and a handle in `ADMIN_HANDLES`.

Sign-in redirects stay on the parent host. Parent pages restrict `form-action` to `'self'` and the configured IdPs; `/o/authorize/` omits `form-action` because Chromium and Safari enforce it across the full redirect chain after a consent POST (for example, Google's `oauth-redirect.googleusercontent.com` relaying to `gemini.google.com`), while the server still strictly validates `redirect_uri` against the registered client. Login, OAuth, download, and admin routes do not run on a user subdomain. The dashboard session cookie is host-only and uses the `__Host-` prefix, so a published page cannot plant it. Signed download URLs (`/_download/<token>`) always force `Content-Disposition: attachment` and `Content-Security-Policy: default-src 'none'; sandbox` on the parent host. Projects under one handle share an origin, so viewer cookies are scoped strictly to `/<slug>/`.

## Not done yet

Deploy with `kamal deploy` from a checkout that has `.kamal/secrets`. The proxy does not buffer responses, so Claude's subscription stream is delivered while it is still open. The wildcard certificate is not issued by Kamal. `SSL_CERTIFICATE_PEM` and `SSL_PRIVATE_KEY_PEM` are a DNS-01 certificate for `vpages.site` and `*.vpages.site`. Renew it before it expires and deploy again. The app serves files itself so a private project can be gated. A public CDN in front is a later choice.
