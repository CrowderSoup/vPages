#!/usr/bin/env python3
"""One rehearsal command for the whole move with made-up projects: public, private, shared,
renamed with old addresses, a profile page, a large file and view statistics. It moves them,
runs the explicit open, publishes something new, changes a page and deletes a project, closes
the new app, goes back with move/back.py without deleting old storage, and compares old and new.

Needs docker and a Python with the Django app's dependencies, run from the repository root:
    ../vPages/.venv/bin/python -B worker/move/rehearse.py
"""
import base64, concurrent.futures, glob, hashlib, http.client, http.server, json, os, re, secrets, shlex, shutil, signal, socket, sqlite3, subprocess, sys, tempfile, threading, time, uuid
from urllib.parse import parse_qs, quote, urlencode, urlsplit, unquote

HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE); REPO = os.path.dirname(WORKER)
sys.path.append(os.path.join(os.path.dirname(REPO), "vSuite-blood/common/backup"))
import rehearsal  # noqa: E402
def free_port():
    with socket.socket() as x: x.bind(("127.0.0.1", 0)); return x.getsockname()[1]
PG_NAME, PG_PORT = "vpages-rehearse", free_port()
PORT = int(os.environ.get("VPAGES_REHEARSE_PORT") or 8850)
OLD_PORT = PORT + 1
OLD, NEW = f"http://localhost:{OLD_PORT}", f"http://localhost:{PORT}"
PAGES = f"localhost:{PORT}"
OLDPAGES = f"localhost:{OLD_PORT}"
T = tempfile.mkdtemp(prefix="vpages-rehearse-", dir="/tmp/opencode")
STORE = f"{T}/store"
DB_URL = f"postgres://postgres:made-up@127.0.0.1:{PG_PORT}/vpages"
DJANGO = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")},
          "DATABASE_URL": DB_URL, "FILE_STORE": "local", "FILE_STORE_DIR": STORE, "DEBUG": "1",
          "SECRET_KEY": "made-up-rehearsal-signing-key", "PUBLIC_URL": OLD, "ALLOWED_HOSTS": "localhost,.localhost",
          "ADMIN_HANDLES": "ann", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC"}
STATE = f"{T}/state"; HERE_LOCAL = ["--local", "--state", f"{STATE}/.cloudflare/state"]
D1 = "00000000-0000-4000-8000-000000000000"
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36"
workers = []; failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name, flush=True)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1800], flush=True)
def run(args, **kw):
    kw.pop("capture_output", None)
    return subprocess.run(args, capture_output=True, **kw)
def need(r, what):
    if r.returncode: raise RuntimeError(f"{what} failed:\n{r.stderr.decode(errors='replace')[-3000:]}\n{r.stdout.decode(errors='replace')[-1500:]}")
    return r.stdout
def django(code, **extra):
    env = {**DJANGO, **extra}
    out = need(run([sys.executable, "-B", "-"], input=("import django; django.setup()\n" + code).encode(), cwd=REPO, env={**env, "DJANGO_SETTINGS_MODULE": "config.settings"}), "django")
    return out.decode().strip()
def move(*args):
    return run([sys.executable, "-B", f"{HERE}/move.py", *args], text=True)

def postgres():
    run(["docker", "rm", "-f", PG_NAME])
    need(run(["docker", "run", "-d", "--rm", "--name", PG_NAME, "-p", f"127.0.0.1:{PG_PORT}:5432", "-e", "POSTGRES_PASSWORD=made-up", "-e", "POSTGRES_DB=vpages", "postgres:17-alpine"]), "docker run")
    for _ in range(80):
        if run(["docker", "exec", PG_NAME, "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "vpages", "-c", "SELECT 1"], env={**os.environ, "PGPASSWORD": "made-up"}).returncode == 0: break
        time.sleep(0.5)
    else: raise RuntimeError("Postgres didn't start")
    need(run([sys.executable, "-B", "manage.py", "migrate", "--noinput"], cwd=REPO, env=DJANGO), "migrate")

class Site:
    def __init__(self, port):
        self.port = port; self.proc = None; self.log = open(f"{T}/site-{port}.log", "w")
    def start_old(self):
        if self.log.closed: self.log = open(f"{T}/site-{self.port}.log", "a")
        self.proc = subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "config.asgi:application", "--host", "127.0.0.1", "--port", str(OLD_PORT), "--log-level", "warning"], cwd=REPO, env=DJANGO, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(100):
            try:
                c = http.client.HTTPConnection("127.0.0.1", OLD_PORT, timeout=5); c.request("GET", "/healthz"); c.getresponse(); c.close(); return
            except OSError: time.sleep(0.2)
        raise RuntimeError("old site didn't start")
    def start_new(self):
        if self.log.closed: self.log = open(f"{T}/site-{self.port}.log", "a")
        for name in ["build", "dev", "worker.js", "previews.js", "cloudflare.config.ts", "migrations", "node_modules", "package.json"]:
            if not os.path.lexists(f"{STATE}/{name}"): os.symlink(f"{WORKER}/{name}", f"{STATE}/{name}")
        env = {k: v for k, v in os.environ.items() if not k.startswith("VPAGES_")}
        env.pop("CLOUDFLARE_API_TOKEN", None)
        env |= {"VPAGES_DEV": "1", "VPAGES_ORIGIN": NEW, "VPAGES_PAGES_DOMAIN": PAGES, "VPAGES_ISSUER": f"http://localhost:{PORT + 2}"}
        self.proc = subprocess.Popen(["npx", "--no-install", "cf", "dev", "--port", str(PORT)], cwd=STATE, env=env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(160):
            try:
                r = self.get(PAGES, "/robots.txt"); return
            except OSError: pass
            if self.proc.poll() is not None: break
            time.sleep(0.25)
        self.log.flush(); raise RuntimeError("new site didn't start:\n" + open(f"{T}/site-{PORT}.log", errors="replace").read()[-3000:])
    def get(self, host, path, method="GET", body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        h = {"host": host, "user-agent": CHROME, **(headers or {})}
        if isinstance(body, (dict, list)): body = json.dumps(body); h.setdefault("content-type", "application/json")
        elif isinstance(body, str): body = body.encode()
        c.request(method, path, body=body, headers=h)
        r = c.getresponse(); raw = r.read(); hs = {k.lower(): v for k, v in r.getheaders()}; st = r.status; c.close()
        return st, hs, raw
    def stop(self):
        if self.proc and self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(15)
            except subprocess.TimeoutExpired:
                try: os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError: pass
        self.proc = None
        try: self.log.close()
        except Exception: pass

class Person:
    def __init__(self, site, handle, email=""):
        self.site, self.handle, self.email = site, handle, email or f"{handle}@example.com"; self.cookie = ""
        st, hs, raw = site.get(PAGES, "/_dev/in", "POST", {"handle": handle, "email": self.email}, {"origin": NEW, "sec-fetch-site": "same-origin"})
        if st != 200: raise RuntimeError(f"dev sign-in {handle}: {st} {raw[:200]}")
        self.cookie = (hs.get("set-cookie") or "").split(";")[0]
        if not self.cookie: raise RuntimeError("no dev cookie")
    def do(self, **body):
        st, hs, raw = self.site.get(PAGES, "/_dev/do", "POST", body, {"origin": NEW, "sec-fetch-site": "same-origin", "cookie": self.cookie})
        if st != 200: raise RuntimeError(f"dev do {body.get('do')}: {st} {raw[:300]}")
        return json.loads(raw)
    def follow(self, host, path):
        st, hs, raw = self.site.get(host, path, headers={"cookie": self.cookie})
        for _ in range(6):
            if st not in (301, 302, 303): break
            loc = urlsplit(hs["location"]); target_host = loc.netloc or host
            self.cookie_jar = hs.get("set-cookie", "").split(";")[0]
            if self.cookie_jar: self.cookie = self.cookie_jar
            hdr = {"cookie": self.cookie}
            st, hs, raw = self.site.get(target_host, loc.path + (("?" + loc.query) if loc.query else ""), headers=hdr)
            host = target_host
        return st, hs, raw

class Files:
    """The new bucket at an address that acts as Cloudflare's edge, for as long as the tools run and the new site doesn't. Counts what they do."""
    def __init__(self):
        cf, self.starts = rehearsal.counted(f"{T}/bin", "cf", [f"{WORKER}/node_modules/.bin/cf"]); self.env = {"VPAGES_CF": str(cf)}
    def __enter__(self):
        self.s3 = rehearsal.s3(WORKER, f"{STATE}/.cloudflare/state/v3", "vpages-files"); self.edge = rehearsal.Edge(self.s3.__enter__())
        self.env |= {"R2_ENDPOINT": self.edge.endpoint, "R2_ACCESS_KEY_ID": "test-access", "R2_SECRET_ACCESS_KEY": "test-secret"}; os.environ.update(self.env); DJANGO.update(self.env)
        return self
    def __exit__(self, *_):
        self.edge.close(); self.s3.__exit__(None, None, None)
        for k in self.env: os.environ.pop(k, None); DJANGO.pop(k, None)
    def cost(self, name):
        """(cf processes, requests, most at once, who asked) since the last time."""
        e = self.edge; out = (self.starts(), sum(e.calls.values()), e.most, set(e.agents)); e.reset(); print(f"  {name}: {out[0]} cf processes, {out[1]} requests to the bucket, {out[2]} at once", flush=True); return out

def role(on):
    """The old site held still for the move, as README.md says, or let go again."""
    sql = "ALTER ROLE postgres IN DATABASE vpages " + ("SET default_transaction_read_only = on" if on else "RESET default_transaction_read_only")
    need(run(["docker", "exec", PG_NAME, "psql", "-U", "postgres", "-d", "vpages", "-c", "SET default_transaction_read_only = off", "-c", sql,
              "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'postgres' AND datname = 'vpages' AND pid <> pg_backend_pid()"]), "psql")

def new_db():
    """The new side's D1 file. The bucket keeps files of the same kind next to it."""
    for q in glob.glob(f"{STATE}/.cloudflare/**/*.sqlite", recursive=True):
        con = sqlite3.connect(q, timeout=20)
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'move_guard'").fetchone(): return con
        con.close()
    raise RuntimeError("no D1 file")

def snapshot_store():
    out = {}
    for d, _, names in os.walk(STORE):
        for n in names:
            p = os.path.join(d, n); out[os.path.relpath(p, STORE)] = open(p, "rb").read()
    return out

def main():
    print("in", T, flush=True)
    postgres(); site_old = Site(OLD_PORT); site_new = Site(PORT)
    try:
        # --- made-up people and pages with every thing the move must carry -------------------------------
        code = r'''
from datetime import datetime, timedelta, timezone
from pathlib import Path
from apps.users.models import User
from apps.pages.models import Project, ProjectAlias, ProjectFile, ProjectGrant
from apps.pages.storage import get_store
from apps.pages.content import content_type_for
from apps.stats.models import DayTotal, DayPage, DayReferrer, Hit
from apps.waitlist.models import WaitlistEntry
S = get_store(); NOW = datetime.now(timezone.utc); TODAY = NOW.date()
ann = User.objects.create(username="ann", handle="ann", email="ann@example.com", display_name="Ann", bio="made-up bio")
bob = User.objects.create(username="bob", handle="bob", email="bob@example.com", display_name="Bob")
cat = User.objects.create(username="cat", handle="cat", email="cat@example.com")
def project(owner, slug, files, visibility="public", title=""):
    p = Project.objects.create(owner=owner, slug=slug, visibility=visibility, title=title)
    for path, data in files.items():
        data = data.encode() if isinstance(data, str) else data
        key = f"pages/{p.id}/{uuid.uuid4().hex}" if False else f"pages/{p.id}/{__import__('uuid').uuid4().hex}"
        S.put(key, data, "")
        ProjectFile.objects.create(project=p, path=path, storage_key=key, size=len(data), sha256=__import__('hashlib').sha256(data).hexdigest(), content_type=content_type_for(path))
    return p
front = project(ann, "front", {"index.html": "<h1>front old</h1>", "docs/index.html": "docs", "style.css": "a{}", "big.bin": bytes((i * 7) % 256 for i in range(1200000))}, title="Front")
ProjectAlias.objects.create(owner=ann, project=front, slug="old-front")
secret = project(ann, "secret", {"index.html": "SECRET OLD", "same.txt": "private"}, visibility="private")
ProjectGrant.objects.create(project=secret, email="bob@example.com")
me = project(ann, "me", {"index.html": "<h1>Ann profile page</h1>", "asset.txt": "asset"}, title="Me")
ann.profile_project = me; ann.save()
temp = project(bob, "temp-old", {"index.html": "<h1>temporary old page</h1>"}, title="Temp")
many = project(cat, "many", {f"{i:03}." + ("txt" if i % 2 else "png"): f"file {i} " * 20 for i in range(120)}, title="Many")
stats = project(cat, "stats-site", {"index.html": "stats page"}, title="Stats")
# view statistics: days, pages, referrers and today's hits
for days, views in [(2, 12), (1, 7)]:
    d = TODAY - timedelta(days=days)
    DayTotal.objects.create(owner=cat, project=stats, day=d, views=views, visits=views // 2 + 1)
    DayTotal.objects.create(owner=cat, project=None, day=d, views=views, visits=views // 2 + 1)
    DayPage.objects.create(project=stats, day=d, path="/", views=views, visits=views // 2 + 1)
    DayReferrer.objects.create(owner=cat, project=stats, day=d, host="news.example", views=views, visits=views // 2 + 1)
for i in (1, 2): WaitlistEntry.objects.create(email=f"waiting{i}@example.com", preferred_username=f"waiting{i}", provider="email", token_hash="ab" * 32, confirm_expires_at=NOW + timedelta(days=2))
Hit.objects.create(owner=cat, project=stats, day=TODAY, path="/", visitor="made-up-visitor", referrer="")
print("seeded old", User.objects.count(), Project.objects.count(), ProjectFile.objects.count())
'''
        print(django(code))
        before_store = snapshot_store()
        assert len(before_store) >= 8, before_store.keys()

        # --- export, unpack, build, load, verify, open -----------------------------------------------------
        with open(f"{T}/export.tar", "wb") as f:
            r = subprocess.run([sys.executable, "-B", "-"], stdin=open(f"{HERE}/export.py", "rb"), stdout=f, stderr=subprocess.PIPE, cwd=REPO, env=DJANGO)
        ok("export reads the old site", r.returncode == 0, r.stderr.decode()[-1500:])
        for args in [("unpack", f"{T}/export.tar", f"{T}/export")]: 
            rr = move(*args); ok("unpack", rr.returncode == 0, rr.stdout + rr.stderr)
        json.dump({"ann": {"sub": "dev:ann", "admin": True}, "bob": {"sub": "dev:bob"}, "cat": {"sub": "dev:cat"}}, open(f"{T}/who.json", "w"))
        b = move("build", f"{T}/export", f"{T}/who.json", f"{T}/plan"); ok("build plan with all the made-up pages", b.returncode == 0, b.stdout + b.stderr)
        # The state directory needs the repo links for cf, as check_move does.
        os.makedirs(f"{T}/state", exist_ok=True)
        for name in ["build", "dev", "worker.js", "previews.js", "cloudflare.config.ts", "migrations", "node_modules", "package.json"]:
            os.symlink(f"{WORKER}/{name}", f"{T}/state/{name}")
        rr = run(["npx", "--no-install", "cf", "d1", "migrations", "apply", D1, "--local"], cwd=f"{T}/state", env={**{k: v for k, v in os.environ.items() if not k.startswith("VPAGES_")}, "VPAGES_DEV": "1"})
        ok("migrations in empty new place", rr.returncode == 0, rr.stderr[-500:])
        half = {k: v for k, v in os.environ.items() if not k.startswith("R2_")}
        r = run([sys.executable, "-B", f"{HERE}/move.py", "load", f"{T}/plan", "--remote", "--d1", "x", "--bucket", "y"], env=half, text=True)
        ok("without the bucket's own key nothing starts over there", r.returncode == 2 and "R2_ENDPOINT" in r.stderr, r.stderr)
        files = Files(); files.__enter__()
        l = move("load", f"{T}/plan", *HERE_LOCAL); ok("load", l.returncode == 0, l.stdout + l.stderr); cost = {"load": files.cost("load")}
        v = move("verify", f"{T}/plan", f"{T}/export", f"{T}/who.json", *HERE_LOCAL); ok("verify new database, storage and sequences before open", v.returncode == 0 and "Everything is the same." in v.stdout, v.stdout + v.stderr)
        # What open runs itself: export.py in the old app, here in this checkout.
        live = shlex.join(["env", "-C", REPO, *(f"{k}={v}" for k, v in DJANGO.items()), sys.executable, "-B", "-"])
        def open_(command=live): return move("open", f"{T}/plan", f"{T}/export", f"{T}/who.json", *HERE_LOCAL, "--old-export", command)
        def marker():
            with_ = new_db()
            try: return with_.execute("SELECT COUNT(*) FROM move_guard").fetchone()[0]
            finally: with_.close()
        o = open_(); ok("M1 open refuses while the old database takes changes", o.returncode == 1 and "still takes changes" in o.stderr and marker() == 0, (o.returncode, o.stdout, o.stderr, marker())); files.cost("open, refused")
        if marker():
            print("the old code opened here; the marker is taken away to go on", flush=True)
            sq = new_db(); sq.execute("DELETE FROM move_guard"); sq.commit(); sq.close()
        def refused(name, o, words):
            ok(name, o.returncode == 1 and words in o.stderr and marker() == 0 and os.listdir(f"{T}/plan") == before, (o.returncode, o.stdout, o.stderr, marker(), os.listdir(f"{T}/plan")))
            if marker():
                sq = new_db(); sq.execute("DELETE FROM move_guard"); sq.commit(); sq.close()
        before = os.listdir(f"{T}/plan")
        # The export of a rehearsal, or of an hour ago: read-only, and the same as what was moved. Then someone publishes.
        role(True)
        with open(f"{T}/old.tar", "wb") as f: need(subprocess.run(shlex.split(live), stdin=open(f"{HERE}/export.py", "rb"), stdout=f, stderr=subprocess.PIPE), "the older export")
        refused("M1 open refuses an export that was made earlier, and says how old it is", open_(f"cat {T}/old.tar"), "minutes ago")
        role(False); django("from apps.pages.models import Project\nProject.objects.filter(slug='stats-site').update(title='published after the export')")
        role(True)
        refused("M1 and also when something was published after that export", open_(f"cat {T}/old.tar"), "made earlier")
        # M19: told to stop while the old database is being copied, and a tar that is damaged halfway.
        slow = shlex.join(["sh", "-c", f"head -c 200000 {T}/old.tar; touch {T}/halfway; exec sleep 60"])
        p = subprocess.Popen([sys.executable, "-B", f"{HERE}/move.py", "open", f"{T}/plan", f"{T}/export", f"{T}/who.json", *HERE_LOCAL, "--old-export", slow], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while not os.path.exists(f"{T}/halfway") and p.poll() is None: time.sleep(0.1)
        during = [n for n in os.listdir(f"{T}/plan") if n not in before]; mode = [os.stat(f"{T}/plan/{n}").st_mode & 0o777 for n in during]
        p.send_signal(signal.SIGTERM); p.communicate(timeout=20)
        ok("M19 open leaves nothing of the old database behind when it is stopped", p.returncode == 130 and mode == [0o700] and os.listdir(f"{T}/plan") == before and marker() == 0, (p.returncode, during, mode, os.listdir(f"{T}/plan")))
        whole = open(f"{T}/old.tar", "rb").read(); open(f"{T}/bad.tar", "wb").write(whole[:len(whole) // 2])
        bad = move("unpack", f"{T}/bad.tar", f"{T}/bad"); full = move("unpack", f"{T}/old.tar", f"{T}/export")
        ok("M19 unpack leaves nothing of a damaged tar, and never touches a folder that was there", bad.returncode == 2 and not os.path.exists(f"{T}/bad") and full.returncode == 2 and os.path.exists(f"{T}/export/export.json"), (bad.returncode, bad.stderr, full.returncode))
        o = open_(); ok("M1 open refuses when something was published after the export", o.returncode == 1 and "changed after the export" in o.stderr and marker() == 0, (o.returncode, o.stdout, o.stderr, marker()))
        if marker():
            sq = new_db(); sq.execute("DELETE FROM move_guard"); sq.commit(); sq.close()
        role(False); django("from apps.pages.models import Project\nProject.objects.filter(slug='stats-site').update(title='Stats')"); role(True)
        files.cost("the refusals")
        o = open_(); ok("open runs verification and writes the marker", o.returncode == 0 and "Opened vPages" in o.stdout, o.stdout + o.stderr)
        cost["open"] = files.cost("open"); files.__exit__()
        ok("the move asks the bucket once an object and some listings, 16 at once, and says who it is", all(130 <= c[1] <= 140 and 8 <= c[2] <= 16 and c[3] == {"vsuite-backup/1"} for c in cost.values()), cost)
        ok("and starts cf as often as there are tables, not files", cost["load"][0] <= 40 and cost["open"][0] <= 28, cost)
        site_old.start_old(); site_new.start_new()
        vp = move("verify", f"{T}/plan", f"{T}/export", f"{T}/who.json", "--only-pages", "--old", OLD, "--new", NEW); ok("pages verified against the live old server", vp.returncode == 0 and "Everything is the same." in vp.stdout, vp.stdout + vp.stderr)

        # --- publish something new, change a page, and delete something on the new app --------------------
        ann = Person(site_new, "ann"); bob = Person(site_new, "bob")
        ann.do(do="publish", project="fresh", visibility="public", files=[{"path": "index.html", "text": "<h1>fresh made on new</h1>"}, {"path": "new.txt", "text": "new file"}])
        ann.do(do="publish", project="front", mode="patch", files=[{"path": "index.html", "text": "<h1>front v2</h1>"}, {"path": "new.txt", "text": "added in v2"}])
        ann.do(do="publish", project="many-new", visibility="public", files=[{"path": f"{i:03}.txt" if i else "index.html", "text": f"new {i} " * 20} for i in range(120)])
        tok = bob.do(do="delete_token", project="temp-old"); bob.do(do="delete", project="temp-old", token=tok)
        def pub(host, path, cookie_cookie=None):
            st, hs, raw = site_new.get(host, path, headers=({"cookie": cookie_cookie} if cookie_cookie else {}))
            return st, hs.get("content-type"), raw, hs.get("location")
        expected = {
            "front": pub(f"ann.{PAGES}", "/front/"),
            "front-new": pub(f"ann.{PAGES}", "/front/new.txt"),
            "fresh": pub(f"ann.{PAGES}", "/fresh/"),
            "profile": pub(f"ann.{PAGES}", "/"),
            "alias": pub(f"ann.{PAGES}", "/old-front/"),
            "deleted": pub(f"bob.{PAGES}", "/temp-old/"),
            "secret-anon": pub(f"ann.{PAGES}", "/secret/"),
        }
        # Someone confirms and is invited; and one page's date is made a clearly different one.
        db = new_db()
        db.execute("UPDATE waitlist SET confirmed_at = 1790000000, invited_at = 1790000100, hash = '' WHERE username = 'waiting1'"); db.execute("UPDATE projects SET updated_at = 1790000200 WHERE slug = 'front'"); db.commit(); db.close()
        ok("new pages reflect the publish and delete", expected["front"][2] == b"<h1>front v2</h1>" and expected["fresh"][0] == 200 and expected["deleted"][0] == 404 and expected["profile"][2] == b"<h1>Ann profile page</h1>", {k: (v[0], v[2][:80]) for k, v in expected.items()})
        # Capture bob's private view before closing.
        st, hs, raw = bob.follow(f"ann.{PAGES}", "/secret/")
        ok("new shared private page works", st == 200 and raw == b"SECRET OLD", (st, raw[:100]))
        private_cookie = bob.cookie

        # --- going back requires close first; dry run then apply ------------------------------------------
        files.env = {"VPAGES_CF": files.env["VPAGES_CF"]}; site_new.stop(); files.__enter__()
        not_closed = run([sys.executable, "-B", f"{HERE}/back.py", *HERE_LOCAL, "--dry-run"], cwd=REPO, env=DJANGO, capture_output=True, text=True)
        ok("back refuses before the new app is closed", not_closed.returncode != 0 and "close" in not_closed.stderr.lower(), (not_closed.returncode, not_closed.stdout, not_closed.stderr))
        c = move("close", *HERE_LOCAL); ok("close the new app before going back", c.returncode == 0 and "Closed vPages" in c.stdout, c.stdout + c.stderr)
        files.__exit__(); site_new.start_new()
        r = site_new.get(PAGES, "/")
        ok("closed new app answers 503", r[0] == 503 and (r[1].get("retry-after") or "").isdigit(), r[:2])
        site_new.stop(); site_old.stop()
        # An R2 object the database never names must not be copied back: the way back follows rows, not a bucket listing.
        cli_env = {k: v for k, v in os.environ.items() if not k.startswith("VPAGES_")}
        cli_env.pop("CLOUDFLARE_API_TOKEN", None)
        cli_env |= {"VPAGES_DEV": "1", "VPAGES_ORIGIN": NEW, "VPAGES_PAGES_DOMAIN": PAGES, "VPAGES_ISSUER": f"http://localhost:{PORT + 2}"}
        orphan = run(["npx", "--no-install", "cf", "r2", "objects", "put", "pages/orphan-never-referenced", "--bucket-name", "vpages-files", "--local", "--body", "orphan bytes"], cwd=STATE, env=cli_env, capture_output=True, text=True)
        ok("unreferenced R2 object placed after close", orphan.returncode == 0, orphan.stderr[-500:])
        files.env = {"VPAGES_CF": files.env["VPAGES_CF"]}; files.__enter__()
        dry = run([sys.executable, "-B", f"{HERE}/back.py", *HERE_LOCAL, "--dry-run"], cwd=REPO, env=DJANGO, capture_output=True, text=True)
        ok("back dry run plans the new publish, the changed page and the deletion, ignoring the R2 orphan", dry.returncode == 0 and "no changes made" in dry.stdout and "files +123" in dry.stdout and "projects +2" in dry.stdout and "copy 124 objects" in dry.stdout, (dry.returncode, dry.stdout, dry.stderr))
        # Dry run changed nothing.
        current_old = django("from apps.pages.models import Project, ProjectFile; print(Project.objects.count(), ProjectFile.objects.count())")
        ok("dry run leaves old Postgres unchanged", current_old == "6 130", current_old)
        ro = run([sys.executable, "-B", f"{HERE}/back.py", *HERE_LOCAL, "--apply"], cwd=REPO, env=DJANGO, capture_output=True, text=True)
        ok("M11 back says the old database is still read-only before it copies anything", ro.returncode == 1 and "still read-only" in ro.stderr and snapshot_store() == before_store, (ro.returncode, ro.stdout, ro.stderr[-600:]))
        role(False); files.cost("dry run and a refusal")
        ba = run([sys.executable, "-B", f"{HERE}/back.py", *HERE_LOCAL, "--apply"], cwd=REPO, env=DJANGO, capture_output=True, text=True)
        ok("back apply succeeds and verifies every row, permission and object", ba.returncode == 0 and "Back applied and verified" in ba.stdout, (ba.returncode, ba.stdout, ba.stderr))
        c = files.cost("back"); files.__exit__()
        ok("back asks for each object once to plan and once to copy, 16 at once, and never starts cf for one", c[1] <= 256 + 124 + 5 and 8 <= c[2] <= 16 and c[0] <= 20, c)
        got = django("from apps.waitlist.models import WaitlistEntry\nw = WaitlistEntry.objects.get(preferred_username='waiting1'); print(int(w.confirmed_at.timestamp()) if w.confirmed_at else 0, int(w.invited_at.timestamp()) if w.invited_at else 0)")
        ok("M6 a changed waitlist row went back", got == "1790000000 1790000100", got)
        got = django("from apps.pages.models import Project\nprint(int(Project.objects.get(slug='front').updated_at.timestamp()))")
        ok("M17 the date a page changed went back", got == "1790000200", got)
        # Old storage bytes were never deleted or overwritten.
        after_store = snapshot_store()
        ok("old storage kept every original object unchanged and gained the new ones", all(after_store.get(k) == v for k, v in before_store.items()) and len(after_store) > len(before_store), (len(before_store), len(after_store), [k for k in before_store if k not in after_store]))
        ok("unreferenced R2 object was not copied back", "pages/orphan-never-referenced" not in after_store, sorted(after_store))
        old_restored = listing = set(after_store)
        site_old.start_old()
        def old_get(host, path):
            st, hs, raw = site_old.get(host, path); return st, hs.get("content-type"), raw, hs.get("location")
        ok("old server serves the new project after going back", old_get(f"ann.{OLDPAGES}", "/fresh/")[2] == expected["fresh"][2])
        ok("old server serves the changed front page and new file byte for byte", old_get(f"ann.{OLDPAGES}", "/front/")[2] == expected["front"][2] and old_get(f"ann.{OLDPAGES}", "/front/new.txt")[2] == expected["front-new"][2])
        ok("old server serves the same profile page", old_get(f"ann.{OLDPAGES}", "/")[2] == expected["profile"][2], (old_get(f"ann.{OLDPAGES}", "/")[2][:100], expected["profile"][2][:100]))
        ok("old project deleted on the new side is gone from old Postgres and old server", old_get(f"bob.{OLDPAGES}", "/temp-old/")[0] == 404)
        ok("old address still redirects to the renamed/new page", old_get(f"ann.{OLDPAGES}", "/old-front/")[3] and urlsplit(old_get(f"ann.{OLDPAGES}", "/old-front/")[3]).path == "/front/")
        # Old private permission and content via Django's test client as bob.
        old_priv = django(f"from django.test import Client; from apps.users.models import User; from apps.pages.access import viewer_cookie_value, VIEWER_COOKIE; c=Client(); c.cookies[VIEWER_COOKIE]=viewer_cookie_value(User.objects.get(handle='bob'),'ann','secret'); r=c.get('/secret/', HTTP_HOST='ann.localhost:{OLD_PORT}'); print(r.status_code); print(b''.join(r.streaming_content).decode())")
        ok("old private page is still shared with bob and serves the same bytes", old_priv.startswith("200\n") and old_priv.split("\n", 1)[1].strip() == "SECRET OLD", old_priv[:200])
        old_anon = old_get(f"ann.{OLDPAGES}", "/secret/")
        ok("old private page still redirects a stranger", old_anon[0] == 302 and expected["secret-anon"][0] == 302 and urlsplit(old_anon[3]).path == "/auth/view/", old_anon[:2])
        seq = django("from django.db import connection\nwith connection.cursor() as c:\n c.execute(\"SELECT last_value FROM users_user_id_seq\"); print(c.fetchone()[0])")
        ok("old Postgres sequence continues from the new database", int(seq) >= 3, seq)
        # Reopening the new app with the state that was just backed up still serves it.
        site_new.stop(); ro = move("reopen", *HERE_LOCAL); ok("reopen after going back succeeds and drops guard triggers", ro.returncode == 0 and "Reopened vPages" in ro.stdout, ro.stdout + ro.stderr)
        con = new_db()
        left = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name LIKE '_vpages_closed_%'").fetchone()[0]; con.close()
        ok("reopen left no guard triggers", left == 0, left)
        site_new.start_new()
        def new_get(host, path):
            st, hs, raw = site_new.get(host, path); return st, hs.get("content-type"), raw, hs.get("location")
        ok("reopened new app still serves the new project", new_get(f"ann.{PAGES}", "/fresh/")[2] == expected["fresh"][2])
        ok("reopened new app still serves the changed page and deleted project is gone", new_get(f"ann.{PAGES}", "/front/")[2] == expected["front"][2] and new_get(f"bob.{PAGES}", "/temp-old/")[0] == 404)
    finally:
        site_new.stop(); site_old.stop()
        run(["docker", "rm", "-f", PG_NAME])
        if failed: print("left for a look:", T)
        else: shutil.rmtree(T, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL REHEARSAL CHECKS PASSED")

if __name__ == "__main__":
    main()
