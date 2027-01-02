# Changelog

## 0.2.0, not released

- Clusters: three to nine servers with `--cluster` and `--node` choose their primary themselves, and replace it when it dies. A message is confirmed once a majority has it. `SIGTERM` hands over first. A member with an empty or a damaged disk copies everything and only then votes again.
- `/readyz`, `/metrics` and `info` speak about the cluster.
- `backup` with several addresses finds the primary.
- Deployment as code: a Helm chart, a Terraform module for AWS, and a cluster for Docker Compose. Alerts for Prometheus, runbooks for them, and a Grafana dashboard. The chart is published with each release, and the container image has a build attestation.
- Metrics `max_bytes` and `max_connections`, and more steps in `round_seconds`. The log names the token when a request is refused for lack of permission.
- Streams that are written in the same round are flushed at the same time, on a primary and on the other members. With many busy streams that is a multiple of the speed.
- The primary of a cluster sends a commit to the others while its own disk is still flushing it. On disks with a slow flush that halves the time until a message is confirmed.
- `backup --keep 7` makes dated copies that share the files that did not change, and `--every 24` goes on doing so. `restore` puts a copy into an empty directory, also for a new cluster with another number of members. The chart has a CronJob for backups and can begin a cluster from one, Compose has both as services, and the Terraform module makes snapshots of the volumes.
- After a failed write, for example on a full disk, a server opens the stream again by itself once writing works. Before, it needed a restart.
- Fixed: after a failed flush and a restart, the end of the log could be taken for stored although only the memory of the system had it. A loss of power could then take it away again. It was never confirmed, but what came after it was. Now it is written and flushed once more.
- `--max-buffers` limits the memory for requests and answers under way, 256 MiB by default. Before, a few dozen clients that asked for much and read nothing could use up the memory of the machine. Clients that are stuck for a minute are disconnected, and with `--idle-seconds` idle ones too. The metrics `connections_dropped_total`, `buffered_bytes` and `max_buffers` and an alert show it.
- `--max-keys` limits the subjects, message ids and queues that the memory has to hold, with metrics `keys` and `max_keys` and an alert. The chart sets it to four million, and the Terraform module to what half of the memory holds.
- Connections use at most half of the files that the system allows, so that the logs keep theirs. Without a free file the server no longer runs in circles.
- `bloodstream change` and `change_stream` in the clients: new limits for a stream that exists.
- Limits are kept more exactly. The files of a stream with `retain_bytes` have at most a quarter of that size, and a file ends when it is older than `retain_ms`. Before, a stream with a small limit or little traffic kept up to 256 MiB more than asked.
- Protocol: the request `STREAM_CHANGE` for everybody. The requests `VOTE`, `BEAT` and `COPY`, and an optional last byte in `TOPICS`, for servers. Older clients work as they are. Data of 0.1 opens as it is. Data of a cluster cannot be opened by 0.1.
- A website with the documents, built and published by CI.
- An example: a message board where people and agents work on the same threads. It runs in a browser, on the engine compiled to WebAssembly, or against a server.

## 0.1.1, 2027-01-02

- Fixed: a server that found damage in the middle of the newest segment took it for a write that was cut off by a crash. It dropped everything after that place from the log, with a warning, confirmed messages included. Now it writes down how far each log was flushed, in a file `flushed` next to the log. If the log ends before that at the next start, the stream is out of service, `verify` reports the place, and nothing is changed. A follower copies the stream again.

## 0.1.0, 2027-01-02

The first version.

- Server with one durable log for each stream, segments, retention and crash recovery.
- Atomic batches, message ids, expectations on the stream or the subject.
- History and fork of a subject.
- Work queues with leases, retries, dead letters, and a commit that ends tasks and publishes results together.
- Replication to followers, confirmations that wait for them with `--replicas`, and promotion of a follower. Servers refuse to mix logs that differ.
- Tokens with roles and lists of streams, read again on `SIGHUP`.
- Limits for connections, streams and bytes. Metrics for Prometheus, `/healthz` and `/readyz`.
- `verify` checks a data directory, and `backup` copies a running server.
- One damaged stream is out of service, and the others go on.
- Clients for Blood, Python and TypeScript, a command line tool with a benchmark, and an MCP server.
