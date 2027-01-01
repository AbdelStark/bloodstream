# Benchmarks

Measured on 2027-01-01 on one cloud virtual machine: 4 vCPUs (Intel Xeon), 15 GB of memory, Linux, ext4 on a virtual disk. Server and client share the machine. Payloads have 256 bytes, there is one stream and no replication. Each number is the median of 3 runs. A flush takes less than 0.1 ms on this disk, which is fast. On a disk that needs 1 ms or more, all numbers with flushing get worse.

## bloodstream 0.1.0

| | `--sync always` | `--sync never` |
|---|---:|---:|
| One publish at a time, p50 | 100 µs | 27 µs |
| One publish at a time, p99 | 193 µs | 49 µs |
| Publish, 8 connections, 400 requests in flight each, 1 message per request | 2,160,000/s | 3,200,000/s |
| Publish, 8 connections, 4 requests in flight each, 100 messages per request | 2,780,000/s | 4,050,000/s |
| Read from the start, 1 connection | 5,900,000/s | 6,100,000/s |
| Pull 100 and settle 100, one worker, one request at a time | 490,000/s | 1,090,000/s |

```sh
bloodstream serve --sync always &
bloodstream bench -n 1000000
bloodstream bench -n 1000000 --mode pub -b 1 -p 400
```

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

- Replication. Kafka and NATS are made to keep data on several machines, and their defaults flush rarely because of that. bloodstream cannot do it.
- Many partitions, many consumers, large payloads, long runs, or data larger than memory.
- Equal clients. Each system was driven by its own client in its own language, and the client uses part of the same 4 vCPUs. None of the systems was tuned by an expert.
- A network.
