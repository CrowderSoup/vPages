#!/usr/bin/env python3
"""Restore a vPages nightly export (common/backup/FORMAT.md: exports/latest.json, manifest and
bounded NDJSON pieces) into an EMPTY local D1 SQLite database. Validates the whole export, inserts
every row, restores sqlite_sequence, and checks every row and foreign key afterwards.

Usage: python3 worker/move/restore.py EXPORT_ROOT (--sqlite FILE | --state CLOUDFLARE_STATE_DIR)
"""
import argparse, glob, hashlib, json, os, re, sqlite3, sys

EXPECTED = {"move_guard", "people", "projects", "aliases", "versions", "version_files", "grants", "objects", "waitlist", "day_totals", "day_pages", "day_referrers", "hits", "oauth_clients", "oauth_grants", "oauth_tokens", "source_sequences"}
EXPORT_TABLES = EXPECTED | {"sqlite_sequences"}
REQUIRED = {"move_guard", "people", "projects", "aliases", "versions", "version_files", "grants", "objects", "sqlite_sequences"}

def die(msg):
    print("restore: " + msg, file=sys.stderr); sys.exit(1)
def sha(b): return hashlib.sha256(b).hexdigest()
def is_int(v): return isinstance(v, int) and not isinstance(v, bool)

def digest_field(obj, primary, legacy, where):
    if not isinstance(obj, dict): die(f"{where} is not an object")
    has_p, has_l = primary in obj, legacy in obj
    if has_p and has_l and obj[primary] != obj[legacy]: die(f"{where}: {primary} and legacy {legacy} disagree")
    v = obj.get(primary, obj.get(legacy))
    if not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v): die(f"{where}: {primary} is not lowercase sha256 hex")
    return v

def read_export(root):
    if not os.path.isdir(root): die(f"{root} is not a folder")
    files = {}
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n); rel = os.path.relpath(p, root).replace(os.sep, "/")
            files[rel] = open(p, "rb").read()
    if "exports/latest.json" not in files: die("export is missing exports/latest.json")
    try: latest = json.loads(files["exports/latest.json"])
    except Exception as e: die(f"latest.json is not JSON: {e}")
    if not isinstance(latest, dict): die("latest.json must be an object")
    run = latest.get("run")
    if not isinstance(run, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", run) or run in (".", ".."): die("latest.json has an invalid run")
    mkey = latest.get("manifest")
    if not isinstance(mkey, str) or not mkey.startswith(f"exports/{run}/") or any(s in ("", ".", "..") for s in mkey.split("/")): die("latest manifestation is outside exports/<run>/")
    if mkey not in files: die(f"manifest {mkey} is missing")
    msha = digest_field(latest, "manifest_sha256", "sha256", "latest.json")
    if sha(files[mkey]) != msha: die("manifest_sha256 does not match the manifest")
    try: manifest = json.loads(files[mkey])
    except Exception as e: die(f"manifest is not JSON: {e}")
    if not isinstance(manifest, dict) or manifest.get("version") != 2: die("manifest must be version 2")
    if manifest.get("run") != run: die("manifest run differs from latest")
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"]: die("manifest created_at is missing")
    tables = manifest.get("tables")
    if not isinstance(tables, list): die("manifest tables must be a list")
    out, total, seen = {}, 0, set()
    for t in tables:
        if not isinstance(t, dict) or not isinstance(t.get("table"), str) or not t["table"] or t["table"] in seen: die("manifest has a bad or duplicate table")
        name = t["table"]
        if name not in EXPORT_TABLES: die(f"export has unknown table {name}")
        seen.add(name)
        if not is_int(t.get("rows")) or t["rows"] < 0: die(f"table {name} rows must be a non-negative integer")
        digest_field(t, "row_digest", "sha256", f"table {name}")
        pieces = t.get("pieces")
        if not isinstance(pieces, list): die(f"table {name} pieces must be a list")
        if t["rows"] > 0 and not pieces: die(f"table {name} has rows but no pieces")
        rows, ptotal, skeys = [], 0, set()
        for p in pieces:
            if not isinstance(p, dict): die(f"table {name} piece must be an object")
            key = p.get("key")
            if not isinstance(key, str) or not key.startswith(f"exports/{run}/") or any(s in ("", ".", "..") for s in key.split("/")) or key in skeys: die(f"table {name} has an invalid or duplicate piece key")
            skeys.add(key)
            if not is_int(p.get("bytes")) or p["bytes"] < 0 or not is_int(p.get("rows")) or p["rows"] < 0: die(f"piece {key} bytes/rows are invalid")
            fsha = digest_field(p, "file_sha256", "sha256", f"piece {key}")
            raw = files.get(key)
            if raw is None: die(f"piece {key} is missing")
            if len(raw) != p["bytes"]: die(f"piece {key} size differs")
            if sha(raw) != fsha: die(f"piece {key} differs from file_sha256")
            try: text = raw.decode("utf-8")
            except UnicodeDecodeError: die(f"piece {key} is not UTF-8")
            n = 0
            for line in text.splitlines():
                if not line.strip(): continue
                try: row = json.loads(line)
                except Exception as e: die(f"piece {key} line {n + 1} is not JSON: {e}")
                if not isinstance(row, dict): die(f"piece {key} line {n + 1} is not an object")
                rows.append(row); n += 1
            if n != p["rows"]: die(f"piece {key} has {n} rows, manifest says {p['rows']}")
            ptotal += n
        if ptotal != t["rows"]: die(f"table {name} pieces total {ptotal}, manifest says {t['rows']}")
        out[name] = rows; total += t["rows"]
    if manifest.get("rows") != total: die("manifest total rows mismatch")
    if not REQUIRED.issubset(seen): die("export is missing required tables: " + ", ".join(sorted(REQUIRED - seen)))
    return run, out

def find_sqlite(state):
    cands = [p for p in glob.glob(os.path.join(state, "**", "*.sqlite"), recursive=True) if "metadata" not in os.path.basename(p)]
    if len(cands) != 1: die(f"could not find exactly one D1 sqlite file under {state}")
    return cands[0]

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root"); ap.add_argument("--sqlite"); ap.add_argument("--state")
    a = ap.parse_args()
    if bool(a.sqlite) == bool(a.state): die("give --sqlite FILE or --state DIR")
    run, tables = read_export(a.root)
    path = a.sqlite or find_sqlite(a.state)
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = OFF")
        exists = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not EXPECTED.issubset(exists): die("target database is missing migrations: " + ", ".join(sorted(EXPECTED - exists)))
        for t in sorted(exists):
            if t.startswith(("sqlite_", "d1_", "_cf_")): continue
            n = db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            if n: die(f"target database is not empty: {t} has {n} rows")
        db.execute("BEGIN IMMEDIATE")
        try:
            for name in tables:
                rows = tables[name]
                if name == "sqlite_sequences": continue
                if not rows: continue
                cols = list(rows[0].keys())
                if any(set(r.keys()) != set(cols) for r in rows): die(f"table {name} rows have different columns")
                for c in cols:
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c): die(f"table {name} has bad column {c!r}")
                known = [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')]
                if any(c not in known for c in cols): die(f"table {name} has a column the database doesn't")
                q = f'INSERT INTO "{name}" (' + ", ".join(f'"{c}"' for c in cols) + ") VALUES (" + ", ".join("?" for _ in cols) + ")"
                db.executemany(q, [tuple(r[c] for c in cols) for r in rows])
            seq_rows = tables.get("sqlite_sequences", [])
            db.execute("DELETE FROM sqlite_sequence")
            for r in seq_rows:
                if not isinstance(r.get("name"), str) or not is_int(r.get("seq")): die("bad sqlite_sequences row")
                db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (r["name"], r["seq"]))
            bad = db.execute("PRAGMA foreign_key_check").fetchall()
            if bad: die(f"foreign key check failed: {bad[:3]}")
            for name in sorted(EXPECTED):
                got = db.execute(f'SELECT * FROM "{name}"').fetchall()
                want = tables.get(name, [])
                if len(got) != len(want): die(f"table {name} has {len(got)} rows after restore, expected {len(want)}")
                cols = [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')]
                norm = lambda row: {c: row[c] for c in cols}
                key = lambda row: json.dumps(row, sort_keys=True, ensure_ascii=False)
                if sorted(key(norm(r)) for r in got) != sorted(key({c: r.get(c) for c in cols}) for r in want):
                    die(f"table {name} rows differ after restore")
            got_seq = [(r["name"], r["seq"]) for r in db.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name").fetchall()]
            want_seq = sorted((r["name"], r["seq"]) for r in seq_rows)
            if got_seq != want_seq: die("sqlite_sequence differs after restore")
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK"); raise
        print(f"Restored and verified export {run}: {len(tables)} tables, {sum(len(v) for v in tables.values())} rows; the sites, private grants and sequences are the same.")
    finally:
        db.close()

if __name__ == "__main__":
    main()
