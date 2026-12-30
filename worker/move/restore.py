#!/usr/bin/env python3
"""vPages back from the backup alone, into a new, empty D1 and bucket. The form, the runbook and what it checks are in
vSuite-blood/common/backup/README.md, "Restoring an app to Cloudflare".

    python3 worker/move/restore.py --backup FOLDER --target d1=ID,bucket=NAME [--identity KEY] [--missing-ok OBJECT ...]
"""
import os, sys

WORKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(WORKER)), "vSuite-blood/common/backup"))
import restore


class VPages(restore.App):
    name, worker, env = "vpages", WORKER, {"VPAGES_DEV": "1"}

    def rows(self, tables): return {t: rows for t, rows in tables.items() if t != "sqlite_sequences"}
    def sequences(self, tables): return {r["name"]: r["seq"] for r in tables["sqlite_sequences"]}

    def objects(self, tables):
        # A row in `objects` is there before its bytes and after them, so alone it says nothing.
        out = {r["key"]: (False, None, None) for r in tables["objects"]}
        for t, column in (("people", "picture_key"), ("projects", "preview_key"), ("versions", "picture_key")):
            out |= {r[column]: (True, None, None) for r in tables[t] if r[column]}
        return out | {f["key"]: (True, f["sha256"], f["size"]) for f in tables["version_files"]}


if __name__ == "__main__": sys.exit(restore.main(VPages()))
