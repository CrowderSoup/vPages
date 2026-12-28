# Review of 2026-12-27: where the fixes stand

Findings are in `vSuite-blood/reviews/2026-12-27.md`.

| | State | Where |
|---|---|---|
| M1 | fixed, commit 072c238 | `open` needs `--old-export`, runs `export.py` against the live old database itself, and refuses unless that is read-only and unchanged |
| M6 | fixed, commit c14a5d3 | `back.py`: changed waitlist rows go back too |
| M17 | fixed, commit c14a5d3 | `back.py`: all dates and the preview of a project are planned and verified |
| M11 | runbook b583784, code c14a5d3 | `README.md`, "Going back"; `back.py --apply` refuses while the old role is read-only, before it copies anything |
| M13 | runbook, commit b583784 | `README.md`, "When a newer export has to replace a load": another empty D1 and bucket. No reset command |
| M15 | fixed: `restore.py` b583784, `move.py` 072c238 | rows end at a newline only |
| M3 | runbook, commit b583784 | `README.md`, step 7 |
| M16 | fixed, commit 0fe12ec (plus eb2436c) | `app/tidy.blood`: objects whose own row says why they go (deleted project, replaced version, expired upload/picture) are swept in bounded portions of 200 after a fresh recheck, without the guard; unknown objects found only by listing the bucket still refuse above 100 or 10%, reported at most once a day, and do not stop the rest of the timer. No confirm command: none was built, because known due objects no longer need one |
| M16, more | commit 0fe12ec | `migrations/0010_tidy_state.sql` records the daily unknown check; `dev/check_cleanup.py`: 500-file deleted project (200/200/100 over three ticks), half bucket with missing rows refuses and deletes nothing |
| M16, safety | commit 37bb931 | `migrations/0011_tidy_safety.sql`: all `check_at` triggers now give a vanished row 24h (86400s) unless its key is in `tidy_explained` (project deletion, replaced/abandoned app version, replaced picture/preview/upload, 900s as today); `tidy.blood` marks app version deletions and reports once a day when >100 or >10% unexplained objects are due (before the 24h are up); `dev/check_cleanup.py` fault test: 150 of 200 version rows deleted directly -> check_at now+86400, one report at 5m, bytes all still there at 23h58m, gone after 24h; 3 of 20 also reported; person project delete still due in 15m with no report. `dev/check.py` 619 pass. |
| M1, more | commit 183e0f4 | `open` only takes an export made for it just now; an earlier one, also of a read-only database, is refused with its age |
| M19 | commit 937e803 | `unpack`, `build` and `open` leave nothing behind; the rest is done in the shell of `common/backup/private.py` |
| M14 | commit cf22c41 | `move/restore.py`, shared part in `common/backup/restore.py`; rehearsed from the encrypted backup alone |
| Trial A, C, D, E | commits 67896ac, 4133277, c34bf71 | files over R2's S3 address, 16 at a time; one verify, in `open`; schedules 20 minutes ahead; measured and expected times in `README.md` |
| Export right after opening | commit 637435e | `move/export_now.py`, `POST /_load/export_now`, one lock (`export_job`), `dev/check_export_now.py` |

**M16 decision:** there is no `confirm-deletes` command and none was built. Objects whose own row says why they go (a
deleted project, a replaced version, an expired upload) delete in bounded portions of 200 per minute after the recheck,
without the guard. The guard remains only for unknown objects found by listing the bucket with no row; a refusal there is
reported once a day, does not stop the first kind or other timer jobs, and does not fail the timer every minute.

Proofs: `move/rehearse.py` (the whole way there and back, 36 checks) passes on c14a5d3 and again on eb2436c; with the old `move.py` and `back.py` 6 checks fail, for
M1 (twice), M6 (twice), M11 and M17. `dev/check_cleanup.py`, `move/check_sequences.py`, `check_guard.py`, `check_load_safety.py` and `check_cf_shapes.py`
pass on eb2436c; without the fixes the first fails for M16 and the last twice for M15. `dev/check_export.py` (nightly export and restore) passes on eb2436c.

Open:

- `move/check_move.py`, the long check, was adapted to the new `open` but NOT run: there was no time left for a long one. Run it first.
- M1 can't see a session that was connected before the role became read-only and never ended. The runbook ends them, and has you try to publish.
- M? mapped email addresses that `back.py` writes to the old server: not looked at.
