# Roadmap

What is planned, in this order, and what each step waits for. Nothing here has a date.

1. **Use by other people.** Version 0.1 was tested hard by its tests and by nobody else. Reports of real use decide what comes next.
2. **Real failures.** Runs on machines that lose power, on slow and on failing disks, and over networks that drop and delay. Today these are simulated.
3. **Automatic failover.** Elections among three or more servers. It needs a written design and a model that is checked before the code. Until then a person or an orchestrator [promotes](docs/operations.md#failover).
4. **TLS in the server**, once there is an audited implementation in Blood. Until then [HAProxy](deploy/haproxy.cfg).
5. **A stable protocol and version 1.0.** After that, changes only add.

Smaller things, in no order: an arm64 program for Linux, old segments in an object store, compression of finished segments, per-stream limits for tokens.

Not planned: partitions with consumer groups as in Kafka, processing of streams, a schema registry, queries over payloads.
