# RULES.md check for the vPages Worker

Checked line by line against `../vSuite-blood/RULES.md` on branch `blood-trial`.
`holds` = matches as written (or the vPages exception in lines 157-158 applies);
`fixed` = did not hold here, now has a failing-before test and a local commit;
`adapted` = earlier vPages port differs in a named mechanism, intent holds;
`N/A` = about another app, Durable Objects, or another app's cutover.

Fixes in this follow-up (all local commits, no push/deploy/production access):
closed/open guard and 503 until opened, write-once load, sequences, storage 503,
atomic visibility, clean-up safety and one-day age, settings/secrets refusal,
nightly export/restore, strict `cf` shapes, signing-in email link refusal,
admin link command, way back and full rehearsal; and the closed check inside every database write
(one atomic batch of guard triggers, held-request/load tests). Tests: `npm test`, `dev/check.py`,
`dev/check_close.py`,
`dev/check_cleanup.py`, `check_storage.py`, `check_atomic.py`, `check_secrets.py`,
`check_export.py`, `check_mcp.py`, `check_pictures.py`, `move/check_move.py`,
`move/check_guard.py`, `move/check_load_safety.py`, `move/check_cf_shapes.py`,
`move/check_sequences.py`, and `move/rehearse.py` all pass locally.

| RULES.md lines | Rule (short) | Holds? | Where / test |
|---|---|---|---|
| 1-4 | Goal: same behaviour, short boring cutover | holds | Existing port tests `dev/check.py`, `check_mcp.py`, `check_pictures.py`; move/rehearse compares live old/new. |
| 5 | (blank) | N/A | |
| 6-14 | Where things are; reference Django read-only; earlier ports examples | holds | Work is only in `vPages-blood-mcp/worker` branch `blood-trial`; Django checkout untouched; tests use local copies. |
| 15-21 | Never push/deploy/production/secrets; made-up data | holds | No network/deploy commands; local docker/PG and stand-ins; tests use made-up data only. |
| 22-27 | What identical means (paths, status, JSON, cookies, limits, MCP, OAuth, HTML) | holds | `dev/check.py`, `dev/check_mcp.py` (compares `dev/django_tools.json`), `dev/check_pictures.py`, `move/rehearse.py`. |
| 28-33 | Blood/Artery app, migrations, config, small worker.js, no TS/Python app | holds | `app/*.blood`, `migrations/0001..0008`, `cloudflare.config.ts`; `worker.js` only R2/uploads/static/timer glue; no TS/Python app in Worker. |
| 34-42 | `port/BUGS.md`, `IDEAS.md`, `QUESTIONS.md`; marked read vs run | N/A | vPages is an earlier port (`vPages-blood-mcp`), has no `port/` list; follow-up only fixes rules, no new features. |
| 43-44 | Heading | N/A | |
| 45 | D1 has no interactive transactions; name replacement for transactions/locks/constraints | holds | One SQL statement/trigger replacements; `dev/check_atomic.py`; publish switch trigger `migrations/0001/0007`. |
| 46 | Postgres/SQLite differences (case, time, JSON, null unique) | holds | `move/export.py`/`move.py` normalize email lower-case, timestamps, JSON/text and booleans; `move/verify` compares every field; `check_move.py`. |
| 47 | Threads/timers/LISTEN become cron/alarms/objects | holds | `cloudflare.config.ts` cron triggers (`* * * * *`, `0 3 * * *`); `worker.js` `scheduled`; no LISTEN/thread code. |
| 48-49 | Existing ids/tokens/hashes/signed links, or list what won't | adapted | Moves ids, waitlist token hashes (confirmation links still work: check_move), stats/aliases/grants; sessions/passwords/connected apps deliberately left out and documented in `move/README.md`; vPages lines 157-158 exception for agents. |
| 50-55 | Storage decision; one DO per app for vTodo/vJournal/vChat | N/A | Earlier vPages port uses D1 + R2, not the new DO architecture; line 53 names only vTodo/vJournal/vChat. |
| 56-58 | Every old atomic becomes `@artery.atomic`; R2 first; clean-up never younger than a day; outbox in same op | adapted / fixed | No `@artery.atomic` in this Worker (one D1 statement/trigger, R2 first). The one-day rule was missing: fixed in `app/tidy.blood` + `dev/check_cleanup.py` test; outbox row written first and sent by timer (`mail.blood`). |
| 59-60 | Atomic operation keeps writes on error; rollback/check before write | adapted | No DO atomic calls; D1 statement failures roll back; `dev/check_atomic.py` proves failed visibility/publish leaves old state. |
| 61-64 | Old sequences (`last_value`, `is_called`) exported, loaded, verified, refuse missing/lower | fixed | Commit `4e4b0f2` (`migrations/0006_sequences.sql`, `move/export.py`, `move/move.py`); `move/check_sequences.py`, `move/check_move.py`, `move/check_load_safety.py`. |
| 65 | Verification every row by content, no fixed counts in code | holds | `move/move.py` `differences()` compares every column/row dynamically; `move/check_move.py` mutates one byte/row/share and checks it notices; `move/rehearse.py`. |
| 66 | Secrets are `bindings.secret()`; internal route 404 when key empty | adapted / fixed | Production secrets are secret bindings and startup refuses missing values (`cloudflare.config.ts`, `worker.js`); fixed by `eea6ffa`, test `dev/check_secrets.py`. `/_inside/*` is Worker-injected header only and public requests get 404 (`app/app.blood`), no key variable. |
| 67 | Growing tables have clean-up; failing job stops | holds | `app/tidy.blood` deletes sessions/uploads/outbox/oauth tries/tokens; mail stops after 5 tries; `scheduled` throws on failure; tests `dev/check.py`, `check_cleanup.py`. |
| 68 | One action one D1 batch/statement; mark used+give access together | fixed | `set_visibility` rewritten as one INSERT + trigger (`migrations/0007_visibility.sql`, `projects.blood`), commit `eec481b`; `dev/check_atomic.py`. Publish switch uses one UPDATE + triggers. |
| 69 | Timer always next run, reports errors, failure counts at Cloudflare | holds | Cron triggers are independent; `worker.js` `scheduled` throws on tidy/mail/pictures/export failure; tests assert timer errors absent on good paths and `check_cleanup` fault paths fail. |
| 70 | No made-up setting outside dev; refuse start without required settings | fixed | Commit `eea6ffa`: `cloudflare.config.ts` and `worker.js` `requireSettings`; `dev/check_secrets.py`. |
| 71 | Verify against OLD server data, not snapshot of copy; test leaving something out | holds | `move.py verify --only-pages` asks live old and new servers; `move/check_move.py` deletes files before export and compares live old pages; `back.py` reads live old DB; `rehearse.py` compares old server after going back. |
| 72 | Move/load refuses once opened; no force option | fixed | Commit `73757bb` (`migrations/0005_move_guard.sql`, `move/move.py`, `worker.js`); `move/check_guard.py`, `check_move.py`, `rehearse.py` (`load refuses after open`). |
| 73 | R2 objects written once under never-reused key; never overwrite/copy otherwise | fixed | Publish generates fresh keys; load refuses overwriting existing key with different bytes (`9eba1d9`, `move/check_load_safety.py`); back copies only absent old keys and rehearsal checks old storage unchanged (`a8ec63e`). |
| 74 | Retry receipt before reading/changing; first answer | N/A | vPages has no Durable Object/object invocation receipts. Its single-statement switches and client-repeated-request behaviour are unchanged; documented here rather than adding a DO. |
| 75 | Storage error is 503, not empty/404/conflict/500 or MCP tool success | fixed | Commit `c12a45b` (`worker.js`, `app/app.blood`, MCP/upload paths); `dev/check_storage.py`; `dev/check.py` fault put now expects 503. |
| 76 | Clean-up listed prefixes, finalized gate, fail-closed errors, recheck, stop >100 or 10%, exports out of reach | fixed | Commit `f221e3d` plus age fix: `app/tidy.blood`, `dev/fault_db.js`, `dev/check_cleanup.py`; `dev/check_export.py` checks `exports/` exclusion; `dev/check.py` batches stale objects. |
| 77 | Export consistent snapshot in bounded pieces; error stops; read back verify before latest | fixed | Commit `200bff1` plus `move/export.py` snapshot cursor fix (`986a486`); `app/export.blood`, `migrations/0008_export_snapshot.sql`, `dev/check_export.py`. |
| 78 | A check fails when it cannot check | holds | Local checks fail closed; `dev/fault_db.js`/`check_cleanup.py` inject missing/error reads; `check_cf_shapes.py` rejects odd `cf` answers; no `|| []` swallowing in move scripts. |
| 79 | App answers 503 until load finalized; closed check inside the database write too | fixed | Commit `73757bb`: Worker checks `move_guard` opened_at/closed_at before serving; 503 + `Retry-After`. Follow-up: `move.py close` atomically sets closed and creates BEFORE write triggers on every app table (sqlite_master list), `reopen` drops them; trigger-aborted writes return the same 503 JSON + Retry-After; `dev/check_close.py`, `move/check_guard.py`. |
| 80 | Upload never uses an in-use key; verify first, then row names new key | holds | Uploads get a fresh random key per PUT and `end_upload` records it (`app/uploads.blood`); publish trigger consumes uploads; tests in `dev/check.py` (reuse/expired/race). |
| 81 | Opening is one explicit command that runs full verification itself; never by first request | fixed | Commit `73757bb`: `move.py open` calls `verify` itself then writes marker; `move/check_guard.py`, `check_move.py`, `rehearse.py`. |
| 82 | Way back built and rehearsed; additions go to old without deleting old | fixed | Commit `a8ec63e`: `move/back.py`, `move/rehearse.py`; rehearsal checks new publish/change/delete, back, old objects retained and old server serves new bytes. |
| 83 | `cf`, `psql` etc answers shape-checked; unexpected stops, never no rows | fixed | Commit `a44567e` (`move/move.py`, `tools/admin.mjs`, `move/check_cf_shapes.py`); `back.py` uses same target reader; no remote calls in tests. |
| 84 | Nightly exports follow `common/backup/FORMAT.md` and pass `check_export.py` | fixed | Commit `200bff1`: `app/export.blood` 03:00 UTC cron, `move/restore.py`; `dev/check_export.py` runs external `common/backup/check_export.py` and restore serves same pages/permissions. |
| 85 | Going back starts by closing new app (503, jobs off) | fixed | `move.py close` (commit `73757bb`) and `back.py` refuses unless closed (`a8ec63e`); `check_guard.py`, `rehearse.py`. |
| 86 | Test clients over HTTPS too; known encryption tools, never own crypto | holds | `dev/check.py` HTTPS/`as_https.js` section tests Secure cookies, HSTS, http→https, old host redirect; uses WebCrypto/Artery/platform crypto (`patches/`, JWT verify) and unit tests. |
| 87 | Test-only routes 404 unless `TEST_MODE=1`; test all of them | adapted | Earlier vPages naming uses `VPAGES_DEV=1` plus localhost origin (`context.blood is_dev`); `dev/check.py` exercises `/_dev/in`, `/_dev/do` and asserts 404 on non-local HTTPS and without DEV. |
| 88 | Going back moves WHOLE state to old server same way as forward | fixed | `move/back.py` syncs people/projects/current files/aliases/grants/waitlist/stats, copies R2 objects, sets PG sequences, verifies; `move/rehearse.py` checks old server pages, private permissions, deleted project, redirects, sequences and storage. |
| 89 | Schema changes numbered, run once, failure stops loudly, never skipped | holds | `migrations/0001..0008` applied by `cf d1 migrations apply` / `move.py load`; missing table refusal in `move.py` (`check_move.py` without tables); failure stops command. |
| 90 | Reads for one page one object call; HTML/Markdown/images made in Worker, not object | N/A | No Durable Object in vPages; D1/Worker serves and Browser Run draws previews (`app/serve.blood`, `previews.js`). |
| 91 | vHub/vUpload D1; vHub DO only live updates | N/A | Other apps. |
| 92-93 | SSE Worker stream + hibernating WebSocket; proven prototype | N/A | vPages has no SSE/WebSocket. |
| 94-95 | Limits: 100 bound params, 50-byte LIKE, no object import (protected repeatable load), own nightly export | adapted | D1 SQL pieces bounded and loaded by CLI in repeatable steps (`move/move.py`, `check_move.py` kill/restart); no object import route; nightly export fixed `200bff1`; no long LIKE patterns (search uses `instr`, `waitlist.blood`). |
| 96-100 | Object call receipts/retries with random id, 10-minute pruning, test fail-after-commit | N/A | No Durable Object calls in vPages; no receipt table needed. D1 atomic statements/triggers provide the single-action guarantees tested in `dev/check_atomic.py`. |
| 101-102 | `spike-object/` and `RESULT.md` | N/A | Earlier port; not applicable to this Worker follow-up. |
| 103-106 | Everyone signs in with Antigen; links `(issuer,sub)->account`; mapping; same account | holds | `app/signin.blood` OIDC/RS256/PKCE, `people.sub UNIQUE`, configured ISSUER; mapping in `move/build`; `dev/check.py`, `check_mcp.py`. |
| 107 | Each app keeps links (issuer,sub) | adapted | Single configured Antigen issuer; `people.sub` stores the unique link, `signin.blood` matches `sub` and updates email/name only for that account. |
| 108 | Mapping fills links; loading stops with list at anyone unmapped | holds | `move.py build` fails listing unmapped unless explicit `--unmapped=keep` (unlinked, nobody can sign in); `move/check_move.py` tests both. |
| 109-112 | Fallback first sign-in with verified email links exactly one unlinked account once; refuse already linked/multiple; never second empty account | fixed | `app/signin.blood` `person_for` checks exact-one lower(email) unlinked, single conditional UPDATE, refuses otherwise with 403; `dev/check.py` tests link once, linked email refusal and multiple refusal; the linking UPDATE is conditional and single-statement. |
| 113 | Agents/device tokens/OAuth grants/API tokens belong to account and untouched | adapted | vPages explicit exception (lines 157-158): README/move says connected apps do not move and connect again; export leaves tokens/grants; OAuth tests `check_mcp.py`. |
| 114 | Accounts without email moved as-is; admin links by hand | fixed | `move` keeps people with empty email; `tools/admin.mjs link <handle> <sub>` added; `dev/check.py` tests link and sign-in as that account + invalid sub refusal. |
| 115-116 | Signed-in websites sign in again; Google/Pocket buttons go; Google endpoint/Calendar stays | N/A / adapted | vPages uses Antigen only; no Google/Pocket buttons or vTodo Android/GCal endpoints in vPages. |
| 117 | (blank) | N/A | |
| 118-120 | Also decided: Django admin goes; needed becomes laptop command; time local; vJournal search | adapted / N/A | No Django admin; waitlist moderation is Worker page `/_admin`, admin role/linking is `tools/admin.mjs` (local CLI). Time/vJournal items other apps N/A. |
| 121-122 | vTodo time; vJournal Workers AI search | N/A | Other apps. |
| 123-137 | Address table; vPages dashboard/API/MCP to `pages.crowder.cloud`; handle pages stay | holds | Names in settings (`APP_ORIGIN`, `PAGES_DOMAIN`), never code; `cloudflare.config.ts`; `dev/check.py` uses configurable hosts. |
| 138-140 | Names in settings; kitchen paired screen stays old host | holds / N/A | Names settings only (`deploy.env.sample`); kitchen screen is vHub N/A. |
| 141 | Same Worker answers old and new address | holds | `cloudflare.config.ts` routes configured dashboard + pages hosts; `dev/check.py` old dashboard path test. |
| 142 | Pages GET/HEAD HTML old→new redirect keeping path/query | adapted | vPages exception lines 157-158: all old dashboard methods redirect via `OLD_HOME` (307/308) preserving path/query; `dev/check.py` tests GET/POST old address. |
| 143 | Program calls old address answered without redirect | adapted | vPages explicit exception lines 157-158; connected agents reconnect. |
| 144 | OAuth issuer/resource/metadata match asked address; old/new tokens and resource | adapted | OAuth resource is `c.origin/mcp` (`oauth.blood`) and metadata per request; vPages exception for pre-move connected apps (move README); `check_mcp.py`. |
| 145 | Cookies/CSRF/origin per address; old signed/emailed links keep working | holds | `__Host-` cookies, per-origin checks (`context.blood`, `forms.blood`), HTTPS tests in `dev/check.py`; waitlist hashes preserved by move (`check_move.py` old confirmation link works); old dashboard redirect preserves path/query. |
| 146 | Redirects temporary until retired then permanent | holds | `OLD_HOME` temporary is 307, permanent is 308 (`worker.js`); temporary tested in `dev/check.py`, permanent branch in code. |
| 147 | Android `assetlinks.json` at both hosts, never redirect | N/A | vPages has no Android app/links. |
| 148-150 | Redirect paragraphs / temporary rationale | adapted | Covered by 141-146. |
| 151 | Android app links | N/A | vPages N/A. |
| 152-154 | vChat browser storage stays; old address serves devices with notice | N/A | vChat only. |
| 155-156 | vChat installed sign-in link per host | N/A | vChat only. |
| 157-158 | vPages exception: bare `vpages.site` redirects, built/tested `VPAGES_OLD_HOME` | holds | `worker.js` OLD_HOME redirect; `dev/check.py` old dashboard tests; `move/README.md` cutover step 7. |
| 159-160 | Find absolute URLs in rows/emails/manifests/CSP/CORS/OAuth/app code and say | holds | Reviewed: configured origins/URLs only; waitlist emails use current origin and old host 307 preserves path/query; move exports `public_url` for reference, changes share emails by mapping; README lists what moves/not; old storage keys unchanged. |
| 161-170 | Feature freeze for vTodo/vJournal/vChat/vHub ports and CATCH-UP | N/A | vPages is earlier port, not in freeze table; this follow-up ports no new Django features. |
| 171 | (blank) | N/A | |
| 172-178 | vJournal/vTodo `/o/applications/*` goes; keep register/authorize/token/device/apps | N/A | Other apps; vPages MCP OAuth covered by `dev/check_mcp.py`. |
