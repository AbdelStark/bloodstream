# Running bloodstream

## Install

Take an archive from the [releases](https://github.com/AbdelStark/bloodstream/releases). The Linux program is static and runs on every x86-64 distribution. Check where it comes from:

```sh
sha256sum --check --ignore-missing SHA256SUMS
gh attestation verify bloodstream-*.tar.gz --repo AbdelStark/bloodstream
```

There is code for the usual places, and the tests run all of it:

| | |
|---|---|
| [deploy/helm/bloodstream](../deploy/helm/bloodstream/README.md) | a cluster on Kubernetes, with network policy, disruption budget, alerts and dashboard |
| [deploy/terraform/aws](../deploy/terraform/aws/README.md) | a cluster on EC2, one member in each availability zone |
| [deploy/compose](../deploy/compose/compose.yaml) | a cluster with Prometheus and Grafana on one machine, to try it |

[deploy/bloodstream.service](../deploy/bloodstream.service) is a systemd unit with its installation steps in the first lines. The container image takes its data directory from a volume:

```sh
docker run -d -p 127.0.0.1:7433:7433 -v bloodstream:/data ghcr.io/abdelstark/bloodstream:0.2.0
```

To build it yourself you need Blood 0.0.27 and a C compiler: `blood pkg fetch && blood build --release bloodstream.cli.main -o bloodstream`.

## Tokens

Without tokens everybody who can connect can do everything. That is fine on `127.0.0.1` of a machine that is only yours, and nowhere else.

```sh
bloodstream token importer --role write --stream 'team-*'
```

This prints the token once, and an entry with its SHA-256 for the token file:

```json
[
  {"name": "importer", "sha256": "44a8…", "role": "write", "streams": ["team-*"]},
  {"name": "ops", "sha256": "0b1e…", "role": "admin", "streams": []}
]
```

Start the server with `--tokens tokens.json`. After a change send it a `SIGHUP`: new rights count at once, also for clients that are connected, and clients whose token is gone are disconnected. A file with a mistake is reported and changes nothing.

| Role | Allows |
|---|---|
| `read` | read messages and histories, see the state of streams |
| `write` | the same, and publish, fork, create and use work queues |
| `admin` | the same, and create, change and delete streams; without a list of streams also replicate and promote |
| `replica` | copy all streams, and read; for followers and backups |

Clients pass their token in the environment variable `BLOODSTREAM_TOKEN` or with `--token`, which other users of the machine can see.

## TLS

bloodstream speaks plain TCP. The TLS package that comes with Blood calls itself unaudited, so this is left to a program with a longer history. [deploy/haproxy.cfg](../deploy/haproxy.cfg) has both sides, and the tests run it. The Python and TypeScript clients speak TLS themselves. For followers and the command line tool use the second half of that file, or a private network such as WireGuard.

## Cluster

Three servers choose the primary among themselves. If it dies, another one takes over, in 1 to 2 seconds with the default settings, and nothing that was confirmed is lost. This is the recommended way to run bloodstream when it matters.

```sh
# The same list on every server, and its own name.
BLOODSTREAM_FOLLOW_TOKEN=bs_… \
bloodstream serve --dir /var/lib/bloodstream --listen 10.0.0.1:7433 --tokens tokens.json --metrics 127.0.0.1:7434 \
    --cluster a=10.0.0.1:7433,b=10.0.0.2:7433,c=10.0.0.3:7433 --node a
```

The token is for the other members and needs the role `replica`. A cluster begins once all members have been there together. Names of hosts are fine. They are looked up again after a failed connection.

A message is confirmed once a majority has it on the disk: 2 of 3, or 3 of 5. So three members go on without one of them, and five without two. Without a majority nothing is published, and followers go on answering readers. Put the members on machines that do not fail together.

Clients take all addresses and find the primary: `-s 10.0.0.1:7433,10.0.0.2:7433,10.0.0.3:7433`. When it changes they get the error `follower` or lose the connection, and connect again. They should publish with message ids, so that they can repeat a request whose answer they did not get.

`bloodstream info` shows the primary, the term and the members. `/readyz` of a member is 200 once it has caught up after its start.

| To do this | |
|---|---|
| **Restart or upgrade** | One server after the other, and the next one only when `/readyz` of the last one is 200. `SIGTERM` hands over first, so publishers wait for some milliseconds and not for an election. |
| **Replace a disk or a server** | Start it with an empty directory, the same name and the same address. It copies everything and then votes again. One at a time: wait for `/readyz`. |
| **Make a cluster from one server** | Stop it, start it as a member with its data, and the others with empty directories. If two members have data, they refuse to begin. |
| **Take the data out of a cluster** | If a majority is lost for good: stop what is left, take the member with the largest `last_seq`, delete `cluster.json` and the directory `streams/$cluster`, and start it without `--cluster`. What only the lost members had is gone. Found a new cluster from it. |
| **Wait longer before an election** | `--election-ms`, 1000 by default, the same on all. Raise it if elections happen while all servers run, for example over slow networks. |

The members of a cluster cannot be changed while it runs. To get from three to five, found a new cluster from a [backup](#restore).

A member whose disk fails ends its process and says why. Let systemd or Kubernetes start it again: it reads back what the disk really has. If a log is damaged, the member copies that stream from the primary.

## Replication without a cluster

Two servers are enough for this, and a person decides about the failover.

A follower copies every stream from a primary and answers readers. It takes no writes.

```sh
bloodstream serve --dir a --listen 10.0.0.1:7433 --tokens tokens.json --replicas 1
BLOODSTREAM_FOLLOW_TOKEN=bs_… \
bloodstream serve --dir b --listen 10.0.0.2:7433 --tokens tokens.json --replicas 1 --follow 10.0.0.1:7433
```

`--replicas n` decides what a confirmation means:

| | A message is confirmed when | If the primary is lost for good |
|---|---|---|
| `0` | it is on the disk of the primary | the newest messages can be lost, usually the last milliseconds |
| `1` | it is also on the disk of a follower | nothing that was confirmed is lost |
| `n` | it is also on the disks of `n` followers | the same, even if `n - 1` followers go with it |

The price of `--replicas` above 0 is that publishing stops while too few followers are connected. With one more follower than `n` you can restart any of them. Readers of the primary see a message only once it is confirmed. Readers of a follower see it as soon as that follower has it.

A follower with nothing in its directory copies everything first. If it was away for longer than the primary keeps its messages, it copies the stream again. If its files are damaged, it copies the stream again.

### Failover

**Without a cluster bloodstream does not decide by itself that a primary is dead.** One server that cannot reach another cannot tell whether it is down or only unreachable, and two primaries would be worse than none. A person, or an orchestrator that can make sure, does this:

1. Stop the old primary, or cut it off. Stop the other followers too if there are more than one. An old primary with `--replicas 1` or more that has no follower left confirms nothing any more. One that still has a follower goes on, and then there are two primaries.
2. Choose the follower that has the most: compare `last_seq` in `bloodstream info`. With `--replicas n` and more than `n` followers this matters.
3. `bloodstream promote -s 10.0.0.2:7433`. It takes writes at once, or, if it was started with `--replicas`, as soon as it has followers itself.
4. Point the other followers at the new primary and restart them. They go on where they were.
5. Start the old machine with an empty directory as a follower of the new one. Its old data may have an end that nobody else has, so bloodstream refuses to reuse it. Delete it when you are sure.

Before the next restart of the promoted server, remove `--follow` from its command line: it is the primary now, and refuses to start with that flag.

Clients take several addresses, and find the primary among them: `-s 10.0.0.1:7433,10.0.0.2:7433`. They should publish with message ids, so that they can repeat a request whose answer they did not get.

Every promotion begins a new lineage, a random number in `lineage.json`. A server only copies from the lineage that it knows or from one that continues it, and compares a checksum of the logs before each piece. If two logs differ, copying stops with an error in the log and in `/readyz`, and nothing is overwritten.

A stream that is deleted on the primary is deleted on the followers, but its files stay in `removed/` there for a day.

## Backup

```sh
bloodstream backup /backup/bloodstream -s 127.0.0.1:7433
```

This copies all streams of a running server and checks the copy. Run it again into the same directory, and it brings only what is new. A `replica` token is enough. For a cluster give all addresses, and it takes the primary.

One such copy follows the server in everything, mistakes included. To be able to go back further, keep several:

```sh
bloodstream backup /backup --keep 7 -s 10.0.0.1:7433,10.0.0.2:7433,10.0.0.3:7433
```

Each run makes a copy with the time as its name, like `/backup/20270102T021700Z`, checks it, and only then deletes the oldest. Files that did not change are shared between the copies, so each one costs what is new since the last. Keep them on another machine, or at least on another disk. `--every 24` goes on and makes one each day.

It is set up already, or a switch away, in [Kubernetes](../deploy/helm/bloodstream/README.md#backups), in [Docker Compose](../deploy/compose/compose.yaml) and on [AWS](../deploy/terraform/aws/README.md#snapshots).

### Restore

```sh
bloodstream restore /backup --dir /var/lib/bloodstream                      # the newest copy
bloodstream restore /backup/20270102T021700Z --dir /var/lib/bloodstream     # this one
```

It checks the copy and puts it into an empty directory. It never writes where data is. Start a server on it, or the first member of a new cluster, and the other members with empty directories: they copy everything. Messages keep their numbers and times, and queues go on where they were at the moment of the backup. So messages that were done after it are handed out again.

Try this before you need it. The tests of this repository do it for a single server, for Compose and for Kubernetes.

A snapshot of the whole file system, taken at one moment, works as well. `restore` takes the data directory of a member from a snapshot too.

## Watching

`--metrics 127.0.0.1:7434` answers plain HTTP without a token, so do not open it to strangers.

- `/healthz`: 200 while the server runs. Restart it if this fails.
- `/readyz`: 503 with a reason if a stream is shut, followers are missing for `--replicas`, or a follower has no connection. For a member of a cluster: if it knows no primary, has not caught up yet, or is a primary without a majority.
- `/metrics`: for Prometheus.

[alerts.yaml](../deploy/helm/bloodstream/files/alerts.yaml) has alerts for Prometheus, the [runbooks](runbooks.md) say what to do about each, and [dashboard.json](../deploy/helm/bloodstream/files/dashboard.json) is for Grafana. What they look at:

| Metric | |
|---|---|
| `bloodstream_stream_failed`, `bloodstream_streams_damaged` above 0 | a stream is out of service |
| `bloodstream_cluster_has_primary` is 0 | nobody can publish |
| `bloodstream_cluster_joined` is 0 for long | a member lost data and cannot catch up. One more failure stops the cluster |
| `bloodstream_cluster_term` growing again and again | the primary changes too often: look at the network and the disks |
| `bloodstream_follower_silent_seconds` above 10, or no such line | a follower is gone |
| `bloodstream_follower_behind_bytes` growing | a follower is too slow |
| `bloodstream_consumer_waiting` growing | workers are too slow, or there are none |
| `bloodstream_round_seconds`, the slowest buckets | the disk is slow |
| `bloodstream_requests_denied_total` growing | a wrong or old token; the log names it |
| `bloodstream_keys` against `bloodstream_max_keys` | new subjects and ids are refused at the limit |
| `bloodstream_stream_bytes` together against `bloodstream_max_bytes` | publishing stops at the limit |
| free space of the disk, from the system | see below |

Delivered messages of a work queue that failed `max_deliver` times are in `$dead.<queue>.<subject>`: `bloodstream sub STREAM -f '$dead.>'`.

## Limits

| | Default | |
|---|---:|---|
| `--max-connections` | 4096 | more are closed at once. On Linux it is at most half of the open files that the system allows, so raise `LimitNOFILE` with it |
| `--max-buffers` | 256 MiB | memory for requests and answers under way, of all clients together. From half of it on answers have at most 64 KiB, or one message. Above it the clients that hold the most are disconnected |
| `--max-keys` | none | subjects, remembered message ids and queues of all streams, which the memory has to hold. Above it new ones are refused. Set it if clients make up subjects, as with one for each run of an agent |
| `--idle-seconds` | never | connections without a request for that long are closed. Who waits for messages is not idle |
| `--max-streams` | 1024 | |
| `--max-bytes` | none | publishing is refused above this size of all logs, and reading goes on. Set it below the size of the disk |
| `retain_bytes`, `retain_ms` of a stream | none | the oldest messages are deleted, in steps of a segment |

`bloodstream change <stream> --retain-bytes … --retain-ms …` gives a stream new limits while it is in use, with 0 for none. What they ask to delete goes within seconds and cannot be brought back. Messages are deleted in whole files: with `retain_ms` a message can stay for up to twice that time, and with `retain_bytes` the files of the stream are at most a quarter of it, or 64 KiB.

Memory: about 115 bytes for each subject with a message in the log, about 105 bytes for each message id within the window of the stream (`dedupe_ms`), a few kilobytes for each connection, and `--max-buffers` at most for what is under way. The server does not always give memory back to the system, so leave twice `--max-buffers`. Measured with short names and a million of each.

A client that takes nothing of an answer for a minute, or does not finish a request, is disconnected.

## When something is wrong

**The disk is full, or a write fails.** The stream is closed, connections that wrote to it are closed without an answer, and the other streams go on. The server reads back what the disk really has and opens the stream again, and tries this every 5 seconds. So make room, and it goes on by itself. Nothing that was confirmed is missing. A member of a cluster ends its process instead, and another one leads while it is away. `--max-bytes` keeps it from coming to this.

**The log says `dropped … bytes after the last whole commit`.** The server was killed while it wrote. Those bytes were never confirmed. They are kept in a `.torn` file next to the segment, which you can delete.

**A stream is out of service because its files are damaged.** `bloodstream verify --dir …` names the file and the position, also while the server runs. On a follower, or if there is one, this heals itself: promote the follower, or delete the stream's directory on the follower. On a server without followers stop it and take the stream's directory from a backup. If there is none, you can keep what comes before the damage: stop the server, copy the stream's directory to a safe place, and delete the file `flushed` in it if the damage is in the newest segment. On the next start the server drops everything from the damage on, confirmed messages included, and puts the bytes into a `.torn` file.

**`is in use by another server`.** Only one process can have a data directory. Do not put it on a network file system: locks and flushes do not mean the same there.

## Upgrades

Until version 1.0 a release may need a change in clients or in the command line, and the [changelog](../CHANGELOG.md) says so. Data that a released version has written can be read by every later one, and a test holds on to a directory from the first release. Going back to an older version is not promised. Upgrade the followers first, then the primary.

In a cluster replace one member after the other, and wait until `/readyz` of each says 200 before the next. A member that gets a `SIGTERM` as the primary hands over first, so clients wait for a fraction of a second. The chart does it this way by itself, and a test in CI upgrades it while a client publishes. On AWS you [replace the machines](../deploy/terraform/aws/README.md) one by one.

`SIGTERM` commits, flushes and ends the server, usually within milliseconds.
