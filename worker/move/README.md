# Moving from the Django vPages

Three steps, each of which can be done again: `export.py` reads the old one, `move.py build` makes a plan of it, `move.py load` carries the plan out. `move.py verify` compares the result with the export, and both sites with each other. The move is always a whole one, into an empty database and bucket: nothing is ever added to what people did here since.

```sh
docker exec -i <web container> python - < move/export.py > export.tar     # on the server, by ssh; reads only
python move/move.py unpack export.tar export
python move/move.py build export mapping.json plan
python move/move.py load plan --local                                     # or: --remote --d1 ID --bucket NAME
python move/move.py verify plan export mapping.json --local
python move/move.py open plan export mapping.json --local --old-export "COMMAND"
python move/move.py verify plan export mapping.json --only-pages --old https://vpages.site --new http://localhost:8820
```

`move.py` needs Python 3.12 or newer, `npm ci` in this project, and nothing else. `--local` is the database and bucket of `cf dev` (`--state` for another place). `--remote` works with your own Cloudflare sign-in. **The tar, the export and the plan hold private pages and email addresses.** Do all of it in the shell of `python3 ../../vSuite-blood/common/backup/private.py`: its folder (`$PRIVATE`, for nobody else) is removed when you leave it, also after an error, Ctrl-C or a closed terminal. What `unpack` and `build` leave half done they remove themselves, and `open` keeps its copy of the old database only while it compares.

`mapping.json` says who people are at the sign-in server. An `email` replaces the old one, also where pages are shared with it (not on the waitlist):

```json
{ "ann": { "sub": "the-sub-of-ann", "email": "ann@example.com", "admin": true }, "bob": { "sub": "the-sub-of-bob" } }
```

`build` stops, with a list, when

- someone isn't in the mapping. `--unmapped=keep` brings them and their pages along, but nobody can sign in as them;
- a file is gone from the old storage. `--missing=skip` leaves it out, so its address says 404 instead of 500;
- a file's bytes aren't what the old database says. `--altered=keep` takes them as they are.

## What moves

| | |
|---|---|
| People | number, handle, name, bio, picture, profile project, turned off or not, when they came |
| Projects | id, address, former addresses, title, visibility, shares, dates, files, preview picture |
| History | one version of each, "Moved from the old vPages", with the date the page last changed |
| Stats | every day's totals, pages and referrers, and the views that aren't in a total yet |
| Waitlist | everything. A confirmation link that was sent already keeps working |
| Not | sessions, passwords, connected apps, uploads nobody published yet, waitlist attempts, visitors' salts |

So everyone signs in again and connects their apps again.

The salt of the day stays behind. The old one is 32 raw bytes and the new one is text, so it doesn't fit as it is; and it is what keeps a visitor's hash from being traced back to an address. Someone who reads a page on both sides of the switch counts as two visits that day. Views are right.

## The day of the switch

The Django app has no read-only mode, but its database does. This needs no deploy: pages are still served (their views just aren't counted), and whoever publishes or signs in gets an error.

```sql
ALTER ROLE <the app's role> IN DATABASE <the database> SET default_transaction_read_only = on;
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '<the app''s role>' AND pid <> pg_backend_pid();
```

`open` never trusts the export it is given. It runs `export.py` itself against the live old database, with the command in `--old-export` (the same one as in step 2, without `<` and `>`: `open` gives it the program and takes the tar), and refuses unless that export was made for this very `open`, the old app's role is read-only, and every row, file and sequence is still what was moved. So somebody's late publish, the export of a rehearsal, or a tar from earlier stops it: `open` sends a number along that only an `export.py` running now can give back. What it can't know is whether the command reaches the live server or a copy of it, so it says which database, address and time it compared with. Read that line.

The files go over R2's S3 address, 16 at a time, because `cf` starts a program for each. Make a **temporary R2 API token: Object Read & Write, only the new bucket**, and set it where the tools run, also for going back:

```sh
export R2_ENDPOINT=https://<account id>.r2.cloudflarestorage.com R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=...
```

**Delete the token when the move is done** (after step 10), and make a new one if you go back. The app itself never has it: it uses its binding.

Before: rehearse all of it with another database, bucket and address (`python move/rehearse.py`). Have the mapping ready, and an empty D1 with the migrations and an empty bucket for the real one. The Worker answers 503 to everything and its timer does nothing until the explicit `open` below.

1. Make the old database read-only, as above. Try to publish something: it has to fail. Don't restart or deploy the old app from here on.
2. `export.py`, `unpack`, `build`. `build` may only name what was known from the rehearsal.
3. `load --remote --d1 ID --bucket NAME`, with the bucket's temporary token set (above). If it stops, run it again. It refuses a database or bucket that has anything else in it. If that is what happens, see "When a newer export has to replace a load" below.
4. Don't run `verify --remote` now: `open` does exactly that first, and opens nothing unless it ends with "Everything is the same." Doing it twice only keeps everybody waiting. By itself it is for the rehearsal, and for looking again when `open` refuses.
5. Deploy the Worker (better still before step 1) with this database and bucket, with the secret `LOADER_TOKEN` (`(umask 077; openssl rand -hex 32 > ~/.vpages-loader-token)`, then `wrangler secret put LOADER_TOKEN < ~/.vpages-loader-token`) and with `VPAGES_NO_DOMAIN=1`, so that it doesn't take the names yet and only has its workers.dev address, where it shows nobody anything: it answers 503 with `Retry-After` and its timer, clean-up and nightly export do nothing.
6. `open plan export mapping.json --remote --d1 ID --bucket NAME --old-export "ssh <old server> docker exec -i <web container> python -"` runs `verify` itself, then exports the live old database again and compares, and only then writes the open marker. Nobody can reach the new app yet: the names still point at the old one. (`load` and full `verify` refuse once opened; `--only-pages` stays available for comparing live pages.)
7. **Backup, before anybody comes in.** The app makes no export before the marker of step 6, so this is the first moment it can. Nobody waits for 03:00 UTC: with the `R2_...` of step 3 still set,
   `python move/export_now.py --url https://vpages.<your subdomain>.workers.dev --token-file ~/.vpages-loader-token --bucket NAME` asks the Worker for the nightly export. Its minute timer makes it (same program and same lock as every night; 36 s for 22,000 rows in the trial), and the command waits until it is published and passes `check_export.py`. Go on only when it says `export ok: vpages run=...`. Then switch `vpages` on in the backup, and prove one backup: `vSuite-blood/common/backup/README.md`, "Switching an app on". Its `bucket` there is the NAME of step 3. If it fails, `close`, and find out why with the old site still untouched.
8. Move the names to the Worker: deploy again without `VPAGES_NO_DOMAIN`, which also takes the workers.dev address away. Overwrite `LOADER_TOKEN` with a random value that you keep nowhere (`openssl rand -hex 32 | wrangler secret put LOADER_TOKEN`): then step 7's door, `POST /_load/export_now`, opens for nobody.
9. `verify --only-pages --old https://vpages.site --old-at <IP of the old server> --new https://vpages.site`: every address, at both. Before anyone publishes, or what they changed shows up as a difference.
   When the dashboard moves to a name of its own (`VPAGES_ORIGIN=https://pages.crowder.cloud`), set `VPAGES_OLD_HOME=temporary`, look at `https://vpages.site/projects/`, and make it `permanent` only once the old server is gone.
10. Sign in, publish something, look at a private page and at the stats.

### When a newer export has to replace a load

`load` only goes on with the plan it began with. After a second export (somebody published after the first, or `open` said the old site changed) don't clear anything by hand: use new, empty places.

1. Make another D1 and another bucket, with names of their own, and apply the migrations to the D1 (`VPAGES_D1_ID` and `VPAGES_BUCKET` say which).
2. `unpack` and `build` the new export into new folders, then steps 3 to 6 with the new ID and NAME.
3. Deploy the Worker with the new `VPAGES_D1_ID` and `VPAGES_BUCKET` **before** `open`, and put the new bucket's name in the backup's `apps.json`.
4. Delete the first D1 and bucket only once the new app is open and backed up.

This only works before opening. Once people have used the new app there is no loading, only going back.

## Going back

In this order. The old app stays **stopped** until the end, because its database takes changes again from step 2 on.

1. `move.py close`, below. Nothing changes on the new side from here.
2. Stop the old web container, and only then let its role write again; the move left it read-only, and `back.py --apply` refuses while it is:
   ```sql
   SET default_transaction_read_only = off;
   ALTER ROLE <the app's role> IN DATABASE <the database> RESET default_transaction_read_only;
   SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '<the app''s role>' AND pid <> pg_backend_pid();
   ```
3. `back.py --dry-run`, read its plan, then `back.py --apply`, below. Go on only when it ends with "Back applied and verified".
4. Start the old web container, look at a page at its IP address, then point the names at it again.

The closing itself is
`python move/move.py close --remote --d1 ID --bucket NAME` (or `--local`). In one D1 batch this sets
`closed_at` and creates BEFORE INSERT/UPDATE/DELETE triggers on every table except `move_guard`
(including tables found in `sqlite_master` at close time, skipping `sqlite_*`, `_cf_*`, `d1_*`), so a
write that passed the Worker's earlier check cannot land after closing. `/` answers 503 with
`Retry-After` again, writes refused by the triggers get the same 503 JSON form, and the timer,
clean-up and nightly export jobs do nothing. Repeating `close` or `reopen` is harmless (`IF NOT
EXISTS` triggers, drops only `_vpages_closed_*` triggers); `python move/move.py reopen
--remote --d1 ID --bucket NAME` clears the marker and drops only those triggers in one batch, leaving
existing triggers untouched. Closing does not stop reads or copy-back: `back.py` and exports
never look at these triggers. Checked against D1 limits: a batch counts as one query,
its ~82 short statements are far below the 100 KB per-statement and 30 s batch limits, and the
local D1 runtime executes the whole close batch atomically (a failed batch rolls back every
statement, including the marker and triggers). From the old Django
checkout with its `DATABASE_URL` and `FILE_STORE...`, run `back.py --dry-run` first and check its
plan, then `back.py --apply` with the same new target flags (`--local --state DIR` or
`--remote --d1 ID --bucket NAME`). It reads the live old database and new D1/R2, copies needed R2
objects to old storage without overwriting or deleting an old object, syncs people, projects,
current files, aliases, grants, waitlist and view statistics, sets old Postgres sequences to
continue from new D1, and verifies every row, permission and object afterwards. Deleted old storage
objects stay in old storage; old Postgres rows for projects/files deleted on the new side are
removed to match the new state.

`python move/rehearse.py` is the one rehearsal command: made-up public, private, shared, renamed,
profile, large-file and statistics projects are moved, the new app is opened, something new is
published, a page changed and a project deleted, then the app is closed, `back.py` goes back, and
old and new pages, permissions and storage are compared.

The nightly export is `exports/` in the Worker's bucket in `common/backup/FORMAT.md`.

## Back from the backup

When the D1 or the bucket is lost: `python3 move/restore.py --backup FOLDER --target d1=ID,bucket=NAME --identity KEY` brings every row,
sequence and file back into a new, empty D1 and bucket, compares all of it, and only then opens. The form and the runbook are in
`vSuite-blood/common/backup/README.md`, "Restoring an app to Cloudflare". For step 4 there: `VPAGES_D1_ID`, `VPAGES_BUCKET`, and the secrets
`SIGNING_KEY`, `OIDC_CLIENT_SECRET` and `RESEND_KEY` (`deploy.env.sample`). With a new `SIGNING_KEY` everyone signs in again. Sessions,
uploads nobody published and the day's salt aren't in the export.
**Take back again what was taken back after that night**, before the name points there: a page that was made private or no longer shared is
public or shared again. Ask the people who use it.

`python dev/check_export.py` rehearses it: export, encrypted backup, everything else lost, restore, every row, sequence and byte
compared, and the same public, private, shared, renamed and profile pages served.

## How long it takes

Meanwhile the old site can be read, but nobody can publish or sign in there. Going back, nobody can do anything.

| 5 people, 61 projects, 574 files, 43 MB, 19,185 rows | measured on Cloudflare, 2026-12-27 | expected now, not measured |
|---|---|---|
| export, unpack, build | 1 s | 1 s |
| `load` | 137 s | 45 s |
| `verify` | 93 s | 0: only in `open` |
| `open` | 94 s | 20 s |
| **nobody can publish** | **325 s** | **about 70 s** |
| back, with 405 new objects: dry run and apply | 820 + 1,244 s | 30 + 45 s |

Measured (`vSuite-blood/trial/small/REPORT.md`) when `cf` was still started for every file. How the last column was made: `rehearse.py` counts
21 `cf` starts for `load`, 22 for `open` and 14 for `back`, however many files there are; a start took about 1.1 s there. Then one
request an object (two for a new one when going back, and one or two to the old storage): 0.4 s for a PUT and 0.06 s for a GET as
measured, 16 at a time. The rest of `load` is what its rows took. By hand and thinking come on top. More files hardly
matter: a thousand more is about 25 s in `load`.

## Checking the tools

`dev/check_export_now.py` proves `export_now.py` and its door: no key, a wrong one, one already running, after a failed one.

`move/check_move.py` does all of this with made-up data, a PostgreSQL in docker and both sites on this computer. It also stops `load` halfway, changes single bytes, rows and shares to see whether `verify` notices, and gives `load` a database with something else in it. `--timing` does one move of about the real size. `move/rehearse.py` is the shorter full rehearsal including opening, new writes, closing, going back and comparing.
