"""The threads MCP requests run their Django code on.

Token checks and tool calls are sync Django code, run from the event loop
with sync_to_async. With thread_sensitive=True (the default) and no
ThreadSensitiveContext around them, which /mcp doesn't have (Django's
handler makes one per request, the MCP app doesn't), every call in the
process went to one shared thread. One slow call (an S3 read, a publish, a
database connect that hangs) then held up every other MCP request in that
worker, token checks included: a 10 ms `list` waited out a 3 s
`create_upload`. That was the long tail on POST /mcp.

These calls keep no state on their thread between calls (each opens and
returns its own connection, see tools._call and auth._verify), so they run
on a small pool of their own instead. MCP_THREADS (config/settings.py)
matches the database pool, so a tool that has a thread is not also left
waiting for a connection by the other tools.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from asgiref.sync import sync_to_async
from django.conf import settings

executor = ThreadPoolExecutor(max_workers=settings.MCP_THREADS, thread_name_prefix="mcp")


def to_async(fn):
    """fn as a coroutine function that runs on one of the MCP threads."""
    return sync_to_async(fn, thread_sensitive=False, executor=executor)
