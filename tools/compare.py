#!/usr/bin/env python3
"""Measures two builds of the server in turns and fails if the second one is slower.

    python3 tools/compare.py OLD NEW [ROUNDS]

Machines differ, and so does one machine from minute to minute. So both run on this one, right after
each other, and what counts is the median of the quotients of all rounds. What looks slower is measured
again with twice the rounds before this fails. The client is that of NEW for both,
or the program in `CLIENT`."""

import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time

OLD, NEW = (os.path.abspath(p) for p in sys.argv[1:3])
CLIENT = os.environ.get("CLIENT", NEW)
ROUNDS = int(sys.argv[3]) if len(sys.argv) > 3 else 5
# A change below this is noise on a shared machine.
SLOWER = 0.8

# What is measured: members, the options of `bloodstream bench`, and the unit.
ONE_BY_ONE = ("--mode", "latency", "-n", "1000")
MEASURES = {
    "one publisher, p50": (1, ONE_BY_ONE, "us"),
    "1 message per request": (1, ("--mode", "pub", "-n", "1500000", "-b", "1", "-p", "400"), "/s"),
    "100 messages per request": (1, ("--mode", "pub", "-n", "3000000"), "/s"),
    "64 publishers, 64 streams": (1, ("--mode", "pub", "-n", "30000", "-b", "1", "-p", "1", "-c", "64", "--streams", "64"), "/s"),
    "read from the start": (1, ("--mode", "sub", "-n", "2000000"), "/s"),
    "pull and settle": (1, ("--mode", "work", "-n", "500000"), "/s"),
    "cluster of 3, one publisher, p50": (3, ONE_BY_ONE, "us"),
    "cluster of 3, 64 publishers": (3, ("--mode", "pub", "-n", "40000", "-b", "1", "-p", "1", "-c", "64"), "/s"),
    "cluster of 3, 1 message per request": (3, ("--mode", "pub", "-n", "1000000", "-b", "1", "-p", "400"), "/s"),
}


class Servers:
    def __init__(self, program, members):
        self.dir = tempfile.TemporaryDirectory(prefix="bloodstream-")
        base = random.randrange(20_000, 30_000)
        addresses = [f"127.0.0.1:{base + i}" for i in range(members)]
        self.servers = ",".join(addresses)
        cluster = ",".join(f"n{i}={a}" for i, a in enumerate(addresses))
        self.processes = [
            subprocess.Popen(
                [program, "serve", "--dir", f"{self.dir.name}/{i}", "--listen", a, *(("--cluster", cluster, "--node", f"n{i}") if members > 1 else ())],
                stderr=subprocess.DEVNULL,
            )
            for i, a in enumerate(addresses)
        ]

    def bench(self, options):
        """The last number that the client prints, or that of the latency."""
        end = time.monotonic() + 20
        while True:
            p = subprocess.run([CLIENT, "bench", "-s", self.servers, *options], capture_output=True, text=True)
            if p.returncode == 0:
                break
            assert time.monotonic() < end, p.stderr
            time.sleep(0.1)
        found = re.search(r"p50 (\d+) us", p.stdout) or re.findall(r"(\d+) messages/s", p.stdout)
        return float(found[1] if isinstance(found, re.Match) else found[-1])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for p in self.processes:
            p.terminate()
        for p in self.processes:
            p.wait()
        self.dir.cleanup()


def measure(names, rounds, found):
    for r in range(rounds):
        for members in sorted({MEASURES[n][0] for n in names}):
            # The one that runs second gets a warmer machine, so they take turns with that too.
            for program in (OLD, NEW) if r % 2 == 0 else (NEW, OLD):
                with Servers(program, members) as s:
                    for n in names:
                        if MEASURES[n][0] == members:
                            found[n][program].append(s.bench(MEASURES[n][1]))


def speedup(name, found):
    """How much faster NEW is: 2 for twice as fast."""
    pairs = zip(found[name][OLD], found[name][NEW])
    return statistics.median(old / new if MEASURES[name][2] == "us" else new / old for old, new in pairs)


found = {n: {OLD: [], NEW: []} for n in MEASURES}
measure(list(MEASURES), ROUNDS, found)
suspects = [n for n in MEASURES if speedup(n, found) < SLOWER]
if suspects:
    print(f"measuring again: {', '.join(suspects)}", file=sys.stderr)
    for n in suspects:
        found[n] = {OLD: [], NEW: []}
    measure(suspects, 2 * ROUNDS, found)

print("| | before | after | |\n|---|---:|---:|---:|")
slower = []
for n, (_, _, unit) in MEASURES.items():
    x = speedup(n, found)
    if x < SLOWER:
        slower.append(n)
    show = lambda program: f"{statistics.median(found[n][program]):,.0f}{' µs' if unit == 'us' else unit}"
    print(f"| {n} | {show(OLD)} | {show(NEW)} | {'**slower** ' if x < SLOWER else ''}{x:.2f} times as fast |")
if slower:
    sys.exit(f"slower than before: {', '.join(slower)}")
