"""Runs a real server and talks to it through the Python client, which shares no code with it.

    python3 tests/end_to_end.py path/to/bloodstream [test name ...]
"""

import json
import os
import random
import resource
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "clients", "python"))
import bloodstream as bs  # noqa: E402

PROGRAM = sys.argv[1]


class Server:
    def __init__(self, *args, env=None, file_limit=None):
        self.dir = tempfile.TemporaryDirectory(prefix="bloodstream-")
        self.args, self.env = args, env
        self.start(file_limit)

    def start(self, file_limit=None):
        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))

        self.process = subprocess.Popen(
            [PROGRAM, "serve", "--dir", self.dir.name, *(self.args if "--listen" in self.args else ("--listen", "127.0.0.1:0", *self.args))],
            stderr=subprocess.PIPE, text=True, env={**os.environ, **(self.env or {})},
            preexec_fn=limit if file_limit else None,
        )
        self.log, self.metrics = [], 0
        while True:
            line = self.process.stderr.readline()
            self.log.append(line)
            if not line:
                raise AssertionError("".join(self.log))
            if ": metrics on " in line:
                self.metrics = int(line.rsplit(":", 1)[1])
            elif ", data in " in line:
                self.port = int(line.split(" on ")[1].split(",")[0].rsplit(":", 1)[1])
                break
        # A full pipe would block the server.
        self.reader = threading.Thread(target=self._read_log, args=(self.process.stderr,), daemon=True)
        self.reader.start()

    def _read_log(self, pipe):
        for line in pipe:
            self.log.append(line)

    def client(self, **more):
        return bs.connect(port=self.port, **more)

    def stop(self, sig=signal.SIGTERM):
        self.process.send_signal(sig)
        self.process.wait(10)
        self.reader.join(5)
        self.process.stderr.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.process.poll() is None:
            self.stop()
        self.dir.cleanup()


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
        memory = int(next(x for x in open(f"/proc/{s.process.pid}/status") if x.startswith("VmRSS")).split()[1])
        assert memory < 300_000, f"{memory} KiB"
        # It still gets every answer once it reads.
        got = raw.makefile("rb")
        for _ in range(100):
            size = struct.unpack("<I", got.read(4))[0]
            assert size > 5_000_000
            got.read(size)
        raw.close()


def test_disk_error():
    """When the disk refuses, nobody is told that it worked, and the stream stays shut until a restart."""
    with Server(file_limit=200_000) as s:
        acked = []
        with s.client() as c, s.client() as d:
            c.create_stream("a")
            c.create_stream("b")
            try:
                for i in range(100):
                    acked.append(c.publish("a", "t", bytes(10_000)))
                raise AssertionError("the limit did not work")
            except bs.Lost:
                pass
            assert 5 < len(acked) < 30
            refused("storage failure", d.publish, "a", "t")
            refused("storage failure", d.fetch, "a")
            assert d.publish("b", "t") == 1
            assert d.info("a")["streams"][0]["failed"]
        s.stop()
        s.start()
        with s.client() as c:
            found = [m.seq for m in c.fetch("a", max_bytes=1 << 22).messages]
            assert found[: len(acked)] == acked, (found, acked)
            assert c.publish("a", "t") > acked[-1]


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


def test_kill():
    """Kills the server while clients write, over and over. What was acknowledged must be there, once, and no batch may be cut."""
    rng = random.Random(1)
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

        for _ in range(12):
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
