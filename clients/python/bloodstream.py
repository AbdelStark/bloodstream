"""A client for bloodstream in one file, without dependencies. Python 3.10 or later.

    import bloodstream
    with bloodstream.connect() as s:
        s.create_stream("agents")
        s.publish("agents", "run.1.step", b"think")
        for m in s.fetch("agents", 1).messages:
            print(m.seq, m.subject, m.payload)

One `Client` is one connection and belongs to one thread. Every method waits for its answer.
docs/protocol.md in the repository describes the protocol.
"""

from __future__ import annotations

import json
import socket
import ssl
import struct
import zlib
from dataclasses import dataclass, field
from typing import Iterable, Iterator, NamedTuple

__all__ = ["connect", "Client", "Message", "Draft", "Fetched", "History", "Work", "Refused", "Lost", "NEW"]

PROTOCOL_VERSION = 1
MAX_PAYLOAD = 8 * 1024 * 1024
#: Start after the newest message.
NEW = "new"

_HEADER = struct.Struct("<IIQQQBBHHH")
_CODES = {
    1: "bad request", 2: "unauthorized", 3: "not found", 4: "already exists", 5: "conflict",
    6: "lease lost", 7: "too large", 8: "storage failure", 9: "follower", 10: "forbidden", 11: "full",
}


class Refused(Exception):
    """The server said no, and nothing changed. `code` is a name such as "conflict"."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class Lost(ConnectionError):
    """The connection broke. Whether the last request took effect is unknown: send it again with the same ids."""


class Lease(NamedTuple):
    seq: int
    lease: int


@dataclass(frozen=True, slots=True)
class Message:
    seq: int
    #: Microseconds since 1970, set by the server.
    time: int
    subject: str
    id: str
    payload: bytes
    #: For work: the proof that this message is ours, and how often it was handed out.
    lease: Lease | None = None
    attempt: int = 0

    def json(self):
        return json.loads(self.payload)


@dataclass(frozen=True, slots=True)
class Draft:
    subject: str
    payload: bytes = b""
    id: str = ""


@dataclass(frozen=True, slots=True)
class Fetched:
    messages: list[Message]
    #: Where to go on, and the newest and the oldest number in the stream.
    next: int
    last: int
    first: int


@dataclass(frozen=True, slots=True)
class History:
    messages: list[Message]
    #: For the page before this one; 0 at the beginning.
    before: int
    #: Older messages existed and were dropped by the limits of the stream.
    truncated: bool


@dataclass(frozen=True, slots=True)
class Work:
    messages: list[Message] = field(default_factory=list)
    #: When the lease ends, in milliseconds since 1970 on the clock of the server.
    deadline_ms: int = 0


def connect(
    host: str | Iterable[str] = "127.0.0.1", port: int = 7433, token: str = "", timeout: float = 10.0,
    tls: ssl.SSLContext | bool = False,
) -> Client:
    """Connects and says hello.

    `host` can also be a list of `host` or `host:port`. Then this connects to the primary among them,
    or to a follower, which only answers readers, if none of them is the primary. After `Lost`, or
    `Refused` with the code "follower", connect again.

    `timeout` is how long to wait for an answer beyond what a request asks for. `tls` is for a proxy
    in front of the server: `True` for the certificates that the system trusts, or a context.
    """
    if isinstance(host, str):
        return Client(host, port, token, timeout, tls)
    spare, why = None, Lost("no address")
    for where in host:
        name, colon, digits = where.rpartition(":")
        try:
            c = Client(name if colon else where, int(digits) if colon else port, token, timeout, tls)
        except OSError as e:
            why = e
            continue
        if not c.follower:
            if spare:
                spare.close()
            return c
        if spare:
            c.close()
        else:
            spare = c
    if spare:
        return spare
    raise why if isinstance(why, Lost) else Lost(str(why)) from why


def _short(s: str) -> bytes:
    b = s.encode()
    if len(b) > 255:
        raise Refused("too large", "name")
    return bytes([len(b)]) + b


def _start(start: int | str) -> bytes:
    return struct.pack("<BQ", 2, 0) if start == NEW else struct.pack("<BQ", 0, start)


def _leases(leases: Iterable[Lease | Message]) -> bytes:
    pairs = [m.lease if isinstance(m, Message) else m for m in leases]
    return struct.pack("<I", len(pairs)) + b"".join(struct.pack("<QQ", *p) for p in pairs)


def _records(b: memoryview) -> Iterator[Message]:
    at = 0
    while at < len(b):
        size, crc, seq, time, _prev, kind, _flags, slen, ilen, _ = _HEADER.unpack_from(b, at)
        if size < 40 or at + size > len(b) or zlib.crc32(b[at + 8 : at + size]) != crc:
            raise Lost(f"damaged record after message {seq}")
        if kind == 1:
            s = at + 40
            i = s + slen
            p = i + ilen
            yield Message(seq, time, str(b[s:i], "utf-8"), str(b[i:p], "utf-8"), bytes(b[p : at + size]))
        at += size


class Client:
    def __init__(self, host: str, port: int, token: str = "", timeout: float = 10.0, tls: ssl.SSLContext | bool = False):
        self._timeout = timeout
        self._corr = 0
        self._sock = socket.create_connection((host, port), timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            if tls:
                context = ssl.create_default_context() if tls is True else tls
                self._sock = context.wrap_socket(self._sock, server_hostname=host)
        except BaseException:
            self._sock.close()
            raise
        self._in = self._sock.makefile("rb")
        try:
            hello = self._ask(1, struct.pack("<H", PROTOCOL_VERSION) + _short(token))
        except BaseException:
            self.close()
            raise
        #: Whether the server copies another one and takes no writes.
        self.follower = len(hello) > 2 and hello[2] == 2

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._in.close()
        self._sock.close()

    def _ask(self, op: int, body: bytes, wait_ms: int = 0) -> memoryview:
        self._corr = (self._corr + 1) & 0xFFFFFFFF
        try:
            self._sock.settimeout(self._timeout + wait_ms / 1000)
            self._sock.sendall(struct.pack("<IIB", len(body) + 5, self._corr, op) + body)
            head = self._in.read(9)
            if len(head) < 9:
                raise Lost("the server closed the connection")
            size, corr, answer = struct.unpack("<IIB", head)
            reply = self._in.read(size - 5)
            if len(reply) < size - 5:
                raise Lost("the server closed the connection")
        except OSError as e:
            # After a timeout the next bytes would belong to this request, so the connection is of no use.
            self.close()
            raise e if isinstance(e, Lost) else Lost(str(e)) from e
        if corr != self._corr:
            self.close()
            raise Lost("answer to another request")
        if answer == 255:
            code = int.from_bytes(reply[:2], "little")
            raise Refused(_CODES.get(code, "unknown error"), reply[2:].decode("utf-8", "replace"))
        return memoryview(reply)

    def create_stream(self, name: str, *, retain_bytes=0, retain_ms=0, segment_bytes=0, dedupe_ms=120_000):
        """0 means no limit, or the default size of a segment."""
        self._ask(2, _short(name) + struct.pack("<QQQQ", retain_bytes, retain_ms, segment_bytes, dedupe_ms))

    def change_stream(self, name: str, *, retain_bytes=None, retain_ms=None, segment_bytes=None, dedupe_ms=None):
        """Changes the limits that are given. What they ask to delete goes within seconds."""
        limits = [(1 << 64) - 1 if v is None else v for v in (retain_bytes, retain_ms, segment_bytes, dedupe_ms)]
        self._ask(19, _short(name) + struct.pack("<QQQQ", *limits))

    def delete_stream(self, name: str):
        self._ask(3, _short(name))

    def promote(self):
        """Makes the follower that this is connected to the primary. The old primary must be stopped first."""
        self._ask(15, b"")
        self.follower = False

    def info(self, stream: str = "") -> dict:
        return json.loads(bytes(self._ask(4, _short(stream))))

    def publish(self, stream: str, subject: str, payload: bytes | str = b"", *, id: str = "", **terms) -> int:
        """Publishes one message and returns its number once it is in the log. See `publish_batch` for the terms."""
        if isinstance(payload, str):
            payload = payload.encode()
        return self.publish_batch(stream, [Draft(subject, payload, id)], **terms)[0]

    def publish_batch(
        self, stream: str, drafts: Iterable[Draft], *, expect_stream: int | None = None,
        expect_subject: int | None = None, consumer: str = "", done: Iterable[Lease | Message] = (),
    ) -> list[int]:
        """Publishes all of the messages or none, and returns their numbers.

        `expect_subject` is the number that the newest message of the first subject must have, 0 for a
        new subject; `expect_stream` is the same for the stream. `done` ends the leases that `consumer`
        gave out, in the same commit.
        """
        if expect_stream is not None and expect_subject is not None:
            raise ValueError("one expectation at a time")
        flags, head = 0, b""
        if expect_stream is not None:
            flags, head = 1, struct.pack("<Q", expect_stream)
        if expect_subject is not None:
            flags, head = 2, struct.pack("<Q", expect_subject)
        if consumer:
            flags |= 4
            head += _short(consumer) + _leases(done)
        elif done:
            raise ValueError("done needs the name of the consumer")
        parts = []
        for d in drafts:
            subject, id = d.subject.encode(), d.id.encode()
            if len(subject) > 255 or len(id) > 255 or len(d.payload) > MAX_PAYLOAD:
                raise Refused("too large", "message")
            parts.append(struct.pack("<HHI", len(subject), len(id), len(d.payload)) + subject + id + d.payload)
        body = _short(stream) + bytes([flags]) + head + struct.pack("<I", len(parts)) + b"".join(parts)
        b = self._ask(5, body)
        first, _last, repeated = struct.unpack_from("<QQI", b)
        if repeated:
            return list(struct.unpack_from(f"<{len(parts)}Q", b, 20))
        return list(range(first, first + len(parts)))

    def fetch(self, stream: str, start: int | str = 1, *, filter: str = ">", max_bytes=1 << 20, wait_ms=0) -> Fetched:
        """Reads from message `start` on, and waits up to `wait_ms` if there is none yet."""
        body = _short(stream) + _start(start) + struct.pack("<II", max_bytes, wait_ms) + _short(filter)
        b = self._ask(6, body, wait_ms)
        next, last, first = struct.unpack_from("<QQQ", b)
        # Without a filter the server sends a piece of its log as it is, dead letters included.
        found = [m for m in _records(b[24:]) if filter.startswith("$") or not m.subject.startswith("$")]
        return Fetched(found, next, last, first)

    def follow(self, stream: str, start: int | str = 1, *, filter: str = ">") -> Iterator[Message]:
        """All messages from `start` on, waiting for new ones without end."""
        while True:
            f = self.fetch(stream, start, filter=filter, wait_ms=30_000)
            yield from f.messages
            start = f.next

    def history(self, stream: str, subject: str, *, limit=100, before=0, max_bytes=1 << 20) -> History:
        """The last messages of `subject`, oldest first, through all the forks that it came from."""
        b = self._ask(7, _short(stream) + struct.pack("<QII", before, limit, max_bytes) + _short(subject))
        older, truncated = struct.unpack_from("<QB", b)
        return History(list(_records(b[9:])), older, bool(truncated))

    def fork(self, stream: str, source: str, target: str, at: int = 0) -> int:
        """Starts `target` from message `at` of `source`, 0 for its newest one. Copies nothing."""
        b = self._ask(8, _short(stream) + struct.pack("<Q", at) + _short(source) + _short(target))
        return int.from_bytes(b, "little")

    def create_consumer(
        self, stream: str, name: str, *, filter: str = ">", lease_ms=30_000, max_deliver=0, max_inflight=1024,
        start: int | str = 1,
    ):
        """Creates a work queue. After `max_deliver` attempts a message goes to `$dead.<name>.<subject>`."""
        limits = struct.pack("<QQQ", lease_ms, max_deliver, max_inflight)
        self._ask(9, _short(stream) + _short(name) + _short(filter) + limits + _start(start))

    def delete_consumer(self, stream: str, name: str):
        self._ask(10, _short(stream) + _short(name))

    def pull(self, stream: str, consumer: str, *, max=1, wait_ms=0, max_bytes=1 << 20) -> Work:
        """Takes up to `max` messages, and waits up to `wait_ms` for the first."""
        body = _short(stream) + _short(consumer) + struct.pack("<III", max, max_bytes, wait_ms)
        b = self._ask(11, body, wait_ms)
        lease, deadline, n = struct.unpack_from("<QQI", b)
        attempts = struct.unpack_from(f"<{n}I", b, 20)
        found = [
            Message(m.seq, m.time, m.subject, m.id, m.payload, Lease(m.seq, lease), a)
            for m, a in zip(_records(b[20 + 4 * n :]), attempts, strict=True)
        ]
        return Work(found, deadline)

    def _settle(self, stream, consumer, verb, ms, leases) -> list[str]:
        b = self._ask(12, _short(stream) + _short(consumer) + struct.pack("<BQ", verb, ms) + _leases(leases))
        return [("held", "lost", "gone")[x] for x in b]

    def done(self, stream: str, consumer: str, *leases: Lease | Message) -> list[str]:
        """Ends leases. Each answer is "held" (it was ours), "lost" (another worker has it) or "gone" (done already)."""
        return self._settle(stream, consumer, 1, 0, leases)

    def retry(self, stream: str, consumer: str, *leases: Lease | Message, delay_ms: int = 0) -> list[str]:
        """Gives work back, to be handed out again after `delay_ms`."""
        return self._settle(stream, consumer, 2, delay_ms, leases)

    def extend(self, stream: str, consumer: str, *leases: Lease | Message, lease_ms: int) -> list[str]:
        """Keeps leases for `lease_ms` from now."""
        return self._settle(stream, consumer, 3, lease_ms, leases)
