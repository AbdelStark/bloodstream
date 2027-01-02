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
2. For each stream that has something new: one write and one flush. The flushes of all streams run at the same time.
3. Answer the requests that wait for messages. Leases that were handed out are events too, and are committed before the answer leaves.
4. Send.

Nothing is sent to a client before step 4, so an answer can never be ahead of its commit. While a flush runs, requests pile up in the sockets and share the next one. That is why there is no batching delay to set.

If a commit fails, nobody can know what is on the disk. The connections that wrote to that stream in this round are closed without an answer, and the stream is closed. Then the server does what it does after a restart: it cuts off what was never committed, reads the log back, and opens the stream again. A member of a cluster ends its process instead, because a member that does not know what it has must not vote.

After a failed flush Linux can forget that the bytes in its memory are not on the disk. They can be read, and the next flush reports success without writing them. So whatever lies after the last flush that worked is written once more before it counts.

## Work queues

A queue is a fold over its events: `Create`, `Deliver`, `Settle`, `Release`, `Extend`, `Delete`. The server applies the same function while it runs and while it recovers. A new segment begins with the state of every queue, so old segments can be deleted.

- Every pull gets a new lease number, and numbers are never used again. A settle or a publish with an older number for the same message is refused.
- Leases are timed by the server's clock. They survive a restart.
- A message that was handed out `max_deliver` times is copied to `$dead.<queue>.<subject>`. The copy and the end of the original are one batch.
- Delivery is at least once. The effect inside a stream is exactly once if the worker uses the step commit: publish with `done`.

## Recovery

A batch is marked record by record: all but the last one say that more follows. On start the server reads the active segment, checks every checksum, and keeps everything up to the last complete batch. Whatever follows is the end of a write that was never acknowledged. It is moved to a `.torn` file next to the log and not thrown away.

Damage can look the same as a write that was cut off. So the server notes in a small file, `flushed`, how far the log was flushed, after every flush. The note itself is flushed about once a second. After a loss of power it may be an older one, and that is still true. If the log ends before the address in the note, the server refuses to open the stream. What remains open is damage to the commits of the last second or so before a loss of power, longer if many streams are written at once.

A finished segment was flushed before the next one appeared, so damage there is not a torn write. The server refuses to open the stream and says where the damage is.

Each finished segment has a small index file. It is a cache: if it is missing or wrong, the segment is read instead.

If a finished segment is damaged, this one stream is out of service and the others are not. Its name stays taken, so that nobody puts a new stream in its place by accident.

## Replication

A follower asks for the bytes of a log from an address on, checks them, writes them, flushes them and applies them with the same function that the primary uses after a restart. Then it asks for more. Its question is its acknowledgement, so there is no second message that could say something else.

A commit on a server with `--replicas n` goes through two gates. The first is the disk of the primary. The second opens when the `n`-th largest address among the followers that were heard in the last 10 seconds has passed the end of the commit. Until then readers do not see it, and the answers that speak of it stay in the send buffer, with everything behind them. Requests from other clients go on.

After a restart such a primary does not know what its followers have. It shows nothing until they have said so.

Without a cluster, the primary sends only what it has flushed. Otherwise a power cut could leave a follower with more than its primary.

**Who is the primary** is decided outside, unless the servers form a cluster (see below). They guard against mistakes instead: every promotion starts a lineage, a random number, and remembers the ones before it. A follower copies only within its lineage or from one that continues it, and every question carries a checksum of the last bytes before the address. Records have a time and a checksum, so logs that took different ways do not agree there. A primary is never turned into a follower with its old data, because its log can have an end that was never confirmed.

## Clusters

Three to nine servers can choose the primary themselves. The protocol is a relative of Raft. There is one primary and one term for all streams, but every stream keeps its own log, and the logs are copied as they are for a follower. So nothing is written twice, and the lessons of the single log hold.

**Terms.** A server that has not heard the primary for a while asks the others whether they would vote for it. Only if a majority would, it begins a new term and asks for real votes. A member votes once in a term, and its vote is on the disk before it is sent. This extra question keeps a member with a bad connection from disturbing the others.

**The winner fetches before it leads.** Since every stream has its own log, no member needs to have the best copy of all of them. A vote therefore comes with a list: for every stream, the last term and the length of the log. The winner takes the best copy of each stream from its voters, which means the later last term and then the longer log. Anything that was confirmed is on a majority, every majority shares a member with the voters, and so the best copy has it. Then the winner writes a record with its term into every log and begins.

**What is confirmed.** A commit counts once a majority has it on the disk, and only if the record of the current term is before it. Without the second rule a message from an old term could be confirmed and then lost in a later election.

**The disks work at the same time.** The primary of a cluster writes a commit, sends it to the others, and only then waits for its own flush. So a confirmation takes about one flush and not two, one after the other. It is still given only after the primary and enough others have flushed. If the primary loses power in between, others can have more of the log than it has itself. Then it is an ordinary member with a shorter log, and the rules of elections deal with that. Without a cluster there are no terms, so there the old rule stays: a primary sends only what it has flushed.

**Logs that went apart.** A member that was the primary can have an end that nobody else has. It asks the new primary to go on from its address, with the last term and a checksum of its log. If they do not fit, the answer names the place where the two logs part, and the member cuts there. What it cuts was never confirmed.

**The roster.** Which streams exist is itself a log, `$cluster`, with the name, the identity and the limits of each stream. A later entry for the same stream changes its limits. A stream counts from the moment its entry is confirmed, and no message in it is confirmed before that. A deleted stream keeps its files until the deletion is confirmed. A primary that inherits a deletion which is not confirmed yet does not touch that stream, because the deletion can still be undone.

**Lost disks.** The proof above needs members that do not forget. A member with an empty or a damaged disk does forget, its own votes too. So it does not vote and its copies do not count until two things are true: it has everything that the primary had when the member came back, and a majority without it has confirmed after that moment that the primary is still the primary. A cluster of three survives one lost disk at a time.

**Founding.** A new cluster has no majority to ask. It begins only when all members answer and none of them has been in a cluster. If one of them has streams, it founds the cluster with them. If two have, a person has to decide.

**Stepping down.** A primary that no majority has answered for a while stops taking requests. One that was paused, as a virtual machine can be, notices this before it does anything else. On `SIGTERM` a primary asks the member with the most to stand at once.

**Readers.** A reader at the primary sees what is confirmed. A reader at a follower sees what that follower knows to be confirmed, which is a moment behind. So a reader never sees a message that is taken back.

[model/Cluster.tla](../model/Cluster.tla) describes these rules for one stream, with crashes and lost disks, and the model checker TLC goes through every state of small clusters. It found that copies of a member with a new disk must not count, which the first design had missed. The model is smaller than the code: it has no roster, no time and no network that reorders. The simulation in `server/cluster_tests.blood` covers those.

## What `--sync` means

| | The answer comes after | A crash of the server loses | A power cut loses |
|---|---|---|---|
| `always` (default) | write and flush | nothing that was acknowledged | nothing that was acknowledged |
| `interval` | write | nothing that was acknowledged | up to about 100 ms |
| `never` | write | nothing that was acknowledged | what the system had not written yet |

Flush means `fdatasync` on Linux. It is as good as the disk's promise.

## Left out

TLS in the server, a change of the members of a cluster while it runs, partitions, compaction by key, queries over payloads, a browser interface.
