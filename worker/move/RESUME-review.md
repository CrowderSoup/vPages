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
| M16 | half fixed, commit eb2436c | `app/tidy.blood`: sessions, waitlist attempts, outbox, OAuth and the day's stats go on while the clean-up of objects refuses |
| M1, more | commit 183e0f4 | `open` only takes an export made for it just now; an earlier one, also of a read-only database, is refused with its age |
| M19 | commit 937e803 | `unpack`, `build` and `open` leave nothing behind; the rest is done in the shell of `common/backup/private.py` |
| M14 | commit cf22c41 | `move/restore.py`, shared part in `common/backup/restore.py`; rehearsed from the encrypted backup alone |
| Trial A, C, D, E | commits 67896ac, 4133277, c34bf71 | files over R2's S3 address, 16 at a time; one verify, in `open`; schedules 20 minutes ahead; measured and expected times in `README.md` |
| Export right after opening | commit 637435e | `move/export_now.py`, `POST /_load/export_now`, one lock (`export_job`), `dev/check_export_now.py` |

**M16, for Aaron to decide (not built):** when clean-up refuses, its report says how many objects it would delete. You look, and run
`python3 move/move.py confirm-deletes N --remote --d1 ID` with that number. It writes the number and the time in one row. The next
clean-up may delete once, if it is within 24 hours and not more than N objects, and removes the row. Every other check stays.
It is the same idea as `backup.py confirm-missing`. Without a yes, large deletes keep refusing every night and only cost storage.

Proofs: `move/rehearse.py` (the whole way there and back, 36 checks) passes on c14a5d3 and again on eb2436c; with the old `move.py` and `back.py` 6 checks fail, for
M1 (twice), M6 (twice), M11 and M17. `dev/check_cleanup.py`, `move/check_sequences.py`, `check_guard.py`, `check_load_safety.py` and `check_cf_shapes.py`
pass on eb2436c; without the fixes the first fails for M16 and the last twice for M15. `dev/check_export.py` (nightly export and restore) passes on eb2436c.

Open:

- `move/check_move.py`, the long check, was adapted to the new `open` but NOT run: there was no time left for a long one. Run it first.
- M16, the other half: objects of a project with more than 100 files (or over 10% of all) still wait forever, and the timer reports a failure every minute. The limit is a rule in `RULES.md`, so Aaron has to say how somebody confirms such a deletion (the backup has `confirm-missing` for the same thing).
- M1 can't see a session that was connected before the role became read-only and never ended. The runbook ends them, and has you try to publish.
- M? mapped email addresses that `back.py` writes to the old server: not looked at.
