"""Hours of load, kills and failovers with other random numbers in every round.

    python3 tests/soak.py path/to/bloodstream [minutes] [seed]

Each round checks the whole log: nothing acknowledged may be lost, nothing may be stored twice. One
server lives through all of it, so that leaks show.
"""

import os
import random
import sys
import threading
import time

import end_to_end
from harness import Server, bs

MINUTES = float(sys.argv[2]) if len(sys.argv) > 2 else 10
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else random.randrange(1 << 32)


def resources(s):
    with open(f"/proc/{s.process.pid}/status") as f:
        kb = next(int(x.split()[1]) for x in f if x.startswith("VmRSS:"))
    return kb, len(os.listdir(f"/proc/{s.process.pid}/fd"))


def steady(s, stop, out):
    """New subjects, ids, clients and consumers without end, in a stream that keeps its size."""
    try:
        with s.client() as c:
            c.create_stream("a", segment_bytes=1 << 20, retain_bytes=8 << 20, dedupe_ms=2000)
            c.create_consumer("a", "w", lease_ms=100, max_deliver=3)
        i = 0
        while not stop.is_set():
            with s.client() as c:
                for _ in range(50):
                    c.publish_batch("a", [bs.Draft(f"run.{i}.{k}", bytes(500), f"{i}-{k}") for k in range(20)])
                    i += 1
                    work = c.pull("a", "w", max=40).messages
                    c.done("a", "w", *work[: len(work) * 3 // 4])
                    c.fetch("a", bs.NEW)
                    c.history("a", f"run.{i - 1}.3")
                c.create_consumer("a", "extra")
                c.delete_consumer("a", "extra")
            out["messages"] = i * 20
            time.sleep(0.01)
    except BaseException as e:
        out["error"] = e


def main():
    rng = random.Random(SEED)
    print(f"seed {SEED}, {MINUTES:g} minutes", flush=True)
    end = time.monotonic() + MINUTES * 60
    stop, out = threading.Event(), {}
    with Server() as s:
        t = threading.Thread(target=steady, args=(s, stop, out))
        t.start()
        began, first, n = time.monotonic(), None, 0
        try:
            while time.monotonic() < end:
                seed = rng.randrange(1 << 32)
                what = rng.choice((end_to_end.test_kill, end_to_end.test_failover))
                try:
                    what(seed, rng.randrange(3, 12))
                except BaseException:
                    print(f"FAIL  {what.__name__} with seed {seed}", flush=True)
                    raise
                n += 1
                if "error" in out:
                    raise out["error"]
                if first is None and time.monotonic() - began > min(60, MINUTES * 20):
                    first = resources(s)
        finally:
            stop.set()
            t.join()
        last = resources(s)
        print(f"{n} rounds, {out.get('messages')} messages in the steady server, kB of memory and open files: {first} then {last}")
        assert first is None or (last[0] < first[0] * 1.5 + 20_000 and last[1] < first[1] + 20), "the server grows"


if __name__ == "__main__":
    main()
