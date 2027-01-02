"""A real server as a child process, for the tests."""

import os
import random
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "clients", "python"))
import bloodstream as bs  # noqa: E402

PROGRAM = sys.argv[1]


class Server:
    def __init__(self, *args, env=None, file_limit=None, files=None, prepare=None):
        self.dir = tempfile.TemporaryDirectory(prefix="bloodstream-")
        self.args, self.env = args, env
        self.port, self.files = 0, files
        if prepare:
            prepare(self.dir.name)
        self.start(file_limit)

    def start(self, file_limit=None):
        def limit():
            # A limit for files is how these tests make writes fail.
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            if self.files:
                resource.setrlimit(resource.RLIMIT_NOFILE, (self.files, self.files))
            if file_limit:
                resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, resource.RLIM_INFINITY))

        self.process = subprocess.Popen(
            [PROGRAM, "serve", "--dir", self.dir.name, *(self.args if "--listen" in self.args else ("--listen", f"127.0.0.1:{self.port}", *self.args))],
            stderr=subprocess.PIPE, text=True, env={**os.environ, **(self.env or {})},
            preexec_fn=limit,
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

    def memory(self):
        """Resident memory in kB."""
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(self.process.pid)], capture_output=True, text=True, check=True).stdout)

    def cpu(self):
        """Seconds of processor time so far, on Linux."""
        with open(f"/proc/{self.process.pid}/stat") as f:
            return sum(map(int, f.read().rsplit(")", 1)[1].split()[11:13])) / os.sysconf("SC_CLK_TCK")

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


def until(f, what, seconds=10):
    """Waits for `f` to answer something true, and returns it."""
    end = time.monotonic() + seconds
    while True:
        try:
            got = f()
        except (bs.Lost, bs.Refused, OSError):
            got = None
        if got:
            return got
        assert time.monotonic() < end, f"waited {seconds} s: {what}"
        time.sleep(0.01)


def follower_of(s, *args, **more):
    return Server("--follow", f"127.0.0.1:{s.port}", *args, **more)


def free_ports(n):
    """Ports below those that the system gives to outgoing connections, which could take one while
    its server is down."""
    ports = []
    while len(ports) < n:
        port = random.randrange(20_000, 32_000)
        try:
            socket.create_server(("127.0.0.1", port)).close()
        except OSError:
            continue
        if port not in ports:
            ports.append(port)
    return ports


class Cluster:
    """Servers that choose their primary themselves."""

    def __init__(self, n=3, *args, first=None, **more):
        """`first` gets the directory of the first member before that starts."""
        self.ports = free_ports(n)
        self.names = [f"n{i}" for i in range(n)]
        self.spec = ",".join(f"{a}=127.0.0.1:{p}" for a, p in zip(self.names, self.ports))
        self.args, self.more = args, more
        self.servers = [self.server(i, prepare=first if i == 0 else None) for i in range(n)]

    def server(self, i, **once):
        return Server("--listen", f"127.0.0.1:{self.ports[i]}", "--cluster", self.spec, "--node", self.names[i], *self.args, **self.more, **once)

    def primary(self, token=""):
        """The server that says it is the primary, or None."""
        for s in self.servers:
            if s.process.poll() is not None:
                continue
            try:
                with s.client(timeout=2, token=token) as c:
                    if not c.follower:
                        return s
            except (OSError, bs.Lost):
                pass
        return None

    def led(self, token="", seconds=15):
        return until(lambda: self.primary(token), "a primary", seconds)

    def client(self, **more):
        return bs.connect([f"127.0.0.1:{p}" for p in self.ports], **more)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for s in self.servers:
            s.__exit__()


def everything(c, stream="a", start=1):
    out = []
    while True:
        f = c.fetch(stream, start)
        out += f.messages
        start = f.next
        if start > f.last:
            return out
