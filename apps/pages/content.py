"""What a project is allowed to contain, and how a browser should see it."""

from __future__ import annotations

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".tsv": "text/tab-separated-values; charset=utf-8",
    ".yaml": "text/yaml; charset=utf-8",
    ".yml": "text/yaml; charset=utf-8",
    ".toml": "application/toml; charset=utf-8",
    ".xml": "application/xml",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".webmanifest": "application/manifest+json",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".wasm": "application/wasm",
}

# A project is a bucket of static files. These are not static files.
REJECTED_SUFFIXES = {
    ".php",
    ".phtml",
    ".py",
    ".rb",
    ".cgi",
    ".pl",
    ".asp",
    ".aspx",
    ".jsp",
    ".sh",
    ".exe",
    ".dll",
    ".so",
    ".htaccess",
    ".env",
}


def content_type_for(path: str) -> str:
    dot = path.rfind(".")
    if dot == -1:
        return "application/octet-stream"
    return CONTENT_TYPES.get(path[dot:].lower(), "application/octet-stream")


_TEXT_APPLICATION_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/toml",
        "application/manifest+json",
        "application/javascript",
    }
)


def is_text_content_type(content_type: str) -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return mime.startswith("text/") or mime in _TEXT_APPLICATION_TYPES or mime == "image/svg+xml"


def suffix_rejected(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if name in {".htaccess", ".env"}:
        return True
    dot = name.rfind(".")
    if dot == -1:
        return False
    return name[dot:] in REJECTED_SUFFIXES
