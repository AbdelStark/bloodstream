"""A cluster of real servers under random trouble, with clients at work the whole time.

    python3 tests/chaos.py path/to/bloodstream [seconds] [seed]

Members are killed, paused, cut off from each other, run into disk errors, and get empty disks.
In the end everything that a client was told must be true: each confirmed message is there once, no
reader at any member ever saw a message that is not in the final log, and each task was finished.
"""

import os
import random
import resource
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

from harness import PROGRAM, Server, bs, everything, free_ports, until

SECONDS = float(sys.argv[2]) if len(sys.argv) > 2 else 30
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else random.randrange(1 << 32)


class Road:
    """A connection point of one member for one other member. It can be closed, and then nothing
    arrives and nobody is told, as in a real network."""

    def __init__(self, port):
        self.port, self.open = port, True
        self.listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                a = self.listener.accept()[0]
            except OSError:
                return
            try:
                b = socket.create_connection(("127.0.0.1", self.port))
            except OSError:
                a.close()
                continue
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=self.carry, args=(x, y), daemon=True).start()

    def carry(self, a, b):
        try:
            while x := a.recv(1 << 16):
                while not self.open:
                    time.sleep(0.01)
                b.sendall(x)
        except OSError:
            pass
        for x in (a, b):
            try:
                x.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class World:
    def __init__(self, n):
        self.ports = free_ports(n)
        # roads[i][j] is how i reaches j.
        self.roads = [[Road(p) for p in self.ports] for _ in range(n)]
        self.servers = []
        for i, p in enumerate(self.ports):
            spec = ",".join(f"n{j}=127.0.0.1:{r.listener.getsockname()[1]}" for j, r in enumerate(self.roads[i]))
            self.servers.append(Server("--listen", f"127.0.0.1:{p}", "--cluster", spec, "--node", f"n{i}", "--election-ms", "300"))
        self.over = False
        self.told = {}
        self.seen = {}
        self.wrong = []
        self.finished = set()
        self.pauses = []
        # Members that are stopped or whose disk fails, and since when the cluster could go on.
        self.sick, self.fine_since, self.slow = set(), time.monotonic(), 0.0

    def client(self, timeout=1.0):
        return bs.connect([f"127.0.0.1:{p}" for p in self.ports], timeout=timeout)

    def publish(self, who):
        """Sends a message again with the same id until somebody confirms it."""
        c, n, last = None, 0, time.monotonic()
        while not self.over:
            try:
                c = c or self.client()
                body = f"{who}:{n}"
                seq = c.publish("a", f"p.{who}", body.encode(), id=body)
                self.told[body] = seq
                n += 1
                now = time.monotonic()
                self.pauses.append(now - last)
                if self.fine_since:
                    self.slow = max(self.slow, now - max(last, self.fine_since))
                last = now
            except (bs.Lost, bs.Refused, OSError):
                if c:
                    c.close()
                c = None
                time.sleep(0.02)

    def read(self, i):
        """Follows one member, whatever it is, and remembers what it showed."""
        c, at = None, 1
        while not self.over:
            try:
                c = c or bs.connect("127.0.0.1", self.ports[i], timeout=1)
                f = c.fetch("a", at, wait_ms=100)
                for m in f.messages:
                    old = self.seen.setdefault(m.seq, m.payload)
                    if old != m.payload:
                        self.wrong.append((i, m.seq, old, m.payload))
                at = f.next
            except (bs.Lost, bs.Refused, OSError):
                if c:
                    c.close()
                c, at = None, max(1, at - 50)
                time.sleep(0.05)

    def work(self):
        c = None
        while not self.over:
            try:
                c = c or self.client()
                got = c.pull("a", "w", max=20, wait_ms=100).messages
                for m, answer in zip(got, c.done("a", "w", *got) if got else []):
                    if answer == "held":
                        self.finished.add(m.seq)
            except (bs.Lost, bs.Refused, OSError):
                if c:
                    c.close()
                c = None
                time.sleep(0.02)

    def up(self, i):
        return self.servers[i].process.poll() is None

    def is_well(self, i):
        """Up, and a voter."""
        try:
            with bs.connect("127.0.0.1", self.ports[i], timeout=1) as c:
                k = c.info()["cluster"]
                return k["joined"] and k["primary"] != ""
        except (bs.Lost, bs.Refused, OSError):
            return False

    def look(self):
        """Notes since when some member reaches a majority, itself included, without a break."""
        n = len(self.servers)
        ok = [self.up(i) and i not in self.sick for i in range(n)]
        fine = any(ok[i] and 2 * sum(ok[j] and (i == j or self.roads[i][j].open) for j in range(n)) > n for i in range(n))
        self.fine_since = (self.fine_since or time.monotonic()) if fine else None

    def cut(self, i, j, on):
        self.roads[i][j].open = self.roads[j][i].open = on

    def heal(self):
        self.sick.clear()
        for row in self.roads:
            for r in row:
                r.open = True
        for s in self.servers:
            if s.process.poll() is None:
                s.process.send_signal(signal.SIGCONT)
                resource.prlimit(s.process.pid, resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))


def trouble(rng, w, count):
    n = len(w.servers)
    i = rng.randrange(n)
    s = w.servers[i]
    kind = rng.choice(("kill", "kill", "term", "pause", "cut", "alone", "disk", "wipe"))
    if not w.up(i):
        return
    if kind in ("kill", "term"):
        s.stop(signal.SIGKILL if kind == "kill" else signal.SIGTERM)
    elif kind == "pause":
        s.process.send_signal(signal.SIGSTOP)
        w.sick.add(i)
        w.look()
        time.sleep(rng.random() * 2)
        s.process.send_signal(signal.SIGCONT)
        w.sick.discard(i)
    elif kind == "cut":
        w.cut(i, rng.choice([j for j in range(n) if j != i]), False)
    elif kind == "alone":
        for j in range(n):
            if j != i:
                w.cut(i, j, False)
    elif kind == "disk" and hasattr(resource, "prlimit"):
        # Every write beyond the first kilobytes of a file fails.
        resource.prlimit(s.process.pid, resource.RLIMIT_FSIZE, (4096, resource.RLIM_INFINITY))
        w.sick.add(i)
    elif kind == "wipe":
        # One empty disk at a time, or the cluster could not know what it has lost.
        if not all(w.is_well(j) for j in range(n) if j != i):
            return
        s.stop(signal.SIGKILL)
        shutil.rmtree(s.dir.name)
        os.mkdir(s.dir.name)
    count[kind] = count.get(kind, 0) + 1


def main():
    rng = random.Random(SEED)
    print(f"seed {SEED}, {SECONDS:g} s", flush=True)
    w, count = World(rng.choice((3, 3, 5))), {}
    try:
        def begin():
            with w.client() as c:
                c.create_stream("a", segment_bytes=200_000)
                c.create_consumer("a", "w", lease_ms=500)
                return True
        until(begin, "the beginning")
        jobs = [threading.Thread(target=w.publish, args=(k,), daemon=True) for k in range(4)]
        jobs += [threading.Thread(target=w.read, args=(i,), daemon=True) for i in range(len(w.servers))]
        jobs += [threading.Thread(target=w.work, daemon=True) for _ in range(2)]
        for j in jobs:
            j.start()
        end = time.monotonic() + SECONDS
        while time.monotonic() < end:
            trouble(rng, w, count)
            w.look()
            time.sleep(rng.random() * 1.5)
            if rng.randrange(3) == 0:
                w.heal()
            w.look()
            for i, s in enumerate(w.servers):
                if not w.up(i) and rng.randrange(2):
                    # Only a kill, an order to stop, or a disk error may end a server.
                    assert s.process.returncode in (0, 1, -signal.SIGKILL), (i, s.process.returncode, s.log[-20:])
                    s.start()
                    w.sick.discard(i)
                    w.look()
        w.heal()
        for i, s in enumerate(w.servers):
            if not w.up(i):
                s.start()
        before = len(w.told)
        until(lambda: len(w.told) > before + 20, "the cluster takes messages again", 30)
        until(lambda: all(w.is_well(i) for i in range(len(w.servers))), "all members vote", 30)
        w.over = True
        for j in jobs:
            j.join(10)
        ends = []
        for p in w.ports:
            with bs.connect("127.0.0.1", p, timeout=5) as c:
                top = max(w.told.values())
                until(lambda c=c: c.info("a")["streams"][0]["last_seq"] >= top, "the copy")
                ends.append({m.seq: m.payload for m in everything(c)})
        with w.client(5) as c:
            # Workers that died may hold tasks for half a second more.
            def rest():
                got = c.pull("a", "w", max=1000, wait_ms=100).messages
                if got:
                    c.done("a", "w", *got)
                return not got and not c.info("a")["streams"][0]["consumers"][0]["pending"]
            until(rest, "the last tasks")
        # Without a majority nobody can publish. With one the cluster must find itself soon.
        assert w.slow < 15, f"no message for {w.slow:.1f} s while a majority could go on"
        log = max(ends, key=len)
        for e in ends:
            assert all(log[k] == v for k, v in e.items()), "two members disagree"
        bodies = list(log.values())
        assert len(bodies) == len(set(bodies)), "a message is stored twice"
        for body, seq in w.told.items():
            assert log.get(seq) == body.encode(), f"{body} was confirmed as {seq}, and there is {log.get(seq)}"
        assert not w.wrong, f"readers saw two messages with one number: {w.wrong[:3]}"
        for seq, body in w.seen.items():
            assert log.get(seq) == body, f"a reader saw {body} at {seq}, and there is {log.get(seq)}"
        for s in w.servers:
            s.stop()
            check = subprocess.run([PROGRAM, "verify", "--dir", s.dir.name], capture_output=True, text=True)
            assert check.returncode == 0, check.stdout
        print(f"ok    {len(w.servers)} members, {len(w.told)} messages confirmed, {len(w.seen)} seen by readers, {len(w.finished)} tasks done, longest pause {max(w.pauses):.1f} s, and {w.slow:.1f} s while a majority could go on")
        print("      " + ", ".join(f"{k} {v}" for k, v in sorted(count.items())))
        return 0
    except BaseException:
        w.over = True
        print(f"FAIL  seed {SEED}, {count}")
        for s in w.servers:
            print("----", s.args[5], s.process.poll())
            print("".join(s.log[-25:]))
        raise
    finally:
        w.heal()
        for s in w.servers:
            s.__exit__()


if __name__ == "__main__":
    sys.exit(main())
