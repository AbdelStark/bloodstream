# Changelog

## Unreleased: 0.1.0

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
