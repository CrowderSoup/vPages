from pathlib import Path
from urllib.parse import urlparse

import environ
from django.conf import global_settings

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CSRF_TRUSTED_ORIGINS=(list, []),
)

BASE_DIR = Path(__file__).resolve().parent.parent
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="django-insecure-change-me-in-production")
DEBUG = env("DEBUG")
# Production sets REQUIRE_SECRET_KEY (config/deploy.yml). The image build
# runs collectstatic without one.
if env.bool("REQUIRE_SECRET_KEY", default=False) and (not SECRET_KEY or SECRET_KEY.startswith("django-insecure")):
    raise RuntimeError("SECRET_KEY must be set")

ALLOWED_HOSTS = env("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")

# Apex of the product. Project sites are https://<handle>.<this host>/<project>/.
# The landing page and the dashboard are this origin. User HTML is not.
PUBLIC_URL = env("PUBLIC_URL", default="http://localhost:8000").rstrip("/")
PARENT_HOST = urlparse(PUBLIC_URL).hostname or "localhost"
MCP_RESOURCE_URL = f"{PUBLIC_URL}/mcp"
# The vSuite app switcher by the logo: vPages' siblings, by their address.
# Empty leaves an app out of the menu.
_vtodo_raw = env("VTODO_URL", default="https://vtodo.crowdersoup.com/").strip("/")
VTODO_URL = f"{_vtodo_raw}/" if _vtodo_raw else ""
_vjournal_raw = env("VJOURNAL_URL", default="https://vjournal.crowdersoup.com/").strip("/")
VJOURNAL_URL = f"{_vjournal_raw}/" if _vjournal_raw else ""

# Waitlist review lives at /_admin. Other logged-in people do not see it.
ADMIN_HANDLES = frozenset(
    part.strip().lower() for part in env.list("ADMIN_HANDLES", default=["crowdersoup"]) if part.strip()
)

# kamal-proxy terminates TLS and sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# One proxy hop appends the client to X-Forwarded-For. The waitlist rate
# limit uses the last address. Tests leave this off and use REMOTE_ADDR.
TRUST_X_FORWARDED_FOR = env.bool("TRUST_X_FORWARDED_FOR", default=not DEBUG)

# Host-only cookies. A Domain of .vpages.site would send the dashboard
# session to every user's published pages. Never set that.
# The __Host- prefix makes the browser reject a Domain attribute, so a
# page on a user subdomain cannot plant this cookie. Path must stay /.
SESSION_COOKIE_NAME = "__Host-sessionid"
CSRF_COOKIE_NAME = "__Host-csrftoken"
SESSION_COOKIE_PATH = "/"
CSRF_COOKIE_PATH = "/"
SESSION_COOKIE_DOMAIN = None
CSRF_COOKIE_DOMAIN = None
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
CSRF_COOKIE_HTTPONLY = True
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True

INSTALLED_APPS = [
    "apps.users.apps.UsersConfig",
    "apps.pages.apps.PagesConfig",
    "apps.waitlist.apps.WaitlistConfig",
    "apps.accounts.apps.AccountsConfig",
    "apps.web.apps.WebConfig",
    "apps.stats.apps.StatsConfig",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "whitenoise.runserver_nostatic",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    "allauth.socialaccount.providers.google",
    "oauth2_provider",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "apps.web.hosts.HostMiddleware",
    "apps.web.headers.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "observability.UserMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # Last: it calls sync views itself, to label their profile samples
    # (observability/profiling.py).
    "observability.profiling.ProfileMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "apps.accounts.context_processors.sign_in",
                "apps.web.context_processors.vsuite_shell",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}
# DATABASE_PORT moves the connection to another port of the same server: 25061
# is DigitalOcean's PgBouncer pool, which is named after its database and
# takes the same login (crowder-cloud's docs/database-users.md). It's set in
# config/deploy.yml, so moving onto the pool or off it is a commit, not a
# change to the DATABASE_URL secret.
if env("DATABASE_PORT", default=""):
    DATABASES["default"]["PORT"] = env.int("DATABASE_PORT")
# Behind the pool (transaction mode) each transaction may run on a different
# server connection, so nothing may outlive one: no server-side cursors
# (.iterator()), and no prepared statements, which psycopg makes of a query
# it has run 5 times. Turning PGBOUNCER on without a pool costs nothing.
PGBOUNCER = env.bool("PGBOUNCER", default=str(DATABASES["default"].get("PORT", "")) == "25061")
POSTGRES = DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql"
if PGBOUNCER:
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
    if POSTGRES:
        DATABASES["default"].setdefault("OPTIONS", {})["prepare_threshold"] = None
if POSTGRES:
    DATABASES["default"].setdefault("OPTIONS", {})["connect_timeout"] = env.int("DB_CONNECT_TIMEOUT", default=5)
# A pool of connections per uvicorn worker, as vTodo and vJournal keep. Under
# ASGI Django can't keep a connection between requests (each request runs on
# a thread of its own), so without one every request opened a new TLS
# connection to PgBouncer before its first query: 39% of /o/token/'s wall
# time. CONN_HEALTH_CHECKS has psycopg_pool check a connection before handing
# it out, so one PgBouncer or the network dropped is replaced, not an error.
#
# Sizing (crowder-cloud's terraform/database.tf and docs/database-users.md):
# the cluster has 22 connections for every app, and the vpages PgBouncer pool
# is 1 of them. Ours are PgBouncer's clients, not the cluster's, so they never
# count against the 22; past 1 they only queue at PgBouncer for that one
# server connection. WEB_WORKERS (2) x DB_POOL_MAX (6) = 12 client connections
# leaves headroom above MCP_THREADS (4) for web, OAuth, and upload requests in
# the same worker, and min_size 1 keeps one warm per worker. Off PgBouncer
# (DATABASE_PORT unset) these are real cluster connections, so the default
# drops to 2 per worker (4 total, out of the budget that ran out on 2026-11-27
# and 2026-12-04). Timeout is how long a request waits for a free one before
# it fails. max_idle closes extras after 5 idle minutes. DB_POOL=False turns
# it off.
DB_POOL = POSTGRES and env.bool("DB_POOL", default=True)
if DB_POOL:
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN", default=1),
        "max_size": env.int("DB_POOL_MAX", default=6 if PGBOUNCER else 2),
        "timeout": env.int("DB_POOL_TIMEOUT", default=10),
        "max_idle": env.int("DB_POOL_MAX_IDLE", default=300),
    }
# Threads per worker for MCP token checks and tool calls
# (apps/mcp_server/threads.py). Each holds at most one connection, so this
# stays below the pool's max_size to leave headroom for web/OAuth/upload
# requests in the same worker (behind PgBouncer: 4 of 6; direct: 1 of 2).
_pool_max = DATABASES["default"].get("OPTIONS", {}).get("pool", {}).get("max_size")
if _pool_max is not None:
    _default_mcp_threads = min(4, max(1, _pool_max - 1)) if PGBOUNCER else max(1, _pool_max - 1)
else:
    _default_mcp_threads = 4 if PGBOUNCER else 2
MCP_THREADS = env.int("MCP_THREADS", default=_default_mcp_threads)

AUTH_USER_MODEL = "users.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Pocket ID is for people created there. Google is only for an invited
# waitlist email. Both stay off until their client id and secret are set.
# There is no public registration.
POCKET_ID_URL = env("POCKET_ID_URL", default="")
POCKET_ID_CLIENT_ID = env("POCKET_ID_CLIENT_ID", default="")
POCKET_ID_CLIENT_SECRET = env("POCKET_ID_CLIENT_SECRET", default="")
POCKET_ID_PROVIDER_ID = "pocketid"
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", default="")
GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", default="")
SOCIALACCOUNT_ONLY = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.SocialAccountAdapter"
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_UNIQUE_EMAIL = False
ACCOUNT_LOGOUT_ON_GET = False
SOCIALACCOUNT_PROVIDERS = {
    "openid_connect": {
        "OAUTH_PKCE_ENABLED": True,
        "SCOPE": ["openid", "profile", "email"],
        "APPS": [
            {
                "provider_id": POCKET_ID_PROVIDER_ID,
                "name": "Pocket ID",
                "client_id": POCKET_ID_CLIENT_ID,
                "secret": POCKET_ID_CLIENT_SECRET,
                "settings": {"server_url": POCKET_ID_URL.rstrip("/"), "oauth_pkce_enabled": True},
            }
        ]
        if POCKET_ID_URL and POCKET_ID_CLIENT_ID and POCKET_ID_CLIENT_SECRET
        else [],
    }
}
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    SOCIALACCOUNT_PROVIDERS["google"] = {
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
        "OAUTH_PKCE_ENABLED": True,
        "APPS": [
            {
                "client_id": GOOGLE_CLIENT_ID,
                "secret": GOOGLE_CLIENT_SECRET,
                "key": "",
            }
        ],
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Published files. "local" is for development and tests. Production is a
# private Spaces bucket; the app serves bytes after the auth check, so the
# bucket is not public.
FILE_STORE = env("FILE_STORE", default="local")
FILE_STORE_DIR = Path(env("FILE_STORE_DIR", default=str(BASE_DIR / "var" / "files")))
FILE_STORE_S3 = {
    "bucket": env("FILE_STORE_S3_BUCKET", default=""),
    "endpoint_url": env("FILE_STORE_S3_ENDPOINT", default="https://sfo3.digitaloceanspaces.com"),
    "region_name": env("FILE_STORE_S3_REGION", default="sfo3"),
    "access_key_id": env("FILE_STORE_S3_ACCESS_KEY_ID", default=""),
    "secret_access_key": env("FILE_STORE_S3_SECRET_ACCESS_KEY", default=""),
}

# Caps. A project is one republish of a small site, not a file host.
MAX_FILE_BYTES = env.int("MAX_FILE_BYTES", default=5 * 1024 * 1024)
MAX_PROJECT_BYTES = env.int("MAX_PROJECT_BYTES", default=20 * 1024 * 1024)
MAX_USER_BYTES = env.int("MAX_USER_BYTES", default=200 * 1024 * 1024)
MAX_FILES_PER_PROJECT = env.int("MAX_FILES_PER_PROJECT", default=200)
# A staged upload is one published file, sent as the raw request body.
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_FILE_BYTES

# Server-rendered hero preview thumbnails (Playwright Chromium).
# Each publish pushes preview_due_at forward by PREVIEW_DEBOUNCE_SECONDS so rapid
# edits coalesce into a single screenshot.
PREVIEW_ENABLED = env.bool("PREVIEW_ENABLED", default=not DEBUG)
PREVIEW_DEBOUNCE_SECONDS = env.int("PREVIEW_DEBOUNCE_SECONDS", default=30)
PREVIEW_VIEWPORT_WIDTH = env.int("PREVIEW_VIEWPORT_WIDTH", default=1200)
PREVIEW_VIEWPORT_HEIGHT = env.int("PREVIEW_VIEWPORT_HEIGHT", default=750)
PREVIEW_CAPTURE_TIMEOUT_MS = env.int("PREVIEW_CAPTURE_TIMEOUT_MS", default=15_000)
PREVIEW_SETTLE_MS = env.int("PREVIEW_SETTLE_MS", default=600)

# Resend SMTP. Username is the literal "resend". The password is the API key.
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="vPages <noreply@vpages.site>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
WAITLIST_CONFIRM_HOURS = env.int("WAITLIST_CONFIRM_HOURS", default=48)

# OAuth 2.1 authorization server for MCP clients.
# The token's user is the publisher. Tools never take a username argument.
OAUTH2_PROVIDER = {
    "OAUTH2_VALIDATOR_CLASS": "apps.accounts.oauth.VPagesOAuthValidator",
    # Client secrets are long and random, so they skip the password hasher's
    # million rounds (apps/accounts/hashers.py).
    "CLIENT_SECRET_HASHER": "client_secret_pbkdf2_sha256",
    "PKCE_REQUIRED": True,
    # localhost is a loopback name for local MCP clients. The port changes every launch.
    "ALLOW_LOCALHOST_LOOPBACK": True,
    # Desktop MCP client callback schemes (validated in apps.accounts.oauth).
    "ALLOWED_REDIRECT_URI_SCHEMES": [
        "http",
        "https",
        "cursor",
        "vscode",
        "vscode-insiders",
        "windsurf",
        "claude",
        "antigravity",
        "zed",
        "raycast",
    ],
    "OAUTH2_RESPONSE_TYPES_SUPPORTED": ["code"],
    "OAUTH2_GRANT_TYPES_SUPPORTED": ["authorization_code", "refresh_token"],
    "OAUTH2_TOKEN_ENDPOINT_AUTH_METHODS_SUPPORTED": [
        "none",
        "client_secret_basic",
        "client_secret_post",
    ],
    "SCOPES": {"vpages": "Publish, read, and manage your vPages projects"},
    "DEFAULT_SCOPES": ["vpages"],
    "ACCESS_TOKEN_EXPIRE_SECONDS": 3600,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 60 * 60 * 24 * 30,
    # Refresh tokens do not rotate, matching vJournal and vTodo: concurrent
    # agents or retried refreshes keep working instead of revoking the grant.
    "ROTATE_REFRESH_TOKEN": False,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "DCR_ENABLED": True,
    "DCR_REGISTRATION_PERMISSION_CLASSES": ("oauth2_provider.dcr.AllowAllDCRPermission",),
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
}
# Django's own list first, so people's passwords keep its default.
PASSWORD_HASHERS = [*global_settings.PASSWORD_HASHERS, "apps.accounts.hashers.ClientSecretHasher"]

# Logs to stdout, each line with the trace id GlitchTip shows for its request
# ("-" outside one), so a log line and a trace can be matched up.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"trace_id": {"()": "observability.TraceIdFilter"}},
    "formatters": {"plain": {"format": "%(levelname)s %(asctime)s %(name)s trace=%(trace_id)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["trace_id"], "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {"apps": {"level": "INFO"}},
}

# Errors, request tracing and logs to GlitchTip, profiles to Pyroscope
# (observability/). Each is off without its setting (SENTRY_DSN,
# PYROSCOPE_PASSWORD).
import observability  # noqa: E402

observability.init("web")
