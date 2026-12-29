"""The move from the Django vPages to this one, after export.py. Python 3.12 or newer, `cf`, and vSuite-blood next to this project. See README.md here.

    move.py unpack export.tar FOLDER
    move.py build  FOLDER MAPPING.json PLAN [--unmapped=keep] [--missing=skip] [--altered=keep]
    move.py load   PLAN  --local [--state DIR]  |  --remote --d1 ID --bucket NAME
    move.py verify PLAN FOLDER MAPPING.json  (the same as load)  [--old URL [--old-at IP]] [--new URL [--new-at IP]] [--only-pages]
    move.py open   PLAN FOLDER MAPPING.json  (the same as load)  --old-export "COMMAND THAT RUNS export.py FROM STDIN"

It ends with 0 when all is well, 1 when something is different or missing, 2 when it couldn't do its work.
FOLDER and PLAN hold private pages and email addresses. `build` names people and files it has a question about; load and
verify only print numbers, and put the details in a file in PLAN.
"""
import argparse, base64, concurrent.futures, datetime, glob, hashlib, http.client, json, os, re, secrets, shutil, shlex, signal, sqlite3, ssl, subprocess, sys, tarfile, tempfile, threading, time
from urllib.parse import quote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(WORKER)), "vSuite-blood/common/backup"))
from bucket import S3Error, WriteS3, again  # noqa: E402
DEV_D1, DEV_BUCKET = "00000000-0000-4000-8000-000000000000", "vpages-files"
# What History says about the version everyone starts with. app/history_pages.blood knows it too.
MOVED = "Moved from the old vPages"
# D1 takes 100 KB a statement, and Linux 128 KB an argument, which is how a statement gets to `cf`.
MOST_SQL = 90_000
ROWS_AT_ONCE = 4000
# In the order that references allow. Objects come first: a row is there before its bytes, and both before a page needs them.
TABLES = ["objects", "people", "versions", "version_files", "projects", "aliases", "grants", "hits", "day_totals", "day_pages", "day_referrers", "waitlist", "source_sequences"]
# Every moved old table has a Postgres id sequence; these three back ids that still exist in the new schema.
SEQUENCE_TABLES = {"users_user": "people", "waitlist_waitlistentry": "waitlist", "stats_hit": "hits"}
OLD_SEQUENCE_TABLES = ["users_user", "pages_projectalias", "pages_projectfile", "pages_projectgrant", "waitlist_waitlistentry", "stats_hit", "stats_daytotal", "stats_daypage", "stats_dayreferrer"]
def seq_target(seq): return int(seq["last_value"]) - (0 if seq["is_called"] else 1)


def stop(text, code=2): print(text, file=sys.stderr); sys.exit(code)
def read(path):
    with open(path, encoding="utf-8") as f: return json.load(f)
def write(path, data):
    with open(path, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
def secs(iso): return int(datetime.datetime.fromisoformat(iso).timestamp()) if iso else 0
def address(raw): return (raw or "").strip().lower()
MADE = []  # What this run is filling. main() removes it when the run doesn't end well: it has people's data in it.
def own_folder(path, what):
    if os.path.exists(path) and os.listdir(path): stop(f"{path} isn't empty. Give {what} a folder of its own.")
    MADE.append(path)
    os.makedirs(path, mode=0o700, exist_ok=True); os.chmod(path, 0o700)


# --- unpack ------------------------------------------------------------------------------------------------------------

def unpack(a):
    """Returns the export it unpacked."""
    own_folder(a.folder, "the export"); os.mkdir(f"{a.folder}/bytes")
    with tarfile.open(a.tar, "r|*") as tar:
        try:
            for m in tar:
                if not m.isfile() or not re.fullmatch(r"bytes/[0-9a-f]{64}|[a-z_]+\.json", m.name): stop(f"This isn't an export: it has {m.name!r} in it.")
                data = tar.extractfile(m).read()
                if m.name.startswith("bytes/") and hashlib.sha256(data).hexdigest() != m.name[6:]: stop(f"{m.name} was damaged on the way.")
                with open(f"{a.folder}/{m.name}", "wb") as f: f.write(data)
        except tarfile.TarError as e: stop(f"The tar is damaged: {e}")
    if not os.path.exists(f"{a.folder}/export.json"): stop("The tar was cut off: export.json, which is written last, isn't in it.")
    e = Export(a.folder)
    print(f"{sum(e.about['counts'].values())} rows and {len(e.objects)} files, as they were at {e.about['at']}")
    if e.lost: print(f"{len(e.lost)} files were missing in storage already.")
    return e


class Export:
    def __init__(self, folder):
        self.folder, self.about = folder, read(f"{folder}/export.json")
        if self.about["format"] != 1: stop("This export is from another version of export.py.")
        self.rows = {name: read(f"{folder}/{name}.json") for name in self.about["counts"]}
        for name, n in self.about["counts"].items():
            if len(self.rows[name]) != n: stop(f"{name}.json has {len(self.rows[name])} rows and should have {n}.")
        self.objects, self.lost = self.about["objects"], {m["key"]: m for m in self.about["missing"]}
        seq_path = f"{folder}/sequences.json"
        if not os.path.exists(seq_path): stop("The export has no sequences.json; refusing without the old database's sequences.")
        self.sequences = read(seq_path)
        if not isinstance(self.sequences, list) or self.about.get("sequences") != len(self.sequences):
            stop("The export's sequence list is missing or doesn't match its count.")


# --- build -------------------------------------------------------------------------------------------------------------

def mapping_of(path, e, unmapped=None):
    """{handle: {sub, email, admin}} for everyone, or a list of what is wrong with it."""
    said, wrong = read(path), []
    handles = {p["handle"] for p in e.rows["people"]}
    for h, m in said.items():
        if h not in handles: wrong.append(f"{h}: nobody has this handle"); continue
        if set(m) - {"sub", "email", "admin"}: wrong.append(f"{h}: only sub, email and admin mean something")
        if not isinstance(m.get("sub"), str) or not 0 < len(m["sub"]) <= 255 or m["sub"] != m["sub"].strip(): wrong.append(f"{h}: sub has to be the text the sign-in server knows them by")
        if "email" in m and not (isinstance(m["email"], str) and re.fullmatch(r"[^@\s]+@[^@\s]+", m["email"])): wrong.append(f"{h}: that isn't an email address")
        if not isinstance(m.get("admin", False), bool): wrong.append(f"{h}: admin is true or false")
    subs = [m.get("sub") for m in said.values()]
    for h, m in said.items():
        if subs.count(m.get("sub")) > 1: wrong.append(f"{h}: someone else has the same sub")
    none = sorted(handles - set(said))
    if none and unmapped != "keep":
        wrong += [f"{h}: isn't in the mapping" for h in none]
        wrong.append("With --unmapped=keep those people and their pages move too, but nobody can sign in as them.")
    old = [address(p["email"]) for p in e.rows["people"]]
    for p in e.rows["people"]:
        if said.get(p["handle"], {}).get("email") and address(p["email"]) and old.count(address(p["email"])) > 1:
            wrong.append(f"{p['handle']}: someone else had the same old address, so it isn't clear whose shares should follow to the new one")
    if wrong: stop("The mapping isn't right yet:\n  " + "\n  ".join(wrong), 1)
    return said


def new_addresses(e, who):
    """Old address -> new one, for those who get another."""
    return {address(p["email"]): address(who[p["handle"]]["email"]) for p in e.rows["people"] if address(p["email"]) and who.get(p["handle"], {}).get("email")}


def build(a):
    began = time.time()
    e = Export(a.folder); who = mapping_of(a.mapping, e, a.unmapped)
    own_folder(a.plan, "the plan"); os.mkdir(f"{a.plan}/sql")
    r, handle = e.rows, {p["id"]: p["handle"] for p in e.rows["people"]}
    where = {p["id"]: f"{handle[p['owner_id']]}/{p['slug']}" for p in r["projects"]}
    seqs = e.sequences
    seen_seq = {}
    for q in seqs:
        if not isinstance(q, dict) or set(q) != {"table", "name", "last_value", "is_called"} or not isinstance(q["table"], str) or not isinstance(q["name"], str) or not isinstance(q["last_value"], int) or isinstance(q["last_value"], bool) or q["last_value"] < 1 or not isinstance(q["is_called"], bool):
            stop("The export's sequence list has a malformed entry.", 1)
        if q["table"] in seen_seq: stop(f"The export has more than one sequence for {q['table']}.", 1)
        seen_seq[q["table"]] = q
    missing_seq = [t for t in OLD_SEQUENCE_TABLES if t not in seen_seq]
    extra_seq = [t for t in seen_seq if t not in OLD_SEQUENCE_TABLES]
    if missing_seq: stop("The export is missing the sequence for: " + ", ".join(missing_seq), 1)
    if extra_seq: stop("The export has unknown sequences for: " + ", ".join(extra_seq), 1)
    row_top = {
        "users_user": max((x["id"] for x in r["people"]), default=0),
        "waitlist_waitlistentry": max((x["id"] for x in r["waitlist"]), default=0),
        "stats_hit": max((x["id"] for x in r["hits"]), default=0),
    }
    for old_table, new_table in SEQUENCE_TABLES.items():
        target = seq_target(seen_seq[old_table])
        if target < 0 or target < row_top[old_table]:
            stop(f"The sequence for {old_table} ({new_table}) is lower than the highest id {row_top[old_table]}; refusing.", 1)

    # Files that are lost, or aren't what the database says. Neither is decided here.
    lost, altered = [], []
    for f in r["files"]:
        o = e.objects.get(f["storage_key"])
        if o is None: lost.append(f"{where[f['project_id']]}/{f['path']}")
        elif o["size"] != f["size"] or (f["sha256"] and o["sha256"] != f["sha256"]): altered.append(f"{where[f['project_id']]}/{f['path']}")
    lost += [f"the picture of {p['handle']}" for p in r["people"] if p["picture_key"] and p["picture_key"] not in e.objects]
    lost += [f"the preview of {where[p['id']]}" for p in r["projects"] if p["preview_key"] and p["preview_key"] not in e.objects]
    if lost and a.missing != "skip": stop("These are gone from the old storage:\n  " + "\n  ".join(lost) + "\nWith --missing=skip the move leaves them out: such an address says 404 then, where it was a 500.", 1)
    if altered and a.altered != "keep": stop("The bytes of these aren't what the database says (size or SHA-256):\n  " + "\n  ".join(altered) + "\nWith --altered=keep they move as they are in storage.", 1)

    # A real database with the real migrations takes every row first. What it refuses here would have failed halfway into
    # the other one; and what its defaults and triggers make of the rows is what verify expects to find.
    db = sqlite3.connect(":memory:", isolation_level=None); db.execute("PRAGMA foreign_keys = ON")
    for m in sorted(glob.glob(f"{a.migrations}/*.sql")):
        with open(m, encoding="utf-8") as f: db.executescript(f.read())
    columns = {t: [c[1] for c in db.execute(f"PRAGMA table_info({t})")] for t in TABLES}
    rows = {t: [] for t in TABLES}
    def add(table, **values): rows[table].append(values)
    def keep(key, made): add("objects", key=key, made_at=made, check_at=0)

    new, on_people = new_addresses(e, who), []
    projects = {p["id"]: p for p in r["projects"]}
    for p in r["people"]:
        m, has = who.get(p["handle"], {}), p["picture_key"] in e.objects
        if has: keep(p["picture_key"], secs(p["date_joined"]))
        add("people", id=p["id"], sub=m.get("sub"), handle=p["handle"], email=address(m.get("email") or p["email"]), name=f"{p['first_name']} {p['last_name']}".strip(),
            display_name=p["display_name"], bio=p["bio"], picture_key=p["picture_key"] if has else None, picture_type=p["picture_type"] if has else "",
            picture_size=e.objects[p["picture_key"]]["size"] if has else 0, off=int(not p["is_active"]), made_at=secs(p["date_joined"]), admin=int(m.get("admin", False)))
        root = projects.get(p["profile_project_id"])
        # Private ones never were shown there, and here they can't be chosen.
        if root and root["visibility"] == "public" and root["owner_id"] == p["id"]: on_people.append((p["id"], root["id"]))
    files = {}
    for f in r["files"]:
        if f["storage_key"] in e.objects: files.setdefault(f["project_id"], []).append(f)
    # Always the same numbers from the same export, so that loading it again finds its own rows.
    for number, p in enumerate(sorted(r["projects"], key=lambda p: (p["created_at"], p["id"])), 1):
        at, mine = secs(p["updated_at"]), sorted(files.get(p["id"], []), key=lambda f: f["path"])
        for f in mine: keep(f["storage_key"], at)
        drawn, due = p["preview_key"] in e.objects, bool(p["preview_due_at"])
        if drawn: keep(p["preview_key"], secs(p["preview_updated_at"]))
        # HOOK for the previews branch: with its migration a version has a picture of its own. One that the old site was
        # about to replace shows an older page, so that is the project's for now, but not this version's.
        picture = {"picture_key": p["preview_key"] if drawn and not due else None} if "picture_key" in columns["versions"] else {}
        add("versions", id=number, project=p["id"], person=p["owner_id"], number=1, made_at=at, client=MOVED, files=len(mine), bytes=sum(e.objects[f["storage_key"]]["size"] for f in mine),
            changes=json.dumps({"added": [f["path"] for f in mine], "changed": [], "removed": []}, ensure_ascii=False, separators=(",", ":")), **picture)
        for f in mine:
            o = e.objects[f["storage_key"]]
            add("version_files", version=number, path=f["path"], key=f["storage_key"], size=o["size"], sha256=o["sha256"], type=f["content_type"], upload=None)
        add("projects", id=p["id"], person=p["owner_id"], slug=p["slug"], title=p["title"], visibility=p["visibility"], current=number, made_at=secs(p["created_at"]), updated_at=at,
            preview_key=p["preview_key"] if drawn else None, preview_type=p["preview_content_type"] if drawn else "", preview_at=secs(p["preview_updated_at"]) if drawn else 0, preview_due_at=at if due or not drawn else 0)
    for x in r["aliases"]: add("aliases", person=x["owner_id"], slug=x["slug"], project=x["project_id"])
    for project, email in sorted({(g["project_id"], new.get(address(g["email"]), address(g["email"]))) for g in r["grants"]}): add("grants", project=project, email=email)
    for h in r["hits"]: add("hits", id=h["id"], person=h["owner_id"], project=h["project_id"], day=h["day"], path=h["path"], visitor=h["visitor"], referrer=h["referrer"])
    for d in r["day_totals"]: add("day_totals", person=d["owner_id"], project=d["project_id"] or "", day=d["day"], views=d["views"], visits=d["visits"])
    for d in r["day_pages"]: add("day_pages", project=d["project_id"], day=d["day"], path=d["path"], views=d["views"], visits=d["visits"])
    for d in r["day_referrers"]: add("day_referrers", person=d["owner_id"], project=d["project_id"] or "", day=d["day"], host=d["host"], views=d["views"], visits=d["visits"])
    # The same SHA-256 of the link that was sent, which is written in hex there and in base64 here.
    for w in r["waitlist"]: add("waitlist", id=w["id"], email=address(w["email"]), username=w["preferred_username"], provider=w["provider"], hash=base64.urlsafe_b64encode(bytes.fromhex(w["token_hash"])).rstrip(b"=").decode(), made_at=secs(w["created_at"]),
        confirmed_at=secs(w["confirmed_at"]), confirm_by=secs(w["confirm_expires_at"]), invited_at=secs(w["invited_at"]))
    for q in seqs: add("source_sequences", name=q["name"], table_name=q["table"], last_value=q["last_value"], is_called=1 if q["is_called"] else 0)

    keys = {t: [c[1] for c in sorted(db.execute(f"PRAGMA table_info({t})"), key=lambda c: c[5]) if c[5]] for t in TABLES}
    batches, text, parts = [], "", []
    def flush():
        nonlocal text, parts
        if not text: return
        name = f"{len(batches) + 1:04}.sql"
        with open(f"{a.plan}/sql/{name}", "w", encoding="utf-8") as f: f.write(text)
        batches.append({"file": name, "parts": parts}); text, parts = "", []
    def put(statement, part):
        nonlocal text
        try: db.execute(statement)
        except sqlite3.Error as err: stop(f"The new database doesn't take these rows of {part[0]}: {err}", 1)
        if len((text + statement).encode()) > MOST_SQL: flush()
        text += statement + ";\n"; parts.append(part)
    for t in TABLES:
        # By key, and so in the order that they are read back in.
        rows[t].sort(key=lambda row: [row[k] for k in keys[t]])
        at = 0
        while at < len(rows[t]):
            cols = list(rows[t][at]); head = f"INSERT INTO {t} ({', '.join(cols)}) VALUES "; tail = f" ON CONFLICT ({', '.join(keys[t])}) DO NOTHING"
            size, values = len(head) + len(tail), []
            for row in rows[t][at:]:
                v = f"({', '.join(literal(row[c]) for c in cols)})"; size += len(v.encode()) + 2
                if values and size > MOST_SQL: break
                values.append(v)
            if len((head + values[0] + tail).encode()) > MOST_SQL: stop(f"One row of {t} is too large for D1.", 1)
            put(head + ", ".join(values) + tail, [t, at, at + len(values)]); at += len(values)
        if t == "objects": flush()
    # Last, since the two refer to each other.
    for i in range(0, len(on_people), 500):
        put("UPDATE people SET profile_project = CASE id " + " ".join(f"WHEN {p} THEN {literal(x)}" for p, x in on_people[i:i + 500]) + f" END WHERE id IN ({', '.join(str(p) for p, _ in on_people[i:i + 500])}) AND profile_project IS NULL", ["people", -1, -1])
    flush()
    bad = db.execute("PRAGMA foreign_key_check").fetchall()
    if bad: stop(f"{len(bad)} rows refer to something that isn't there, the first in {bad[0][0]}.", 1)

    done = {t: {"columns": columns[t], "key": keys[t], "rows": [list(x) for x in db.execute(f"SELECT {', '.join(columns[t])} FROM {t} ORDER BY {', '.join(keys[t])}")]} for t in TABLES}
    os.mkdir(f"{a.plan}/bytes"); objects = []
    for (key, *_) in done["objects"]["rows"]:
        o = e.objects[key]; src, to = f"{a.folder}/bytes/{o['sha256']}", f"{a.plan}/bytes/{o['sha256']}"
        if not os.path.exists(to): shutil.copyfile(src, to)
        with open(to, "rb") as f: data = f.read()
        if hashlib.sha256(data).hexdigest() != o["sha256"]: stop(f"bytes/{o['sha256']} was changed since the export.")
        objects.append({"key": key, **o, "md5": hashlib.md5(data).hexdigest()})
    write(f"{a.plan}/plan.json", {"format": 1, "export_at": e.about["at"], "tables": done, "batches": batches, "objects": objects, "stored": stored(done), "lost": lost, "altered": altered, "sequences": seqs})

    print("rows: " + ", ".join(f"{len(done[t]['rows'])} {t}" for t in TABLES))
    print(f"{len(batches)} pieces of SQL, {len(objects)} objects of {sum(o['size'] for o in objects)} bytes ({time.time() - began:.1f} s)")
    if lost: print(f"left out: {len(lost)} files that were gone already")
    if altered: print(f"moved as they are: {len(altered)} files that aren't what the old database says")
    nobody = [h for h in handle.values() if h not in who]
    if nobody: print(f"nobody can sign in as: {', '.join(sorted(nobody))}")
    admins = {h for h, m in who.items() if m.get("admin")}; before = set(e.about["admins"]) & set(handle.values())
    if admins != before: print(f"NOTE: admins were {', '.join(sorted(before)) or 'nobody'} and will be {', '.join(sorted(admins)) or 'nobody'}")


def literal(v):
    if v is None: return "NULL"
    if isinstance(v, int): return str(int(v))
    return "'" + v.replace("'", "''") + "'"


def stored(tables):
    """What each person's pages take up, counted as the app does: every object once."""
    t = {name: [dict(zip(x["columns"], row)) for row in x["rows"]] for name, x in tables.items() if name in ("versions", "version_files", "people", "projects")}
    owner, live, out = {v["id"]: v["person"] for v in t["versions"]}, {p["current"] for p in t["projects"]}, {p["id"]: {} for p in t["people"]}
    for f in t["version_files"]:
        if f["version"] in live and owner.get(f["version"]) in out: out[owner[f["version"]]][f["key"]] = f["size"]
    return {str(p): sum(x.values()) for p, x in out.items()}


# --- the place it goes to ----------------------------------------------------------------------------------------------

def parse_cf_json(raw, what):
    if not isinstance(raw, (bytes, bytearray)):
        raise Failed(f"{what}: output is not bytes")
    if not raw.strip():
        raise Failed(f"{what}: no output (refusing to treat it as no rows)")
    try: text = raw.decode("utf-8")
    except UnicodeDecodeError as e: raise Failed(f"{what}: output is not UTF-8: {e}")
    try: return json.loads(text)
    except Exception as e: raise Failed(f"{what}: output is not one JSON document: {e}")


class Failed(Exception): pass


class Target:
    """D1 by `cf`, and R2 by its S3 address, several files at a time: `cf` starts a program for each. Only on this computer, and
    without R2_ENDPOINT, `cf` does the files too."""
    def __init__(self, a, files=False):
        if a.local == a.remote: stop("Say where: --local, or --remote with --d1 and --bucket.")
        if a.remote and not (a.d1 and a.bucket): stop("--remote needs --d1 ID and --bucket NAME.")
        if a.local and (a.d1 or a.bucket): stop("--d1 and --bucket are for --remote.")
        if a.remote and a.d1 == DEV_D1: stop("That is the id of the local database.")
        self.d1, self.bucket = a.d1 or DEV_D1, a.bucket or DEV_BUCKET
        self.more = ["--local", "--persist-to", os.path.abspath(a.state)] if a.local else []
        self.env = {**os.environ, **({"VPAGES_DEV": "1"} if a.local else {})}
        if a.local: self.env.pop("CLOUDFLARE_API_TOKEN", None)
        said = [os.environ.get(f"R2_{k}") for k in ("ENDPOINT", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")]
        if files and not all(said) and (a.remote or any(said)): stop("The files go over R2's S3 address: set R2_ENDPOINT, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY, a temporary token for this one bucket (README.md).")
        self.s3 = WriteS3(*said) if files and all(said) else None
        self.at_once = getattr(a, "at_once", None) or (16 if self.s3 else 6)

    def cf(self, *args, sql=False):
        wait = 1
        for left in range(5, -1, -1):
            # Now and then one of several local ones never ends. All of these can be done twice.
            try: r = subprocess.run([os.environ.get("VPAGES_CF") or f"{WORKER}/node_modules/.bin/cf", *args, *self.more], cwd=WORKER, env=self.env, capture_output=True, timeout=20 if self.more else 120)
            except subprocess.TimeoutExpired: why = "no answer"
            else:
                if r.returncode == 0: return r.stdout, r.stderr
                why = (r.stderr + r.stdout).decode("utf-8", "replace").strip()
                status = re.search(r'"status":\s*(\d+)', why)
                # What the database itself refuses, it will refuse again. The rest may be a full line, or a bad moment.
                if re.search(r"SQLITE_(?!BUSY)|constraint failed|no such|syntax error", why) or (status and int(status[1]) in (400, 401, 403, 404)): break
                # Cloudflare takes 1200 requests in five minutes, about as many as a move makes, and then none for as long.
                if status and int(status[1]) == 429: wait = 65
            if left: time.sleep(wait); wait = 1 if self.more else min(wait * 2, 60)
        # Never the SQL itself: it has people's data in it.
        raise Failed(f"cf {' '.join(args[:3])}: {re.sub(r'\s+', ' ', why)[:300]}")

    def sql(self, text):
        out, _ = self.cf("d1", "raw", self.d1, "--sql", text)
        got = parse_cf_json(out, "cf d1 raw")
        if not isinstance(got, list) or not got:
            raise Failed("cf d1 raw: expected a non-empty array of result objects")
        for item in got:
            if not isinstance(item, dict) or item.get("success") is not True:
                raise Failed("cf d1 raw: a statement did not answer with success true")
            res = item.get("results")
            if not isinstance(res, dict) or not isinstance(res.get("rows"), list):
                raise Failed("cf d1 raw: result has no rows array")
            for row in res["rows"]:
                if not isinstance(row, list):
                    raise Failed("cf d1 raw: a row is not an array")
        # Of several statements the local one only gives the last one's rows, so nothing here asks for more than that.
        return got[-1]["results"]["rows"]

    def batch(self, statements):
        """One D1 batch: all statements commit together or none do. Each is a plain SQL string."""
        if not statements:
            raise Failed("empty D1 batch")
        payload = json.dumps([{"sql": q} for q in statements], ensure_ascii=False)
        out, _ = self.cf("d1", "raw", self.d1, "--batch", payload)
        got = parse_cf_json(out, "cf d1 raw --batch")
        if not isinstance(got, list) or len(got) != len(statements):
            raise Failed(f"cf d1 raw --batch: expected {len(statements)} result objects, got {len(got) if isinstance(got, list) else 'not a list'}")
        for item in got:
            if not isinstance(item, dict) or item.get("success") is not True:
                raise Failed("cf d1 raw --batch: a statement did not answer with success true")
            res = item.get("results")
            if not isinstance(res, dict) or not isinstance(res.get("rows"), list):
                raise Failed("cf d1 raw --batch: result has no rows array")
        return got

    def tables(self):
        return [r[0] for r in self.sql("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]

    def rows(self, table, columns, key):
        """All of them, by key, a page at a time."""
        out, after, spot = [], "", [columns.index(k) for k in key]
        while True:
            page = self.sql(f"SELECT {', '.join(columns)} FROM {table}{after} ORDER BY {', '.join(key)} LIMIT {ROWS_AT_ONCE}")
            out += page
            if len(page) < ROWS_AT_ONCE: return out
            after = f" WHERE ({', '.join(key)}) > ({', '.join(literal(page[-1][i]) for i in spot)})"

    def objects(self):
        """{key: (size, MD5)}"""
        if self.s3: return {o["key"]: (o["size"], o["etag"]) for o in self.over_s3(lambda: self.s3.list_all(self.bucket))}
        out, cursor = {}, None
        while True:
            body, note = self.cf("r2", "objects", "list", "--bucket-name", self.bucket, "--per-page", "1000", *(["--cursor", cursor] if cursor else []))
            page = parse_cf_json(body, "cf r2 objects list")
            if not isinstance(page, list):
                raise Failed("cf r2 objects list: output is not a JSON array")
            for o in page:
                if not isinstance(o, dict):
                    raise Failed("cf r2 objects list: an object entry is not an object")
                key, size, etag = o.get("key"), o.get("size"), o.get("etag")
                if not isinstance(key, str) or not key or not isinstance(size, int) or isinstance(size, bool) or size < 0 or not isinstance(etag, str):
                    raise Failed("cf r2 objects list: an object entry is missing key, size or etag")
                out[key] = (size, etag.strip('"'))
            note_text = note.decode("utf-8", "replace") if isinstance(note, (bytes, bytearray)) else str(note)
            lines = [line.strip() for line in note_text.split("\n") if line.strip().startswith("result_info:")]
            if len(lines) != 1:
                raise Failed("cf r2 objects list: result_info is missing or repeated")
            try: info = json.loads(lines[0][len("result_info:"):].strip())
            except Exception as e: raise Failed(f"cf r2 objects list: result_info is not JSON: {e}")
            if not isinstance(info, dict): raise Failed("cf r2 objects list: result_info is not an object")
            trunc = info.get("is_truncated")
            if isinstance(trunc, bool): truncated = trunc
            elif isinstance(trunc, str) and trunc.lower() in ("true", "false"): truncated = trunc.lower() == "true"
            else: raise Failed("cf r2 objects list: result_info has no true/false is_truncated")
            if not truncated: return out
            nxt = info.get("cursor") or info.get("next_cursor")
            if not isinstance(nxt, str) or not nxt:
                raise Failed("cf r2 objects list: truncated result has no cursor")
            if nxt == cursor:
                raise Failed("cf r2 objects list: a repeated cursor does not make progress")
            cursor = nxt

    def over_s3(self, work):
        try: return again(work)
        except (S3Error, OSError, http.client.HTTPException) as e: raise Failed(f"R2 over S3: {e}")

    def put(self, key, path):
        if self.s3:
            with open(path, "rb") as f: data = f.read()
            return self.over_s3(lambda: self.s3.put(self.bucket, key, data, len(data), hashlib.sha256(data).hexdigest(), "application/octet-stream"))
        # `cf` takes no empty file, but it does take no text.
        self.cf("r2", "objects", "put", key, "--bucket-name", self.bucket, *(["--file", path] if os.path.getsize(path) else ["--body", ""]), "--content-type", "application/octet-stream")
    def get(self, key):
        if self.s3:
            got = self.over_s3(lambda: self.s3.get(self.bucket, key))
            if got is None: raise Failed(f"{key} isn't in the bucket")
            return got["bytes"]
        return self.cf("r2", "objects", "get", key, "--bucket-name", self.bucket)[0]


def together(work, items, n):
    with concurrent.futures.ThreadPoolExecutor(n) as pool:
        jobs = [pool.submit(work, i) for i in items]
        try:
            for j in concurrent.futures.as_completed(jobs): yield j.result()
        except BaseException:
            for j in jobs: j.cancel()
            raise


def read_target(to, plan):
    """Every row there is, and what is wrong with the tables themselves."""
    there, wrong = to.tables(), []
    ours = [t for t in there if not t.startswith(("sqlite_", "_cf_", "d1_"))]
    for t in TABLES:
        if t not in ours: wrong.append(f"{t}: the table isn't there. Apply the migrations first")
    if wrong: return {}, wrong
    info = to.sql(f"SELECT m.name, c.cid, c.name FROM sqlite_master m, pragma_table_info(m.name) c WHERE m.type = 'table' AND m.name IN ({', '.join(map(literal, TABLES))})")
    for t in TABLES:
        if [c[2] for c in sorted(info, key=lambda c: c[1]) if c[0] == t] != plan["tables"][t]["columns"]: wrong.append(f"{t}: other columns than the plan was built for. Build it again with these migrations")
    if wrong: return {}, wrong
    rest = [t for t in ours if t not in TABLES]
    if rest:
        for t, n in zip(rest, to.sql("SELECT " + ", ".join(f"(SELECT COUNT(*) FROM {t})" for t in rest))[0]):
            if n: wrong.append(f"{t}: {n} rows, and the move brings none")
    rows = dict(together(lambda t: (t, to.rows(t, plan["tables"][t]["columns"], plan["tables"][t]["key"])), TABLES, 4))
    return rows, wrong


def differences(plan, rows, halfway=False):
    """[(table, key, what)] between the plan and what is there. `halfway`: rows that are still to come are fine."""
    out = []
    for t in TABLES:
        x = plan["tables"][t]; cols = x["columns"]; spot = [cols.index(k) for k in x["key"]]
        want, have = ({tuple(r[i] for i in spot): r for r in list_} for list_ in (x["rows"], rows[t]))
        for k, r in have.items():
            if k not in want: out.append((t, k, "isn't from this move")); continue
            for c, a, b in zip(cols, want[k], r):
                if a == b and type(a) is type(b): continue
                if halfway and (t, c, b) == ("people", "profile_project", None): continue
                out.append((t, k, f"{c} is {b!r} and should be {a!r}"))
        if not halfway: out += [(t, k, "is missing") for k in want if k not in have]
    return out


# --- load --------------------------------------------------------------------------------------------------------------

def plan_of(folder):
    p = read(f"{folder}/plan.json")
    if p["format"] != 1: stop("This plan is from another version of move.py.")
    return p


def refuse(a, what, list_):
    path = f"{a.plan}/refused.txt"
    with open(path, "w", encoding="utf-8") as f: f.writelines(f"{x}\n" for x in list_)
    stop(f"{what} Nothing was written. {len(list_)} reasons are in {path}.", 1)


def guard_of(to):
    rows = to.sql("SELECT opened_at, closed_at FROM move_guard WHERE id = 1 LIMIT 1")
    return rows[0] if rows else None


def refuse_if_opened(to, what):
    try: g = guard_of(to)
    except Failed as e:
        # A database without the guard migration is reported by read_target with the other missing tables.
        if "no such table" in str(e): return
        raise
    if g is not None and g[0]:
        stop(f"The new vPages has been opened for use at {g[0]}; refusing to {what} again. No force option exists.", 1)


def when_text():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


def still_the_same(a):
    """Exports the live old database once more, here and now, and stops unless it is read-only and still what was moved.
    Someone may have published after the export in a.folder, or that may be the one of a rehearsal."""
    e = Export(a.folder)
    with tempfile.TemporaryDirectory(prefix="live-", dir=a.plan) as t:
        # Only an export.py that runs now can give this back. A tar from before can't, however alike it is.
        asked = secrets.token_hex(16)
        with open(f"{HERE}/export.py", "rb") as program, open(f"{t}/live.tar", "wb") as tar:
            r = subprocess.run(shlex.split(a.old_export), input=f'ASKED = "{asked}"\n'.encode() + program.read(), stdout=tar, stderr=subprocess.PIPE)
        if r.returncode: stop(f"The old database couldn't be exported, so nothing was opened: {r.stderr.decode('utf-8', 'replace').strip()[-500:]}")
        live = unpack(argparse.Namespace(tar=f"{t}/live.tar", folder=f"{t}/live"))
        if live.about.get("asked") != asked:
            age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(live.about["at"])).total_seconds()
            stop(f"--old-export gave an export that was made earlier, at {live.about['at']} ({age / 60:.0f} minutes ago), not one of the old database as it is now. It has to run the export.py that it gets on stdin. Nothing was opened.", 1)
        if live.about.get("read_only") is not True: stop("The old database still takes changes. Make it read-only first (README.md); nothing was opened.", 1)
        other = [n for n in sorted({*e.rows, *live.rows}) if e.rows.get(n) != live.rows.get(n)]
        if live.objects != e.objects or live.lost != e.lost: other.append("the files in storage")
        if live.sequences != e.sequences: other.append("sequences")
        print(f"compared with {live.about.get('database') or 'the old database'} as it was at {live.about['at']}")
        if other: stop(f"The old site changed after the export that was moved: {', '.join(other)}. Nothing was opened. Export, build and load again (README.md).", 1)


def open_app(a):
    # Explicitly open only after the full data verification passes itself; no force flag.
    if a.only_pages: stop("open compares everything; --only-pages is for verify.")
    to = Target(a)
    g = guard_of(to)
    if g is not None and g[0]:
        stop(f"The new vPages has been opened for use at {g[0]}; refusing to open it again.", 1)
    verify(a)
    # Last, so that nothing can change between this and opening.
    still_the_same(a)
    g = guard_of(to)
    if g is not None and g[0]:
        stop(f"The new vPages was opened while this was verifying at {g[0]}; refusing to open it again.", 1)
    now = when_text()
    to.sql(f"INSERT INTO move_guard (id, opened_at) VALUES (1, {literal(now)})")
    g = guard_of(to)
    if g is None or g[0] != now:
        stop("The open marker could not be confirmed.", 2)
    print(f"Opened vPages at {now}; the Worker now serves it.")


def qident(name):
    return '"' + name.replace('"', '""') + '"'

# Every table that holds app state, except move_guard itself. Read from sqlite_master at close time, so
# tables added by later migrations are covered without a fixed list. A BEFORE trigger on each write
# event aborts with one message that the Worker turns into its ordinary 503.
GUARD_PREFIX = "_vpages_closed_"

def guard_tables(to):
    rows = to.sql("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    return [r[0] for r in rows if r[0] != "move_guard" and not r[0].startswith(("sqlite_", "_cf_", "d1_"))]

def guard_trigger_rows(to):
    return [r[0] for r in to.sql("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE %s ORDER BY name" % literal(GUARD_PREFIX + "%"))]

def guard_triggers(tables):
    out = []
    for t in tables:
        table, name = qident(t), qident(t)
        for op, tag in (("INSERT", "ins"), ("UPDATE", "upd"), ("DELETE", "del")):
            trg = qident(f"{GUARD_PREFIX}{tag}_{t}")
            out.append(f"CREATE TRIGGER IF NOT EXISTS {trg} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT, 'app is closed'); END")
    return out

def drop_guard_triggers(to):
    return [f"DROP TRIGGER IF EXISTS {qident(n)}" for n in guard_trigger_rows(to)]

def close_app(a):
    to = Target(a)
    g = guard_of(to)
    if g is None or not g[0]:
        stop("The new vPages has not been opened yet; refusing to close it.", 1)
    was = g[1]
    now = was or when_text()
    # One atomic batch: the closed marker and every guard trigger together. IF NOT EXISTS makes
    # repeating close (also after lost output) harmless, and also adds guards for a new table.
    to.batch([f"UPDATE move_guard SET closed_at = COALESCE(closed_at, {literal(now)}) WHERE id = 1 AND opened_at IS NOT NULL"] + guard_triggers(guard_tables(to)))
    g = guard_of(to)
    if g is None or not g[1]:
        stop("The closed marker could not be confirmed.", 2)
    if was:
        print(f"vPages is already closed at {was}")
        return
    print(f"Closed vPages at {g[1]}; the Worker answers 503 again and its jobs do nothing.")

def reopen_app(a):
    to = Target(a)
    g = guard_of(to)
    if g is None or not g[0]:
        stop("The new vPages has not been opened yet; refusing to reopen it.", 1)
    was_closed = bool(g[1])
    # One atomic batch: clear the marker and drop every guard trigger by our own prefix. Existing
    # app triggers and tables are untouched. Idempotent, including after a lost answer.
    statements = ["UPDATE move_guard SET closed_at = NULL WHERE id = 1 AND opened_at IS NOT NULL"] + drop_guard_triggers(to)
    to.batch(statements)
    g = guard_of(to)
    if g is None or not g[0] or g[1]:
        stop("The open marker could not be confirmed after reopen.", 2)
    left = guard_trigger_rows(to)
    if left:
        stop(f"Reopen left guard triggers behind: {', '.join(left[:5])}", 2)
    if was_closed:
        print(f"Reopened vPages at {when_text()}; the Worker serves it again.")
    else:
        print("vPages is already open.")


def apply_sequences(a, to, plan):
    seqs = plan.get("sequences")
    if not isinstance(seqs, list) or not seqs:
        stop("The plan has no old sequences; build it again from an export that has them.", 1)
    by = {q["table"]: q for q in seqs if isinstance(q, dict) and "table" in q}
    want = {}
    for old_table, new_table in SEQUENCE_TABLES.items():
        q = by.get(old_table)
        if q is None: stop(f"The plan is missing the sequence for {old_table} ({new_table}).", 1)
        want[new_table] = (seq_target(q), old_table)
    # One question, one batch and one look, since every one of them starts `cf`.
    tops = to.sql("SELECT " + ", ".join(f"(SELECT COALESCE(MAX(id), 0) FROM {t})" for t in want))[0]
    for (t, (target, old_table)), top in zip(want.items(), tops):
        if target < top: stop(f"The sequence for {old_table} ({t}) is lower than the highest id {top}; refusing.", 1)
    there = lambda: dict(map(tuple, to.sql("SELECT name, seq FROM sqlite_sequence")))
    have = there(); change = {t: target for t, (target, _) in want.items() if have.get(t, 0) != target}
    if not change: return
    to.batch([x for t, target in change.items() for x in (f"DELETE FROM sqlite_sequence WHERE name = {literal(t)}", f"INSERT INTO sqlite_sequence (name, seq) VALUES ({literal(t)}, {target})")])
    have = there()
    for t, target in change.items():
        if have.get(t) != target: stop(f"Could not set the {t} sequence to {target}.", 2)


def load(a):
    plan, to, began = plan_of(a.plan), Target(a, files=True), time.time()
    refuse_if_opened(to, "load")
    rows, wrong = read_target(to, plan)
    if wrong: refuse(a, "The database isn't ready for this.", wrong)
    other = differences(plan, rows, halfway=True)
    if other: refuse(a, "The database has something else in it than this move.", [f"{t} {k}: {what}" for t, k, what in other])
    have, known = to.objects(), {o["key"]: o for o in plan["objects"]}
    strange = [k for k in have if k not in known]
    if strange: refuse(a, "The bucket has something else in it than this move.", strange)
    changed = [f"{o['key']}: the bucket already has {have[o['key']][0]} bytes with MD5 {have[o['key']][1]}, and this move needs {o['size']} with {o['md5']}; refusing to overwrite it" for o in plan["objects"] if o["key"] in have and have[o["key"]] != (o["size"], o["md5"])]
    if changed: refuse(a, "The bucket has different bytes at a key this move names.", changed)
    print(f"looked at what is there: {sum(map(len, rows.values()))} rows, {len(have)} objects ({time.time() - began:.1f} s)", flush=True)

    keys = {t: {tuple(r[plan["tables"][t]["columns"].index(k)] for k in plan["tables"][t]["key"]) for r in rows[t]} for t in TABLES}
    def there(t, at, end):
        x = plan["tables"][t]; spot = [x["columns"].index(k) for k in x["key"]]
        if at < 0: i = x["columns"].index("profile_project"); return len(rows[t]) == len(x["rows"]) and all(r[i] == w[i] for r, w in zip(rows[t], x["rows"]))
        return all(tuple(r[i] for i in spot) in keys[t] for r in x["rows"][at:end])
    def run(batches):
        n = 0
        for b in batches:
            if all(there(*p) for p in b["parts"]): continue
            with open(f"{a.plan}/sql/{b['file']}", encoding="utf-8") as f: to.sql(f.read())
            n += 1
        return n
    first = [b for b in plan["batches"] if b["parts"][0][0] == "objects"]
    began, n = time.time(), run(first)
    missing = [o for o in plan["objects"] if o["key"] not in have]
    done = 0
    for _ in together(lambda o: to.put(o["key"], os.path.abspath(f"{a.plan}/bytes/{o['sha256']}")), missing, to.at_once):
        done += 1
        if done % 100 == 0: print(f"  {done} of {len(missing)} files", flush=True)
    print(f"files: {len(missing)} sent, {len(known) - len(missing)} were there ({time.time() - began:.1f} s)", flush=True)
    began = time.time(); n += run([b for b in plan["batches"] if b not in first])
    print(f"rows: {n} of {len(plan['batches'])} pieces of SQL were needed ({time.time() - began:.1f} s)")
    apply_sequences(a, to, plan)
    print("Loaded. Now verify it.")


# --- verify ------------------------------------------------------------------------------------------------------------

def against_export(e, who, tables, objects):
    """The same question without build's help: does what is there mean what Django's rows meant? `objects` is key -> SHA-256
    of the bytes that are really in the bucket."""
    t = {n: [dict(zip(x["columns"], r)) for r in x["rows"]] for n, x in tables.items()}
    new, r = new_addresses(e, who), e.rows
    sha = lambda key: e.objects.get(key, {}).get("sha256")
    slug = {p["id"]: p["slug"] for p in r["projects"] if p["visibility"] == "public"}
    now = {p["current"]: p["id"] for p in t["projects"]}
    at_root = {p["id"]: p["slug"] for p in t["projects"]}
    pairs = {
        "people": ([(p["id"], p["handle"], who.get(p["handle"], {}).get("sub"), address(who.get(p["handle"], {}).get("email") or p["email"]), bool(who.get(p["handle"], {}).get("admin")), p["display_name"], p["bio"], p["is_active"], secs(p["date_joined"]), sha(p["picture_key"]), slug.get(p["profile_project_id"])) for p in r["people"]],
                   [(p["id"], p["handle"], p["sub"], p["email"], p["admin"] == 1, p["display_name"], p["bio"], p["off"] == 0, p["made_at"], objects.get(p["picture_key"]), at_root.get(p["profile_project"])) for p in t["people"]]),
        "projects": ([(p["id"], p["owner_id"], p["slug"], p["title"], p["visibility"], secs(p["created_at"]), secs(p["updated_at"]), sha(p["preview_key"])) for p in r["projects"]],
                     [(p["id"], p["person"], p["slug"], p["title"], p["visibility"], p["made_at"], p["updated_at"], objects.get(p["preview_key"])) for p in t["projects"]]),
        "history": ([(p["id"], 1, secs(p["updated_at"]), MOVED) for p in r["projects"]], [(v["project"], v["number"], v["made_at"], v["client"]) for v in t["versions"]]),
        "files": ([(f["project_id"], f["path"], sha(f["storage_key"]), sha(f["storage_key"]), e.objects[f["storage_key"]]["size"], f["content_type"]) for f in r["files"] if f["storage_key"] in e.objects],
                  [(now.get(f["version"]), f["path"], f["sha256"], objects.get(f["key"]), f["size"], f["type"]) for f in t["version_files"]]),
        "former addresses": ([(x["owner_id"], x["slug"], x["project_id"]) for x in r["aliases"]], [(x["person"], x["slug"], x["project"]) for x in t["aliases"]]),
        "shares": ({(g["project_id"], new.get(address(g["email"]), address(g["email"]))) for g in r["grants"]}, [(g["project"], g["email"]) for g in t["grants"]]),
        "waitlist": ([(w["id"], address(w["email"]), w["preferred_username"], w["provider"], w["token_hash"], *(secs(w[k]) for k in ("created_at", "confirmed_at", "confirm_expires_at", "invited_at"))) for w in r["waitlist"]],
                     [(w["id"], w["email"], w["username"], w["provider"], base64.urlsafe_b64decode(w["hash"] + "=" * (-len(w["hash"]) % 4)).hex(), w["made_at"], w["confirmed_at"], w["confirm_by"], w["invited_at"]) for w in t["waitlist"]]),
        "views today": ([(h["owner_id"], h["project_id"], h["day"], h["path"], h["visitor"], h["referrer"]) for h in r["hits"]], [(h["person"], h["project"], h["day"], h["path"], h["visitor"], h["referrer"]) for h in t["hits"]]),
        "stats by day": ([(d["owner_id"], d["project_id"] or "", d["day"], d["views"], d["visits"]) for d in r["day_totals"]], [(d["person"], d["project"], d["day"], d["views"], d["visits"]) for d in t["day_totals"]]),
        "stats by page": ([(d["project_id"], d["day"], d["path"], d["views"], d["visits"]) for d in r["day_pages"]], [(d["project"], d["day"], d["path"], d["views"], d["visits"]) for d in t["day_pages"]]),
        "stats by referrer": ([(d["owner_id"], d["project_id"] or "", d["day"], d["host"], d["views"], d["visits"]) for d in r["day_referrers"]], [(d["person"], d["project"], d["day"], d["host"], d["views"], d["visits"]) for d in t["day_referrers"]]),
    }
    out = []
    for name, (old, now_) in pairs.items():
        left = {}
        for x in old: left[x] = left.get(x, 0) + 1
        for x in now_: left[x] = left.get(x, 0) - 1
        out += [(name, x[:2], f"{'only in the export' if n > 0 else 'not in the export'}: {x!r}") for x, n in left.items() if n]
    size, owner = {}, {p["id"]: p["owner_id"] for p in r["projects"]}
    for f in r["files"]:
        if f["storage_key"] in e.objects: size[owner[f["project_id"]]] = size.get(owner[f["project_id"]], 0) + e.objects[f["storage_key"]]["size"]
    have = stored(tables)
    out += [("storage", p["id"], f"{have.get(str(p['id']))} bytes, and {size.get(p['id'], 0)} before") for p in r["people"] if have.get(str(p["id"])) != size.get(p["id"], 0)]
    return out


class Site:
    """The old or the new vPages from outside, as someone without an account."""
    def __init__(self, url, at=None):
        u = urlsplit(url); self.scheme, self.host, self.at = u.scheme, u.netloc, at
        if u.scheme not in ("http", "https") or not u.netloc or u.path.strip("/"): stop(f"{url}: an address like https://vpages.site is needed.")
        self.mine = threading.local()

    def get(self, handle, path):
        host = f"{handle}.{self.host}"; name, _, port = host.partition(":")
        # Browsers know that these are this computer. Not every resolver does.
        ip = self.at or ("127.0.0.1" if name.endswith("localhost") else name)
        open_ = self.mine.__dict__.setdefault("open", {})
        for last in (False, True):
            c = open_.pop(host, None)
            if c is None:
                c = http.client.HTTPConnection(ip, int(port or 80), timeout=60) if self.scheme == "http" else Named(name, int(port or 443), ip)
            try:
                c.request("GET", path, headers={"host": host, "user-agent": "vpages-move-check (bot)", "accept-encoding": "identity"})
                r = c.getresponse(); body = r.read(); open_[host] = c
                return r.status, {k.lower(): v for k, v in r.getheaders()}, body
            except (OSError, http.client.HTTPException):
                c.close()
                if last: raise


class Named(http.client.HTTPSConnection):
    """TLS for `name`, wherever that is: after the switch the old site is only at its IP address. A server that is asked there,
    past the proxy in front of it, may have a certificate that only the proxy trusts. Nothing secret is sent or asked for."""
    def __init__(self, name, port, ip):
        context = ssl.create_default_context()
        if ip != name: context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
        super().__init__(name, port, timeout=60, context=context); self.ip = ip
    def connect(self):
        import socket
        self.sock = self._context.wrap_socket(socket.create_connection((self.ip, self.port), self.timeout), server_hostname=self.host)


def addresses(e):
    """[(handle, path, how to compare)] of everything someone without an account can ask for."""
    r, out = e.rows, []
    handle, projects = {p["id"]: p["handle"] for p in r["people"]}, {p["id"]: p for p in r["projects"]}
    files = {}
    for f in r["files"]: files.setdefault(f["project_id"], []).append(f)
    for p in r["projects"]:
        h, under = handle[p["owner_id"]], f"/{p['slug']}"
        out += [(h, f"{under}/", "all")]
        if p["visibility"] != "public": continue
        out += [(h, under, "all"), (h, f"{under}/no-such-file.html", "all")]
        for f in files.get(p["id"], []):
            out.append((h, f"{under}/{quote(f['path'])}", "all"))
            if f["path"].endswith("/index.html"): folder = quote(f["path"][:-11]); out += [(h, f"{under}/{folder}/", "all"), (h, f"{under}/{folder}", "all")]
    for x in r["aliases"]: out += [(handle[x["owner_id"]], f"/{x['slug']}/", "all"), (handle[x["owner_id"]], f"/{x['slug']}/a/b.html", "all")]
    for p in r["people"]:
        root = projects.get(p["profile_project_id"])
        whole = root is not None and root["visibility"] == "public" and any(f["path"] == "index.html" for f in files.get(root["id"], []))
        out += [(p["handle"], "/", "all" if whole else "card"), (p["handle"], "/_profile.json", "profile"), (p["handle"], "/_picture", "all"), (p["handle"], "/no-such-page", "all")]
        if root is not None and root["visibility"] == "public": out += [(p["handle"], f"/{quote(f['path'])}", "all") for f in files.get(root["id"], [])]
    return out


def looks(site, answer, how):
    status, headers, body = answer
    out = {"status": status}
    if 300 <= status < 400:
        # Only where on the site it leads to: the two sites have different names.
        to = urlsplit(headers.get("location", "")); host = to.netloc
        out["to"] = (host[:-len(site.host)] if host.endswith(site.host) else host, to.path, to.query)
    if status != 200: return out
    out["type"] = re.sub(r"\s", "", headers.get("content-type", "")).lower()
    if how == "all": out |= {"bytes": hashlib.sha256(body).hexdigest(), "size": len(body), "etag": (headers.get("etag") or "").removeprefix("W/"), "download": headers.get("content-disposition")}
    if how == "profile":
        v = json.loads(body); path = lambda u: urlsplit(u).path if u else u
        # The old one says a time to the microsecond, and marks the picture in another way.
        for p in v["projects"]: p["updated_at"], p["url"] = secs(p["updated_at"]), path(p["url"])
        out["says"] = {**v, "profile_url": path(v["profile_url"]), "picture_url": path(v["picture_url"])}
    return out


def pages(a, e):
    old, new, bad = Site(a.old, a.old_at), Site(a.new, a.new_at), []
    # The old site has lost the bytes of these. It answers with an error, and the new one doesn't know them.
    owner = {p["id"]: (p["owner_id"], p["slug"]) for p in e.rows["projects"]}; person = {p["id"]: p for p in e.rows["people"]}
    gone = set()
    for f in e.rows["files"]:
        if f["storage_key"] not in e.lost: continue
        (who, slug), names = owner[f["project_id"]], [f["path"]] + ([f["path"][:-10]] if f["path"].endswith("index.html") else [])
        gone |= {(person[who]["handle"], f"{under}/{quote(n)}") for n in names for under in (f"/{slug}", *([""] if person[who]["profile_project_id"] == f["project_id"] else []))}
    gone |= {(p["handle"], "/_picture") for p in e.rows["people"] if p["picture_key"] in e.lost}
    todo = list(dict.fromkeys(addresses(e)))
    def one(x):
        h, path, how = x
        try: one_, two = looks(old, old.get(h, path), how), looks(new, new.get(h, path), how)
        except (OSError, http.client.HTTPException, ValueError) as err: return x, f"no answer to compare: {type(err).__name__} {err}"
        if one_ == two: return x, None
        if (h, path) in gone and two["status"] == 404 and one_["status"] >= 500: return x, "lost"
        return x, "; ".join(f"{k}: {one_.get(k)!r} before, {two.get(k)!r} now" for k in {**one_, **two} if one_.get(k) != two.get(k))
    lost = 0
    for x, why in together(one, todo, 8):
        if why == "lost": lost += 1
        elif why: bad.append(("page", f"{x[0]}{x[1]}", why))
    return len(todo), lost, bad


def verify(a):
    plan, e, began = plan_of(a.plan), Export(a.folder), time.time()
    who = mapping_of(a.mapping, e, "keep")
    if plan["export_at"] != e.about["at"]: stop("The plan was built from another export.")
    if bool(a.old) != bool(a.new) or (a.only_pages and not a.old): stop("Comparing pages needs --old and --new.")
    found, words = [], []
    def said(ok, text): words.append(f"{'ok  ' if ok else 'DIFF'} {text}")
    if plan.get("sequences") != e.sequences:
        found.append(("sequence", "", "the plan's sequences differ from the export's"))
        said(False, "sequences: the plan differs from the export")
    if not a.only_pages:
        to = Target(a, files=True); refuse_if_opened(to, "verify"); rows, wrong = read_target(to, plan)
        found += [("tables", "", w) for w in wrong]
        if not rows: said(False, "the tables aren't what the plan was built for")
        else:
            said(not wrong, "tables the move doesn't fill are empty")
            d = differences(plan, rows); found += d
            for t in TABLES:
                n = sum(x[0] == t for x in d); said(not n, f"{t}: {len(rows[t])} of {len(plan['tables'][t]['rows'])} rows{f', {n} differences' if n else ', every field the same'}")
            high = dict(map(tuple, to.sql("SELECT name, seq FROM sqlite_sequence")))
            by_seq = {q["table"]: q for q in plan.get("sequences", []) if isinstance(q, dict) and "table" in q}
            for old_table, new_table in SEQUENCE_TABLES.items():
                q = by_seq.get(old_table)
                if q is None:
                    found.append(("counter", old_table, "sequence is missing from the plan"))
                    said(False, f"{new_table}: sequence {old_table} is missing")
                    continue
                target = seq_target(q)
                top = max([r[plan["tables"][new_table]["columns"].index("id")] for r in rows[new_table]], default=0)
                got_seq = high.get(new_table)
                if got_seq is None and target == 0: got_seq = 0
                if target < top:
                    found.append(("counter", new_table, f"sequence {target} is lower than the highest id, {top}"))
                    said(False, f"{new_table}: sequence {target} is below the highest id {top}")
                elif got_seq is None or got_seq != target:
                    found.append(("counter", new_table, f"sequence is {got_seq!r}, expected {target} from {old_table}"))
                    said(False, f"{new_table}: sequence is {got_seq!r}, expected {target} from {old_table}")
                else:
                    said(True, f"{new_table}: next id continues from {old_table} ({target})")
            for t in ("versions",):
                top = max([r[plan["tables"][t]["columns"].index("id")] for r in rows[t]], default=0)
                ok = high.get(t, 0) >= top
                if not ok: found.append(("counter", t, f"{high.get(t, 0)} is below the highest id, {top}"))
                said(ok, f"{t}: the next id is above the highest")
            print(f"  rows compared ({time.time() - began:.1f} s)", flush=True); began = time.time()

            have, real, d = to.objects(), {}, []
            known = {o["key"]: o for o in plan["objects"]}
            d += [("bucket", k, "isn't from this move") for k in have if k not in known] + [("bucket", k, "is missing") for k in known if k not in have]
            def fetch(k):
                try: return k, to.get(k)
                except Failed as err: return k, err
            for k, data in together(fetch, [k for k in known if k in have], to.at_once):
                if isinstance(data, Failed): d.append(("bucket", k, f"couldn't be read: {data}")); continue
                real[k] = hashlib.sha256(data).hexdigest()
                if (real[k], len(data)) != (known[k]["sha256"], known[k]["size"]): d.append(("bucket", k, f"{len(data)} bytes with SHA-256 {real[k]}, and should be {known[k]['size']} with {known[k]['sha256']}"))
            found += d; said(not d, f"files: {len(real)} of {len(known)} downloaded, {len(d) or 'no'} differences")
            print(f"  files compared ({time.time() - began:.1f} s)", flush=True); began = time.time()

            d = against_export(e, who, {t: {**plan["tables"][t], "rows": rows[t]} for t in TABLES}, real); found += d
            n = sum(x[0] == "storage" for x in d)
            said(len(d) == n, f"the export itself, compared without the plan: {len(d) - n or 'no'} differences")
            said(not n, f"storage: {'the same as before for all' if not n else f'{n} differences, of'} {len(e.rows['people'])} people")
    if a.old:
        n, lost, d = pages(a, e); found += d
        said(not d, f"pages: {n} addresses asked at both sites, {len(d) or 'no'} differences{f', {lost} that were lost before' if lost else ''}")
        print(f"  pages compared ({time.time() - began:.1f} s)", flush=True)
    path = f"{a.plan}/verify.txt"
    with open(path, "w", encoding="utf-8") as f: f.writelines(f"{t} {k}: {what}\n" for t, k, what in found)
    print("\n".join(words))
    if plan["lost"]: print(f"note {len(plan['lost'])} files were gone before the move, and were left out")
    if found: stop(f"NOT THE SAME: {len(found)} differences, all in {path}.", 1)
    print("Everything is the same.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); s = p.add_subparsers(dest="do", required=True)
    x = s.add_parser("unpack"); x.add_argument("tar"); x.add_argument("folder")
    x = s.add_parser("build"); x.add_argument("folder"); x.add_argument("mapping"); x.add_argument("plan")
    x.add_argument("--unmapped", choices=["keep"]); x.add_argument("--missing", choices=["skip"]); x.add_argument("--altered", choices=["keep"]); x.add_argument("--migrations", default=f"{WORKER}/migrations")
    for name in ("load", "verify", "open"):
        x = s.add_parser(name); x.add_argument("plan")
        if name in ("verify", "open"):
            x.add_argument("folder"); x.add_argument("mapping"); x.add_argument("--old"); x.add_argument("--old-at"); x.add_argument("--new"); x.add_argument("--new-at"); x.add_argument("--only-pages", action="store_true")
        if name == "open": x.add_argument("--old-export", required=True, metavar="COMMAND")
        x.add_argument("--local", action="store_true"); x.add_argument("--remote", action="store_true"); x.add_argument("--d1"); x.add_argument("--bucket")
        x.add_argument("--state", default=f"{WORKER}/.cloudflare/state"); x.add_argument("--at-once", type=int)
    for name in ("close", "reopen"):
        x = s.add_parser(name); x.add_argument("--local", action="store_true"); x.add_argument("--remote", action="store_true"); x.add_argument("--d1"); x.add_argument("--bucket"); x.add_argument("--state", default=f"{WORKER}/.cloudflare/state")
    a = p.parse_args(); os.umask(0o077)
    def told(number, _): raise KeyboardInterrupt
    for s in (signal.SIGTERM, signal.SIGHUP): signal.signal(s, told)
    try: {"unpack": unpack, "build": build, "load": load, "verify": verify, "open": open_app, "close": close_app, "reopen": reopen_app}[a.do](a)
    except (Failed, OSError, ValueError) as err: stop(f"It stopped: {err}\n{'Do the same again: it goes on where it was.' if a.do == 'load' else ''}")
    except KeyboardInterrupt: stop("Stopped.", 130)
    finally:
        if sys.exc_info()[0]:
            for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP): signal.signal(s, signal.SIG_IGN)
            for path in MADE: shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__": main()
