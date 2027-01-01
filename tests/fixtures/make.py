"""Writes the data directory `data-1` with the format of record version 1. Run it only for a new
format, into a new directory: the old one must stay as it is, because servers out there have it.

    python3 tests/fixtures/make.py path/to/bloodstream
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from harness import Server, bs  # noqa: E402

target = os.path.join(os.path.dirname(__file__), "data-1")
assert not os.path.exists(target), "it exists"
with Server() as s:
    with s.client() as c:
        c.create_stream("agents", segment_bytes=65_536, dedupe_ms=1000)
        c.create_consumer("agents", "w", filter="job.*", lease_ms=1000, max_deliver=2)
        for i in range(70):
            c.publish("agents", f"job.{i % 3}", f"{i}".encode() + b"." * 1000, id=f"id-{i}")
        work = c.pull("agents", "w", max=3).messages
        c.publish("agents", "result", b"of 1", consumer="w", done=[work[0]])
        c.fork("agents", "job.0", "branch", at=4)
        c.publish("agents", "branch", b"another way")
        c.create_stream("empty", retain_bytes=1_000_000)
    s.stop()
    shutil.copytree(s.dir.name, target, ignore=shutil.ignore_patterns("lock", "*.lock", "LOCK"))
