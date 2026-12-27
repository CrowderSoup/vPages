"""The whole move with made-up people: a Django vPages with a PostgreSQL of its own, and an empty vPages on this computer.

    npm run build && ../.venv/bin/python -B move/check_move.py            every odd thing there can be
                     ../.venv/bin/python -B move/check_move.py --timing   how long it takes with as much as the real one has

It needs docker and the Python of the Django app. Ports: VPAGES_CHECK_PORT, the one above it, and 55433.
"""
import contextlib, hashlib, http.server, json, os, random, re, shlex, shutil, signal, subprocess, sys, threading, time
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE); REPO = os.path.dirname(WORKER)
sys.path.insert(0, f"{WORKER}/dev")
import local  # noqa: E402

TIMING = "--timing" in sys.argv
PG, PG_PORT, OLD_PORT = "vpages-move-check", 55433, local.PORT + 1
OLD, NEW = f"http://localhost:{OLD_PORT}", f"http://localhost:{local.PORT}"
T = f"{local.STATE}/move"; os.mkdir(T)
DJANGO = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}, "DATABASE_URL": f"postgres://postgres:made-up@127.0.0.1:{PG_PORT}/vpages", "FILE_STORE": "local", "FILE_STORE_DIR": f"{T}/store",
    "DEBUG": "1", "SECRET_KEY": "made-up-signing-key", "PUBLIC_URL": OLD, "ALLOWED_HOSTS": "localhost,.localhost", "ADMIN_HANDLES": "ann,nobody-like-this", "PYTHONDONTWRITEBYTECODE": "1"}
count, failed = 0, []


def ok(name, good, more=""):
    global count
    count += 1
    if not good: failed.append(name); print(f"FAIL {name}: {str(more)[:1500]}", flush=True)
def run(args, **kw): return subprocess.run(args, capture_output=True, **kw)
def must(r, what):
    if r.returncode: sys.exit(f"{what}:\n{r.stderr.decode()[-3000:]}\n{r.stdout.decode()[-1000:]}")
    return r.stdout
def django(code, **env): return must(run([sys.executable, "-B", "-"], input=("import django; django.setup()\n" + code).encode(), cwd=REPO, env={**DJANGO, "DJANGO_SETTINGS_MODULE": "config.settings", **env}), "django")
def move(*args):
    t = time.time(); r = run([sys.executable, "-B", f"{HERE}/move.py", *args], text=True); r.took = time.time() - t; r.all = r.stdout + r.stderr
    return r
STATE = f"{local.STATE}/.cloudflare/state"
HERE_LOCAL = ["--local", "--state", STATE]
def export(to, how=None, env=None):
    t = time.time()
    with open(to, "wb") as f: r = subprocess.run(how or [sys.executable, "-B", "-"], stdin=open(f"{HERE}/export.py", "rb"), stdout=f, stderr=subprocess.PIPE, cwd=REPO, env=env or DJANGO)
    r.took, r.stderr = time.time() - t, r.stderr.decode()
    return r


@contextlib.contextmanager
def postgres():
    run(["docker", "rm", "-f", PG])
    must(run(["docker", "run", "-d", "--rm", "--name", PG, "-p", f"127.0.0.1:{PG_PORT}:5432", "-e", "POSTGRES_PASSWORD=made-up", "-e", "POSTGRES_DB=vpages", "postgres:17-alpine"]), "docker")
    try:
        for _ in range(60):
            # The first server only sets things up, and doesn't listen for others.
            if run(["docker", "exec", PG, "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "vpages", "-c", "SELECT 1"], env={**os.environ, "PGPASSWORD": "made-up"}).returncode == 0: break
            time.sleep(1)
        must(run([sys.executable, "-B", "manage.py", "migrate", "--noinput"], cwd=REPO, env=DJANGO), "migrate")
        yield
    finally: run(["docker", "rm", "-f", PG])
def dump():
    text = must(run(["docker", "exec", PG, "pg_dump", "-U", "postgres", "vpages"]), "pg_dump").decode()
    return re.sub(r"^\\(un)?restrict .*$", "", text, flags=re.M)
def role(*x): return must(run(["docker", "exec", PG, "psql", "-U", "postgres", "-d", "vpages", *(y for z in x for y in ("-c", z))]), "psql")
def open_():
    """The old one is held still, as on the day of the switch, and open exports it once more by itself."""
    end = "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'postgres' AND datname = 'vpages' AND pid <> pg_backend_pid()"
    role("ALTER ROLE postgres IN DATABASE vpages SET default_transaction_read_only = on", end)
    r = move("open", f"{T}/plan", f"{T}/export", f"{T}/who.json", *HERE_LOCAL, "--old-export", shlex.join(["env", "-C", REPO, *(f"{k}={v}" for k, v in DJANGO.items()), sys.executable, "-B", "-"]))
    role("SET default_transaction_read_only = off", "ALTER ROLE postgres IN DATABASE vpages RESET default_transaction_read_only", end)
    return r
def store_files(): return {p: hashlib.sha256(open(p, "rb").read()).hexdigest() for d, _, names in os.walk(f"{T}/store") for p in [f"{d}/{n}" for n in names]}


@contextlib.contextmanager
def old_site():
    p = subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "config.asgi:application", "--host", "127.0.0.1", "--port", str(OLD_PORT), "--log-level", "warning"], cwd=REPO, env=DJANGO, stdout=open(f"{T}/old.log", "w"), stderr=subprocess.STDOUT)
    try:
        import http.client
        for _ in range(60):
            try: c = http.client.HTTPConnection("127.0.0.1", OLD_PORT); c.request("GET", "/healthz"); c.getresponse(); break
            except OSError: time.sleep(0.5)
        yield
    finally: p.terminate(); p.wait(15)


@contextlib.contextmanager
def bucket():
    """As much of S3 as reading needs, in front of the same files."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = f"{T}/store/{unquote(self.path.split('?')[0]).removeprefix('/made-up-bucket/')}"
            good = os.path.isfile(path); body = open(path, "rb").read() if good else b"<Error><Code>NoSuchKey</Code><Message>gone</Message></Error>"
            self.send_response(200 if good else 404); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_PUT(self): self.server.wrote = True; self.send_error(500)
        do_POST = do_DELETE = do_PUT
        def log_message(self, *a): pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); s.wrote = False
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try: yield s
    finally: s.shutdown()


COMMON = """
import hashlib, random, uuid, secrets
from datetime import datetime, timedelta, UTC
from apps.pages.models import *
from apps.pages.storage import get_store
from apps.pages.content import content_type_for
from apps.stats.models import *
from apps.users.models import User
from apps.waitlist.models import *
R = random.Random(7); NOW = datetime.now(UTC); TODAY = NOW.date(); S = get_store()
def person(handle, email="", **k):
    u = User(username=handle, handle=handle, email=email, **k); u.set_password("PLANTED-password"); u.save(); return u
def project(owner, slug, files, title="", visibility="public", days=30, **k):
    p = Project.objects.create(owner=owner, slug=slug, title=title, visibility=visibility)
    made = NOW - timedelta(days=days, microseconds=R.randrange(10**6))
    Project.objects.filter(pk=p.pk).update(created_at=made, updated_at=made + timedelta(days=days / 2, microseconds=123456), **k)
    rows = []
    for path, data in files.items():
        data = data.encode() if isinstance(data, str) else data
        key = f"pages/{p.pk}/{uuid.uuid4().hex}"; S.put(key, data, "")
        rows.append(ProjectFile(project=p, path=path, storage_key=key, size=len(data), sha256=hashlib.sha256(data).hexdigest(), content_type=content_type_for(path)))
    ProjectFile.objects.bulk_create(rows); return p
def stats(p, days, pages, hosts):
    for d in range(1, days + 1):
        day = TODAY - timedelta(days=d); v = R.randrange(1, 90)
        yield DayTotal(owner=p.owner, project=p, day=day, views=v, visits=v // 2 + 1)
        for x in pages: yield DayPage(project=p, day=day, path=x, views=v, visits=1)
        for x in hosts: yield DayReferrer(owner=p.owner, project=p, day=day, host=x, views=v, visits=1)
def keep(rows):
    kinds = {}
    for r in rows: kinds.setdefault(type(r), []).append(r)
    for k, v in kinds.items(): k.objects.bulk_create(v, batch_size=2000)
def picture(u, data):
    u.picture_key, u.picture_type = f"profiles/{u.pk}/{uuid.uuid4().hex}", "image/png"; S.put(u.picture_key, data, ""); u.save()
def preview(p, data, due=None):
    key = f"previews/{p.pk}/{uuid.uuid4().hex}.jpg"; S.put(key, data, ""); Project.objects.filter(pk=p.pk).update(preview_key=key, preview_content_type="image/jpeg", preview_updated_at=NOW - timedelta(days=1), preview_due_at=due)
"""

RICH = COMMON + """
from django.contrib.sessions.models import Session
from oauth2_provider.models import get_application_model, get_access_token_model
gone = person("gone-by-now", "gone@example.com"); gone.delete()
ann = person("ann", "Ann@Example.com", first_name="Ann", last_name="O'Hara", display_name="Ann \\u2603 \\"quoted\\"; DROP TABLE people;--", bio="Line one\\nLine two \\U0001f600 'x' ?1 $2 \\\\ %s")
bob = person("bob-the-second", "bob@example.com", display_name="\\u00fc" * 80, bio="\\U0001f600" * 500)
cat = person("cat", "cat@example.com", is_active=False); dan = person("dan", "dan@example.com"); eve = person("eve")
same = b"<!doctype html><p>the same everywhere</p>"
front = project(ann, "front", {"index.html": "<h1>caf\\u00e9 \\U0001f600</h1>", "empty.txt": b"", "empty.html": b"", "docs/index.html": same, "docs/a.css": "a{}", "bin.dat": bytes(range(256)) * 40, "~x_y-z.JSON": "{}", "noending": b"\\r\\n\\x00\\xff"}, title="\\u00e9\\U0001f600" * 40, days=300)
big = project(ann, "big", {"index.html": same, **{f"{'d' * 100}/{'e' * 100}/{i:03}.html": f"<p>{i}" for i in range(199)}}, title="Two hundred", days=200)
secret = project(ann, "secret", {"index.html": "<p>PRIVATE", "same.html": same}, visibility="private", days=100)
site = project(bob, "my-site", {"index.html": "<h1>Root", "about/index.html": same, "style.css": "b{}", "large.bin": random.Random(3).randbytes(5242880)}, title="x" * 80, days=90)
theirs = project(bob, "a" * 63, {"index.html": same}, days=5); off = project(cat, "still-up", {"index.html": same, "x.txt": "x"}, days=4)
nothing = project(bob, "no-index", {"only.txt": "text"}, days=3)
ProjectGrant.objects.bulk_create([ProjectGrant(project=secret, email=f"reader{i}@example.com") for i in range(48)] + [ProjectGrant(project=secret, email="bob@example.com"), ProjectGrant(project=secret, email="dan@example.com")])
for p, slugs in [(front, ["old-front", "older-front"]), (site, ["first-name"]), (secret, ["was-secret"])]:
    for s in slugs: ProjectAlias.objects.create(project=p, owner=p.owner, slug=s)
ann.picture_key = ""; picture(ann, b"\\x89PNG made up"); bob.profile_project = site; bob.save(); picture(bob, b"\\x89PNG another")
User.objects.filter(pk=dan.pk).update(profile_project=secret)
preview(front, b"jpeg one"); preview(big, b"jpeg two", due=NOW); preview(secret, b"jpeg three")
Project.objects.filter(pk=theirs.pk).update(preview_due_at=NOW)
keep(stats(front, 400, ["/", "/docs/", "/bin's.html"], ["", "news.example", "xn--caf-dma.example"])); keep(stats(site, 400, ["/"], [""]))
keep(DayTotal(owner=ann, project=None, day=TODAY - timedelta(days=d), views=9, visits=3) for d in range(1, 401)); keep(DayReferrer(owner=ann, project=None, day=TODAY - timedelta(days=d), host="", views=9, visits=3) for d in range(1, 401))
for day in (TODAY, TODAY - timedelta(days=1)):
    StatsSalt.objects.create(day=day, secret=b"PLANTED-salt-32-bytes-of-it-----")
    Hit.objects.bulk_create([Hit(owner=p.owner, project=p, day=day, path=R.choice(["/", "/docs/"]), visitor=f"{R.randrange(9):016x}", referrer=R.choice([None, "", "news.example"])) for p in (front, site) for _ in range(60)])
for i, (conf, inv) in enumerate([(None, None), (NOW, None), (NOW, NOW), (None, None)]):
    WaitlistEntry.objects.create(email=f"waiting{i}@example.com", preferred_username=["wanted", "wanted", "other", "third"][i], provider="email", token_hash=hashlib.sha256(str(i).encode()).hexdigest() if i else "", confirmed_at=conf, invited_at=inv, confirm_expires_at=NOW + timedelta(days=2) if i else None)
WaitlistAttempt.objects.create(ip="203.0.113.9", email="PLANTED-attempt@example.com")
Session.objects.create(session_key="PLANTED-session", session_data="PLANTED-data", expire_date=NOW + timedelta(days=9))
app = get_application_model().objects.create(name="PLANTED-app", client_type="public", authorization_grant_type="authorization-code", redirect_uris="https://app.example/")
get_access_token_model().objects.create(user=ann, application=app, token="PLANTED-token", expires=NOW + timedelta(days=9), scope="")
Upload.objects.create(owner=ann, token_hash="PLANTED-upload", expires_at=NOW + timedelta(hours=1))
"""

LIKE_REAL = COMMON + """
people = [person(h, f"{h}@example.com") for h in ["ann", "bob", "cat", "dan", "eve"]]
sizes = [R.lognormvariate(9.5, 1.6) for _ in range(513)]; k = 35e6 / sum(sizes); sizes = [min(5_000_000, int(s * k)) for s in sizes]
many = [1] * 61
for _ in range(513 - 61): many[min(60, int(R.expovariate(1 / 12)))] += 1
for i, n in enumerate(many):
    n = min(n, 200)
    p = project(people[0] if i < 40 else people[i % 5], f"page-{i}", {("index.html" if j == 0 else f"files/{j}.{R.choice(['js', 'css', 'png', 'html'])}"): R.randbytes(sizes.pop()) for j in range(n)}, visibility="private" if i % 4 == 0 else "public", days=200 - i)
    preview(p, R.randbytes(40000)); keep(stats(p, 60, ["/", "/files/1.html"], ["", "news.example"]))
Hit.objects.bulk_create([Hit(owner=p.owner, project=p, day=TODAY, path="/", visitor=f"{i:016x}", referrer="") for p in Project.objects.all() for i in range(5)])
"""


def tar_out(name, **k):
    """Export and unpack, as someone would."""
    r = export(f"{T}/{name}.tar", **k)
    if r.returncode: sys.exit(f"export:\n{r.stderr}")
    u = move("unpack", f"{T}/{name}.tar", f"{T}/{name}")
    if u.returncode: sys.exit(f"unpack:\n{u.all}")
    return r, u


def empty():
    """The new one with nothing in it."""
    shutil.rmtree(f"{local.STATE}/.cloudflare", ignore_errors=True)
    r = local.cf("d1", "migrations", "apply", local.D1, "--local")
    if r.returncode: sys.exit(r.stderr)


def verify(plan="plan", folder="export", mapping="who.json", *more): return move("verify", f"{T}/{plan}", f"{T}/{folder}", f"{T}/{mapping}", *HERE_LOCAL, *more)
def why(plan="plan"): return open(f"{T}/{plan}/verify.txt", encoding="utf-8").read()
SITES = ["--old", OLD, "--new", NEW]


def timing():
    django(LIKE_REAL)
    e, u = tar_out("export"); print(e.stderr + u.stdout)
    json.dump({h: {"sub": f"dev:{h}"} for h in ["ann", "bob", "cat", "dan", "eve"]}, open(f"{T}/who.json", "w"))
    b = move("build", f"{T}/export", f"{T}/who.json", f"{T}/plan"); print(b.all); empty()
    l = move("load", f"{T}/plan", *HERE_LOCAL); print(l.all); again = move("load", f"{T}/plan", *HERE_LOCAL); print(again.all)
    v0 = verify("plan", "export", "who.json"); op = open_()
    local.start(VPAGES_DEV="1")
    with old_site(): v = verify("plan", "export", "who.json", *SITES, "--only-pages")
    print(v0.all + op.all + v.all)
    for name, r in [("export", e), ("unpack", u), ("build", b), ("load", l), ("load again", again), ("verify", v0), ("open", op), ("verify pages", v)]: ok(name, r.returncode == 0, getattr(r, "all", "")); print(f"{name:<11}{r.took:6.1f} s")


def everything():
    django(RICH)
    # Lost and altered files, which the old site has no idea of.
    import glob
    keys = json.loads(django("import json\nfrom apps.pages.models import *\nprint(json.dumps({f.path: f.storage_key for f in ProjectFile.objects.filter(project__slug='front')} | {'theirs': ProjectFile.objects.get(project__slug='still-up', path='x.txt').storage_key}))"))
    os.remove(f"{T}/store/{keys['docs/a.css']}"); os.remove(f"{T}/store/{keys['theirs']}")
    before, files = dump(), store_files()

    # --- export ------------------------------------------------------------------------------------------------------
    e, u = tar_out("export")
    ok("export only read", dump() == before and store_files() == files)
    ok("it says what is lost", "MISSING: 2 files" in e.stderr and "2 files were missing" in u.stdout, e.stderr + u.all)
    raw = open(f"{T}/export.tar", "rb").read()
    ok("no secrets in it", b"PLANTED" not in raw and b"pbkdf2" not in raw and b"made-up" not in raw and b"argon" not in raw)
    ok("nothing personal said", "example.com" not in e.stderr and "ann" not in e.stderr, e.stderr)
    with bucket() as s:
        # As in the live container: Python 3.13, nothing to write to, an ordinary user, and files in a bucket.
        env = {**DJANGO, "FILE_STORE": "s3", "FILE_STORE_S3_BUCKET": "made-up-bucket", "FILE_STORE_S3_ENDPOINT": f"http://127.0.0.1:{s.server_port}", "FILE_STORE_S3_ACCESS_KEY_ID": "made-up", "FILE_STORE_S3_SECRET_ACCESS_KEY": "made-up", "DATABASE_PORT": str(PG_PORT), "PGBOUNCER": "1"}
        r, _ = tar_out("export-s3", env=env)
        ok("the same from a bucket", all(json.load(open(f"{T}/export/{n}")) == json.load(open(f"{T}/export-s3/{n}")) for n in os.listdir(f"{T}/export") if n.endswith(".json") and n != "export.json") and set(os.listdir(f"{T}/export/bytes")) == set(os.listdir(f"{T}/export-s3/bytes")) and not s.wrote, r.stderr)
        packages = next(p for p in sys.path if p.endswith("site-packages"))
        if sys.version_info[:2] == (3, 13):
            box = ["docker", "run", "--rm", "-i", "--network", "host", "--read-only", "--user", "65534:65534", "-w", "/app", "-v", f"{REPO}:/app:ro", "-v", f"{packages}:/packages:ro", "-e", "PYTHONPATH=/packages", *(x for k, v in env.items() if k not in ("PATH", "HOME", "LANG") for x in ("-e", f"{k}={v}")), "python:3.13-bookworm", "python", "-"]
            r, _ = tar_out("export-box", how=box); ok("the same from a container it can't write in", set(os.listdir(f"{T}/export/bytes")) == set(os.listdir(f"{T}/export-box/bytes")), r.stderr)
        else: print(f"skipped: the container (it has Python 3.13, these packages are for {sys.version_info[0]}.{sys.version_info[1]})")
    open(f"{T}/cut.tar", "wb").write(raw[:len(raw) // 2]); r = move("unpack", f"{T}/cut.tar", f"{T}/cut"); ok("a cut-off tar is refused", r.returncode != 0, r.all)

    # --- build -------------------------------------------------------------------------------------------------------
    who = {"ann": {"sub": "dev:ann", "email": "Ann@Example.com", "admin": True}, "bob-the-second": {"sub": "dev:bob-the-second", "email": "Bob.New@example.com"}, "cat": {"sub": "dev:cat"}, "dan": {"sub": "dev:dan"}, "eve": {"sub": "dev:eve"}}
    def build(name, m, *more): json.dump(m, open(f"{T}/{name}.json", "w")); return move("build", f"{T}/export", f"{T}/{name}.json", f"{T}/{name}-plan", *more)
    both = ["--missing=skip", "--altered=keep"]
    r = build("short", {k: v for k, v in who.items() if k not in ("dan", "eve")}, *both); ok("people who aren't mapped stop it, by name", r.returncode == 1 and "dan: isn't in the mapping" in r.stderr and "eve: isn't" in r.stderr and not os.path.exists(f"{T}/short-plan"), r.all)
    r = build("wrong", {**who, "zed": {"sub": "x"}, "eve": {"sub": "dev:ann"}, "dan": {"sub": "dan", "admn": True}, "cat": {"sub": ""}}, *both); ok("a wrong mapping is refused", r.returncode == 1 and all(x in r.stderr for x in ["zed: nobody", "eve: someone else", "dan: only sub", "cat: sub has to be"]), r.all)
    r = build("lost", who); ok("lost files stop it, by name", r.returncode == 1 and "ann/front/docs/a.css" in r.stderr and "cat/still-up/x.txt" in r.stderr, r.all)
    shutil.copytree(f"{T}/export", f"{T}/odd"); odd = json.load(open(f"{T}/odd/files.json")); odd[0]["sha256"] = "0" * 64; json.dump(odd, open(f"{T}/odd/files.json", "w"))
    r = move("build", f"{T}/odd", f"{T}/lost.json", f"{T}/odd-plan", "--missing=skip"); ok("altered files stop it too", r.returncode == 1 and "aren't what the database says" in r.stderr, r.all)
    r = build("half", {k: v for k, v in who.items() if k != "eve"}, "--unmapped=keep", *both); half = json.load(open(f"{T}/half-plan/plan.json"))["tables"]["people"]
    ok("--unmapped=keep brings them along without a way in", r.returncode == 0 and "nobody can sign in as: eve" in r.stdout and [x[1] for x in half["rows"]] == ["dev:ann", "dev:bob-the-second", "dev:cat", "dev:dan", None], r.all)
    json.dump(who, open(f"{T}/who.json", "w")); r = move("build", f"{T}/export", f"{T}/who.json", f"{T}/plan", *both); print(r.stdout); ok("build", r.returncode == 0, r.all)
    sizes = [os.path.getsize(p) for p in glob.glob(f"{T}/plan/sql/*")]; ok("no piece of SQL over 100 KB", max(sizes) < 100_000, max(sizes))
    move("build", f"{T}/export", f"{T}/who.json", f"{T}/twin", *both); ok("the same plan every time", open(f"{T}/twin/plan.json").read() == open(f"{T}/plan/plan.json").read())

    # The previews branch's migration, wherever it is by now.
    four = next(iter(glob.glob(f"{WORKER}/migrations/0004_pictures.sql") + glob.glob(f"{REPO}/../vPages-blood/worker/migrations/0004_pictures.sql")), None)
    if four:
        shutil.copytree(f"{WORKER}/migrations", f"{T}/migrations", dirs_exist_ok=True); shutil.copy(four, f"{T}/migrations/")
        r = move("build", f"{T}/export", f"{T}/who.json", f"{T}/pictures", *both, "--migrations", f"{T}/migrations"); x = json.load(open(f"{T}/pictures/plan.json"))["tables"] if r.returncode == 0 else None
        if x:
            v = [dict(zip(x["versions"]["columns"], y)) for y in x["versions"]["rows"]]; p = {y["current"]: y for y in [dict(zip(x["projects"]["columns"], y)) for y in x["projects"]["rows"]]}
            got = {p[y["id"]]["slug"]: (y["picture_key"] is not None, p[y["id"]]["preview_key"] is not None, p[y["id"]]["preview_due_at"] > 0) for y in v}
            ok("pictures belong to the version", got["front"] == (True, True, False) and got["secret"] == (True, True, False) and got["big"] == (False, True, True) and got["still-up"] == (False, False, True), got)
        else: ok("pictures", False, r.all)
    else: print("skipped: pictures of versions (no 0004_pictures.sql)")

    # --- load, stopped again and again ---------------------------------------------------------------------------------
    r = move("load", f"{T}/plan", "--local", "--state", f"{T}/nowhere"); ok("without tables it says so", r.returncode == 1 and "migrations first" in open(f"{T}/plan/refused.txt").read(), r.all)
    r = move("load", f"{T}/plan"); ok("it wants to know where", r.returncode == 2 and "--remote" in r.stderr, r.all)
    empty(); stops, middle = 0, False
    # Stopped after some seconds, or that long after the last file was sent, when the rows are on their way.
    for after, rows in [(6, False), (14, False), (20, False), (1.5, True), (2.5, True)]:
        p = subprocess.Popen([sys.executable, "-B", f"{HERE}/move.py", "load", f"{T}/plan", *HERE_LOCAL], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, text=True)
        line, told = "", []
        while rows and not line.startswith("files:"):
            line = p.stdout.readline(); told.append(line)
            if not line: break
        try: p.wait(after); ok(f"load {after} didn't end by itself", False, "".join(told) + p.stdout.read())
        except subprocess.TimeoutExpired: os.killpg(p.pid, signal.SIGKILL); p.wait(); stops += 1
        n = local.sql("SELECT (SELECT COUNT(*) FROM objects) o, (SELECT COUNT(*) FROM projects) p, (SELECT COUNT(*) FROM day_pages) d, (SELECT COUNT(*) FROM waitlist) w")[0]; middle |= n["p"] > 0 and n["w"] == 0
        print(f"  killed {after} s after {'the files' if rows else 'the start'}: {n}, {len(local.bucket())} files", flush=True)
        if stops == 4: r = verify(); ok("half a load isn't taken for a whole one", r.returncode == 1, r.all)
    ok("it was stopped among the rows too", middle)
    ok("it was stopped a few times", stops >= 4, stops)
    r = move("load", f"{T}/plan", *HERE_LOCAL); print(r.stdout); ok("load goes on", r.returncode == 0, r.all)
    r = move("load", f"{T}/plan", *HERE_LOCAL); ok("loading again does nothing", r.returncode == 0 and "files: 0 sent" in r.stdout and "rows: 0 of" in r.stdout, r.all)

    # --- verify, mismatches and load refusals before opening --------------------------------------------
    r = verify("plan", "export", "who.json"); print(r.stdout); ok("verify", r.returncode == 0, r.all + why())
    ok("it says nothing personal", "example.com" not in r.stdout and "ann" not in r.stdout.replace("planned", ""), r.stdout)
    ok("the old one still wasn't written to", dump() == before and store_files() == files)
    find = lambda path: local.one("SELECT f.key FROM version_files f JOIN versions v ON v.id = f.version JOIN projects p ON p.id = v.project WHERE p.slug = 'front' AND f.path = ?", path)
    key = find("index.html"); good = open(f"{T}/store/{keys['index.html']}", "rb").read(); one = bytes([good[0] ^ 1]) + good[1:]
    open(f"{T}/one", "wb").write(one); open(f"{T}/good", "wb").write(good); put = lambda f: move_put(key, f)
    def notices(name, change, back, say, *more):
        change(); r = verify("plan", "export", "who.json", *more); text = why(); back()
        ok(f"notices {name}", r.returncode == 1 and say in text, r.all + text)
    notices("one byte", lambda: put("one"), lambda: put("good"), key)
    sql = lambda *x: lambda: local.sql(*x)
    notices("one row", sql("UPDATE day_totals SET views = views + 1 WHERE person = 2 AND project = '' AND day = (SELECT MIN(day) FROM day_totals)"), sql("UPDATE day_totals SET views = views - 1 WHERE person = 2 AND project = '' AND day = (SELECT MIN(day) FROM day_totals)"), "day_totals")
    notices("one share that is gone", sql("DELETE FROM grants WHERE email = 'reader7@example.com'"), sql("INSERT INTO grants SELECT id, 'reader7@example.com' FROM projects WHERE slug = 'secret'"), "reader7@example.com")
    for x in ["INSERT INTO grants SELECT id, 'stranger@example.com' FROM projects WHERE slug = 'secret'", "UPDATE projects SET title = title || ' ' WHERE slug = 'big'", "UPDATE projects SET visibility = 'public' WHERE slug = 'secret'", "UPDATE sqlite_sequence SET seq = 1 WHERE name = 'people'"]: local.sql(x)
    r = verify("plan", "export", "who.json"); text = why()
    ok("notices all of several things", r.returncode == 1 and all(x in text for x in ["stranger@example.com", "title is", "visibility is", "people: sequence is", "users_user"]), r.all + text)
    for x in ["DELETE FROM grants WHERE email = 'stranger@example.com'", "UPDATE projects SET title = 'Two hundred' WHERE slug = 'big'", "UPDATE projects SET visibility = 'private' WHERE slug = 'secret'", "UPDATE sqlite_sequence SET seq = (SELECT last_value - CASE WHEN is_called = 0 THEN 1 ELSE 0 END FROM source_sequences WHERE table_name = 'users_user') WHERE name = 'people'"]: local.sql(x)
    r = verify("plan", "export", "who.json"); ok("and it is all right again", r.returncode == 0, r.all + why())

    # --- somewhere else's data, before open ------------------------------------------------------------
    def refused(name, change, back, say):
        change(); was = local.sql("SELECT * FROM grants ORDER BY project, email"); r = move("load", f"{T}/plan", *HERE_LOCAL); text = open(f"{T}/plan/refused.txt").read()
        ok(f"load refuses {name}", r.returncode == 1 and say in text and "Nothing was written" in r.stderr and local.sql("SELECT * FROM grants ORDER BY project, email") == was, r.all + text); back()
    refused("a person of someone else's", sql("INSERT INTO people (id, handle, made_at) VALUES (1, 'stranger', 1)"), sql("DELETE FROM people WHERE id = 1"), "isn't from this move")
    refused("a row that changed", sql("UPDATE people SET bio = 'new' WHERE handle = 'dan'"), sql("UPDATE people SET bio = '' WHERE handle = 'dan'"), "bio")
    refused("a table the move leaves empty", sql("INSERT INTO sessions VALUES ('x', 2, 1, 1, 1)"), sql("DELETE FROM sessions"), "sessions")
    refused("a bucket with something else in it", lambda: move_put("pages/other/thing", "good"), lambda: local.cf("r2", "objects", "delete", "pages/other/thing", "--bucket-name", "vpages-files", "--local", "--force"), "pages/other/thing")

    # --- open explicitly, then compare the live pages and page-level changes ---------------------------
    op = open_()
    ok("open runs verification itself and writes the open marker", op.returncode == 0 and "Opened vPages" in op.stdout, op.all)
    r = move("load", f"{T}/plan", *HERE_LOCAL)
    ok("load refuses after open", r.returncode != 0 and "opened" in r.stderr, r.all)
    local.start(VPAGES_DEV="1")
    with old_site():
        r = verify("plan", "export", "who.json", *SITES, "--only-pages"); print(r.stdout); ok("verify pages old against new", r.returncode == 0 and "version_files" not in r.stdout, r.all)
        ok("the old one still wasn't written to", dump() == before and store_files() == files)
        def only_pages(): return verify("plan", "export", "who.json", *SITES, "--only-pages")
        put("one"); r = only_pages(); ok("one byte shows at the page too", r.returncode == 1 and "ann/front/" in why(), r.all); put("good")
        r = only_pages(); ok("and it is right again", r.returncode == 0, r.all + why())

    # --- the old one, read-only ------------------------------------------------------------------------------------------
    chrome = {"host": f"ann.localhost:{OLD_PORT}", "user-agent": local.CHROME}
    def old(path):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", OLD_PORT, timeout=30); c.request("GET", path, headers=chrome); x = c.getresponse(); return x.status, x.read()
    # The first view of a day also adds up the days before it.
    hits = "from apps.stats.models import *; from datetime import *; print(Hit.objects.filter(day=datetime.now(UTC).date()).count())"
    with old_site():
        was = int(django(hits)); ok("the old one serves and counts", old("/front/")[0] == 200 and int(django(hits)) == was + 1)
        role("ALTER ROLE postgres IN DATABASE vpages SET default_transaction_read_only = on", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'postgres' AND datname = 'vpages' AND pid <> pg_backend_pid()")
        seen = [old("/front/") for _ in range(4)]; ok("read-only, it still serves", all(x == (200, open(f"{T}/store/{keys['index.html']}", "rb").read()) for x in seen) and int(django(hits)) == was + 1, seen)
        try_it = "from apps.users.models import User\nfrom apps.pages import services\ntry: services.publish(User.objects.get(handle='ann'), 'front', [{'path': 'index.html', 'text': 'new'}]); print('went through')\nexcept Exception as e: print(type(e.__cause__ or e).__name__)"
        r = django(try_it).decode(); ok("but nobody can publish", "ReadOnlySqlTransaction" in r, r)
        r = export(f"{T}/late.tar"); ok("and the export still works", r.returncode == 0, r.stderr)
        role("SET default_transaction_read_only = off", "ALTER ROLE postgres IN DATABASE vpages RESET default_transaction_read_only", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'postgres' AND datname = 'vpages' AND pid <> pg_backend_pid()")
        r = django(try_it).decode(); ok("and it can be taken back", "went through" in r, r)

    # --- living there ----------------------------------------------------------------------------------------------------
    ann, bob, dan = local.Person("ann", "ann@example.com"), local.Person("bob-the-second", "bob.new@example.com"), local.Person("dan")
    ok("people find their pages", {p["slug"] for p in ann.do("list")["projects"]} == {"front", "big", "secret"} and local.one("SELECT COUNT(*) FROM people") == 5, ann.do("list"))
    ok("a share follows to the new address", [p["slug"] for p in bob.do("list")["shared"]] == ["secret"] and [p["slug"] for p in dan.do("list")["shared"]] == ["secret"], bob.do("list"))
    r = local.Browser().post("/_dev/in", {"handle": "cat", "email": "cat@example.com"}); ok("someone turned off stays out", r.status == 403, r)
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", ann.get("/projects/front/?tab=history").body)); ok("History says where it came from", "Moved from the old vPages · 7 files" in t and "Published by Moved" not in t and "Live now" in t, t[600:1800])
    v = ann.versions("front"); ok("and so does the list for apps", len(v) == 1 and v[0]["by"] == "Moved from the old vPages" and v[0]["number"] == 1, v)
    r = local.Browser().get("/waitlist/confirm/3/"); ok("a confirmation link from before still works", r.status == 200 and local.one("SELECT confirmed_at > 0 FROM waitlist WHERE username = 'third'") == 1, r)
    ok("admin is who the mapping says", ann.get("/_admin").status == 200 and bob.get("/_admin").status == 404, (ann.get("/_admin"), bob.get("/_admin")))
    ann.publish("front", {"index.html": "<p>after the move"}); v = ann.versions("front"); ok("publishing goes on from there", [x["number"] for x in v] == [2, 1] and local.at("ann", "/front/").body == "<p>after the move", v)
    ann.do("restore", "front", version=v[1]["id"]); ok("and the old page can come back", local.at("ann", "/front/").raw == good and local.at("ann", "/front/docs/").status == 200, local.at("ann", "/front/"))
    n = len(local.bucket()); views = local.one("SELECT SUM(views) FROM day_totals WHERE project != ''"); local.tick()
    ok("the timer takes nothing away", len(local.bucket()) == n and local.one("SELECT COUNT(*) FROM projects") == 7 and local.one("SELECT COUNT(*) FROM version_files f JOIN projects p ON p.current = f.version") == 216, (n, len(local.bucket()), local.one("SELECT COUNT(*) FROM version_files f JOIN projects p ON p.current = f.version")))
    ok("and folds yesterday", local.one("SELECT SUM(views) FROM day_totals WHERE project != ''") == views + 120 and local.one("SELECT COUNT(*) FROM hits") == 120, (views, local.one("SELECT COUNT(*) FROM hits")))
    ok("nothing went wrong unseen", "is missing" not in local.log().replace(keys["docs/a.css"], ""), local.log())


def move_put(key, name): must(run(["npx", "--no-install", "cf", "r2", "objects", "put", key, "--bucket-name", "vpages-files", "--local", "--file", f"{T}/{name}"], cwd=local.STATE, env={**local.ENV, "VPAGES_DEV": "1"}, timeout=60), "put")


try:
    with postgres(): (timing if TIMING else everything)()
finally:
    local.stop(); shutil.rmtree(local.STATE, ignore_errors=True)
failed += [x for x in local.failed]
print(f"{count} checks, {len(failed)} failed" + "".join(f"\n  {f}" for f in failed)); sys.exit(bool(failed))
