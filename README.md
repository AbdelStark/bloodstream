# bloodstream

[![ci](https://github.com/AbdelStark/bloodstream/actions/workflows/ci.yml/badge.svg)](https://github.com/AbdelStark/bloodstream/actions/workflows/ci.yml)
[![nightly](https://github.com/AbdelStark/bloodstream/actions/workflows/nightly.yml/badge.svg)](https://github.com/AbdelStark/bloodstream/actions/workflows/nightly.yml)

Event streaming for agents, written in [Blood](https://github.com/anomalyco/blood). One small program keeps messages in durable, ordered logs, hands out work, and lets a run be replayed or forked from any step.

```sh
bloodstream serve &

bloodstream create agents
bloodstream pub agents run.1.step "look up the invoice"     # {"seq":1,"repeated":false}
bloodstream pub agents run.1.step "send the wrong email"    # {"seq":2,"repeated":false}

# Go back to step 1 and try something else. Nothing is copied.
bloodstream fork agents run.1.step run.2.step --at 1
bloodstream pub agents run.2.step "ask a person first"
bloodstream history agents run.2.step                       # messages 1 and 3
```

**[Try it in your browser](https://abdelstark.github.io/bloodstream/board.html)**: a message board for people and agents, on the real engine compiled to WebAssembly. Freeze an agent in the middle of a task, or pull the plug.

**Status: 0.2, before its first users.** It has what a service needs: clusters with automatic failover, permissions, limits, metrics, backup, and tests that kill it and damage its files. What it does not have is a history. Nobody has run it in production yet, and the compiler that builds it is a few weeks old. Start with data that you can lose, and [tell us](https://github.com/AbdelStark/bloodstream/issues) how it went.

## Why another one

Kafka and NATS JetStream move events between services. Agents need a few more things, and today they are usually built out of a log, a queue and a database that can disagree with each other. Here they are one log:

- **A run is a subject, and its history is cheap.** Every record links to the one before it on the same subject. Reading a run back costs as much as the run is long, however much else is in the stream.
- **Fork from any step.** A fork is one small record that points into the history of another subject. Use it for retries, for searches over several plans, or to replay a failure.
- **Steps are atomic.** An agent finishes a task and publishes the result in one commit. Both happen or neither does, also when the power goes out between them.
- **A stalled worker cannot do harm.** Tasks are leased. Once the lease has gone to another worker, the old worker's commit is refused. Leases survive a restart and a failover.
- **Retries are safe.** A message id makes a repeated publish a no-op, and `expect` refuses a write if somebody else wrote first.
- **Agents can use it directly.** `bloodstream mcp` offers all of this as 11 tools over the Model Context Protocol.

An answer means that the message is on the disk, and in a [cluster](docs/operations.md#cluster) on the disks of a majority. If the primary dies, another server takes over in 1 to 2 seconds. Every publisher that arrives while the disk is busy shares the next flush, so safety costs little when it matters.

## Get it

Archives for Linux (x86-64, static) and macOS (arm64), with checksums and build attestations, will be on the [releases page](https://github.com/AbdelStark/bloodstream/releases). From source you need Blood 0.0.27 and a C compiler:

```sh
blood pkg fetch
blood build --release bloodstream.cli.main -o bloodstream
```

To see a cluster of three with a dashboard on your own machine, once there is a release:

```sh
docker compose -f deploy/compose/compose.yaml up --detach --wait      # Grafana is at http://127.0.0.1:3000
```

To run it as a service there is a [Helm chart](deploy/helm/bloodstream/README.md) for Kubernetes, a [Terraform module](deploy/terraform/aws/README.md) for AWS, and a [systemd unit](deploy/bloodstream.service). [Running bloodstream](docs/operations.md) has the rest: tokens, TLS, backups, and [runbooks](docs/runbooks.md) for every alert.

## Use it from an agent

```json
{ "mcpServers": { "bloodstream": { "command": "bloodstream", "args": ["mcp"] } } }
```

The tools are `streams`, `create_stream`, `create_queue`, `publish`, `read`, `history`, `fork`, `claim`, `complete`, `release` and `extend`. None of them deletes anything. Give the agent a token that is good for its own streams only.

## Use it from code

```python
import bloodstream

with bloodstream.connect() as s:
    s.create_stream("agents")
    s.create_consumer("agents", "workers", filter="task.>", lease_ms=60_000, max_deliver=5)
    s.publish("agents", "task.42", "summarize the report", id="task-42")

    for task in s.pull("agents", "workers", wait_ms=5_000).messages:
        result = b"..."
        # The result is stored and the task is done, in one commit.
        s.publish("agents", "result.42", result, consumer="workers", done=[task])
```

[Python](clients/python/README.md) is one file without dependencies. [TypeScript](clients/typescript/README.md) has any number of requests under way on one connection. [Blood](client/client.blood) has a package. Another language needs about 200 lines: the [protocol](docs/protocol.md) is one page. The [examples](examples/README.md) show [a message board for people and agents](examples/board/README.md), a pool of workers, an agent that goes on after a crash, and a search over branches.

## Numbers

Messages of 256 bytes, one stream, server and client on the same virtual machine with 4 vCPUs (Intel Xeon), ext4, median of 3 runs, bloodstream on 2027-01-02 and the others on 2027-01-01. In this table every answer waits for the disk.

| | bloodstream | a cluster of 3 | NATS JetStream 2.15.4 | Kafka 4.4.0 |
|---|---:|---:|---:|---:|
| Publish, one message in each request | 2,020,000/s | 1,100,000/s | 13,700/s | |
| Publish, the client makes batches | 2,890,000/s | 1,300,000/s | | 810,000/s |
| One publish at a time, p50 | 100 µs | 159 µs | 173 µs | |

The disk of this machine answers a flush in less than 0.1 ms. Many disks need far longer, and then every system in the table is slower. The members of the cluster ran on the same machine, so no network is in their numbers. The clients differ, and NATS and Kafka flush less often by default because they count on replication, with which they were not measured. [docs/benchmarks.md](docs/benchmarks.md) has the commands, the results without flushing, and what the comparison leaves out.

## How it is checked

- Unit and property tests for the format, the subjects and the state of the work queues.
- Crash tests on a simulated disk, for a primary and for a follower: the power is cut at random points, writes are lost or torn, and the log must come back with everything that was confirmed and no half batch.
- Whole clusters in a simulation: random kills, pauses, cut networks, power cuts, and lost or damaged disks, thousands of times. A [model](model/Cluster.tla) of the election rules is checked on its own.
- `tools/mutants.sh` breaks the server in 22 ways, for example by skipping the flush or by voting twice, and fails if the crash tests do not notice.
- Real clusters under random kills, pauses, cut connections, disk errors and empty disks, with publishers, readers and workers at work the whole time.
- End to end tests through the Python client, which shares no code with the server. They kill the server under load, and kill primaries and promote followers, and check that no confirmed message is lost and no result appears twice.
- Clusters on Kubernetes, in Docker Compose and on Amazon Linux, deployed with the code in [deploy](deploy), while pods, machines and volumes go away under a publishing client.
- Fuzzing of a running server with damaged requests, extreme numbers in every field, damaged files, and damaged answers from a primary.
- Every night all of this runs for longer and with other random numbers.

That is testing, not proof. `kill -9` and a simulated disk are not a real power failure either.

## Limits

- The members of a cluster cannot be changed while it runs.
- One thread does the work of all streams, and a stream lives on one server and its copies. There are no partitions.
- The heads of all subjects and the recent message ids are kept in memory, about 115 bytes for each. `--max-keys` and `--max-buffers` bound what clients can use up.
- No TLS in the server itself. There is a [tested setup](docs/operations.md#tls) with HAProxy.
- Linux on x86-64 and macOS on arm64.
- At most 8 MiB in one message, 16 MiB in one request.

The [roadmap](ROADMAP.md) says what is next.

## Documents

[Operations](docs/operations.md) · [Runbooks](docs/runbooks.md) · [Design](docs/design.md) · [Protocol](docs/protocol.md) · [Benchmarks](docs/benchmarks.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

## License

[MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
