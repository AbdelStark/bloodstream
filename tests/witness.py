#!/usr/bin/env python3
"""Publishes into a running cluster while somebody else breaks it, then reads everything back.

    python3 witness.py SECONDS HOST:PORT,HOST:PORT,... [STREAM]

It needs only the Python client, from the same directory or from `PYTHONPATH`. The token is in
`BLOODSTREAM_TOKEN`. With the name of a stream it goes on with what is there, and leaves it there.
tests/compose.sh and tests/kubernetes.sh use it."""

import os
import sys
import time

import bloodstream as bs

seconds, servers = float(sys.argv[1]), sys.argv[2].split(",")
token = os.environ.get("BLOODSTREAM_TOKEN", "")
kept = len(sys.argv) > 3
stream = sys.argv[3] if kept else f"witness-{os.getpid()}-{int(time.time())}"


def client(until):
    """The primary, as soon as there is one."""
    while True:
        try:
            c = bs.connect(servers, token=token, timeout=3)
            if not c.follower:
                return c
            c.close()
        except (bs.Lost, OSError):
            pass
        assert time.monotonic() < until, "no primary"
        time.sleep(0.02)


start = last = time.monotonic()
longest, told, c = 0.0, {}, None
made = False
# A publish without an answer may be stored or not. So the last one is sent again until there is an answer,
# also after the time is over. Otherwise one message more than was confirmed would be right, and look wrong.
open_publish = False
while time.monotonic() < start + seconds or open_publish:
    try:
        if c is None:
            c = client(time.monotonic() + 120)
        if not made:
            try:
                c.create_stream(stream)
            except bs.Refused as e:
                if e.code != "already exists":
                    raise
            if kept:
                last_seq = c.info(stream)["streams"][0]["last_seq"]
                told = {n: n + 1 for n in range(last_seq)}
                print(f"{last_seq} messages were there", flush=True)
            made, last = True, time.monotonic()
            print("publishing", flush=True)
        n = len(told)
        open_publish = True
        told[n] = c.publish(stream, "n", str(n), id=f"n{n}")
        open_publish = False
        now = time.monotonic()
        longest, last = max(longest, now - last), now
        time.sleep(0.001)
    except (bs.Lost, bs.Refused, OSError):
        if c:
            c.close()
        c = None
        time.sleep(0.02)

found, at = [], 1
deadline = time.monotonic() + 120
c = c or client(deadline)
while len(found) < len(told):
    assert time.monotonic() < deadline, f"{len(told) - len(found)} messages are missing"
    try:
        got = c.fetch(stream, at, wait_ms=1000)
    except (bs.Lost, bs.Refused, OSError):
        c.close()
        c = client(deadline)
        continue
    found += [(m.seq, bytes(m.payload).decode()) for m in got.messages]
    at = got.next
want = [(told[n], str(n)) for n in range(len(told))]
if found != want:
    at = next((i for i, (a, b) in enumerate(zip(found, want)) if a != b), min(len(found), len(want)))
    sys.exit(f"what was read is not what was confirmed: {len(found)} read, {len(want)} confirmed, they differ at "
             f"{at}: {found[at:at + 3]} read, {want[at:at + 3]} confirmed")
while not kept:
    try:
        c.delete_stream(stream)
        break
    except (bs.Lost, bs.Refused, OSError) as e:
        if getattr(e, "code", "") == "not found":
            break
        assert time.monotonic() < deadline, f"the stream cannot be deleted: {e}"
        c.close()
        c = client(deadline)
print(f"{len(told)} messages confirmed, all there once and in order. Longest pause {longest:.2f} s", flush=True)
