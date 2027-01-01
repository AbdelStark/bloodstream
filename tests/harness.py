"""A real server as a child process, for the tests."""

import os
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "clients", "python"))
import bloodstream as bs  # noqa: E402

PROGRAM = sys.argv[1]


class Server:
    def __init__(self, *args, env=None, file_limit=None):
        self.dir = tempfile.TemporaryDirectory(prefix="bloodstream-")
        self.args, self.env = args, env
        self.port = 0
        self.start(file_limit)

    def start(self, file_limit=None):
        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))

        self.process = subprocess.Popen(
            [PROGRAM, "serve", "--dir", self.dir.name, *(self.args if "--listen" in self.args else ("--listen", f"127.0.0.1:{self.port}", *self.args))],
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

    def memory(self):
        """Resident memory in kB."""
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(self.process.pid)], capture_output=True, text=True, check=True).stdout)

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


def everything(c, stream="a", start=1):
    out = []
    while True:
        f = c.fetch(stream, start)
        out += f.messages
        start = f.next
        if start > f.last:
            return out
