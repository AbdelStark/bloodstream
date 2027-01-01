# Design

## One log

A stream is one append-only log, cut into segment files. Everything that can be lost is in it: messages, forks, and every event of every work queue. There is no second store that could disagree, and one flush makes a whole step durable.

The address of a record is its byte position in the log, counted across all segments. It never changes. A record has the same bytes on the disk and on the wire, so an unfiltered read copies a piece of a file into a socket buffer, and the checksum that the server wrote is the one that the client checks.

## Subjects are linked lists

Each record holds the address of the previous record on its subject. In memory there is only the newest address of each subject. `history` walks the links back, so its cost is the number of messages returned. `fork` writes a record whose link points into the other subject.

The price is that a history read is random access. For long runs on a cold disk a filtered read from the start can be faster.

## The loop

One thread does all the work, in rounds:

1. Read what has arrived on every socket, and put what it writes into the buffers of the streams.
2. For each stream that has something new: one write, one flush.
3. Answer the requests that wait for messages. Leases that were handed out are events too, and are committed before the answer leaves.
4. Send.

Nothing is sent before step 4, so an answer can never be ahead of its commit. While a flush runs, requests pile up in the sockets and share the next one. That is why there is no batching delay to set.

If a commit fails, nobody can know what is on the disk. The connections that wrote to that stream in this round are closed without an answer, and the stream stays shut until the server starts again and reads what is really there.

## Work queues

A queue is a fold over its events: `Create`, `Deliver`, `Settle`, `Release`, `Extend`, `Delete`. The server applies the same function while it runs and while it recovers. A new segment begins with the state of every queue, so old segments can be deleted.

- Every pull gets a new lease number, and numbers are never used again. A settle or a publish with an older number for the same message is refused.
- Leases are timed by the server's clock. They survive a restart.
- A message that was handed out `max_deliver` times is copied to `$dead.<queue>.<subject>`. The copy and the end of the original are one batch.
- Delivery is at least once. The effect inside a stream is exactly once if the worker uses the step commit: publish with `done`.

## Recovery

A batch is marked record by record: all but the last one say that more follows. On start the server reads the active segment, checks every checksum, and keeps everything up to the last complete batch. Whatever follows is the end of a write that was never acknowledged. It is moved to a `.torn` file next to the log and not thrown away.

A finished segment was flushed before the next one appeared, so damage there is not a torn write. The server refuses to open the stream and says where the damage is.

Each finished segment has a small index file. It is a cache: if it is missing or wrong, the segment is read instead.

## What `--sync` means

| | The answer comes after | A crash of the server loses | A power cut loses |
|---|---|---|---|
| `always` (default) | write and flush | nothing that was acknowledged | nothing that was acknowledged |
| `interval` | write | nothing that was acknowledged | up to about 100 ms |
| `never` | write | nothing that was acknowledged | what the system had not written yet |

Flush means `fdatasync` on Linux. It is as good as the disk's promise.

## Left out

Replication and clustering, TLS, accounts and permissions per stream, partitions, compaction by key, queries over payloads, a browser interface. Replication is the one that matters most. The log is made for it: a follower would copy bytes from an address on.
