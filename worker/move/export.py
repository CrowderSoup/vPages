"""Step 1 of the move: everything worth taking out of the Django vPages, as one tar on stdout. It only ever reads.

It needs nothing but the Django app, comes in on stdin and leaves by stdout, so nothing is written where it runs, not even
in the live container, where the app may not write anyway:

    docker exec -i <web container> python - < move/export.py > export.tar

`move.py open` runs it like that too, with a line `ASKED = "..."` in front that comes back in export.json: so it knows the
export was made for it. Or, in a checkout of the Django app, with DATABASE_URL and FILE_STORE... pointing at a restored copy:

    python - < worker/move/export.py > export.tar

then `move.py unpack export.tar FOLDER`. All rows come from one read-only snapshot. The files are read after it, so one that is
replaced in the meantime is reported as missing: run the last export when nobody can publish any more.

The tar has names, email addresses and private pages in it. It has no sessions, passwords, tokens, keys or visitors' salts.
"""
import concurrent.futures, hashlib, io, json, os, sys, tarfile, time

# Whatever Django or a library prints must not end up in the middle of the tar.
out = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)
if out.isatty(): sys.exit("This writes a tar. Send it to a file: > export.tar")

# Reading a copy of everything is not a request: no traces of it, and no profile.
for name in ["SENTRY_DSN", "PYROSCOPE_SERVER"]: os.environ[name] = ""
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
sys.path.insert(0, os.getcwd())

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from apps.pages.models import Project, ProjectAlias, ProjectFile, ProjectGrant, Upload  # noqa: E402
from apps.pages.storage import get_store  # noqa: E402
from apps.stats.models import DayPage, DayReferrer, DayTotal, Hit, StatsSalt  # noqa: E402
from apps.users.models import User  # noqa: E402
from apps.waitlist.models import WaitlistAttempt, WaitlistEntry  # noqa: E402

# What is taken of each, and what is left on purpose. A column in neither stops the export: it is newer than this file.
TAKE = {
    "people": (User, "id handle email first_name last_name display_name bio picture_key picture_type profile_project_id is_active date_joined",
               "password last_login is_superuser is_staff username"),
    "projects": (Project, "id owner_id slug title visibility preview_key preview_content_type preview_updated_at preview_due_at created_at updated_at", ""),
    "aliases": (ProjectAlias, "id owner_id project_id slug", ""),
    "files": (ProjectFile, "id project_id path storage_key size sha256 content_type", ""),
    "grants": (ProjectGrant, "id project_id email", ""),
    "waitlist": (WaitlistEntry, "id email preferred_username provider token_hash created_at confirmed_at confirm_expires_at invited_at", ""),
    "day_totals": (DayTotal, "id owner_id project_id day views visits", ""),
    "day_pages": (DayPage, "id project_id day path views visits", ""),
    "day_referrers": (DayReferrer, "id owner_id project_id day host views visits", ""),
    "hits": (Hit, "id owner_id project_id day path visitor referrer", ""),
}
LEAVE = {"uploads": Upload, "salts": StatsSalt, "waitlist_attempts": WaitlistAttempt}
AT_ONCE = 8


def say(text): print(text, file=sys.stderr, flush=True)
def plain(v): return v if v is None or isinstance(v, (bool, int, str)) else v.isoformat() if hasattr(v, "isoformat") else str(v)


def read_only_now():
    """Whether whoever connects as the app can only read, which is how the old site is held still for the move (README.md)."""
    with connection.cursor() as c:
        # DigitalOcean's connection pool gives every client the setting it once saw, also after the role's changed. So the role may have lost
        # its right to write instead: then no table is left that takes anything from it, over whatever connection.
        c.execute("SELECT current_setting('default_transaction_read_only') = 'on' OR (SELECT count(*) > 0 AND NOT bool_or("
                  "has_table_privilege(c.oid, 'INSERT') OR has_table_privilege(c.oid, 'UPDATE') OR has_table_privilege(c.oid, 'DELETE') OR has_table_privilege(c.oid, 'TRUNCATE')) "
                  "FROM pg_class c WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace)")
        return c.fetchone()[0] is True


def read_rows():
    with transaction.atomic():
        with connection.cursor() as c:
            # Has to be the first thing in the transaction. The server itself refuses a write from here on.
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            c.execute("SELECT current_setting('transaction_read_only'), current_setting('transaction_isolation'), now()")
            read_only, level, at = c.fetchone()
        if (read_only, level) != ("on", "repeatable read"): sys.exit("The database didn't give a read-only snapshot. Nothing was exported.")
        rows = {}
        for name, (model, take, _) in TAKE.items():
            take = take.split()
            rows[name] = [{k: plain(v) for k, v in zip(take, r)} for r in model.objects.order_by("pk").values_list(*take)]
        left = {name: model.objects.count() for name, model in LEAVE.items()}
        sequences = []
        with connection.cursor() as c:
            for name, (model, take, _) in TAKE.items():
                table = model._meta.db_table
                c.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table])
                seq = c.fetchone()[0]
                if not seq:
                    continue
                c.execute(f"SELECT last_value, is_called FROM {seq}")
                last_value, is_called = c.fetchone()
                sequences.append({"table": table, "name": seq.split(".")[-1], "last_value": int(last_value), "is_called": bool(is_called)})
    return rows, left, at, sequences


def fetch(key):
    try: return get_store().get(key), ""
    except Exception as e:  # noqa: BLE001 - each kind of storage has its own, and one lost file must not hide the others
        return None, getattr(e, "response", {}).get("Error", {}).get("Code") or type(e).__name__


def main():
    if connection.vendor != "postgresql": sys.exit("This reads the PostgreSQL database of the Django vPages.")
    for name, (model, take, leave) in TAKE.items():
        new = {f.attname for f in model._meta.concrete_fields} - set(take.split()) - set(leave.split())
        if new: sys.exit(f"{model.__name__} has columns this doesn't know: {', '.join(sorted(new))}. Nothing was exported.")
    began = time.time()
    read_only, where = read_only_now(), "{NAME} at {HOST}:{PORT}".format(**connection.settings_dict)
    rows, left, at, sequences = read_rows()
    connection.close()
    say(f"rows: {', '.join(f'{len(v)} {k}' for k, v in rows.items())} ({time.time() - began:.1f} s)")

    want = [("file", f["storage_key"]) for f in rows["files"]]
    want += [("picture", p["picture_key"]) for p in rows["people"] if p["picture_key"]]
    want += [("preview", p["preview_key"]) for p in rows["projects"] if p["preview_key"]]
    objects, missing, written, size = {}, [], set(), 0
    with tarfile.open(fileobj=out, mode="w|") as tar:
        def add(name, data):
            info = tarfile.TarInfo(name); info.size, info.mode, info.mtime = len(data), 0o600, int(began)
            tar.addfile(info, io.BytesIO(data))
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            # A few at a time, so that no more than those are in memory.
            for i in range(0, len(want), AT_ONCE * 2):
                part = want[i:i + AT_ONCE * 2]
                for (kind, key), (data, why) in zip(part, pool.map(lambda w: fetch(w[1]), part)):
                    if data is None: missing.append({"kind": kind, "key": key, "why": why}); continue
                    sha = hashlib.sha256(data).hexdigest()
                    objects[key] = {"sha256": sha, "size": len(data)}
                    if sha in written: continue
                    add(f"bytes/{sha}", data); written.add(sha); size += len(data)
        for name, list_ in rows.items(): add(f"{name}.json", json.dumps(list_, ensure_ascii=False, indent=0).encode())
        add("sequences.json", json.dumps(sequences, ensure_ascii=False, indent=1).encode())
        # Last, so that a tar without it is one that was cut off.
        add("export.json", json.dumps({"format": 1, "at": at.isoformat(), "asked": globals().get("ASKED", ""), "database": where, "read_only": read_only, "public_url": settings.PUBLIC_URL, "admins": sorted(settings.ADMIN_HANDLES),
            "counts": {k: len(v) for k, v in rows.items()}, "left_out": left, "objects": objects, "missing": missing, "sequences": len(sequences)}, ensure_ascii=False, indent=1).encode())
    out.close()
    say(f"files: {len(objects)} read, {len(written)} different ones, {size} bytes ({time.time() - began:.1f} s in all)")
    say(f"left out: {', '.join(f'{v} {k}' for k, v in left.items())}; and all sessions, passwords and connected apps")
    if missing: say(f"MISSING: {len(missing)} files are not in storage. They are listed in export.json, and build will ask what to do.")


main()
