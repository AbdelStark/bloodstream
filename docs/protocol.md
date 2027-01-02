# Protocol, version 1

TCP, port 7433. All integers are little-endian. `short` is one length byte and that many bytes of UTF-8.

## Frames

| Field | Type | |
|---|---|---|
| `len` | u32 | bytes after this field, at most 16,777,216 in a request |
| `corr` | u32 | chosen by the client and repeated in the answer |
| `op` | u8 | |
| body | | |

An answer has `op | 128`, or `op` 255 for a refusal: `code u16`, then a text. Requests can be sent without waiting. Answers to `FETCH`, `PULL`, `TOPICS` and `FOLLOW` can come later than answers to requests that were sent after them, all others come in order.

A refused request had no effect. If the connection ends before the answer, the outcome is unknown: send the request again with the same message ids.

| Code | | |
|---:|---|---|
| 1 | bad request | |
| 2 | unauthorized | |
| 3 | not found | the text says what: `stream`, `consumer`, `subject`, `message` |
| 4 | already exists | |
| 5 | conflict | the text is the sequence number that was found |
| 6 | lease lost | the text is the sequence number of the message |
| 7 | too large | |
| 8 | storage failure | the stream is closed, and the server tries to open it again every 5 seconds |
| 9 | follower | this server copies another one and takes no writes. In a cluster, connect to the others: one of them is the primary, or will be soon |
| 10 | forbidden | the token does not allow this |
| 11 | full | a limit of the server is reached |

## Names

Stream and consumer names have 1 to 64 lowercase letters, digits, `_` and `-`, and do not begin with `-`. Subjects are tokens joined by dots, at most 255 bytes, for example `run.42.step`. Subjects that begin with `$` belong to the server. In a filter `*` stands for one token, and `>` at the end for one or more. A filter that begins with a wildcard does not match `$` subjects.

## Requests

| `op` | Name | Body | Answer |
|---:|---|---|---|
| 1 | `HELLO` | version u16 = 1, token short | version u16, role u8: 1 primary, 2 follower; text |
| 2 | `STREAM_CREATE` | stream short, retain_bytes u64, retain_ms u64, segment_bytes u64, dedupe_ms u64 | |
| 3 | `STREAM_DELETE` | stream short | |
| 4 | `INFO` | stream short, empty for all | JSON |
| 5 | `PUBLISH` | see below | first u64, last u64, repeated u32; if repeated > 0, one sequence number u64 for each message |
| 6 | `FETCH` | stream short, start, max_bytes u32, wait_ms u32, filter short | next u64, last u64, first u64, records |
| 7 | `HISTORY` | stream short, before u64, limit u32, max_bytes u32, subject short | before u64, truncated u8, records |
| 8 | `FORK` | stream short, at u64, from short, to short | sequence number of the fork point u64 |
| 9 | `CONSUMER_CREATE` | stream short, name short, filter short, lease_ms u64, max_deliver u64, max_inflight u64, start | first sequence number u64 |
| 10 | `CONSUMER_DELETE` | stream short, name short | |
| 11 | `PULL` | stream short, name short, max u32, max_bytes u32, wait_ms u32 | lease u64, deadline_ms u64, n u32, n times attempts u32, n records |
| 12 | `SETTLE` | stream short, name short, verb u8, ms u64, leases | one byte for each lease: 0 it was held, 1 another worker has it, 2 it is not out |
| 13 | `TOPICS` | see Replication | |
| 14 | `FOLLOW` | see Replication | |
| 15 | `PROMOTE` | | |
| 16 | `VOTE` | see Clusters | |
| 17 | `BEAT` | see Clusters | |
| 18 | `COPY` | see Clusters | |
| 19 | `STREAM_CHANGE` | as `STREAM_CREATE` | |

`start` is a kind u8 and a value u64: 0 for a sequence number, 1 for a time in microseconds since 1970, 2 for after the newest message. `leases` is n u32 and n times a sequence number u64 and a lease u64. The verbs are 1 done, 2 hand out again after `ms`, 3 extend to `ms` from now.

`lease_ms` is 1 to 31536000000, a year, and `ms` at most that. `retain_ms` is at most 3153600000000 and `dedupe_ms` at most 86400000. In `STREAM_CHANGE` the value 2^64 - 1 leaves a limit as it is. Servers before 0.2 refuse this request as a bad one.

`HELLO` is needed only if the server has tokens. Until a good one has come, a request can have 1024 bytes at most, and the server hangs up after 10 seconds.

### PUBLISH

`stream short, flags u8`, then

- with flag 1 or 2: `expect u64`. Flag 1: the last sequence number of the stream. Flag 2: that of the subject of the first message, 0 for a new subject.
- with flag 4: `consumer short, leases`. They are done in the same commit. If one of them is not held, the whole request is refused.
- `count u32`, and for each message `subject length u16, id length u16, payload length u32, subject, id, payload`.

All messages are stored or none. A message whose id the stream remembers is not stored again. If that is true for all of them, the request succeeds without looking at `expect` or at the leases: it is the repetition of a request that worked.

### FETCH

Go on with `next`. An answer can be empty before `wait_ms` is over only if `wait_ms` was 0. With a filter, an answer without messages can still move `next` forward. The end is reached when `next > last`.

For the filter `>` the records are a raw piece of the log. Skip every record whose kind is not 1, and every subject that begins with `$`. Records of other kinds are not news: if nothing else has arrived, they can be left out, and `next` moves past them. Use `HISTORY` to see where a subject was forked.

### HISTORY

Messages come oldest first. `before` is 0 for the newest page. Pass the returned `before` to get the page before it, until it is 0. It is a position and not a sequence number. `truncated` is 1 if older messages existed and were removed by the limits of the stream.

## Replication

A follower is a client that asks for bytes of the log. It needs a token with the role `replica`, or `admin` for all streams.

`TOPICS`: lineage short, version u64, wait_ms u32. The answer comes when the version of the list differs from the given one, or when the time is over: lineage short, version u64, n u32, and for each stream name short, uid short, retain_bytes u64, retain_ms u64, segment_bytes u64, dedupe_ms u64. An empty lineage is that of a follower that has nothing yet. Any other one must be the lineage of the primary or one that it continues, or the answer is 5 conflict. A stream that is deleted and created again has another uid.

`FOLLOW`: stream short, uid short, follower short, addr u64, check u32, max_bytes u32, wait_ms u32. `addr` says two things: the follower has everything before this address on its disk, and it wants what comes after. `check` is the CRC-32 of the last 256 bytes before `addr`, or of fewer if the segment begins later. 0 if `addr` is 0. If it does not fit to the log of the primary, the answer is 5 conflict. The answer is base u64, addr u64, end u64, bytes:

- `base` is the address of the segment that the bytes are from, and the name of its file.
- `addr` is the address of the first byte. If the primary has deleted what was asked for, this is the beginning of its oldest segment, and the follower has to begin again there.
- `end` is the end of the primary's log.
- The bytes are whole batches from one segment. If `addr` equals `base` they begin with the header of the segment. There are none if `wait_ms` was over first.

`PROMOTE` makes a follower the primary. Members of a cluster refuse it.

## Clusters

Members of a [cluster](design.md#clusters) use these requests among themselves. Clients do not need them. They need a token with the role `replica`, or `admin` for all streams. `id` is that of the cluster, 32 hexadecimal digits, or empty for a member of none. `who` is the name of the sender. Connections go both ways: each member asks the others over its own.

`VOTE`: id short, kind u8, term u64, who short. Kind 0 asks whether the vote would be given, 1 asks for it, and 2 asks to found a cluster with this id. The answer is term u64, granted u8, stage u8, has streams u8, n u32, and for each stream name short, uid short, retain_bytes u64, retain_ms u64, segment_bytes u64, dedupe_ms u64, last term u64, end u64. The list is there only with a vote. The stage is 0 for a member of no cluster, 1 and 2 during the founding, 3 after it.

`BEAT`: id short, term u64, who short, flags u8, life short. The winner of an election sends it ten times within the time of an election. Flag 1: the term has begun. Flag 2: the receiver has caught up and may vote, if its life has the given number. Flag 4: the receiver is to stand now. Flag 8: the founding is over. The answer is term u64, accepted u8, may vote u8.

`COPY`: term u64, who short, life short, may vote u8, uid short, addr u64, last term u64, check u32, commit u64, max_bytes u32, wait_ms u32. This is `FOLLOW` with a term: `last term` is that of the log before `addr`, and `commit` is what the follower knows to be confirmed. The answer begins with a u8:

- 0: base u64, addr u64, end u64, confirmed u64, bytes, as for `FOLLOW`.
- 1: the logs differ. term u64, end u64: the newest term that both can have, and where it ends here.
- 2: the logs have nothing in common.

Instead of `FOLLOW` a member uses `COPY`, and it ends its `TOPICS` with one more byte, 1. That shows it the stream `$cluster`.

## Records

| At | Size | |
|---:|---:|---|
| 0 | 4 | length of the whole record |
| 4 | 4 | CRC-32 (IEEE) of the bytes from 8 to the end |
| 8 | 8 | sequence number, 1 for the first message |
| 16 | 8 | time in microseconds since 1970, set by the server |
| 24 | 8 | address plus one of the previous record of the subject, 0 for none |
| 32 | 1 | kind: 1 message, 2 control, 3 fork. Others skip control records: leases, consumers, and the terms of a cluster |
| 33 | 1 | bit 0: the next record belongs to the same batch |
| 34 | 2 | subject length |
| 36 | 2 | id length |
| 38 | 2 | 0 |
| 40 | | subject, id, payload |
