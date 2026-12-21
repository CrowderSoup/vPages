import tempfile
from pathlib import Path

from .settings import *  # noqa: F403

SECRET_KEY = "test"
DEBUG = True
PREVIEW_ENABLED = False
FILE_STORE = "local"
FILE_STORE_DIR = Path(tempfile.mkdtemp(prefix="vpages-files-"))
STATIC_ROOT = Path(tempfile.mkdtemp(prefix="vpages-static-"))
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher", "apps.accounts.hashers.ClientSecretHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
TRUST_X_FORWARDED_FOR = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False

PUBLIC_URL = "http://testserver"
PARENT_HOST = "testserver"
MCP_RESOURCE_URL = f"{PUBLIC_URL}/mcp"
ALLOWED_HOSTS = [".testserver", "testserver", "localhost"]

POCKET_ID_URL = "https://id.example.test"
SOCIALACCOUNT_PROVIDERS = {
    "openid_connect": {
        **SOCIALACCOUNT_PROVIDERS["openid_connect"],  # noqa: F405
        "APPS": [
            {
                "provider_id": "pocketid",
                "name": "Pocket ID",
                "client_id": "test-client",
                "secret": "test-secret",
                "settings": {"server_url": POCKET_ID_URL, "oauth_pkce_enabled": True},
            }
        ],
    }
}
