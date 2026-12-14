"""Requests that aren't a person reading a page: bots, link previews, prefetches."""

import re

# Case-insensitive substrings of a User-Agent that mean a machine, not a reader.
BOT_PATTERNS = (
    "bot",
    "crawl",
    "spider",
    "slurp",
    "preview",
    "fetch",
    "monitor",
    "curl",
    "wget",
    "httpie",
    "python-",
    "go-http",
    "java/",
    "okhttp",
    "axios",
    "node-fetch",
    "headless",
    "lighthouse",
    "facebookexternalhit",
    "embedly",
    "whatsapp",
    "telegram",
)

_BOT = re.compile("|".join(re.escape(p) for p in BOT_PATTERNS), re.IGNORECASE)


def is_bot(user_agent: str) -> bool:
    """No User-Agent at all counts as a bot: every browser sends one."""
    return not user_agent.strip() or _BOT.search(user_agent) is not None


def is_prefetch(headers) -> bool:
    """Speculative loads. A prerender that is later shown can't be told apart, so it isn't counted either."""
    purpose = f"{headers.get('Sec-Purpose', '')} {headers.get('Purpose', '')} {headers.get('X-Moz', '')}".lower()
    return "prefetch" in purpose or "prerender" in purpose
