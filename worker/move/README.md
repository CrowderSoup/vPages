# Moving from the Django vPages

Three steps, each of which can be done again: `export.py` reads the old one, `move.py build` makes a plan of it, `move.py load` carries the plan out. `move.py verify` compares the result with the export, and both sites with each other. The move is always a whole one, into an empty database and bucket: nothing is ever added to what people did here since.

```sh
docker exec -i <web container> python - < move/export.py > export.tar     # on the server, by ssh; reads only
python move/move.py unpack export.tar export
python move/move.py build export mapping.json plan
python move/move.py load plan --local                                     # or: --remote --d1 ID --bucket NAME
python move/move.py verify plan export mapping.json --local --old https://vpages.site --new http://localhost:8820
```

`move.py` needs Python 3.12 or newer, `npm ci` in this project, and nothing else. `--local` is the database and bucket of `cf dev` (`--state` for another place). `--remote` works with your own Cloudflare sign-in. **The tar, the export and the plan hold private pages and email addresses**: keep them off shared disks and delete them afterwards.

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

Before: rehearse all of it with another database, bucket and address. Have the mapping ready, and an empty D1 with the migrations and an empty bucket for the real one. Its Worker isn't deployed yet: its timer would start to work on the rows before they are verified.

1. Make the old database read-only, as above. Try to publish something: it has to fail. Don't restart or deploy the old app from here on.
2. `export.py`, `unpack`, `build`. `build` may only name what was known from the rehearsal.
3. `load --remote`. If it stops, run it again. It refuses a database or bucket that has anything else in it.
4. `verify --remote`, without `--old` and `--new`: rows, files, storage, counters. Go on only if it ends with "Everything is the same."
5. Deploy the Worker with this database and bucket, and move the names to it.
6. `verify --only-pages --old https://vpages.site --old-at <IP of the old server> --new https://vpages.site`: every address, at both. Before anyone publishes, or what they changed shows up as a difference.
   When the dashboard moves to a name of its own (`VPAGES_ORIGIN=https://pages.crowder.cloud`), set `VPAGES_OLD_HOME=temporary`, look at `https://vpages.site/projects/`, and make it `permanent` only once the old server is gone.
7. Sign in, publish something, look at a private page and at the stats.

To go back: point the names at the old server again, then `ALTER ROLE ... IN DATABASE ... RESET default_transaction_read_only;` (in a session that began with `SET default_transaction_read_only = off;`) and end the connections as above. What was published on the new one in the meantime isn't on the old one. Leave the old one as it is, read-only, until nobody wants to go back.

## How long it takes

With 61 projects, 513 files and 61 previews (37 MB) and 60 days of stats, all on one computer: export 1 s, unpack and build under 1 s, load 2.5 minutes, verify 2.5 minutes. Nearly all of that is `cf` starting once for each file. The real one adds the way over the network, which hasn't been measured. A load and a verify make some 1200 requests together, which is what Cloudflare takes in five minutes; when it says no, they wait and go on.

## Checking the tools

`move/check_move.py` does all of this with made-up data, a PostgreSQL in docker and both sites on this computer. It also stops `load` halfway, changes single bytes, rows and shares to see whether `verify` notices, and gives `load` a database with something else in it. `--timing` does one move of about the real size.
