#!/usr/bin/env python3
"""Clusters of real servers: elections, failover, rolling restarts, new disks.

    python3 tests/cluster.py ./bloodstream [test ...]
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request

from harness import PROGRAM, Cluster, Server, bs, everything, until


def refused(code, f, *a, **k):
    try:
        f(*a, **k)
    except bs.Refused as e:
        assert e.code == code, (e.code, code)
        return
    raise AssertionError(f"expected a refusal: {code}")


def ready(s):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{s.metrics}/readyz", timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except OSError as e:
        return 0, str(e)


def metric(s, name):
    with urllib.request.urlopen(f"http://127.0.0.1:{s.metrics}/metrics", timeout=5) as r:
        for line in r.read().decode().splitlines():
            if line.startswith(f"bloodstream_{name} "):
                return float(line.split()[1])
    return None


def all_ready(c, seconds=15):
    for s in c.servers:
        until(lambda s=s: ready(s)[0] == 200, f"{s.args} ready", seconds)


class Publisher:
    """Publishes without end, and keeps what it was told. A message whose fate is unknown is sent
    again with the same id."""

    def __init__(self, cluster, stream="a", **more):
        self.cluster, self.stream, self.more = cluster, stream, more
        self.told, self.longest, self.end = {}, 0.0, False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        c, n, last = None, 0, time.monotonic()
        while not self.end:
            try:
                if c is None:
                    c = self.cluster.client(timeout=3, **self.more)
                r = c.publish(self.stream, "x", str(n).encode(), id=f"id{n}")
                self.told[n] = r
                n += 1
                now = time.monotonic()
                self.longest, last = max(self.longest, now - last), now
            except (bs.Lost, bs.Refused, OSError):
                if c:
                    c.close()
                c = None
                time.sleep(0.02)
        if c:
            c.close()

    def stop(self):
        self.end = True
        self.thread.join(10)
        return self.told


def check(c, told, stream="a"):
    """Every message that was confirmed is there, once."""
    with c.client(timeout=5) as k:
        have = [m.payload for m in everything(k, stream)]
    assert len(have) == len(set(have)), "stored twice"
    missing = {str(n).encode() for n in told} - set(have)
    assert not missing, (len(missing), "lost", sorted(missing)[:5])


def web(*args, **more):
    return Cluster(3, "--metrics", "127.0.0.1:0", *args, **more)


def test_failover():
    with web() as c:
        c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
        all_ready(c)
        p = Publisher(c)
        for _ in range(4):
            time.sleep(0.5)
            old = c.led()
            old.stop(signal.SIGKILL)
            new = c.led()
            assert new is not old
            time.sleep(0.3)
            old.start()
            all_ready(c)
        told = p.stop()
        check(c, told)
        print(f"      {len(told)} messages, longest pause {p.longest:.2f} s", flush=True)
        # Followers answer readers, and nobody else.
        for s in c.servers:
            with s.client(timeout=5) as k:
                until(lambda k=k: len(everything(k)) == len(everything(k)) >= len(told), "the copy")
                if k.follower:
                    refused("follower", k.publish, "a", "x", b"")
                    refused("follower", k.create_stream, "b")


def test_rolling_restart():
    """SIGTERM hands over first. With readiness as the gate, a publisher hardly notices."""
    with web() as c:
        c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
        all_ready(c)
        p = Publisher(c)
        for s in c.servers:
            s.stop()
            assert s.process.returncode == 0, s.log[-5:]
            s.start()
            all_ready(c)
        told = p.stop()
        check(c, told)
        print(f"      {len(told)} messages, longest pause {p.longest:.2f} s", flush=True)
        assert p.longest < 2


def test_change_limits():
    """New limits hold on all members, and the next primary knows them."""
    with Cluster(3) as c:
        c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            k.publish("a", "x", b"1")
            k.change_stream("a", retain_bytes=5_000_000)
            k.change_stream("a", retain_ms=77_000_000)
            assert limits_of(k) == (5_000_000, 77_000_000)
        old = c.led()
        old.stop(signal.SIGKILL)
        assert c.led() is not old
        with c.client(timeout=5) as k:
            assert limits_of(k) == (5_000_000, 77_000_000)
            k.change_stream("a", retain_bytes=0)
        old.start()
        for s in c.servers:
            with s.client(timeout=5) as k:
                until(lambda k=k: limits_of(k) == (0, 77_000_000), "the limits")


def limits_of(k):
    info = k.info()["streams"]
    return (info[0]["retain_bytes"], info[0]["retain_ms"]) if info else None


def test_new_disk():
    with web() as c:
        first = c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            for i in range(300):
                k.publish("a", "x", str(i).encode() + bytes(5000))
        all_ready(c)
        victim = next(s for s in c.servers if s is not first)
        for s in (victim, first):
            s.stop(signal.SIGKILL)
            shutil.rmtree(s.dir.name)
            os.mkdir(s.dir.name)
            c.led()
            s.start()
            until(lambda s=s: ready(s)[0] == 200 and metric(s, "cluster_joined") == 1, "the new disk", 20)
        with c.client(timeout=5) as k:
            n = len(everything(k))
        for s in c.servers:
            with s.client(timeout=5) as k:
                until(lambda k=k: len(everything(k)) == n, "all messages")


def test_damaged_member():
    """A flipped bit in the log of one member: it says so, copies the stream again and votes again."""
    with web() as c:
        first = c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            for i in range(200):
                k.publish("a", "x", str(i).encode())
        all_ready(c)
        victim = next(s for s in c.servers if s is not first)
        victim.stop()
        path = f"{victim.dir.name}/streams/a/{0:020}.seg"
        b = bytearray(open(path, "rb").read())
        b[len(b) // 2] ^= 1
        open(path, "wb").write(b)
        victim.start()
        assert any("out of service" in x for x in victim.log)
        until(lambda: ready(victim)[0] == 200, "healed")
        with victim.client(timeout=5) as k:
            assert [int(m.payload) for m in everything(k)] == list(range(200))


def test_no_majority():
    with web() as c:
        first = c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            k.publish("a", "x", b"1")
        all_ready(c)
        others = [s for s in c.servers if s is not first]
        for s in others:
            s.stop(signal.SIGKILL)
        with first.client(timeout=3) as k:
            try:
                k.publish("a", "x", b"2")
                raise AssertionError("confirmed by one of three")
            except (bs.Lost, bs.Refused, OSError):
                pass
        until(lambda: ready(first)[0] == 503, "not ready")
        # It goes on reading, but takes nothing.
        with first.client(timeout=3) as k:
            assert k.follower and everything(k)[0].payload == b"1"
        others[0].start()
        c.led()
        with c.client(timeout=5) as k:
            k.publish("a", "x", b"3")


def test_paused_primary():
    """A primary that stood still wakes up and must not confirm anything on its own."""
    with web() as c:
        old = c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            k.publish("a", "x", b"1")
        all_ready(c)
        k = old.client(timeout=1)
        old.process.send_signal(signal.SIGSTOP)
        try:
            k.publish("a", "x", b"stale")
            raise AssertionError("a paused server answered")
        except (bs.Lost, OSError):
            pass
        others = [s for s in c.servers if s is not old]

        def other():
            for s in others:
                with s.client(timeout=2) as q:
                    if not q.follower:
                        return s

        new = until(other, "another primary")
        with new.client(timeout=5) as q:
            q.publish("a", "x", b"2")
        old.process.send_signal(signal.SIGCONT)
        all_ready(c)
        k.close()
        for s in c.servers:
            with s.client(timeout=5) as q:
                assert q.follower == (s is not new)
                got = until(lambda q=q: len(everything(q)) >= 2 and everything(q), "the copy")
                assert [m.payload for m in got] == [b"1", b"2"], got


def test_work_goes_on():
    """A worker finishes at the new primary what it began at the old one."""
    with web() as c:
        c.led()
        with c.client(timeout=5) as k:
            k.create_stream("a")
            k.create_consumer("a", "w", lease_ms=60_000)
            for i in range(10):
                k.publish("a", "task", str(i).encode())
            mine = k.pull("a", "w", max=3).messages
            assert len(mine) == 3
        old = c.led()
        old.stop(signal.SIGKILL)
        c.led()
        with c.client(timeout=5) as k:
            assert set(k.done("a", "w", *mine)) == {"held"}
            rest = k.pull("a", "w", max=100).messages
            assert [m.seq for m in rest] == list(range(4, 11)), rest


def test_streams_come_and_go():
    with web() as c:
        c.led()
        with c.client(timeout=5) as k:
            for i in range(5):
                k.create_stream(f"s{i}")
            refused("already exists", k.create_stream, "s1")
            k.delete_stream("s1")
            refused("not found", k.publish, "s1", "x", b"")
            k.create_stream("s1")
            k.publish("s1", "x", b"new")
            refused("bad request", k.create_stream, "$cluster")
        all_ready(c)
        c.led().stop(signal.SIGKILL)
        c.led()
        with c.client(timeout=5) as k:
            assert sorted(s["name"] for s in k.info()["streams"]) == [f"s{i}" for i in range(5)]
            assert [m.payload for m in everything(k, "s1")] == [b"new"]
            info = k.info()["cluster"]
            assert info["joined"] and info["primary"] == info["node"] and len(info["members"]) == 3, info
            refused("bad request", k.promote)


def test_from_one_server():
    """The data of a server that was alone founds the cluster. Two such servers do not mix."""
    with Cluster(3, "--metrics", "127.0.0.1:0") as c:
        c.led()
        for s in c.servers:
            s.stop()
            shutil.rmtree(s.dir.name)
            os.mkdir(s.dir.name)

        def alone(s, n):
            d = Server("--listen", "127.0.0.1:0")
            with d.client() as k:
                k.create_stream("a")
                for i in range(n):
                    k.publish("a", "x", str(i).encode())
            d.stop()
            shutil.rmtree(s.dir.name)
            shutil.copytree(d.dir.name, s.dir.name)
            d.__exit__()

        alone(c.servers[1], 50)
        alone(c.servers[2], 5)
        for s in c.servers:
            s.start()
        until(lambda: any("both have streams" in x for s in c.servers for x in s.log), "a complaint")
        assert c.primary() is None
        c.servers[2].stop()
        shutil.rmtree(c.servers[2].dir.name)
        os.mkdir(c.servers[2].dir.name)
        c.servers[2].start()
        c.led()
        all_ready(c)
        for s in c.servers:
            with s.client(timeout=5) as k:
                assert len(until(lambda k=k: len(everything(k)) == 50 and everything(k), "the data")) == 50


def test_tokens():
    with tempfile.TemporaryDirectory() as d:
        env = {"BLOODSTREAM_TOKEN": "secret", "BLOODSTREAM_FOLLOW_TOKEN": "secret"}
        with Cluster(3, "--metrics", "127.0.0.1:0", env=env) as c:
            c.led("secret")
            with c.client(timeout=5, token="secret") as k:
                k.create_stream("a")
                k.publish("a", "x", b"1")
            refused("unauthorized", c.client, token="wrong")
            # A backup can come from any member.
            for s in c.servers:
                to = f"{d}/{s.port}"
                until(lambda s=s: ready(s)[0] == 200, "ready")
                p = subprocess.run([PROGRAM, "backup", to, "--server", ",".join(f"127.0.0.1:{x}" for x in [s.port, *c.ports]), "--token", "secret"], capture_output=True, text=True, timeout=30)
                assert p.returncode == 0, p.stderr
                v = subprocess.run([PROGRAM, "verify", "--dir", to], capture_output=True, text=True, timeout=30)
                assert v.returncode == 0 and '"messages":1' in v.stdout.replace(" ", "") or "1 message" in v.stdout, v.stdout


def test_restore_a_cluster():
    """Everything is gone but a backup. A new cluster, here with five members, goes on from it."""
    def bloodstream(*args):
        p = subprocess.run([PROGRAM, *args], capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr

    with tempfile.TemporaryDirectory() as d:
        with Cluster(3) as c:
            c.led()
            with c.client(timeout=5) as k:
                k.create_stream("a")
                k.create_consumer("a", "w")
                for i in range(50):
                    k.publish("a", "x", str(i).encode())
            bloodstream("backup", d, "--keep", "3", "--server", ",".join(f"127.0.0.1:{x}" for x in c.ports))
        with Cluster(5, first=lambda to: bloodstream("restore", d, "--dir", to)) as c:
            c.led()
            with c.client(timeout=5) as k:
                until(lambda: [m.payload for m in everything(k)] == [str(i).encode() for i in range(50)], "the past")
                assert k.publish("a", "x", b"goes on") == 51
                assert len(k.pull("a", "w", max=99).messages) == 51
            for s in c.servers:
                with s.client(timeout=5) as k:
                    until(lambda k=k: len(everything(k)) == 51, "the copy")


def test_wrong_starts():
    def fails(what, *args, dir=None):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([PROGRAM, "serve", "--dir", dir or d, "--listen", "127.0.0.1:0", *args], capture_output=True, text=True, timeout=10)
            assert p.returncode == 1 and what in p.stderr, (args, p.stderr)

    three = "a=127.0.0.1:1,b=127.0.0.1:2,c=127.0.0.1:3"
    fails("3 to 9 members", "--cluster", "a=127.0.0.1:1,b=127.0.0.1:2", "--node", "a")
    fails("is not one of the members", "--cluster", three, "--node", "d")
    fails("is there twice", "--cluster", three + ",a=127.0.0.1:4", "--node", "a")
    fails("is not name=host:port", "--cluster", "a,b,c", "--node", "a")
    fails("--sync always", "--cluster", three, "--node", "a", "--sync", "never")
    fails("--follow and --replicas", "--cluster", three, "--node", "a", "--replicas", "1")
    fails("--node needs --cluster", "--node", "a")
    with Cluster(3) as c:
        c.led()
        c.servers[0].stop()
        fails("belongs to a member of a cluster", dir=c.servers[0].dir.name)
        fails("", "--cluster", three, "--node", "a", dir=c.servers[0].dir.name)


def main():
    wanted = sys.argv[2:]
    tests = [(k[5:], f) for k, f in globals().items() if k.startswith("test_") and (not wanted or k[5:] in wanted)]
    failed = 0
    for name, f in tests:
        began = time.monotonic()
        try:
            f()
            print(f"ok    {name} ({time.monotonic() - began:.1f} s)", flush=True)
        except Exception:
            failed += 1
            print(f"FAIL  {name}", flush=True)
            traceback.print_exc()
    print(f"{len(tests) - failed} passed, {failed} failed")
    return 1 if failed or not tests else 0


if __name__ == "__main__":
    sys.exit(main())
