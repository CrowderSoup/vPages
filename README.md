# vPages

A static site host with an MCP server. Someone tells Claude "publish this to vPages" and gets `https://<handle>.vpages.site/<project>/`.

The handle comes from their Pocket ID login. Callers never pass it. Each person has their own subdomain so one person's pages cannot read another's. The landing page and the dashboard stay on `vpages.site`.

## What v1 does

- Landing page: Pocket ID login, and a waitlist (username, email, confirmation link, honeypot, rate limit). Confirming the email holds that username. Joining does not create a site. The sign-in provider is inferred from the email domain.
- Dashboard, once you are logged in: copy a project URL, open it, edit the title and slug, change public/private, share a private project with a Pocket ID email, delete it in two steps. No uploader. The same page explains how to add the Claude connector. The remote MCP address is `{PUBLIC_URL}/mcp`. Claude has to register itself (dynamic client registration). Its published client identity is not accepted. Name, bio, and picture for `https://<handle>.vpages.site/` are edited at `/_profile`. That public page lists public projects only, by title.
- Waitlist review is `/_admin`, and only the handles in `ADMIN_HANDLES` (default `crowdersoup`) can open it. Other logins get a 404. Joining the list stays on the public landing page.
- MCP tools on `/mcp`: `create_upload`, `publish`, `list`, `set_project`, `set_visibility`, `delete`. `delete` returns a confirm token first. `publish` sets visibility only when it creates a project. An update leaves that setting alone. Each project has a stable `id`, a `title`, and a `slug`. `set_project` changes the title or the slug. A former slug still refers to that project, and the old address redirects.
- A file that is already on disk is uploaded with `create_upload`, then `curl -T` to the returned URL, then `{path, upload_id}` in `publish`. `text` and `content_base64` are for short files composed in the tool call. `publish` mode `patch` updates only the files you send. `replace` is the default and drops the rest. `list` and `publish` return `bytes` and `sha256` for each file.
- Files are static. A project must include `index.html`. Private projects are served by this app after a host-only cookie on that project path. The dashboard session cookie is never scoped at `.vpages.site`.

## Run

```sh
uv sync
cp .env.example .env
uv run python manage.py migrate
uv run uvicorn config.asgi:application --reload
```

Tests: `uv run pytest`.

Pocket ID has to be configured (`POCKET_ID_URL`, client id, secret) before login works. The waitlist email uses the Resend SMTP settings in `.env`. With the console backend, the confirmation link is printed instead of sent.

## Security

Claude registers its own OAuth client. The only redirect URIs accepted are `https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`, and a loopback `http://127.0.0.1:<port>/callback`, `http://localhost:<port>/callback`, or `http://[::1]:<port>/callback` for Claude Code. An access token has to name this server as its audience. The HTML form for creating OAuth clients by hand is off. Django admin requires both staff and a handle in `ADMIN_HANDLES`.

Images and video are checked before they are stored, once a scanner key is set. `HIVE_CSAM_API_KEY` is Hive's combined CSAM model (hash match and classifier; bytes are posted to the model, not put on a public URL). `HIVE_VISUAL_API_KEY` or `VISION_API_KEY` adds a nudity check. A match suspends the account. Other sexual images are refused with the same sentence, and the account stays. The file is not kept, not shown in admin, and not attached to the operator email. This app does not file the scanner's own report. `MODERATION_REQUIRED` refuses images and video when no scanner is configured, so leave it false until the keys exist. A report link is added to published HTML and the public profile. The form is `POST /_report` on the parent host.

Sign-in redirects stay on the parent host. Login and Connect post on this site, then the response redirects to Pocket ID or back to Claude. Parent pages list those origins in `form-action`, because Chrome drops a redirect that the policy does not name. Login, OAuth, and admin routes do not run on a user subdomain. The dashboard session cookie is host-only and uses the `__Host-` prefix, so a published page cannot plant it. Projects under one handle share an origin, so a public page on that host is sent the viewer cookie for a sibling private path.

## Not done yet

Deploy with `kamal deploy` from a checkout that has `.kamal/secrets`. The proxy does not buffer responses, so Claude's subscription stream is delivered while it is still open. The wildcard certificate is not issued by Kamal. `SSL_CERTIFICATE_PEM` and `SSL_PRIVATE_KEY_PEM` are a DNS-01 certificate for `vpages.site` and `*.vpages.site`. Renew it before it expires and deploy again. The app serves files itself so a private project can be gated. A public CDN in front is a later choice.
