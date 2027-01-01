# bloodstream

Event streaming for agents, written in [Blood](https://github.com/anomalyco/blood). One small server keeps messages in durable, ordered logs, hands out work, and lets a run be replayed or forked from any step.

**Status: MVP, pre-alpha.** One server, no replication, no clustering, no TLS. The protocol and the file format can still change. Do not keep the only copy of anything in it.

```sh
blood build --release bloodstream.cli.main -o bloodstream
./bloodstream serve &

./bloodstream create agents
./bloodstream pub agents run.1.step "look up the invoice"     # {"seq":1,"repeated":false}
./bloodstream pub agents run.1.step "send the wrong email"    # {"seq":2,"repeated":false}

# Go back to step 1 and try something else. Nothing is copied.
./bloodstream fork agents run.1.step run.2.step --at 1
./bloodstream pub agents run.2.step "ask a person first"
./bloodstream history agents run.2.step                       # messages 1 and 3
```

## Why another one

Kafka and NATS JetStream move events between services. Agents need a few more things, and today they are usually built out of a log, a queue and a database that can disagree with each other. Here they are one log:

- **A run is a subject, and its history is cheap.** Every record links to the one before it on the same subject. Reading a run back costs as much as the run is long, however much else is in the stream.
- **Fork from any step.** A fork is one small record that points into the history of another subject. Use it for retries, for searches over several plans, or to replay a failure.
- **Steps are atomic.** An agent finishes a task and publishes the result in one commit. Both happen or neither does, also when the power goes out between them.
- **A stalled worker cannot do harm.** Tasks are leased. Once the lease has gone to another worker, the old worker's commit is refused. Leases survive a restart of the server.
- **Retries are safe.** A message id makes a repeated publish a no-op, and `expect` refuses a write if somebody else wrote first.
- **Agents can use it directly.** `bloodstream mcp` offers all of this as 11 tools over the Model Context Protocol.

An answer means that the message is on the disk. Every publisher that arrives while the disk is busy shares the next flush, so safety costs little when it matters.

## Use it from an agent

```json
{ "mcpServers": { "bloodstream": { "command": "bloodstream", "args": ["mcp"] } } }
```

The tools are `streams`, `create_stream`, `create_queue`, `publish`, `read`, `history`, `fork`, `claim`, `complete`, `release` and `extend`. None of them deletes anything.

## Use it from Python

[clients/python/bloodstream.py](clients/python/bloodstream.py) is one file without dependencies.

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

From Blood, use the package in [client/](client/client.blood). Other languages need about 200 lines: see [docs/protocol.md](docs/protocol.md).

## Numbers

Messages of 256 bytes, one stream, server and client on the same virtual machine with 4 vCPUs (Intel Xeon), ext4, median of 3 runs on 2027-01-01. In this table every answer waits for the disk.

| | bloodstream | NATS JetStream 2.15.4 | Kafka 4.4.0 |
|---|---:|---:|---:|
| Publish, one message in each request | 2,160,000/s | 13,700/s | |
| Publish, the client makes batches | 2,780,000/s | | 810,000/s |
| One publish at a time, p50 | 100 µs | 173 µs | |

The disk of this machine answers a flush in less than 0.1 ms. Many disks need far longer, and then every system in the table is slower. The clients differ, NATS and Kafka flush less often by default, and both replicate, which bloodstream does not. [docs/benchmarks.md](docs/benchmarks.md) has the commands, the results without flushing, and what the comparison leaves out.

## How it is checked

- Unit and property tests for the format, the subjects and the state of the work queues.
- Crash tests on a simulated disk: the power is cut at chosen points and at random, writes are lost or torn, and the log must come back with everything that was acknowledged and no half batch.
- `tools/mutants.sh` breaks the server on purpose, for example by skipping the flush, and fails if the crash tests do not notice.
- End to end tests through the Python client, which shares no code with the server. One of them kills the server 12 times while 4 writers and 2 workers are busy, and checks that no acknowledged message is lost and no result appears twice.

That is testing, not proof. `kill -9` and a simulated disk are not a real power failure either.

## Limits

- One server and one thread. If the machine is gone, so is the data.
- The heads of all subjects and the recent message ids are kept in memory.
- The token is a single shared secret, sent in the clear. Listen on localhost or a private network.
- Linux on x86-64 is the only tested platform.
- At most 8 MiB in one message, 16 MiB in one request.

## Documents

[Design](docs/design.md) · [Protocol](docs/protocol.md) · [Benchmarks](docs/benchmarks.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

## License

[MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
