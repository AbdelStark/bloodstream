# Changelog

## Unreleased

The first version.

- Server with one durable log for each stream, segments, retention and crash recovery.
- Atomic batches, message ids, expectations on the stream or the subject.
- History and fork of a subject.
- Work queues with leases, retries, dead letters, and a commit that ends tasks and publishes results together.
- Clients for Blood and Python, a command line tool with a benchmark, and an MCP server.
