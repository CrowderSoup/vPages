#!/usr/bin/env python3
"""The way back after opening: bring what was added, changed or deleted on the new Worker to the
old Django vPages. The new app must be closed first (move.py close). Old storage objects are never
deleted or overwritten; old Postgres rows are brought in line with the new state, and every row and
object is verified afterwards against the new database and the old live database.

Run from the Django checkout with its environment (DATABASE_URL, FILE_STORE...):
    python -B worker/move/back.py --local --state DIR [--dry-run | --apply]
    python -B worker/move/back.py --remote --d1 ID --bucket NAME [--dry-run | --apply]
Dry run is the default.
"""
import argparse, base64, datetime, hashlib, json, os, sys, uuid

WORKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import move

def stop(msg, code=2):
    print("back: " + msg, file=sys.stderr); sys.exit(code)

# Start Django from the checkout we were run in (like export.py).
sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django  # noqa: E402
django.setup()
from django.db import connection, transaction  # noqa: E402
from apps.pages.models import Project, ProjectAlias, ProjectFile, ProjectGrant  # noqa: E402
from apps.pages.storage import get_store  # noqa: E402
from apps.stats.models import DayPage, DayReferrer, DayTotal, Hit  # noqa: E402
from apps.users.models import User  # noqa: E402
from apps.waitlist.models import WaitlistEntry  # noqa: E402

UTC = datetime.timezone.utc
NEW = {
    "people": (["id", "sub", "handle", "email", "name", "display_name", "bio", "picture_key", "picture_type", "picture_size", "profile_project", "off", "made_at", "seen_at", "admin", "refresh_free_at"], ["id"]),
    "projects": (["id", "person", "slug", "title", "visibility", "current", "made_at", "updated_at", "preview_key", "preview_type", "preview_at", "preview_due_at", "preview_tries", "preview_free_at"], ["id"]),
    "aliases": (["person", "slug", "project"], ["person", "slug"]),
    "versions": (["id", "project", "person", "number", "made_at", "dropped_at", "client", "restored_from", "restored_at", "files", "bytes", "changes", "kept", "name", "picture_key"], ["id"]),
    "version_files": (["version", "path", "key", "size", "sha256", "type", "upload"], ["version", "path"]),
    "grants": (["project", "email"], ["project", "email"]),
    "objects": (["key", "made_at", "check_at", "gone"], ["key"]),
    "waitlist": (["id", "email", "username", "provider", "hash", "made_at", "confirmed_at", "confirm_by", "invited_at"], ["id"]),
    "day_totals": (["person", "project", "day", "views", "visits"], ["person", "project", "day"]),
    "day_pages": (["project", "day", "path", "views", "visits"], ["project", "day", "path"]),
    "day_referrers": (["person", "project", "day", "host", "views", "visits"], ["person", "project", "day", "host"]),
    "hits": (["id", "person", "project", "day", "path", "visitor", "referrer"], ["id"]),
}

def dt(sec):
    return datetime.datetime.fromtimestamp(int(sec), UTC) if sec else None

def sha(data):
    return hashlib.sha256(data).hexdigest()

def when(t):
    return int(t.timestamp()) if t else 0

# What is compared of a project and of someone on the waitlist, the same way to plan and to verify. The new side has whole seconds.
def old_project(p):
    return {"owner_id": p.owner_id, "slug": p.slug, "title": p.title, "visibility": p.visibility, "preview_key": p.preview_key or "",
            "preview_content_type": p.preview_content_type or "", "created_at": when(p.created_at), "updated_at": when(p.updated_at),
            "preview_updated_at": when(p.preview_updated_at), "preview_due_at": when(p.preview_due_at)}

def new_project(p):
    return {"owner_id": p["person"], "slug": p["slug"], "title": p["title"], "visibility": p["visibility"], "preview_key": p["preview_key"] or "",
            "preview_content_type": p["preview_type"] or "", "created_at": p["made_at"], "updated_at": p["updated_at"],
            "preview_updated_at": p["preview_at"] or 0, "preview_due_at": p["preview_due_at"] or 0}

def old_waiting(w):
    return (w.email, w.preferred_username, w.provider, w.token_hash, when(w.created_at), when(w.confirmed_at), when(w.confirm_expires_at), when(w.invited_at))

def new_waiting(w):
    raw = base64.urlsafe_b64decode(w["hash"] + "=" * (-len(w["hash"]) % 4)).hex() if w["hash"] else ""
    return (w["email"], w["username"], w["provider"], raw, w["made_at"], w["confirmed_at"], w["confirm_by"], w["invited_at"])

def read_new(a):
    to = move.Target(a, files=True)
    g = move.guard_of(to)
    if g is None or not g[0]:
        stop("the new vPages was never opened; there is nothing to go back from", 1)
    if not g[1]:
        stop("the new vPages is still open; run move.py close first (503 and jobs off), then back", 1)
    rows = {}
    for table, (cols, key) in NEW.items():
        got = to.rows(table, cols, key)
        rows[table] = [dict(zip(cols, r)) for r in got]
    seq = {}
    for name, value in to.sql("SELECT name, seq FROM sqlite_sequence"):
        seq[name] = int(value)
    return to, rows, seq

def old_get(store, key):
    try:
        return store.get(key)
    except FileNotFoundError:
        return None
    except Exception as e:  # botocore ClientError for a missing key
        code = getattr(e, "response", {}).get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        raise

def current_files(rows):
    projects = {p["id"]: p for p in rows["projects"]}
    by = {pid: [] for pid in projects}
    for f in rows["version_files"]:
        for pid, p in projects.items():
            if f["version"] == p["current"]:
                by[pid].append(f)
                break
    return by

def plan(a):
    to, rows, d1seq = read_new(a)
    store = get_store()
    people = {p["id"]: p for p in rows["people"]}
    projects = {p["id"]: p for p in rows["projects"]}
    files = current_files(rows)
    aliases = {(x["person"], x["slug"]): x["project"] for x in rows["aliases"]}
    grants = {(g["project"], g["email"]) for g in rows["grants"]}

    # Every object a current page/profile/preview needs, and its real bytes/digest.
    needed = {}
    def need(key, kind, declared=None, size=0):
        if key: needed.setdefault(key, []).append((kind, declared, size))
    for p in rows["people"]:
        if p["picture_key"]: need(p["picture_key"], p["picture_type"] or "image/png", None, p["picture_size"])
    for proj in rows["projects"]:
        if proj["preview_key"]: need(proj["preview_key"], proj["preview_type"] or "image/jpeg")
        for f in files[proj["id"]]: need(f["key"], f["type"], f["sha256"], f["size"])
    def look(key):
        data, old = to.get(key), old_get(store, key)
        return key, sha(data), len(data), None if old is None else sha(old)
    required, copies = {}, []
    # Each once, and several at a time, from both sides.
    for key, got, length, was in move.together(look, needed, to.at_once):
        for kind, declared, size in needed[key]:
            if declared and declared != got:
                stop(f"new R2 object {key} has sha256 {got}, but its row says {declared}", 1)
            if size and int(size) != length:
                stop(f"new R2 object {key} has size {length}, but its row says {size}", 1)
            required[key] = {"type": kind or "application/octet-stream", "sha256": got, "size": length}
        if was is None:
            copies.append(key)
        elif was != got:
            stop(f"old storage already has {key} with different bytes; refusing to overwrite or delete it", 1)

    # Compare live old Postgres rows with the new state to make the plan.
    old_users = {u.id: u for u in User.objects.all()}
    old_projects = {str(p.id): p for p in Project.objects.all()}
    old_files = {(str(f.project_id), f.path): f for f in ProjectFile.objects.all()}
    old_aliases = {(a.owner_id, a.slug): str(a.project_id) for a in ProjectAlias.objects.all()}
    old_grants = {(str(g.project_id), g.email): g for g in ProjectGrant.objects.all()}
    old_waitlist = {w.id: w for w in WaitlistEntry.objects.all()}
    old_hits = {h.id: h for h in Hit.objects.all()}
    old_dt = {(x.owner_id, x.project_id or "", x.day.isoformat()): x for x in DayTotal.objects.all()}
    old_dp = {(str(x.project_id), x.day.isoformat(), x.path): x for x in DayPage.objects.all()}
    old_dr = {(x.owner_id, x.project_id or "", x.day.isoformat(), x.host): x for x in DayReferrer.objects.all()}

    add_people, upd_people = [], []
    for p in rows["people"]:
        u = old_users.get(p["id"])
        expected = {
            "handle": p["handle"], "email": p["email"], "display_name": p["display_name"], "bio": p["bio"],
            "picture_key": p["picture_key"] or "", "picture_type": p["picture_type"] or "",
            "is_active": p["off"] == 0,
        }
        if u is None: add_people.append(p)
        else:
            diff = (str(u.profile_project_id) if u.profile_project_id else None) != p["profile_project"]
            for k, v in expected.items():
                if getattr(u, k) != v: diff = True
            # Name is stored split on the old side; keep the split unless the new name changed.
            if f"{u.first_name} {u.last_name}".strip() != p["name"]: diff = True
            if diff: upd_people.append((u, p, expected))
    add_projects, upd_projects, del_projects = [], [], []
    old_projects_by_slug = {(p.owner_id, p.slug): p for p in old_projects.values()}
    for p in rows["projects"]:
        old = old_projects.get(str(p["id"]))
        old_by_slug = old_projects_by_slug.get((p["person"], p["slug"]))
        if old is None and old_by_slug is not None and str(old_by_slug.id) != str(p["id"]):
            del_projects.append(old_by_slug)  # old row at this address belongs to a project deleted since
        if old is None: add_projects.append(p)
        else:
            if old_project(old) != new_project(p): upd_projects.append((old, p))
    for pid, old in old_projects.items():
        if pid not in projects and old not in del_projects: del_projects.append(old)
    add_files, upd_files, del_files = [], [], []
    new_file_keys = set()
    for pid, flist in files.items():
        for f in flist: new_file_keys.add((pid, f["path"]))
    for pid, flist in files.items():
        for f in flist:
            old = old_files.get((pid, f["path"]))
            if old is None: add_files.append((pid, f))
            elif old.storage_key != f["key"] or old.size != f["size"] or old.sha256 != f["sha256"] or old.content_type != f["type"]:
                upd_files.append((old, f))
    for (pid, path), old in old_files.items():
        if (pid, path) not in new_file_keys: del_files.append(old)
    add_aliases, del_aliases = [], []
    for (person, slug), project in aliases.items():
        old = old_aliases.get((person, slug))
        if old is None: add_aliases.append((person, slug, project))
        # existing alias already points to same project (new aliases key includes project ID)
    for key, old in old_aliases.items():
        if key not in aliases or aliases.get(key) != old: del_aliases.append(key)
    add_grants, del_grants = [], []
    want_grants = grants
    for g in rows["grants"]:
        if (g["project"], g["email"]) not in old_grants: add_grants.append(g)
    for key, old in old_grants.items():
        if key not in want_grants: del_grants.append(old)
    # Waitlist and stats rows are new/changed only; old rows not in the new state are mirrored too.
    wait_add = [w for w in rows["waitlist"] if w["id"] not in old_waitlist or old_waiting(old_waitlist[w["id"]]) != new_waiting(w)]
    wait_del = [w.id for w in old_waitlist.values() if w.id not in {x["id"] for x in rows["waitlist"]}]
    hits_add = [h for h in rows["hits"] if h["id"] not in old_hits]
    hits_del = [h.id for h in old_hits.values() if h.id not in {x["id"] for x in rows["hits"]}]
    dt_add = [d for d in rows["day_totals"] if (d["person"], d["project"], d["day"]) not in old_dt]
    dp_add = [d for d in rows["day_pages"] if (d["project"], d["day"], d["path"]) not in old_dp]
    dr_add = [d for d in rows["day_referrers"] if (d["person"], d["project"], d["day"], d["host"]) not in old_dr]
    # Existing day aggregates may have changed.
    dt_upd = [d for d in rows["day_totals"] if (d["person"], d["project"], d["day"]) in old_dt and (old_dt[(d["person"], d["project"], d["day"])].views != d["views"] or old_dt[(d["person"], d["project"], d["day"])].visits != d["visits"])]
    dp_upd = [d for d in rows["day_pages"] if (d["project"], d["day"], d["path"]) in old_dp and (old_dp[(d["project"], d["day"], d["path"])].views != d["views"] or old_dp[(d["project"], d["day"], d["path"])].visits != d["visits"])]
    dr_upd = [d for d in rows["day_referrers"] if (d["person"], d["project"], d["day"], d["host"]) in old_dr and (old_dr[(d["person"], d["project"], d["day"], d["host"])].views != d["views"] or old_dr[(d["person"], d["project"], d["day"], d["host"])].visits != d["visits"])]
    return {
        "to": to, "rows": rows, "d1seq": d1seq, "store": store, "required": required, "copies": copies,
        "add_people": add_people, "upd_people": upd_people,
        "add_projects": add_projects, "upd_projects": upd_projects, "del_projects": del_projects,
        "add_files": add_files, "upd_files": upd_files, "del_files": del_files,
        "add_aliases": add_aliases, "del_aliases": del_aliases, "add_grants": add_grants, "del_grants": del_grants,
        "wait_add": wait_add, "wait_del": wait_del, "hits_add": hits_add, "hits_del": hits_del,
        "dt_add": dt_add, "dt_upd": dt_upd, "dp_add": dp_add, "dp_upd": dp_upd, "dr_add": dr_add, "dr_upd": dr_upd,
    }

def apply(p):
    rows, store, required = p["rows"], p["store"], p["required"]
    # Copy bytes to old storage first, never overwriting/deleting an old object.
    def copy(key):
        data = p["to"].get(key)
        if sha(data) != required[key]["sha256"]: stop(f"new R2 object {key} changed after planning; refusing", 1)
        old = old_get(store, key)
        if old is not None:
            if sha(old) != required[key]["sha256"]: stop(f"old storage object {key} appeared with different bytes; refusing", 1)
            return
        store.put(key, data, required[key]["type"])
    for _ in move.together(copy, p["copies"], p["to"].at_once): pass
    now = datetime.datetime.now(UTC)
    with transaction.atomic():
        # Projects that were deleted on the new side are removed from old Postgres (their old storage stays).
        for old in p["del_projects"]:
            Project.objects.filter(pk=old.pk).delete()
        # People
        for u, np, exp in p["upd_people"]:
            for k, v in exp.items(): setattr(u, k, v)
            if f"{u.first_name} {u.last_name}".strip() != np["name"]:
                u.first_name = np["name"]; u.last_name = ""
            u.save()
        for np in p["add_people"]:
            handle = np["handle"]
            username = handle
            if User.objects.filter(username=username).exists(): username = f"{handle}-{np['id']}"[:150]
            u = User(id=np["id"], username=username, handle=handle, email=np["email"], first_name=np["name"], last_name="",
                     display_name=np["display_name"], bio=np["bio"], picture_key=np["picture_key"] or "", picture_type=np["picture_type"] or "",
                     is_active=np["off"] == 0, date_joined=dt(np["made_at"]), profile_project_id=None)
            u.set_unusable_password()
            u.save()
        # Projects
        for old, np in p["upd_projects"]:
            old.owner_id = np["person"]; old.slug = np["slug"]; old.title = np["title"]; old.visibility = np["visibility"]
            old.preview_key = np["preview_key"] or ""; old.preview_content_type = np["preview_type"] or ""
            old.save()
            Project.objects.filter(pk=old.pk).update(created_at=dt(np["made_at"]), updated_at=dt(np["updated_at"]),
                preview_updated_at=dt(np["preview_at"]) if np["preview_at"] else None,
                preview_due_at=dt(np["preview_due_at"]) if np["preview_due_at"] else None)
        for np in p["add_projects"]:
            proj = Project.objects.create(id=uuid.UUID(np["id"]), owner_id=np["person"], slug=np["slug"], title=np["title"],
                visibility=np["visibility"], preview_key=np["preview_key"] or "", preview_content_type=np["preview_type"] or "")
            Project.objects.filter(pk=proj.pk).update(created_at=dt(np["made_at"]), updated_at=dt(np["updated_at"]),
                preview_updated_at=dt(np["preview_at"]) if np["preview_at"] else None,
                preview_due_at=dt(np["preview_due_at"]) if np["preview_due_at"] else None)
        # Profile pages point at projects, so set them after the projects exist.
        for np in rows["people"]:
            target = uuid.UUID(np["profile_project"]) if np["profile_project"] else None
            User.objects.filter(pk=np["id"]).update(profile_project_id=target)
        # Files
        for old in p["del_files"]:
            ProjectFile.objects.filter(pk=old.pk).delete()
        for old, nf in p["upd_files"]:
            old.storage_key = nf["key"]; old.size = nf["size"]; old.sha256 = nf["sha256"]; old.content_type = nf["type"]
            old.save(update_fields=["storage_key", "size", "sha256", "content_type"])
        for pid, nf in p["add_files"]:
            ProjectFile.objects.create(project_id=uuid.UUID(pid), path=nf["path"], storage_key=nf["key"], size=nf["size"],
                sha256=nf["sha256"], content_type=nf["type"])
        # Aliases
        for key in p["del_aliases"]:
            ProjectAlias.objects.filter(owner_id=key[0], slug=key[1]).delete()
        for person, slug, project in p["add_aliases"]:
            ProjectAlias.objects.update_or_create(owner_id=person, slug=slug, defaults={"project_id": uuid.UUID(project)})
        # Grants
        for old in p["del_grants"]:
            ProjectGrant.objects.filter(pk=old.pk).delete()
        for g in p["add_grants"]:
            ProjectGrant.objects.get_or_create(project_id=uuid.UUID(g["project"]), email=g["email"])
        # Waitlist
        if p["wait_del"]:
            WaitlistEntry.objects.filter(id__in=p["wait_del"]).delete()
        for w in p["wait_add"]:
            raw = base64.urlsafe_b64decode(w["hash"] + "=" * (-len(w["hash"]) % 4)).hex() if w["hash"] else ""
            obj, _ = WaitlistEntry.objects.update_or_create(id=w["id"], defaults={
                "email": w["email"], "preferred_username": w["username"], "provider": w["provider"], "token_hash": raw,
                "confirmed_at": dt(w["confirmed_at"]), "confirm_expires_at": dt(w["confirm_by"]),
                "invited_at": dt(w["invited_at"]),
            })
            WaitlistEntry.objects.filter(pk=obj.pk).update(created_at=dt(w["made_at"]))
        # Stats mirror current new state (old storage is not involved).
        Hit.objects.all().delete(); DayTotal.objects.all().delete(); DayPage.objects.all().delete(); DayReferrer.objects.all().delete()
        if rows["hits"]:
            Hit.objects.bulk_create([Hit(id=h["id"], owner_id=h["person"], project_id=uuid.UUID(h["project"]), day=datetime.date.fromisoformat(h["day"]),
                path=h["path"], visitor=h["visitor"], referrer=h["referrer"]) for h in rows["hits"]], batch_size=2000)
        if rows["day_totals"]:
            DayTotal.objects.bulk_create([DayTotal(owner_id=d["person"], project_id=uuid.UUID(d["project"]) if d["project"] else None,
                day=datetime.date.fromisoformat(d["day"]), views=d["views"], visits=d["visits"]) for d in rows["day_totals"]], batch_size=2000)
        if rows["day_pages"]:
            DayPage.objects.bulk_create([DayPage(project_id=uuid.UUID(d["project"]), day=datetime.date.fromisoformat(d["day"]), path=d["path"],
                views=d["views"], visits=d["visits"]) for d in rows["day_pages"]], batch_size=2000)
        if rows["day_referrers"]:
            DayReferrer.objects.bulk_create([DayReferrer(owner_id=d["person"], project_id=uuid.UUID(d["project"]) if d["project"] else None,
                day=datetime.date.fromisoformat(d["day"]), host=d["host"], views=d["views"], visits=d["visits"]) for d in rows["day_referrers"]], batch_size=2000)
        # New D1 sequences continue on old Postgres too.
        seq_want = {
            "users_user": p["d1seq"].get("people", 0),
            "waitlist_waitlistentry": p["d1seq"].get("waitlist", 0),
            "stats_hit": p["d1seq"].get("hits", 0),
        }
        with connection.cursor() as c:
            for table in ["users_user", "waitlist_waitlistentry", "stats_hit", "pages_projectfile", "pages_projectgrant", "pages_projectalias", "stats_daytotal", "stats_daypage", "stats_dayreferrer"]:
                c.execute(f'SELECT COALESCE(MAX(id), 0) FROM "{table}"')
                top = c.fetchone()[0]
                val = max(int(top), int(seq_want.get(table, 0)))
                if val > 0:
                    c.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)", [table, val])
                else:
                    c.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), 1, false)", [table])

def verify(p):
    rows, store, required, at_once = p["rows"], p["store"], p["required"], p["to"].at_once
    problems = []
    projs = {x["id"]: x for x in rows["projects"]}
    people = {x["id"]: x for x in rows["people"]}
    old_projects = {str(x.id): x for x in Project.objects.all()}
    if set(old_projects) != set(projs): problems.append(f"old Postgres projects {sorted(set(old_projects) ^ set(projs))[:3]} differ from new")
    for p in rows["projects"]:
        old = old_projects.get(p["id"])
        if old is None: continue
        got = old_project(old)
        for k, v in new_project(p).items():
            if got[k] != v: problems.append(f"project {p['id']} {k} is {got[k]!r}, expected {v!r}")
    for p in rows["people"]:
        old = User.objects.filter(pk=p["id"]).first()
        if old is None: problems.append(f"old Postgres missing person {p['id']}"); continue
        for k, v in [("handle", p["handle"]), ("email", p["email"]), ("display_name", p["display_name"]), ("bio", p["bio"]),
                     ("picture_key", p["picture_key"] or ""), ("picture_type", p["picture_type"] or ""),
                     ("is_active", p["off"] == 0)]:
            if getattr(old, k) != v: problems.append(f"person {p['id']} {k} is {getattr(old, k)!r}, expected {v!r}")
        if (str(old.profile_project_id) if old.profile_project_id else None) != p["profile_project"]:
            problems.append(f"person {p['id']} profile_project differs")
    # Files current
    files = current_files(rows)
    old_files = {(str(f.project_id), f.path): f for f in ProjectFile.objects.all()}
    want_files = {(pid, f["path"]): f for pid, flist in files.items() for f in flist}
    if set(old_files) != set(want_files): problems.append("old Postgres file rows differ from new current files")
    for key, f in want_files.items():
        old = old_files.get(key)
        if old is None: continue
        if (old.storage_key, old.size, old.sha256, old.content_type) != (f["key"], f["size"], f["sha256"], f["type"]):
            problems.append(f"old Postgres file {key[0]}/{key[1]} differs from new")
    # Aliases and grants
    old_aliases = {(a.owner_id, a.slug): str(a.project_id) for a in ProjectAlias.objects.all()}
    want_aliases = {(x["person"], x["slug"]): x["project"] for x in rows["aliases"]}
    if old_aliases != want_aliases: problems.append("old Postgres aliases differ from new")
    old_grants = {(str(g.project_id), g.email) for g in ProjectGrant.objects.all()}
    want_grants = {(g["project"], g["email"]) for g in rows["grants"]}
    if old_grants != want_grants: problems.append("old Postgres grants differ from new")
    # Waitlist and stats: every row and field, not only counts.
    old_wait = {w.id: w for w in WaitlistEntry.objects.all()}
    if set(old_wait) != {w["id"] for w in rows["waitlist"]}:
        problems.append("old Postgres waitlist rows differ from new")
    for w in rows["waitlist"]:
        ow = old_wait.get(w["id"])
        if ow is None: continue
        if old_waiting(ow) != new_waiting(w): problems.append(f"old Postgres waitlist row {ow.id} differs from new")
    old_hits = sorted((h.id, h.owner_id, str(h.project_id), h.day.isoformat(), h.path, h.visitor, h.referrer) for h in Hit.objects.all())
    want_hits = sorted((h["id"], h["person"], h["project"], h["day"], h["path"], h["visitor"], h["referrer"]) for h in rows["hits"])
    if old_hits != want_hits: problems.append("old Postgres hits differ from new")
    old_dt = sorted((d.owner_id, str(d.project_id) if d.project_id else "", d.day.isoformat(), d.views, d.visits) for d in DayTotal.objects.all())
    want_dt = sorted((d["person"], d["project"], d["day"], d["views"], d["visits"]) for d in rows["day_totals"])
    if old_dt != want_dt: problems.append("old Postgres day_totals differ from new")
    old_dp = sorted((str(d.project_id), d.day.isoformat(), d.path, d.views, d.visits) for d in DayPage.objects.all())
    want_dp = sorted((d["project"], d["day"], d["path"], d["views"], d["visits"]) for d in rows["day_pages"])
    if old_dp != want_dp: problems.append("old Postgres day_pages differ from new")
    old_dr = sorted((d.owner_id, str(d.project_id) if d.project_id else "", d.day.isoformat(), d.host, d.views, d.visits) for d in DayReferrer.objects.all())
    want_dr = sorted((d["person"], d["project"], d["day"], d["host"], d["views"], d["visits"]) for d in rows["day_referrers"])
    if old_dr != want_dr: problems.append("old Postgres day_referrers differ from new")
    # Storage: every needed new object is in old storage with exactly its bytes.
    def look(key):
        old = old_get(store, key)
        return key, None if old is None else sha(old)
    for key, got in move.together(look, required, at_once):
        if got is None: problems.append(f"old storage missing {key}")
        elif got != required[key]["sha256"]: problems.append(f"old storage {key} has different bytes")
    if problems:
        for x in problems[:30]: print("back: " + x, file=sys.stderr)
        stop(f"verification failed with {len(problems)} differences", 1)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--local", action="store_true"); ap.add_argument("--remote", action="store_true")
    ap.add_argument("--d1"); ap.add_argument("--bucket"); ap.add_argument("--state", default=f"{WORKER}/.cloudflare/state")
    g = ap.add_mutually_exclusive_group(); g.add_argument("--apply", action="store_true"); g.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(); os.umask(0o077)
    if a.apply:
        # The move left the old database read-only. Say so before anything is copied.
        with connection.cursor() as c:
            c.execute("SELECT current_setting('default_transaction_read_only')")
            if c.fetchone()[0] != "off": stop("the old database is still read-only; stop the old app and reset its role first (README.md). Nothing was changed", 1)
    p = plan(a)
    summary = (f"copy {len(p['copies'])} objects; people +{len(p['add_people'])} ~{len(p['upd_people'])}; "
               f"projects +{len(p['add_projects'])} ~{len(p['upd_projects'])} -{len(p['del_projects'])}; "
               f"files +{len(p['add_files'])} ~{len(p['upd_files'])} -{len(p['del_files'])}; "
               f"aliases +{len(p['add_aliases'])} -{len(p['del_aliases'])}; grants +{len(p['add_grants'])} -{len(p['del_grants'])}")
    if not a.apply:
        print("Back dry run: would " + summary + "; old storage objects are never deleted or overwritten; no changes made.")
        return
    apply(p)
    verify(p)
    print(f"Back applied and verified: {summary}; old storage objects were never deleted or overwritten.")

if __name__ == "__main__":
    try: main()
    except move.Failed as e: stop(f"it stopped: {e}")
