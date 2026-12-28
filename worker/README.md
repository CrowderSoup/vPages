# vPages on Cloudflare

The new vPages: one Worker written in Blood with [Artery](https://github.com/matthewp/artery), a D1 database and a private R2 bucket. The Django app next to this folder is what it has to behave like, and still the one that runs.

It has publishing, versions, serving, private pages, uploads, sign-in, pictures of pages, the dashboard with History, stats and the waitlist, and MCP with its own OAuth server. `move/` brings the data over from the Django app: see [its README](move/README.md).

## Commands

Needs Node, the Blood compiler on your `PATH`, and for the checks a Python with `cryptography`, and with `playwright` and Chrome for the last one.

```sh
npm ci
npm run build
npm test                  # unit tests
python dev/check.py       # everything else: its own server on 8820, with an empty database in a temporary folder
python dev/check_pictures.py  # pictures of pages, also of pages that try to misuse the browser; needs playwright and Chrome
python dev/browser.py OUT  # clicks through the dashboard in Chrome, with pictures of every page in OUT
python dev/check_mcp.py   # MCP and OAuth, on 8830. With the `mcp` package it runs the official client too
VPAGES_CHECK_PORT=8840 python dev/check.py   # any of the three on another port, and the one after it
python move/check_move.py  # the move from the Django app, with made-up data. Needs docker and the Django app's Python
python move/rehearse.py   # one full rehearsal: move, open, publish/delete, close, back and compare
python dev/check_cleanup.py  # clean-up bounds, errors, rechecks and age (also check_storage/atomic/secrets/export)
python dev/oidc.py &      # a stand-in for the sign-in server, on 8821
node dev/chrome.mjs &     # a stand-in for Browser Run, on 8822, with the Chrome that is installed
npm run dev               # http://localhost:8820, and http://<handle>.localhost:8820
```

The checks use the same ports, so run them one after another.

`cf dev` doesn't run the timer by itself. `curl http://localhost:8820/cdn-cgi/local/scheduled` does it once.

## Settings

All come from the environment when it is deployed: see `deploy.env.sample`. Three are secrets of the Worker:

- `SIGNING_KEY`: 32 random bytes in base64 (`openssl rand -base64 32`). Signs links and the cookies for private pages, and seals unfinished sign-ins. A new one ends all of those.
- `OIDC_CLIENT_SECRET`: from the sign-in server. The return address to give it is `<origin>/login/callback`.

- `RESEND_KEY`: sends email through [Resend](https://resend.com). `VPAGES_MAIL_FROM` has to be at a domain it may send for.

Admins see the waitlist and invite people. No page can make someone an admin: once they have signed in, use `npm run admin -- add <handle>` with `deploy.env` loaded. An account without an email, or one whose sign-in has to be linked by hand, can be linked with `npm run admin -- link <handle> <sub>`. Inviting only marks someone here. The invitation itself is made at the sign-in server, which `VPAGES_INVITE_URL` leads to.

In development no email is sent. It stays in the `outbox` table, readable.

`VPAGES_DEV=1` turns on `/_dev/in` and `/_dev/do`, which sign in as anyone and do what MCP will. They only answer when the address is `http://localhost` as well.

Don't let Cloudflare cache people's pages (no Workers Cache, no cache rule): who may see them is asked every time.

## How publishing works

1. The new files go to R2 under names never used before, each with a row in `objects` written first.
2. A complete new version goes into `versions` and `version_files`. Nobody sees it yet.
3. One `UPDATE` makes it live, if the version it was based on is still the live one, its uploads are unused, every file is there and there is room for it. Triggers in the migration do what belongs to that within the same statement: number it, use up its uploads, push the sixth version off the list, remember a former address.
4. If someone else was first, it starts again at 2 on top of theirs, so a patch never loses another's files.

Stopping anywhere before 3 changes nothing for readers. The timer deletes what is left behind after an hour (never anything younger than a day), and bytes at least a day old after the last thing that used them is gone. Clean-up only touches listed prefixes, stops above 100 objects or 10%, rechecks before deleting, and never touches `exports/`.

## Moving, opening and exports

Before the move is finalized `/` answers 503 with `Retry-After`, and the timer, clean-up and nightly export do nothing. `move/move.py open` runs full verification itself and writes the marker; `close` puts it back to 503 and jobs off before going back with `move/back.py`, and in one atomic D1 batch also creates BEFORE INSERT/UPDATE/DELETE guard triggers on every app table so a request that passed the Worker check before close cannot write afterwards. `reopen` drops exactly those triggers and clears the marker in one batch; both are idempotent. `dev/check_close.py` proves held requests, close under load, retries and R2 safety; `move/check_move.py` and `move/rehearse.py` cover the move, open, new writes, close, way back, reopening and live page comparison.

The scheduled export at 03:00 UTC writes `exports/` in the bucket in `common/backup/FORMAT.md`. `move/restore.py` brings it all back from the backup into an empty D1 and bucket (`move/README.md`, "Back from the backup"), and `dev/check_export.py` checks that the same pages and permissions come out byte for byte.

## Apps

An app finds everything from `<origin>/mcp`: it registers itself, a person says yes at `/o/authorize/`, and it gets an access token for an hour and a refresh token for 30 days. A refresh gives a new access token and the same refresh token, whose 30 days start over, because several agents can share one connection. The access tokens before it keep their hour. A code that is used twice ends the connection. People see and disconnect their apps at `/_settings/mcp/`.

`dev/django_tools.json` is what the Django app's `tools/list` said, for `dev/check_mcp.py` to compare with.

## Pictures of pages

Each version has its own picture, and a project shows its live version's. The timer takes them in [Browser Run](https://developers.cloudflare.com/browser-run/), up to four a minute, each in a browser of its own that is closed right after.

- **When:** 30 seconds after the last publish. A page can have eight right after another, then one every three hours, so one that is published every hour costs eight a day. Refresh takes one anyway: 20 at once for a person, then one every three minutes. Restoring a version takes its picture along.
- **If it fails:** again after 5 and after 20 minutes, then not until the next publish. When there is no browser to be had, that doesn't count.
- **What the page sees:** itself at its real address. `previews.js` answers for that address with the files of that one version, so there is no cookie and no view. Other requests go out only to public https sites. Not to the dashboard, anyone else's pages, other projects, addresses in numbers, or names that lead to a private address. Names are looked up at `cloudflare-dns.com`.
- **What it can't do:** open windows, download, use sockets or service workers, or go somewhere else. If it leaves its own files there is no picture.

Browser Run is billed by the time browsers are open, and needs no setting besides the binding.

## Where things are

- `worker.js`: sends files from R2, takes uploads, serves `static/`, counts views and sends email after the answer, the timer
- `app/app.blood`: routes; `context.blood`: whose address it is and who is signed in
- `publish.blood`, `history.blood`, `projects.blood`, `uploads.blood`, `profile.blood`: what the dashboard and MCP call
- `serve.blood`: people's addresses, private pages, older versions, downloads
- `mcp.blood`: the protocol; `mcp_tools.blood`: the tools and their descriptions
- `oauth.blood`: registering, codes and tokens; `oauth_consent.blood`: the question, and connected apps
- `stats_read.blood`: reading views and visits back
- `previews.js`: takes the pictures; `previews.blood`: when, and whose they are
- `signin.blood`, `tokens.blood`, `stats.blood`, `tidy.blood`, `export.blood`
- `shell.blood`: the frame around a page, its policy, and what was just done; `frame.blood`: its markup
- `pages.blood`, `project_pages.blood`, `history_pages.blood`, `landing.blood`, `connected.blood`: the pages; `forms.blood`: what their forms do
- `stats_data.blood`, `stats_pages.blood`, `charts.blood`; `waitlist.blood`, `mail.blood`
- `dev.blood`: the doors for developing
- `dev/`: the checks and their stand-ins: `oidc.py`, `chrome.mjs`, `fake_web.js` and others
- `static/`: the vSuite theme, scripts and pictures. `tools/static.mjs` puts them in the Worker, which serves them only at the dashboard's address, so that they never hide a file of someone's
- `patches/`: WebCrypto, HMAC and several R2 writes at once for the pinned Artery
