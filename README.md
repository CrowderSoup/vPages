# vPages

A static site host with an MCP server. Someone tells Claude "publish this to vPages" and gets `https://<handle>.vpages.site/<project>/`.

The handle comes from the first sign-in. Callers never pass it. Pocket ID people get it from Pocket ID. An invited Google sign-in gets the username the waitlist is holding. Each person has their own subdomain so one person's pages cannot read another's. The landing page and the dashboard stay on `vpages.site`.

## What v1 does

- Landing page: Pocket ID login, Google for an invited email, and a waitlist (username, email, confirmation link, honeypot, rate limit). Confirming the email holds that username. Joining does not create a site. The sign-in provider is inferred from the email domain. The Google button appears only when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set.
- Dashboard, once you are logged in: copy a project URL, open it, edit the title and slug, change public/private, share a private project with a Pocket ID email, delete it in two steps. No uploader. The same page explains how to add the Claude connector. The remote MCP address is `{PUBLIC_URL}/mcp`. Claude has to register itself (dynamic client registration). Its published client identity is not accepted. Name, bio, and picture for `https://<handle>.vpages.site/` are edited at `/_profile`. That public page lists public projects only, by title.
- Waitlist review is `/_admin`, and only the handles in `ADMIN_HANDLES` (default `crowdersoup`) can open it. Other logins get a 404. The queue searches username or email and filters by confirmed, waiting, invited, signed in, and collision. Invite emails a confirmed address and lets that exact verified Google account sign in. Revoke takes the invite back, or locks the account after they have signed in. Joining the list stays on the public landing page.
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

Pocket ID has to be configured (`POCKET_ID_URL`, client id, secret) before that login works. Google sign-in needs `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Add those two names to the Kamal secret list once the client exists. The waitlist email uses the Resend SMTP settings in `.env`. With the console backend, the confirmation link is printed instead of sent.

## Security

MCP clients register their own OAuth client. The only redirect URIs accepted, matched exactly, are Claude's `https://claude.ai/api/mcp/auth_callback` and `https://claude.com/api/mcp/auth_callback`; Cursor's `https://www.cursor.com/agents/mcp/oauth/callback`, `https://www.cursor.com/bot/mcp/oauth/callback`, and `cursor://anysphere.cursor-mcp/oauth/callback`; Grok's `https://grok.com/connectors-oauth-exchange-code/`; and a loopback `http://127.0.0.1:<port>/callback`, `http://localhost:<port>/callback`, or `http://[::1]:<port>/callback` for Claude Code and other local clients (Cursor and Grok use port 8787). An access token has to name this server as its audience. The HTML form for creating OAuth clients by hand is off. Django admin requires both staff and a handle in `ADMIN_HANDLES`.

Sign-in redirects stay on the parent host. Login and Connect post on this site, then the response redirects to Pocket ID, Google, or back to the MCP client. Parent pages list those origins in `form-action`, because Chrome drops a redirect that the policy does not name. The Cursor app callback is listed as the scheme `cursor:`. A host-source such as `cursor://anysphere.cursor-mcp` does not match, and the Connect button then reloads the page. Login, OAuth, and admin routes do not run on a user subdomain. The dashboard session cookie is host-only and uses the `__Host-` prefix, so a published page cannot plant it. Projects under one handle share an origin, so a public page on that host is sent the viewer cookie for a sibling private path.

## Not done yet

Deploy with `kamal deploy` from a checkout that has `.kamal/secrets`. The proxy does not buffer responses, so Claude's subscription stream is delivered while it is still open. The wildcard certificate is not issued by Kamal. `SSL_CERTIFICATE_PEM` and `SSL_PRIVATE_KEY_PEM` are a DNS-01 certificate for `vpages.site` and `*.vpages.site`. Renew it before it expires and deploy again. The app serves files itself so a private project can be gated. A public CDN in front is a later choice.
