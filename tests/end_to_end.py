"""Runs a real server and talks to it through the Python client, which shares no code with it.

    python3 tests/end_to_end.py path/to/bloodstream [test name ...]
"""

import hashlib
import json
import os
import random
import resource
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request

from harness import PROGRAM, Server, bs, everything, follower_of, until


def refused(code, f, *a, **k):
    try:
        f(*a, **k)
    except bs.Refused as e:
        assert e.code == code, e
        return e.detail
    raise AssertionError(f"not refused: {code}")


def test_publish_and_read():
    with Server() as s, s.client() as c:
        c.create_stream("a")
        refused("already exists", c.create_stream, "a")
        refused("bad request", c.create_stream, "../a")
        refused("not found", c.publish, "b", "x")
        assert c.publish("a", "run.1", b"\x00\xff") == 1
        assert c.publish_batch("a", [bs.Draft("run.2", b"x" * 100_000), bs.Draft("run.1", b"", "id")]) == [2, 3]
        assert c.publish_batch("a", [bs.Draft("run.1", b"", "id"), bs.Draft("run.1", b"new")]) == [3, 4]
        f = c.fetch("a")
        assert [(m.seq, m.subject, len(m.payload)) for m in f.messages] == [(1, "run.1", 2), (2, "run.2", 100_000), (3, "run.1", 0), (4, "run.1", 3)]
        assert (f.next, f.last, f.first) == (5, 4, 1)
        assert [m.seq for m in c.fetch("a", filter="run.1").messages] == [1, 3, 4]
        assert [m.seq for m in c.fetch("a", 3, filter="*.2").messages] == []
        refused("bad request", c.fetch, "a", 99)
        refused("bad request", c.publish, "a", "no spaces")
        assert refused("conflict", c.publish, "a", "run.1", expect_subject=3) == "4"
        assert c.publish("a", "run.1", expect_subject=4) == 5
        assert c.publish("a", "run.3", expect_subject=0) == 6
        refused("conflict", c.publish, "a", "run.3", expect_stream=5)
        refused("bad request", c.publish, "a", "$dead.x")


def test_history_and_fork():
    with Server() as s, s.client() as c:
        c.create_stream("a")
        for i in range(300):
            c.publish_batch("a", [bs.Draft("run.1", str(i).encode()), bs.Draft("noise", b"n" * 50)])
        pages, before = [], 0
        while True:
            h = c.history("a", "run.1", limit=70, before=before)
            pages.insert(0, [int(m.payload) for m in h.messages])
            before = h.before
            if not before:
                break
        assert sum(pages, []) == list(range(300))
        point = c.history("a", "run.1", limit=200).messages[0].seq
        assert c.fork("a", "run.1", "run.2", point) == point
        c.publish("a", "run.2", b"1000")
        assert [int(m.payload) for m in c.history("a", "run.2", limit=500).messages] == list(range(101)) + [1000]
        assert [int(m.payload) for m in c.history("a", "run.1", limit=500).messages] == list(range(300))
        refused("already exists", c.fork, "a", "run.1", "run.2")
        refused("not found", c.fork, "a", "run.1", "run.3", 2)
        # Positions that a client made up must not hurt the server.
        last = c.publish("a", "evil", bytes(200))
        for before in range(1, 400):
            try:
                c.history("a", "run.1", before=before)
            except bs.Refused as e:
                assert e.code == "bad request", (before, e)
        s.stop()
        s.start()
        with s.client() as d:
            assert len(d.history("a", "run.2", limit=500).messages) == 102
            assert d.fetch("a").last == last


def test_forged_links():
    """A record inside a payload whose link points at itself must not trap the server in a circle."""
    import zlib

    with Server() as s, s.client() as c:
        c.create_stream("a")
        for kind in (1, 3):
            size = os.path.getsize(f"{s.dir.name}/streams/a/{'0' * 20}.seg")
            log = c.info("a")["streams"][0]["bytes"]
            # The payload starts 41 bytes after the end of the log. Try every address near it.
            for guess in range(log, log + 120):
                body = struct.pack("<QQQBBHHH", 1, 1, guess + 1, kind, 0, 1, 0, 0) + b"x"
                forged = struct.pack("<II", len(body) + 8, zlib.crc32(body)) + body
                c.publish("a", "x", forged)
            assert size >= 0
            end = c.info("a")["streams"][0]["bytes"]
            for before in range(1, end + 1):
                try:
                    c.history("a", "x", before=before, limit=3)
                except bs.Refused as e:
                    assert e.code == "bad request"


def test_waiting_readers():
    with Server() as s, s.client() as c:
        c.create_stream("a")
        got = []

        def read():
            with s.client() as r:
                got.append(r.fetch("a", bs.NEW, filter="x.*", wait_ms=5000).messages[0].payload)

        threads = [threading.Thread(target=read) for _ in range(5)]
        [t.start() for t in threads]
        time.sleep(0.2)
        began = time.monotonic()
        c.publish("a", "y.1", b"no")
        c.publish("a", "x.1", b"yes")
        [t.join() for t in threads]
        assert got == [b"yes"] * 5 and time.monotonic() - began < 1
        began = time.monotonic()
        assert c.fetch("a", bs.NEW, wait_ms=150).messages == []
        assert 0.14 < time.monotonic() - began < 0.5
        with s.client() as d:
            t = threading.Thread(target=lambda: got.append(refused("not found", d.fetch, "a", bs.NEW, wait_ms=5000)))
            t.start()
            time.sleep(0.1)
            c.delete_stream("a")
            t.join(2)
            assert got[-1] == "stream"


def test_work_queue():
    with Server() as s, s.client() as c, s.client() as d:
        c.create_stream("a")
        c.create_consumer("a", "w", filter="task.*", lease_ms=300, max_deliver=3)
        c.publish_batch("a", [bs.Draft("task.1", b"1"), bs.Draft("other"), bs.Draft("task.2", b"2")])
        one = c.pull("a", "w").messages
        two = d.pull("a", "w", max=10).messages
        assert [m.seq for m in one + two] == [1, 3] and one[0].attempt == 1
        assert c.pull("a", "w", max=10).messages == []
        assert d.retry("a", "w", *two) == ["held"]
        assert d.done("a", "w", *two) == ["lost"] or d.done("a", "w", *two) == ["gone"]
        again = d.pull("a", "w").messages
        assert again[0].attempt == 2 and d.done("a", "w", *again) == ["held"]
        # The lease of `one` ends while a worker waits for it.
        began = time.monotonic()
        late = d.pull("a", "w", wait_ms=3000).messages
        assert late[0].seq == 1 and time.monotonic() - began < 0.5
        refused("lease lost", c.publish, "a", "result.1", b"stale", consumer="w", done=one)
        assert d.extend("a", "w", *late, lease_ms=60_000) == ["held"]
        time.sleep(0.35)
        assert c.pull("a", "w").messages == []
        seq = d.publish("a", "result.1", b"good", id="r1", consumer="w", done=late)
        assert d.publish("a", "result.1", b"good", id="r1", consumer="w", done=late) == seq
        assert [m.payload for m in c.fetch("a", filter="result.1").messages] == [b"good"]


def test_extreme_limits():
    """No number in a request may stop the server."""
    with Server() as s, s.client() as c:
        c.create_stream("a")
        c.publish("a", "x", b"1")
        for ms in (0, 31_536_000_001, 2**63, 2**64 - 1):
            refused("bad request", c.create_consumer, "a", "w", lease_ms=ms)
        c.create_consumer("a", "w", lease_ms=31_536_000_000)
        assert c.pull("a", "w").messages[0].payload == b"1"
        for field in ("retain_ms", "dedupe_ms"):
            refused("bad request", c.create_stream, "b", **{field: 2**64 - 1})
            refused("bad request", c.change_stream, "a", **{field: 2**64 - 2})
        assert s.process.poll() is None


def test_dead_letters():
    with Server() as s, s.client() as c:
        c.create_stream("a")
        c.create_consumer("a", "w", max_deliver=2)
        c.publish("a", "task.1", b"poison")
        for _ in range(2):
            c.retry("a", "w", *c.pull("a", "w").messages)
        assert c.pull("a", "w").messages == []
        assert [m.payload for m in c.fetch("a", filter="$dead.>").messages] == [b"poison"]
        assert [m.subject for m in c.fetch("a").messages] == ["task.1"]


def test_leases_survive_a_restart():
    with Server() as s:
        with s.client() as c:
            c.create_stream("a")
            c.create_consumer("a", "w", lease_ms=60_000)
            c.publish_batch("a", [bs.Draft("t", str(i).encode()) for i in range(4)])
            held = c.pull("a", "w", max=2).messages
        s.stop(signal.SIGKILL)
        s.start()
        with s.client() as c:
            rest = c.pull("a", "w", max=9).messages
            assert [m.seq for m in rest] == [3, 4]
            assert c.done("a", "w", *held, *rest) == ["held"] * 4


def test_retention():
    with Server() as s, s.client() as c:
        c.create_stream("a", retain_bytes=300_000, segment_bytes=65_536)
        c.create_consumer("a", "w")
        for i in range(100):
            c.publish("a", "t", b"z" * 10_000)
        time.sleep(1.3)
        f = c.fetch("a", 1)
        assert f.first > 50 and f.messages[0].seq == f.first
        assert c.history("a", "t").truncated
        assert c.pull("a", "w").messages[0].seq == f.first
        s.stop()
        s.start()
        with s.client() as d:
            assert d.fetch("a", 1).first == f.first


def test_change_limits():
    with Server() as s, s.client() as c:
        c.create_stream("a", dedupe_ms=50_000)
        for i in range(100):
            c.publish("a", "t", b"z" * 10_000)
        time.sleep(1.3)
        assert c.fetch("a", 1).first == 1
        refused("not found", c.change_stream, "b", retain_bytes=1)
        # The files are small because of the limit, but the first one is from before it.
        c.change_stream("a", retain_bytes=300_000, retain_ms=86_400_000)
        for i in range(40):
            c.publish("a", "t", b"z" * 10_000)
        time.sleep(1.3)
        first = c.fetch("a", 1).first
        assert first > 100, first
        s.stop()
        s.start()
        with s.client() as d:
            now = d.info("a")["streams"][0]
            assert (now["retain_bytes"], now["retain_ms"]) == (300_000, 86_400_000)
            d.change_stream("a", retain_bytes=0)
            now = d.info("a")["streams"][0]
            assert (now["retain_bytes"], now["retain_ms"]) == (0, 86_400_000)


def test_old_messages_go_from_a_quiet_stream():
    with Server() as s, s.client() as c:
        c.create_stream("a", retain_ms=1000)
        c.create_consumer("a", "w", lease_ms=60_000)
        c.publish("a", "t", b"old")
        time.sleep(4.5)
        f = c.fetch("a", 1)
        assert (f.first, f.messages) == (2, []), f
        assert c.publish("a", "t", b"new") == 2
        assert [m.payload for m in c.pull("a", "w").messages] == [b"new"]


def test_dated_backups():
    with Server() as s, s.client() as c, tempfile.TemporaryDirectory() as d:
        c.create_stream("a", segment_bytes=65_536, retain_ms=80_000_000)
        c.create_consumer("a", "w")
        where = (f"{d}/copies", "--keep", "2", "--server", f"127.0.0.1:{s.port}")
        copies = lambda: sorted(n for n in os.listdir(f"{d}/copies") if n[0] != "." and n != "unfinished")
        kept = []
        for i in range(4):
            for _ in range(100):
                c.publish("a", "x", b"y" * 1000)
            run("backup", *where)
            kept = [*kept[-1:], copies()[-1]]
            assert copies() == kept, (copies(), kept)
            time.sleep(1.1)
        # Finished files are there once, and every copy is whole.
        first = f"{'0' * 20}.seg"
        assert os.path.samefile(*(f"{d}/copies/{n}/streams/a/{first}" for n in kept))
        for name, n in zip(kept, (300, 400)):
            found = json.loads(run("verify", "--dir", f"{d}/copies/{name}").stdout)
            assert (found["messages"], found["problems"]) == (n, []), found
        # Damage in the last copy does not get into the next one.
        with open(f"{d}/copies/{kept[1]}/streams/a/{first}", "r+b") as f:
            f.seek(5000)
            f.write(b"\xff")
        run("backup", *where)
        kept = copies()
        assert json.loads(run("verify", "--dir", f"{d}/copies/{kept[1]}").stdout)["messages"] == 400
        # A failure leaves the copies as they are, and a new server starts with the newest.
        s.stop()
        assert "does not answer" in run("backup", *where, code=1).stderr
        assert copies() == kept
        with Server(prepare=lambda to: run("restore", f"{d}/copies", "--dir", to)) as t, t.client() as e:
            assert len(everything(e)) == 400 and e.info("a")["streams"][0]["retain_ms"] == 80_000_000
            assert e.publish("a", "x", b"goes on") == 401
            assert len(e.pull("a", "w", max=5).messages) == 5
            assert "has data already" in run("restore", f"{d}/copies", "--dir", t.dir.name, code=1).stderr
        assert "is not a copy" in run("restore", f"{d}/nothing", "--dir", f"{d}/other", code=1).stderr


def test_token_and_garbage():
    with Server(env={"BLOODSTREAM_TOKEN": "secret"}) as s:
        refused("unauthorized", s.client)
        refused("unauthorized", s.client, token="guess")
        with s.client(token="secret") as c:
            c.create_stream("a")
            rng = random.Random(7)
            for i in range(400):
                raw = socket.create_connection(("127.0.0.1", s.port))
                if i % 2:
                    raw.sendall(struct.pack("<IIBH", 13, 1, 1, 1) + b"\x06secret")
                op = rng.randrange(16)
                body = (b"\x01a" if i % 4 == 1 else b"") + rng.randbytes(rng.randrange(60))
                raw.sendall(struct.pack("<IIB", len(body) + 5, 2, op) + body)
                if i % 3 == 0:
                    raw.sendall(rng.randbytes(40))
                raw.close()
            raw = socket.create_connection(("127.0.0.1", s.port))
            raw.sendall(struct.pack("<IIBB", 6, 1, 4, 0))
            assert raw.recv(100)[8] == 255, "a request without a hello was answered"
            raw.close()
            c.info()


def test_slow_reader():
    """A client that asks for much and reads nothing must not take the server's memory or its time."""
    with Server() as s, s.client() as c:
        c.create_stream("a")
        for _ in range(20):
            c.publish("a", "t", bytes(1_000_000))
        raw = socket.create_connection(("127.0.0.1", s.port))
        ask = struct.pack("<IIB", 5 + 2 + 9 + 8 + 2, 1, 6) + b"\x01a" + struct.pack("<BQII", 0, 1, 8_000_000, 0) + b"\x01>"
        raw.sendall(ask * 100)
        time.sleep(0.5)
        began = time.monotonic()
        for _ in range(20):
            c.publish("a", "t", b"x")
        assert time.monotonic() - began < 1
        memory = s.memory()
        assert memory < 300_000, f"{memory} KiB"
        # It still gets every answer once it reads.
        got = raw.makefile("rb")
        for _ in range(100):
            size = struct.unpack("<I", got.read(4))[0]
            assert size > 5_000_000
            got.read(size)
        raw.close()


def test_memory_of_connections():
    """Many clients that hold much cannot use up the memory, and those that behave do not notice."""
    with Server("--max-buffers", "67108864", "--metrics", "127.0.0.1:0") as s, s.client() as c:
        c.create_stream("a")
        for _ in range(20):
            c.publish("a", "t", bytes(1_000_000))
        ask = struct.pack("<IIB", 5 + 2 + 9 + 8 + 2, 1, 6) + b"\x01a" + struct.pack("<BQII", 0, 1, 8_000_000, 0) + b"\x01>"
        half = struct.pack("<IIB", 16_000_000, 1, 2) + bytes(12_000_000)

        def crowd(what):
            out = []
            for _ in range(40):
                raw = socket.create_connection(("127.0.0.1", s.port), timeout=0.5)
                try:
                    raw.sendall(what)
                except OSError:
                    pass
                out.append(raw)
            return out

        for what in (ask * 20, half):
            others = crowd(what)
            began = time.monotonic()
            for _ in range(20):
                c.publish("a", "t", b"x")
            assert time.monotonic() - began < 1
            # A page is shorter when memory is scarce, and nothing is missing.
            at, n = 1, 0
            while at <= c.info("a")["streams"][0]["last_seq"]:
                got = c.fetch("a", at, max_bytes=8_000_000)
                assert got.next > at
                n, at = n + len(got.messages), got.next
            assert n == at - 1
            assert s.memory() < 400_000, f"{s.memory()} KiB"
            for raw in others:
                raw.close()
        text = http(s, "/metrics")[1]
        dropped = int(text.split("\nbloodstream_connections_dropped_total ")[1].split()[0])
        assert dropped > 0, text


def test_limit_of_keys():
    with Server("--max-keys", "100") as s, s.client() as c:
        c.create_stream("a", dedupe_ms=1000)
        c.create_consumer("a", "old")
        for n in range(50):
            c.publish("a", f"s.{n}", b"x", id=f"i{n}")
        refused("full", c.publish, "a", "new", b"x")
        refused("full", c.publish, "a", "s.1", b"x", id="new")
        refused("full", c.fork, "a", "s.1", "s.fork")
        refused("full", c.create_consumer, "a", "w")
        refused("already exists", c.create_consumer, "a", "old")
        # What takes no more memory goes on: a known subject, and a repetition.
        assert c.publish("a", "s.1", b"x") == 51
        assert c.publish("a", "s.2", b"x", id="i2") == 3
        # Ids are forgotten after their time, and then there is room.
        until(lambda: c.publish("a", "new", b"x"), "room for a new subject")


def test_idle_clients():
    with Server("--idle-seconds", "1") as s:
        quiet, waiting = s.client(), s.client()
        quiet.create_stream("a")
        # Who waits for messages is not idle.
        assert waiting.fetch("a", wait_ms=3500).messages == []
        try:
            quiet.info("a")
            raise AssertionError("an idle client was kept")
        except bs.Lost:
            pass


def test_no_open_files():
    """More clients than the system gives files for: the logs go on, and the server does not run in circles."""
    if not os.path.exists("/proc/self/limits"):  # macOS does not say its limit there
        return
    with Server(files=64) as s, s.client() as c:
        c.create_stream("a")

        def crowd():
            out = [socket.create_connection(("127.0.0.1", s.port)) for _ in range(100)]
            c.publish("a", "t", b"x")
            before = s.cpu()
            time.sleep(1)
            assert s.cpu() - before < 0.3, "the server is busy with nothing"
            return out

        first = crowd()
        # Half of the files are kept for the logs.
        c.create_stream("b")
        for raw in first:
            raw.close()
        # Now the logs take so many that there are none for half as many clients.
        time.sleep(0.2)
        for n in range(64):
            try:
                c.create_stream(f"s{n}")
            except bs.Refused:
                break
        else:
            raise AssertionError("64 files were enough for 64 streams")
        second = crowd()
        assert any("cannot take new connections" in line for line in s.log), "".join(s.log)
        for raw in second:
            raw.close()
        c.delete_stream("s0")
        with until(s.client, "a new client") as d:
            assert len(d.fetch("a").messages) == 2


def publish_until_lost(c, size=10_000):
    """Publishes until the disk refuses. Returns what was confirmed."""
    acked = []
    try:
        for _ in range(1000):
            acked.append(c.publish("a", "t", bytes(size)))
    except bs.Lost:
        return acked
    raise AssertionError("the limit did not work")


def test_disk_error():
    """When the disk refuses, nobody is told that it worked. When there is room again, the stream goes on."""
    with Server(file_limit=200_000) as s, s.client() as d:
        with s.client() as c:
            c.create_stream("a")
            c.create_stream("b")
            c.create_consumer("a", "w")
            acked = publish_until_lost(c)
        assert 5 < len(acked) < 30
        # Another stream does not notice.
        assert d.publish("b", "t") == 1
        # The server opens the stream again by itself, and as long as there is no room it closes it again.
        until(lambda: not d.info("a")["streams"][0]["failed"], "the stream is open")
        assert [m.seq for m in everything(d)] == acked
        with s.client() as c:
            try:
                c.publish("a", "t", bytes(20_000))
                raise AssertionError("the limit did not work")
            except (bs.Lost, bs.Refused):
                pass
        refused("storage failure", d.fetch, "a")
        refused("storage failure", d.publish, "a", "t")
        make_room(s)

        def goes_on():
            with s.client() as c:
                return c.publish("a", "t", b"", id="after") == acked[-1] + 1 and len(c.pull("a", "w", max=99).messages) == len(acked) + 1

        until(goes_on, "room")
        s.stop()
        s.start()
        with s.client() as c:
            assert [m.seq for m in everything(c)] == [*acked, acked[-1] + 1]


def test_follower_with_a_full_disk():
    with Server() as s, s.client() as c, follower_of(s, file_limit=200_000) as t:
        c.create_stream("a")
        for _ in range(40):
            c.publish("a", "t", bytes(10_000))
        until(lambda: any("stays closed" in x or "closed until" in x or "copying stopped" in x for x in t.log), "trouble")
        make_room(t)
        until(lambda: same_files(s, t), "the same files", 20)


def make_room(s):
    if not hasattr(resource, "prlimit"):  # macOS
        s.stop()
        s.start()
        return
    resource.prlimit(s.process.pid, resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))


def test_only_one_server():
    with Server() as s:
        other = subprocess.run([PROGRAM, "serve", "--dir", s.dir.name, "--listen", "127.0.0.1:0"], capture_output=True, text=True, timeout=10)
        assert other.returncode == 1 and "in use" in other.stderr


def test_commands():
    with Server() as s:
        def run(*args, stdin=None, code=0):
            p = subprocess.run([PROGRAM, *args, "--server", f"127.0.0.1:{s.port}"], input=stdin, capture_output=True, text=True, timeout=10)
            assert p.returncode == code, (args, p.returncode, p.stderr)
            return [json.loads(x) for x in p.stdout.splitlines()] if code == 0 else p.stderr

        run("create", "a")
        run("pub", "a", "run.1", "one")
        assert run("pub", "a", "run.1", stdin="two\nlines", code=0)[0]["seq"] == 2
        assert run("pub", "a", "task.1", "--lines", stdin="\n".join(map(str, range(2500))))[0] == {"messages": 2500, "last": 2502}
        assert [m["data"] for m in run("sub", "a", "-n", "2")] == ["one", "two\nlines"]
        assert len(run("sub", "a", "-f", "task.>")) == 2500
        run("fork", "a", "run.1", "run.2", "--at", "1")
        assert [m["data"] for m in run("history", "a", "run.2")] == ["one"]
        assert len(run("history", "a", "task.1")) == 2500
        run("consumer", "a", "w", "-f", "task.*")
        m = run("pull", "a", "w")[0]
        assert m["data"] == "0" and m["attempt"] == 1
        run("pub", "a", "result.1", "r", "--consumer", "w", "--done", m["lease"])
        assert run("settle", "a", "w", "done", m["lease"])[0]["result"] == "gone"
        assert "conflict" in run("pub", "a", "run.1", "x", "--expect", "1", code=1)
        assert "--yes" in run("delete", "a", code=1)
        run("delete", "a", "--yes")
        assert run("info")[0]["streams"] == []
        out = subprocess.run([PROGRAM, "bench", "-n", "20000", "--server", f"127.0.0.1:{s.port}"], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0 and out.stdout.count("messages/s") == 3, out


def test_agent_tools():
    with Server() as s:
        p = subprocess.Popen([PROGRAM, "mcp", "--server", f"127.0.0.1:{s.port}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        n = 0

        def ask(method, **params):
            nonlocal n
            n += 1
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}) + "\n")
            p.stdin.flush()
            answer = json.loads(p.stdout.readline())
            assert answer["id"] == n, answer
            return answer["result"]

        def call(tool, fails=False, **args):
            r = ask("tools/call", name=tool, arguments=args)
            assert bool(r.get("isError")) == fails, r
            text = r["content"][0]["text"]
            return text if fails else [json.loads(x) for x in text.splitlines()]

        hello = ask("initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo={"name": "test", "version": "0"})
        assert hello["serverInfo"]["name"] == "bloodstream" and "fork" in hello["instructions"]
        p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        names = {t["name"] for t in ask("tools/list")["tools"]}
        assert names == {"streams", "create_stream", "create_queue", "publish", "read", "history", "fork", "claim", "complete", "release", "extend"}
        call("create_stream", stream="a")
        for i in range(5):
            call("publish", stream="a", subject="run.1", text=f"step {i}")
        assert call("publish", stream="a", subject="run.1", text="x", expect=5)[0]["seq"] == 6
        assert "conflict" in call("publish", fails=True, stream="a", subject="run.1", text="x", expect=5)
        assert call("fork", stream="a", **{"from": "run.1", "to": "run.2", "at": 3}) == [{"at": 3}]
        h = call("history", stream="a", subject="run.2", limit=2)
        assert [m["data"] for m in h[1:]] == ["step 1", "step 2"]
        assert [m["data"] for m in call("history", stream="a", subject="run.2", before=h[0]["before"])[1:]] == ["step 0"]
        r = call("read", stream="a", limit=4)
        assert r[0]["next"] == 5 and len(r) == 5
        call("create_queue", stream="a", queue="q", filter="task.>", lease_ms=60000)
        for i in range(3):
            call("publish", stream="a", subject="task.x", text=f"do {i}")
        one, two, three = call("claim", stream="a", queue="q", max=3)[1:]
        done = call("complete", stream="a", queue="q", lease=one["lease"], subject="result.x", text="42")
        assert done[0]["repeated"] is False
        assert call("complete", stream="a", queue="q", lease=one["lease"], subject="result.x", text="42")[0] == {"seq": done[0]["seq"], "repeated": True}
        call("extend", stream="a", queue="q", lease=two["lease"], ms=90000)
        call("release", stream="a", queue="q", lease=two["lease"])
        assert call("claim", stream="a", queue="q")[1]["attempt"] == 2
        call("complete", stream="a", queue="q", lease=three["lease"])
        assert "not claimed" in call("complete", fails=True, stream="a", queue="q", lease=three["lease"])
        assert "bad request" in call("publish", fails=True, stream="a", subject="a b", text="")
        assert "bad request" in call("read", fails=True, stream="a", form=3)
        s.stop()
        port = s.port
        s.args = ("--listen", f"127.0.0.1:{port}")
        s.start()
        assert "connection lost" in call("streams", fails=True)
        assert call("streams")[0]["streams"][0]["last_seq"] == done[0]["seq"]
        p.stdin.close()
        assert p.wait(5) == 0
        p.stdout.close()


def test_kill(seed=1, rounds=12):
    """Kills the server while clients write, over and over. What was acknowledged must be there, once, and no batch may be cut."""
    rng = random.Random(seed)
    with Server() as s:
        with s.client() as c:
            c.create_stream("a", segment_bytes=262_144)
            c.create_consumer("a", "w", lease_ms=50)
        acked, finished = [set() for _ in range(4)], [set() for _ in range(2)]

        def write(n, stop):
            i = len(acked[n])
            try:
                with s.client() as c:
                    while not stop.is_set():
                        size = (i * 7 + n) % 9 + 1
                        # The same ids as the try before, which may or may not have made it.
                        c.publish_batch("a", [bs.Draft(f"w.{n}", f"{i}/{k}/{size}".encode() + b"." * 200, f"{n}-{i}-{k}") for k in range(size)])
                        acked[n].add(i)
                        i += 1
            except (bs.Lost, OSError):
                pass

        def work(n, stop):
            try:
                with s.client() as c:
                    while not stop.is_set():
                        for m in c.pull("a", "w", max=20, wait_ms=20).messages:
                            if m.subject.startswith("w."):
                                c.publish("a", "result", str(m.seq), id=f"r{m.seq}", consumer="w", done=[m])
                                finished[n].add(m.seq)
                            else:
                                c.done("a", "w", m)
            except (bs.Lost, OSError):
                pass
            except bs.Refused as e:
                assert e.code == "lease lost", e

        for _ in range(rounds):
            stop = threading.Event()
            threads = [threading.Thread(target=write, args=(n, stop)) for n in range(4)]
            threads += [threading.Thread(target=work, args=(n, stop)) for n in range(2)]
            [t.start() for t in threads]
            time.sleep(0.05 + rng.random() * 0.3)
            s.stop(signal.SIGKILL)
            stop.set()
            [t.join() for t in threads]
            s.start()
        seen, results, last, start = {}, {}, 0, 1
        with s.client() as c:
            while True:
                f = c.fetch("a", start)
                for m in f.messages:
                    assert m.seq == last + 1
                    last = m.seq
                    if m.subject == "result":
                        results[int(m.payload)] = results.get(int(m.payload), 0) + 1
                        continue
                    i, k, size = (int(x) for x in m.payload.rstrip(b".").split(b"/"))
                    seen.setdefault((int(m.subject[2:]), i), []).append((k, size))
                start = f.next
                if start > f.last:
                    break
        for key, parts in seen.items():
            assert [k for k, _ in parts] == list(range(parts[0][1])), (key, parts)
        for n in range(4):
            assert all((n, i) in seen for i in acked[n]), f"writer {n} lost an acknowledged batch"
        assert all(n == 1 for n in results.values()), "a result was published twice"
        assert all(q in results for q in finished[0] | finished[1])
        assert sum(map(len, acked)) > 100 and len(results) > 50, (sum(map(len, acked)), len(results))


def same_files(s, t, stream="a"):
    """The logs of two servers, compared byte by byte."""
    def read(x):
        d = f"{x.dir.name}/streams/{stream}"
        return {n: open(f"{d}/{n}", "rb").read() for n in os.listdir(d) if n.endswith(".seg")}
    return read(s) == read(t)


def test_follower():
    with Server() as s, s.client() as c:
        c.create_stream("a", segment_bytes=65_536)
        c.create_consumer("a", "w")
        for i in range(300):
            c.publish("a", f"run.{i % 7}", b"x" * 1000, id=str(i))
        with follower_of(s) as t:
            d = until(t.client, "follower")
            assert d.follower and not c.follower
            until(lambda: len(everything(d)) == 300, "copy of the past")
            # A waiting reader of the follower hears of new messages.
            got = []
            reader = threading.Thread(target=lambda: got.extend(d.fetch("a", 301, wait_ms=5000).messages))
            reader.start()
            c.publish("a", "run.1", b"live")
            reader.join()
            assert [m.payload for m in got] == [b"live"]
            work = c.pull("a", "w", max=3)
            c.done("a", "w", work.messages[0])
            until(lambda: same_files(s, t), "the same files")
            assert d.info("a")["streams"][0]["consumers"][0]["pending"] == 2
            assert [m.seq for m in d.history("a", "run.1").messages] == [m.seq for m in c.history("a", "run.1").messages]
            for call in (lambda: d.publish("a", "x"), lambda: d.create_stream("b"), lambda: d.pull("a", "w"), lambda: d.delete_stream("a"),
                         lambda: d.change_stream("a", retain_ms=1)):
                refused("follower", call)
            # New streams follow too, and each side can be restarted.
            c.create_stream("b")
            c.publish("b", "x", b"1")
            until(lambda: len(everything(d, "b")) == 1, "new stream")
            t.stop(signal.SIGKILL)
            c.publish("a", "run.1", b"while it was away")
            t.start()
            d = t.client()
            until(lambda: len(everything(d)) == 302, "catching up")
            s.stop(signal.SIGKILL)
            s.start()
            with s.client() as c2:
                c2.publish("a", "run.1", b"after the restart")
                until(lambda: len(everything(d)) == 303, "reconnect")
                c2.change_stream("a", retain_ms=77_000_000)
                until(lambda: d.info("a")["streams"][0]["retain_ms"] == 77_000_000, "new limits")
                # Deleted streams go, but the files stay for a while.
                c2.delete_stream("b")
                until(lambda: len(d.info()["streams"]) == 1, "deletion")
                assert any(n.endswith("-b") for n in os.listdir(f"{t.dir.name}/removed"))
                # The same name again is another stream.
                c2.create_stream("b")
                c2.publish("b", "x", b"2")
                until(lambda: [m.payload for m in everything(d, "b")] == [b"2"], "stream with a used name")
            until(lambda: same_files(s, t), "the same files")
            d.close()


def test_follower_heals():
    """A follower whose files are damaged gets the stream again."""
    with Server() as s, s.client() as c, follower_of(s) as t:
        c.create_stream("a", segment_bytes=65_536)
        for _ in range(200):
            c.publish("a", "x", b"y" * 1000)
        until(lambda: same_files(s, t), "copy")
        t.stop()
        with open(f"{t.dir.name}/streams/a/{'0' * 20}.seg", "r+b") as f:
            f.seek(5000)
            f.write(b"\0")
        t.start()
        until(lambda: same_files(s, t), "a new copy")
        assert len(everything(t.client())) == 200


def test_follower_behind_retention():
    with Server() as s, s.client() as c:
        c.create_stream("a", segment_bytes=65_536, retain_bytes=200_000)
        c.publish("a", "x", b"first")
        with follower_of(s) as t:
            until(lambda: len(everything(t.client())) == 1, "copy")
            t.stop()
            for _ in range(100):
                c.publish("a", "x", bytes(10_000))
            until(lambda: c.fetch("a").first > 1, "retention")
            t.start()
            until(lambda: everything(t.client())[-1].seq == 101, "a new copy")
            until(lambda: any("fell behind" in x for x in t.log), "a warning")
            first = t.client().fetch("a").first
            assert first > 1


def test_replicas():
    """With --replicas 1 nothing is confirmed or shown before the follower has it."""
    with Server("--replicas", "1", "--metrics", "127.0.0.1:0") as s:
        c = s.client(timeout=0.5)
        try:
            c.create_stream("a")
            raise AssertionError("confirmed without a follower")
        except bs.Lost:
            pass
        with s.client() as c:
            # It exists here, but no reader is told so.
            assert c.fetch("a").messages == []
            code, why = ready(s)
            assert code == 503 and "waits for followers" in why
            with follower_of(s) as t:
                until(lambda: ready(s)[0] == 200, "ready")
                assert c.publish("a", "x", b"1") == 1
                assert [m.payload for m in everything(t.client())] == [b"1"]
                c.create_consumer("a", "w")
                assert len(c.pull("a", "w").messages) == 1
                assert t.client().info("a")["streams"][0]["consumers"][0]["pending"] == 1
                t.stop()
                impatient = s.client(timeout=0.5)
                try:
                    impatient.publish("a", "x", b"2", id="2")
                    raise AssertionError("confirmed without a follower")
                except bs.Lost:
                    pass
                assert [m.payload for m in everything(c)] == [b"1"], "a reader saw a message that could still be lost"
                assert [m.seq for m in c.history("a", "x").messages] == [1]
                # After a restart nobody knows what the followers have.
                s.stop(signal.SIGKILL)
                s.start()
                with s.client() as c2:
                    assert c2.fetch("a").messages == []
                    # A reader that goes on where it was is not turned away.
                    assert c2.fetch("a", 2, wait_ms=50).messages == []
                    t.start()
                    assert [m.payload for m in c2.fetch("a", 2, wait_ms=5000).messages] == [b"2"]
                    assert c2.publish("a", "x", b"2", id="2") == 2


def test_lineage():
    """Servers refuse to mix histories."""
    with Server() as s, follower_of(s) as t, follower_of(s) as u:
        with s.client() as c:
            c.create_stream("a")
            c.publish("a", "x", b"1")
            refused("bad request", c.promote)
            for x in (t, u):
                until(lambda: len(everything(x.client())) == 1, "copies")
            u.stop()
            # The follower loses the connection, and the primary goes on alone for a bit.
            t.stop()
            c.publish("a", "x", b"lost with the primary")
        s.stop()
        t.args = ()
        t.start()
        with t.client() as d:
            assert not d.follower
            d.publish("a", "x", b"2")
            # The other follower can go on with the new primary.
            u.args = ("--follow", f"127.0.0.1:{t.port}")
            u.start()
            until(lambda: [m.payload for m in everything(u.client())] == [b"1", b"2"], "the other follower")
        # The old primary has a message that nobody else has. It must not become a follower with it,
        # and the others must not follow it.
        old = subprocess.run([PROGRAM, "serve", "--dir", s.dir.name, "--listen", "127.0.0.1:0", "--follow", f"127.0.0.1:{t.port}"], capture_output=True, text=True, timeout=10)
        assert old.returncode == 1 and "belongs to a primary" in old.stderr, old.stderr
        s.start()
        u.stop()
        u.args = ("--follow", f"127.0.0.1:{s.port}")
        u.start()
        until(lambda: any("another lineage" in x for x in u.log), "a refusal")
        assert [m.payload for m in everything(u.client())] == [b"1", b"2"]


def test_different_logs():
    """A follower that has more than the new primary notices it, and keeps what it has."""
    with Server() as s, follower_of(s) as t, follower_of(s) as u:
        with s.client() as c:
            c.create_stream("a")
            c.publish("a", "x", b"1")
            until(lambda: len(everything(t.client())) == 1, "copies")
            t.stop()
            c.publish("a", "x", b"2")
            until(lambda: len(everything(u.client())) == 2, "copies")
        u.stop()
        s.stop()
        t.start()
        with t.client() as d:
            d.promote()
            d.publish("a", "x", b"two")
            d.publish("a", "x", b"three")
        u.args = ("--follow", f"127.0.0.1:{t.port}", "--metrics", "127.0.0.1:0")
        u.start()
        until(lambda: any("differs" in x for x in u.log), "an error")
        assert [m.payload for m in everything(u.client())] == [b"1", b"2"]
        assert ready(u)[0] == 503


def test_failover(seed=2, rounds=5):
    """Kills the primary under load and promotes the follower, over and over. With --replicas 1 nothing
    that was acknowledged is lost, and no result is stored twice."""
    rng = random.Random(seed)
    servers = [Server("--replicas", "1")]
    servers.append(follower_of(servers[0], "--replicas", "1"))
    ended = threading.Event()
    acked, finished, trouble = [set() for _ in range(3)], set(), []

    def dial():
        return bs.connect([f"127.0.0.1:{s.port}" for s in servers[-2:]], timeout=2)

    def keep_on(step):
        c = None
        while not ended.is_set():
            try:
                c = c or dial()
                step(c)
            except (bs.Lost, OSError):
                c = None
            except bs.Refused as e:
                if e.code not in ("follower", "not found", "lease lost"):
                    trouble.append(e)
                    return
                c = c if e.code == "lease lost" else None
                time.sleep(0.01)
            except Exception as e:
                trouble.append(e)
                return

    def write(n):
        state = [0]

        def step(c):
            i = state[0]
            c.publish_batch("a", [bs.Draft(f"w.{n}", f"{n}/{i}/{k}".encode(), f"{n}-{i}-{k}") for k in range(3)])
            acked[n].add(i)
            state[0] += 1
        keep_on(step)

    def work(c):
        for m in c.pull("a", "w", max=20, wait_ms=20).messages:
            if m.subject.startswith("w."):
                c.publish("a", "result", str(m.seq), consumer="w", done=[m])
                finished.add(m.seq)
            else:
                c.done("a", "w", m)

    try:
        with servers[0].client() as c:
            c.create_stream("a", segment_bytes=262_144)
            c.create_consumer("a", "w", lease_ms=50)
        threads = [threading.Thread(target=write, args=(n,)) for n in range(3)] + [threading.Thread(target=keep_on, args=(work,)) for _ in range(2)]
        [t.start() for t in threads]
        for _ in range(rounds):
            time.sleep(0.2 + rng.random() * 0.4)
            old, new = servers[-2:]
            old.stop(signal.SIGKILL)
            with new.client() as c:
                c.promote()
            servers.append(follower_of(new, "--replicas", "1"))
            old.dir.cleanup()
            count = sum(map(len, acked))
            until(lambda: sum(map(len, acked)) > count, "writers go on")
        ended.set()
        [t.join() for t in threads]
        assert not trouble, trouble
        with dial() as c:
            messages = everything(c)
        assert [m.seq for m in messages] == list(range(1, len(messages) + 1))
        results = [int(m.payload) for m in messages if m.subject == "result"]
        assert len(results) == len(set(results)), "a result was stored twice"
        assert finished <= set(results), "a finished result is lost"
        stored = [m.payload for m in messages if m.subject != "result"]
        assert len(stored) == len(set(stored)), "a message was stored twice"
        for n in range(3):
            assert {f"{n}/{i}/{k}".encode() for i in acked[n] for k in range(3)} <= set(stored), f"writer {n} lost acknowledged batches"
        assert sum(map(len, acked)) > 100 and len(results) > 50, (sum(map(len, acked)), len(results))
    finally:
        ended.set()
        for s in servers:
            s.__exit__()


def ready(s):
    return http(s, "/readyz")


def http(s, path):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{s.metrics}{path}", timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_metrics():
    with Server("--metrics", "127.0.0.1:0") as s, s.client() as c:
        c.create_stream("a")
        c.create_consumer("a", "w")
        c.publish("a", "x", b"1")
        c.pull("a", "w")
        refused("not found", c.publish, "b", "x")
        assert http(s, "/healthz") == (200, "ok\n") and ready(s) == (200, "ready\n")
        assert http(s, "/other")[0] == 404
        code, text = http(s, "/metrics")
        values = dict(line.rsplit(" ", 1) for line in text.splitlines() if not line.startswith("#"))
        for name, value in {
            "messages_published_total": 1, "messages_delivered_total": 1, "requests_refused_total": 1, "connections": 2,
            'stream_last_seq{stream="a"}': 1, 'consumer_pending{stream="a",consumer="w"}': 1, 'consumer_waiting{stream="a",consumer="w"}': 0,
        }.items():
            assert float(values["bloodstream_" + name]) == value, (name, text)
        # A client that never finishes its request holds up nobody.
        with socket.create_connection(("127.0.0.1", s.metrics)) as slow:
            slow.sendall(b"GET /metrics HTTP/1.1\r\n")
            assert http(s, "/healthz")[0] == 200
            slow.sendall(b"Host: x\r\n\r\n")
            assert slow.recv(100).startswith(b"HTTP/1.1 200 OK")


def token_file(path, **grants):
    def entry(name, grant):
        role, *streams = grant.split()
        return {"name": name, "sha256": hashlib.sha256(name.encode()).hexdigest(), "role": role, "streams": streams}
    with open(path, "w") as f:
        json.dump([entry(*g) for g in grants.items()], f)


def test_permissions():
    with tempfile.TemporaryDirectory() as d:
        tokens = f"{d}/tokens.json"
        token_file(tokens, root="admin", reader="read a", writer="write team-* a", copier="replica")
        with Server("--tokens", tokens) as s:
            refused("unauthorized", s.client)
            refused("unauthorized", s.client, token="nobody")
            root, reader, writer, copier = (s.client(token=t) for t in ("root", "reader", "writer", "copier"))
            for name in ("a", "b", "team-1"):
                root.create_stream(name)
            writer.publish("a", "x", b"1")
            writer.publish("team-1", "x")
            refused("forbidden", writer.publish, "b", "x")
            refused("forbidden", writer.create_stream, "team-2")
            refused("forbidden", writer.promote)
            assert len(reader.fetch("a").messages) == 1
            refused("forbidden", reader.fetch, "b")
            refused("forbidden", reader.publish, "a", "x")
            refused("forbidden", reader.pull, "a", "w")
            assert [x["name"] for x in reader.info()["streams"]] == ["a"]
            refused("forbidden", copier.publish, "a", "x")
            # A follower needs a token, and replica is enough for it.
            with follower_of(s, env={"BLOODSTREAM_FOLLOW_TOKEN": "copier"}) as t:
                until(lambda: len(everything(t.client())) == 1, "copy")
            with follower_of(s, env={"BLOODSTREAM_FOLLOW_TOKEN": "writer"}) as t:
                until(lambda: any("forbidden" in x for x in t.log), "refusal")

            def named():
                refused("forbidden", writer.publish, "b", "x")
                return any("refused the token writer" in x for x in s.log)
            # One line in each second.
            until(named, "the name of the token in the log")
            # A new file counts for the clients that are there already.
            token_file(tokens, root="admin", writer="read a")
            s.process.send_signal(signal.SIGHUP)
            until(lambda: any("2 tokens" in x for x in s.log), "reload")
            refused("forbidden", writer.publish, "a", "x")
            assert len(writer.fetch("a").messages) == 1
            try:
                reader.fetch("a")
                raise AssertionError("a token that is gone still works")
            except bs.Lost:
                pass
            # A broken file changes nothing.
            with open(tokens, "w") as f:
                f.write("[]")
            s.process.send_signal(signal.SIGHUP)
            until(lambda: any("stay as they were" in x for x in s.log), "complaint")
            root.publish("a", "x")
            # The command makes tokens that work.
            p = subprocess.run([PROGRAM, "token", "new", "--role", "read", "--stream", "a"], capture_output=True, text=True, check=True)
            with open(tokens, "w") as f:
                f.write("[" + p.stderr.strip().splitlines()[-1] + "]")
            s.process.send_signal(signal.SIGHUP)
            until(lambda: any("1 tokens" in x for x in s.log), "reload")
            with s.client(token=p.stdout.strip()) as c:
                assert len(c.fetch("a").messages) == 2


def test_limits():
    with Server("--max-connections", "3", "--max-streams", "2", "--max-bytes", "50000") as s:
        a, b, c = s.client(), s.client(), s.client()
        try:
            s.client()
            raise AssertionError("a fourth client")
        except bs.Lost:
            pass
        c.close()
        c = until(s.client, "a free place")
        a.create_stream("a")
        a.create_stream("b")
        refused("full", a.create_stream, "c")
        a.publish("a", "x", bytes(60_000))
        refused("full", b.publish, "b", "x")
        assert len(b.fetch("a").messages) == 1
        a.delete_stream("a")
        b.publish("b", "x")


def run(*args, code=0, env=None):
    p = subprocess.run([PROGRAM, *args], capture_output=True, text=True, timeout=30, env={**os.environ, **(env or {})})
    assert p.returncode == code, (args, p.returncode, p.stdout, p.stderr)
    return p


def test_verify_and_backup():
    with Server() as s, s.client() as c, tempfile.TemporaryDirectory() as d:
        c.create_stream("a", segment_bytes=65_536)
        c.create_stream("b")
        c.create_consumer("a", "w")
        for i in range(200):
            c.publish("a", "x", b"y" * 1000)
        found = [json.loads(x) for x in run("verify", "--dir", s.dir.name).stdout.splitlines()]
        assert [(x["stream"], x["messages"], x["last_seq"], x["problems"]) for x in found] == [("a", 200, 200, []), ("b", 0, 0, [])]
        where = ("--server", f"127.0.0.1:{s.port}")
        run("backup", f"{d}/copy", *where)
        c.publish("a", "x", b"later")
        # Again into the same directory brings only what is new.
        run("backup", f"{d}/copy", *where)
        s.stop()
        assert "does not answer" in run("backup", f"{d}/other", *where, code=1).stderr
        # A server on the copy is the restored server.
        with Server() as t:
            t.stop()
            shutil.rmtree(t.dir.name)
            shutil.copytree(f"{d}/copy", t.dir.name)
            t.start()
            e = t.client()
            assert len(everything(e)) == 201 and not e.follower
            e.publish("a", "x", b"goes on")
            assert len(e.pull("a", "w", max=5).messages) == 5
        # One flipped bit in an old segment is found, and named.
        path = f"{s.dir.name}/streams/a/{'0' * 20}.seg"
        with open(path, "r+b") as f:
            f.seek(5000)
            old = f.read(1)
            f.seek(5000)
            f.write(bytes([old[0] ^ 4]))
        assert "wrong checksum" in run("verify", "--dir", s.dir.name, code=1).stdout
        # It costs this stream, not the server.
        s.args = ("--metrics", "127.0.0.1:0")
        s.start()
        with s.client() as c2:
            c2.publish("b", "x")
            assert "damaged" in refused("storage failure", c2.fetch, "a")
            refused("already exists", c2.create_stream, "a")
            assert c2.info()["damaged"] == ["a"] and ready(s)[0] == 503


def test_old_data():
    """Data from the first release opens, whatever was changed since."""
    with Server() as s:
        s.stop()
        shutil.rmtree(s.dir.name)
        shutil.copytree(os.path.join(os.path.dirname(__file__), "fixtures", "data-1"), s.dir.name)
        for _ in range(2):  # from the index, and after a restart
            s.start()
            with s.client() as c:
                found = everything(c, "agents")
                assert [m.seq for m in found] == list(range(1, 73))
                assert [m.payload.rstrip(b".") for m in found[:70]] == [str(i).encode() for i in range(70)]
                assert [m.seq for m in c.history("agents", "branch").messages] == [1, 4, 72]
                info = {x["name"]: x for x in c.info()["streams"]}
                assert info["empty"]["retain_bytes"] == 1_000_000 and info["agents"]["segments"] == 2
                assert info["agents"]["consumers"][0]["pending"] == 2
            s.stop()
        s.start()
        with s.client() as c:
            got = [(m.seq, m.attempt) for m in c.pull("agents", "w", max=3).messages]
            assert got == [(2, 2), (3, 2), (4, 1)], got


def test_examples():
    top = os.path.join(os.path.dirname(__file__), "..")
    with Server("--listen", "127.0.0.1:7433"):
        for name in ("workers", "resume", "branches"):
            p = subprocess.run([sys.executable, f"{top}/examples/{name}.py"], env={**os.environ, "PYTHONPATH": f"{top}/clients/python"}, capture_output=True, text=True, timeout=30)
            assert p.returncode == 0, (name, p.stdout, p.stderr)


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
