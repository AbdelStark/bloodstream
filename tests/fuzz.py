"""Feeds a real server damaged requests, extreme numbers, damaged answers of a primary,
noise between the members of a cluster, and damaged files.

    python3 tests/fuzz.py path/to/bloodstream [seconds] [seed]

Whatever comes in, the server must not crash, hang or grow without limit, and clients that behave
must not notice. Prints the seed, so that a failure can be repeated.
"""

import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

from harness import PROGRAM, Server, bs, free_ports

SECONDS = float(sys.argv[2]) if len(sys.argv) > 2 else 20
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else random.randrange(1 << 32)


class Recorder(bs.Client):
    """Keeps every request body that it sends."""

    def __init__(self, *args):
        self.seen = []
        super().__init__(*args)

    def _ask(self, op, body, wait_ms=0):
        self.seen.append((op, bytes(body)))
        return super()._ask(op, body, wait_ms)


def requests(port):
    """One good request of every kind."""
    c = Recorder("127.0.0.1", port)
    c.create_stream("a", segment_bytes=65_536)
    c.create_stream("gone")
    c.change_stream("gone", retain_bytes=1 << 20)
    c.delete_stream("gone")
    c.publish_batch("a", [bs.Draft("x.1", b"one", "id"), bs.Draft("x.2", b"two")], expect_stream=0)
    c.publish("a", "x.1", b"three", expect_subject=1)
    c.create_consumer("a", "w", filter="x.*", lease_ms=10, max_deliver=3)
    m = c.pull("a", "w").messages[0]
    c.publish("a", "y", b"z", consumer="w", done=[m])
    c.done("a", "w", m)
    c.retry("a", "w", m, delay_ms=5)
    c.extend("a", "w", m, lease_ms=5)
    c.fetch("a", filter="x.*")
    c.fetch("a", bs.NEW, wait_ms=5)
    try:
        c.history("a", "x.1", before=90)
    except bs.Refused:
        pass
    c.fork("a", "x.1", "x.3")
    c.info()
    c._ask(13, b"\0" + struct.pack("<QI", 0, 5))
    uid = bytes(c._ask(13, b"\0" + struct.pack("<QI", 0, 5)))
    uid = uid[uid.index(b"\x01a") + 2 :][:33]
    c._ask(14, b"\x01a" + uid + b"\x03fff" + struct.pack("<QIII", 0, 0, 1000, 5))
    c.create_consumer("a", "v")
    c.delete_consumer("a", "v")
    seen = c.seen
    c.close()
    return seen


def bend(rng, b):
    b = bytearray(b)
    for _ in range(rng.choice((1, 1, 1, 2, 5))):
        at = rng.randrange(len(b) + 1)
        kind = rng.randrange(6)
        if kind == 0 and b:
            b[at % len(b)] ^= 1 << rng.randrange(8)
        elif kind == 1:
            del b[at : at + rng.randrange(1, 9)]
        elif kind == 2:
            b[at:at] = rng.randbytes(rng.randrange(1, 9))
        elif kind == 3:
            value = rng.choice((0, 1, 255, 65_535, 2**31, 2**32 - 1, 2**63, 2**64 - 1, rng.randrange(200)))
            size = rng.choice((1, 2, 4, 8))
            b[at : at + size] = (value % (1 << 8 * size)).to_bytes(size, "little")
        elif kind == 4:
            other = rng.randrange(len(b) + 1)
            b[at:at] = b[min(at, other) : max(at, other)][:300]
        elif kind == 5 and b:
            b[at % len(b)] = rng.randrange(256)
    return bytes(b)


def alive(s, what):
    assert s.process.poll() is None, f"the server died with {s.process.returncode} after {what}:\n{''.join(s.log[-20:])}"


def damaged_requests(rng, end):
    n = 0
    with Server("--max-bytes", "50000000", "--max-streams", "64") as s:
        seeds = requests(s.port)
        good = s.client(timeout=5)
        good.create_stream("calm")
        while time.monotonic() < end:
            with socket.create_connection(("127.0.0.1", s.port), 5) as raw:
                sent = []
                try:
                    for corr in range(rng.randrange(1, 30)):
                        op, body = rng.choice(seeds)
                        body = bend(rng, body)
                        frame = struct.pack("<IIB", len(body) + 5, corr, op) + body
                        if rng.randrange(20) == 0:
                            frame = bend(rng, frame)
                        sent.append(frame)
                        raw.sendall(frame)
                        n += 1
                    raw.settimeout(0.05)
                    while rng.randrange(3) and raw.recv(1 << 16):
                        pass
                except OSError:
                    pass
            if n % 7 == 0:
                seq = good.publish("calm", "x", b"still here")
                assert good.fetch("calm", seq).messages[0].payload == b"still here"
            alive(s, sent)
        assert s.memory() < 1_000_000, f"{s.memory()} kB"
        # What the noise wrote must be a log that can be opened.
        s.stop()
        s.start()
        with s.client() as c:
            assert c.info()["damaged"] == []
    return f"{n} requests"


def extreme_numbers(rng, end):
    """Repeats a whole session with one field of one request set to an extreme value. All of
    them take a few seconds."""
    n = 0
    with Server() as s:
        seeds = requests(s.port)
        reset = (3, b"\x01a")
        cases = [
            (i, at, size, value)
            for i, (_, body) in enumerate(seeds)
            for size in (4, 8)
            for at in range(len(body) - size + 1)
            for value in (0, 2 ** (8 * size - 1) - 1, 2 ** (8 * size - 1), 2 ** (8 * size) - 1)
        ]
        rng.shuffle(cases)  # A short run does not reach all of them.
        for i, at, size, value in cases:
            if time.monotonic() >= end:
                break
            session = [reset, *seeds]
            op, body = seeds[i]
            session[i + 1] = (op, body[:at] + value.to_bytes(size, "little") + body[at + size :])
            # Whatever was made with that number is used once more.
            session += [(11, b"\x01a\x01w" + struct.pack("<III", 10, 1000, 0)), (4, b"\0")]
            with socket.create_connection(("127.0.0.1", s.port), 5) as raw:
                raw.sendall(b"".join(struct.pack("<IIB", len(b) + 5, k, op) + b for k, (op, b) in enumerate(session)))
                got = b""
                try:
                    while True:
                        while len(got) >= 9 and len(got) >= 4 + int.from_bytes(got[:4], "little"):
                            size_, corr = struct.unpack_from("<II", got)
                            got = got[4 + size_ :]
                            if corr == len(session) - 1:
                                raise EOFError
                        more = raw.recv(1 << 16)
                        if not more:
                            break
                        got += more
                except (EOFError, OSError):
                    pass
            n += 1
            alive(s, f"{value:#x} in {size} bytes at {at} of request {i}, {seeds[i]}")
    return f"{n} of {len(cases)} sessions"


def damaged_answers(rng, end):
    """A man in the middle bends what the primary sends to its follower."""
    rounds = 0
    with Server() as s, s.client() as c:
        c.create_stream("a", segment_bytes=65_536)
        c.create_consumer("a", "w")
        listener = socket.create_server(("127.0.0.1", 0))
        noise = [0.02]

        def carry(a, b, bent):
            try:
                while x := a.recv(rng.choice((100, 5000, 1 << 16))):
                    b.sendall(bend(rng, x) if bent and rng.random() < noise[0] else x)
            except OSError:
                pass
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def serve():
            while True:
                try:
                    a = listener.accept()[0]
                    b = socket.create_connection(("127.0.0.1", s.port))
                except OSError:
                    return
                threading.Thread(target=carry, args=(a, b, False), daemon=True).start()
                threading.Thread(target=carry, args=(b, a, True), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        with Server("--follow", f"127.0.0.1:{listener.getsockname()[1]}") as t:
            while time.monotonic() < end:
                c.publish_batch("a", [bs.Draft("x", rng.randbytes(rng.randrange(3000))) for _ in range(rng.randrange(1, 9))])
                c.pull("a", "w", max=3)
                time.sleep(0.005)
                alive(t, "a bent answer")
                rounds += 1
            # Bent bytes can claim that a stream is gone or that the logs differ, and then a person
            # has to look. What they can never do is get into the copy.
            t.stop()
            check = subprocess.run([PROGRAM, "verify", "--dir", t.dir.name], capture_output=True, text=True)
            assert check.returncode == 0, check.stdout
        listener.close()
    return f"{rounds} rounds"


def damaged_members(rng, end):
    """The same between the members of a cluster, in both directions. They may end with a message,
    or never agree again. They must not crash, and what is in their logs must be whole."""
    rounds = ended = 0
    noise = [0.0]

    def tunnel(port):
        """Forwards to `port`, with some bytes bent."""
        listener = socket.create_server(("127.0.0.1", 0))

        def carry(a, b):
            try:
                while x := a.recv(1 << 16):
                    b.sendall(bend(rng, x) if rng.random() < noise[0] else x)
            except OSError:
                pass
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def serve():
            while True:
                try:
                    a = listener.accept()[0]
                except OSError:
                    return
                try:
                    b = socket.create_connection(("127.0.0.1", port))
                except OSError:
                    a.close()
                    continue
                threading.Thread(target=carry, args=(a, b), daemon=True).start()
                threading.Thread(target=carry, args=(b, a), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        return listener

    while time.monotonic() < end:
        ports = free_ports(3)
        doors = [tunnel(p) for p in ports]
        spec = ",".join(f"n{i}=127.0.0.1:{d.getsockname()[1]}" for i, d in enumerate(doors))
        servers = [Server("--listen", f"127.0.0.1:{p}", "--cluster", spec, "--node", f"n{i}", "--election-ms", "200") for i, p in enumerate(ports)]
        noise[0] = 0.0
        until_noise = time.monotonic() + 1
        stop = min(end, time.monotonic() + 8)
        try:
            while time.monotonic() < stop:
                if time.monotonic() > until_noise:
                    noise[0] = 0.02
                for s in servers:
                    if s.process.poll() is not None:
                        assert s.process.returncode == 1, f"a member died with {s.process.returncode}:\n{''.join(s.log[-20:])}"
                        ended += 1
                        s.start()
                try:
                    with bs.connect([f"127.0.0.1:{p}" for p in ports], timeout=1) as c:
                        name = f"s{rng.randrange(4)}"
                        try:
                            c.create_stream(name, segment_bytes=65_536)
                        except bs.Refused:
                            pass
                        for _ in range(20):
                            c.publish_batch(name, [bs.Draft("x", rng.randbytes(rng.randrange(3000))) for _ in range(rng.randrange(1, 9))])
                            rounds += 1
                except (bs.Lost, bs.Refused, OSError):
                    time.sleep(0.02)
            for s in servers:
                if s.process.poll() is None:
                    s.stop(signal.SIGKILL)
                check = subprocess.run([PROGRAM, "verify", "--dir", s.dir.name], capture_output=True, text=True)
                assert check.returncode == 0, check.stdout
        finally:
            for s in servers:
                s.__exit__()
            for d in doors:
                d.close()
    return f"{rounds} batches, {ended} members ended with a message"


def damaged_files(rng, end):
    n = refused = 0
    with Server() as s, s.client() as c:
        requests(s.port)
        c.create_stream("b")
        for i in range(150):
            c.publish("a", f"s.{i % 5}", rng.randbytes(1000), id=str(i))
        s.stop()
        whole = tempfile.mkdtemp()
        shutil.copytree(f"{s.dir.name}", f"{whole}/d")
        try:
            while time.monotonic() < end:
                shutil.rmtree(s.dir.name)
                shutil.copytree(f"{whole}/d", s.dir.name)
                files = [os.path.join(d, f) for d, _, fs in os.walk(s.dir.name) for f in fs]
                path = rng.choice(files)
                with open(path, "rb") as f:
                    b = f.read()
                k = rng.randrange(max(len(b), 1))
                part = bend(rng, b[k : k + 64])
                with open(path, "wb") as f:
                    f.write(b[:k] + part + b[k + 64 :] if rng.randrange(4) else b[:k])
                n += 1
                try:
                    s.start()
                except AssertionError as e:
                    # Refusing to start is fine. Crashing is not.
                    assert s.process.wait(5) == 1, (path, str(e))
                    refused += 1
                    continue
                with s.client(timeout=5) as c2:
                    c2.info()
                    for name in ("a", "b"):
                        try:
                            f = c2.fetch(name, 1, filter="s.*")
                            c2.history(name, "s.1")
                            c2.publish(name, "s.1", b"new")
                        except bs.Refused:
                            pass
                alive(s, path)
                s.stop()
        finally:
            shutil.rmtree(whole)
    return f"{n} starts, {refused} refused"


def main():
    print(f"seed {SEED}, {SECONDS:g} s for each of 5 parts", flush=True)
    failed = []

    def part(f):
        try:
            print(f"ok    {f.__name__}: {f(random.Random(SEED), time.monotonic() + SECONDS)}", flush=True)
        except BaseException as e:
            failed.append(f.__name__)
            print(f"FAIL  {f.__name__}: {type(e).__name__}: {str(e)[:3000]}", flush=True)
            raise

    threads = [threading.Thread(target=part, args=(f,)) for f in (damaged_requests, extreme_numbers, damaged_answers, damaged_members, damaged_files)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
