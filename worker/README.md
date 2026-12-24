# vPages on Cloudflare

The new vPages: one Worker written in Blood with [Artery](https://github.com/matthewp/artery), a D1 database and a private R2 bucket. The Django app next to this folder is what it has to behave like, and still the one that runs.

So far it has publishing, versions, serving, private pages, uploads, sign-in, counting views, and MCP with its own OAuth server. The dashboard is a plain placeholder. Stats pages, previews, the waitlist's pages and moving the data over come next.

## Commands

Needs Node, the Blood compiler on your `PATH`, and for the checks a Python with `cryptography`.

```sh
npm ci
npm run build
npm test                  # unit tests
python dev/check.py       # everything else: its own server on 8820, with an empty database in a temporary folder
python dev/check_mcp.py   # MCP and OAuth, on 8830. With the `mcp` package it runs the official client too
python dev/oidc.py &      # a stand-in for the sign-in server, on 8821
npm run dev               # http://localhost:8820, and http://<handle>.localhost:8820
```

`cf dev` doesn't run the timer by itself. `curl http://localhost:8820/cdn-cgi/local/scheduled` does it once.

## Settings

All come from the environment when it is deployed: see `deploy.env.sample`. Two are secrets of the Worker:

- `SIGNING_KEY`: 32 random bytes in base64 (`openssl rand -base64 32`). Signs links and the cookies for private pages, and seals unfinished sign-ins. A new one ends all of those.
- `OIDC_CLIENT_SECRET`: from the sign-in server. The return address to give it is `<origin>/login/callback`.

`VPAGES_DEV=1` turns on `/_dev/in` and `/_dev/do`, which sign in as anyone and do what the dashboard and MCP will. They only answer when the address is `http://localhost` as well.

Don't let Cloudflare cache people's pages (no Workers Cache, no cache rule): who may see them is asked every time.

## How publishing works

1. The new files go to R2 under names never used before, each with a row in `objects` written first.
2. A complete new version goes into `versions` and `version_files`. Nobody sees it yet.
3. One `UPDATE` makes it live, if the version it was based on is still the live one, its uploads are unused, every file is there and there is room for it. Triggers in the migration do what belongs to that within the same statement: number it, use up its uploads, push the sixth version off the list, remember a former address.
4. If someone else was first, it starts again at 2 on top of theirs, so a patch never loses another's files.

Stopping anywhere before 3 changes nothing for readers. The timer deletes what is left behind after an hour, and bytes 15 minutes after the last thing that used them is gone.

## Apps

An app finds everything from `<origin>/mcp`: it registers itself, a person says yes at `/o/authorize/`, and it gets an access token for an hour and a refresh token for 30 days. Every refresh gives a new pair. A code or refresh token that is used twice ends the connection, except when two refreshes come within 20 seconds of each other: then only the first gets something. People see and disconnect their apps at `/_settings/apps/`.

`dev/django_tools.json` is what the Django app's `tools/list` said, for `dev/check_mcp.py` to compare with.

## Where things are

- `worker.js`: sends files from R2, takes uploads, counts views after the answer, the timer
- `app/app.blood`: routes; `context.blood`: whose address it is and who is signed in
- `publish.blood`, `history.blood`, `projects.blood`, `uploads.blood`, `profile.blood`: what the dashboard and MCP call
- `serve.blood`: people's addresses, private pages, older versions, downloads
- `mcp.blood`: the protocol; `mcp_tools.blood`: the tools and their descriptions
- `oauth.blood`: registering, codes and tokens; `oauth_consent.blood`: the question, and connected apps
- `stats_read.blood`: reading views and visits back
- `signin.blood`, `tokens.blood`, `stats.blood`, `tidy.blood`
- `pages.blood`: placeholders; `dev.blood`: the doors for developing
- `patches/`: WebCrypto and HMAC for the pinned Artery
