# Benchmarks

Measured on one cloud virtual machine: 4 vCPUs (Intel Xeon), 15 GB of memory, Linux, ext4 on a virtual disk. bloodstream on 2027-01-02, NATS and Kafka on 2027-01-01. Server and client share the machine. Payloads have 256 bytes, there is one stream and no replication unless it is said. Each number is the median of 3 runs. A flush takes less than 0.1 ms on this disk, which is fast. On a disk that needs 1 ms or more, all numbers with flushing get worse.

## bloodstream 0.2.0

| | `--sync always` | `--sync never` |
|---|---:|---:|
| One publish at a time, p50 | 100 µs | 30 µs |
| One publish at a time, p99 | 178 µs | 49 µs |
| Publish, 8 connections, 400 requests in flight each, 1 message per request | 2,020,000/s | 2,920,000/s |
| Publish, 8 connections, 4 requests in flight each, 100 messages per request | 2,890,000/s | 4,050,000/s |
| Read from the start, 1 connection | 5,690,000/s | 5,670,000/s |
| Pull 100 and settle 100, one worker, one request at a time | 506,000/s | 985,000/s |

```sh
bloodstream serve --sync always &
bloodstream bench -n 1000000
bloodstream bench -n 1000000 --mode pub -b 1 -p 400
```

With `--sync always`, other ways to run it:

| | This build, as above | The static program of the releases | `--replicas 1`, one follower | A cluster of 3 |
|---|---:|---:|---:|---:|
| One publish at a time, p50 | 100 µs | 78 µs | 214 µs | 159 µs |
| One publish at a time, p99 | 178 µs | 178 µs | 420 µs | 289 µs |
| Publish, 1 message per request | 2,020,000/s | 1,860,000/s | 1,210,000/s | 1,100,000/s |
| Publish, 100 messages per request | 2,890,000/s | 2,590,000/s | 1,420,000/s | 1,300,000/s |
| Pull 100 and settle 100 | 506,000/s | 485,000/s | 180,000/s | 192,000/s |

The static program uses the memory allocator of musl and instructions that every x86-64 processor has. Followers and members ran on the same machine and the same disk as the primary and the client, so the last columns say what the work costs and nothing about a network. Over a network add one round trip to each publish.

### Many streams

Each stream is a file of its own with a flush of its own, and the flushes of one round run at the same time. 64 connections, each with one message under way: `bloodstream bench --mode pub -b 1 -p 1 -c 64 -n 40000 --streams 8`.

| Streams | One server | A cluster of 3 |
|---:|---:|---:|
| 1 | 81,700/s | 65,900/s |
| 8 | 66,800/s | 42,400/s |
| 64 | 26,500/s | 16,400/s |

So where agents publish one message at a time, one stream with many subjects is faster than many streams.

### A slow flush

With a wrapper that adds 1 ms to every flush, one publish at a time in a cluster of 3 takes 1.25 to 1.30 ms at the median. The primary sends to the others while it flushes, so a confirmation costs one flush and not two.

### Compare two builds

`python3 tools/compare.py OLD NEW` measures two programs in turns on the same machine. Every pull request runs it against `main`, and fails if something got slower by more than a fifth.

## NATS JetStream 2.15.4

File storage, one replica. The Go client in [bench/nats](../bench/nats/main.go) publishes asynchronously from 8 connections with 400 messages in flight on each, which matches the second command above.

| | `sync_interval: always` | `sync_interval: 2m` (default) |
|---|---:|---:|
| One publish at a time, p50 | 173 µs | 88 µs |
| Publish | 13,700/s | 384,000/s |
| Read from the start | 897,000/s | 813,000/s |

The first column used 40,000 messages and the second 1,000,000.

## Kafka 4.4.0

One broker, one partition, default heap of 2 GB, `acks=all`, and the producer that comes with it: `kafka-producer-perf-test.sh --num-records 4000000 --record-size 256 --throughput -1` with `batch.size=262144 linger.ms=2`.

| | `flush.messages=1` | default |
|---|---:|---:|
| Publish, one producer | 810,000/s | 905,000/s |

Kafka got faster from run to run while the broker warmed up: 705,000, 810,000 and 873,000 with flushing.

## What this does not show

- Replication between machines. Kafka and NATS are made for it, and their defaults flush rarely because of that. Neither was measured with replication here.
- Many partitions, many consumers, large payloads, long runs, or data larger than memory.
- Equal clients. Each system was driven by its own client in its own language, and the client uses part of the same 4 vCPUs. None of the systems was tuned by an expert.
- A network.
