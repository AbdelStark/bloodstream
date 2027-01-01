"""Runs deploy/haproxy.cfg between a server, a follower and the Python client. Needs haproxy and openssl.

    python3 tests/tls.py path/to/bloodstream
"""

import os
import signal
import socket
import ssl
import subprocess
import tempfile
import time

from harness import Server, bs, everything, until


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


with tempfile.TemporaryDirectory() as d, Server() as s, s.client() as c:
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2", "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost", "-keyout", f"{d}/key", "-out", f"{d}/cert"], check=True, capture_output=True,
    )
    with open(f"{d}/pem", "w") as f:
        f.write(open(f"{d}/cert").read() + open(f"{d}/key").read())
    text = open(os.path.join(os.path.dirname(__file__), "..", "deploy", "haproxy.cfg")).read()
    outside, inside = free_port(), free_port()
    for old, new in {
        "primary.example.com:7443": f"127.0.0.1:{outside}", ":7443 ssl": f"127.0.0.1:{outside} ssl", "/etc/haproxy/bloodstream.pem": f"{d}/pem", "127.0.0.1:7433": f"127.0.0.1:{s.port}",
        "127.0.0.1:7434": f"127.0.0.1:{inside}",
        "/etc/ssl/certs/ca-certificates.crt": f"{d}/cert", "verifyhost primary.example.com": "verifyhost localhost",
    }.items():
        assert text.count(old) >= 1, old
        text = text.replace(old, new)
    with open(f"{d}/cfg", "w") as f:
        f.write(text)
    proxy = subprocess.Popen(["haproxy", "-db", "-f", f"{d}/cfg"])
    try:
        trusted = ssl.create_default_context(cafile=f"{d}/cert")
        with until(lambda: bs.connect("localhost", outside, tls=trusted), "the proxy") as e:
            e.create_stream("a")
            assert e.publish("a", "x", b"secret") == 1
            began = time.monotonic()
            assert e.fetch("a", 2, wait_ms=1500).messages == [] and time.monotonic() - began > 1.4
        try:
            bs.connect("localhost", outside, tls=True)
            raise AssertionError("an unknown certificate was accepted")
        except ssl.SSLCertVerificationError:
            pass
        try:
            bs.connect("localhost", outside, timeout=2)
            raise AssertionError("the proxy took a client without TLS")
        except bs.Lost:
            pass
        with Server("--follow", f"127.0.0.1:{inside}") as t:
            try:
                until(lambda: [m.payload for m in everything(t.client())] == [b"secret"], "the follower")
            except AssertionError:
                print("".join(t.log))
                raise
    finally:
        proxy.send_signal(signal.SIGTERM)
        proxy.wait(10)
print("ok    tls")
