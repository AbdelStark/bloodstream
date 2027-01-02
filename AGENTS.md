# AGENTS.md

For coding agents, and for people in a hurry.

## What this is

Event streaming for agents in Blood: a server with one durable log per stream, a client, a command line tool and an MCP server. It is version 0.2, with clusters that elect their primary, and has no users in production yet.

## Layout

| | |
|---|---|
| `core/` | record format, subjects, wire protocol, state of the work queues. `caps: []` |
| `server/` | the log on disk (`stream`, `segment`), copies of it (`copy`), replication (`follow`), elections (`cluster`), requests (`engine`), sockets (`serve`) |
| `client/` | the blocking client |
| `cli/` | commands, `bench`, `mcp` |
| `clients/python/` | the Python client. It shares no code with the server on purpose: it checks the protocol |
| `clients/typescript/` | the TypeScript client, with tests of its own |
| `model/` | the TLA+ model of the cluster |
| `web/` | the engine of the server as a WebAssembly module, on a simulated disk |
| `examples/board/` | the message board: the same code in the browser and against a server |
| `site/` | the website, published by `.github/workflows/site.yml`. [site/README.md](site/README.md) has the commands |
| `tests/` | `end_to_end.py`, `cluster.py`, `chaos.py`, `fuzz.py`, `soak.py` and `tls.py` against real server processes |
| `deploy/` | Helm chart with alerts and dashboard, Terraform for AWS, Docker Compose, systemd, container, HAProxy |

## Commands

Blood 0.0.27, a C compiler (Clang 16 or later on Linux) and Python 3.10 or later:

```sh
blood pkg fetch                 # once
blood check
blood lint
blood test
blood build --release bloodstream.cli.main -o bloodstream
python3 tests/end_to_end.py ./bloodstream            # add names to run only these
python3 tests/cluster.py ./bloodstream               # failover, rolling restarts, new disks
python3 tests/chaos.py ./bloodstream 60               # after a change to the cluster
python3 tests/fuzz.py ./bloodstream 20                # after a change to parsing
blood test server --engine native --seeds 300         # crash tests with more cases, after a change to the log
tests/kubernetes.sh IMAGE                            # after a change to the chart; also compose.sh and aws.sh
tools/mutants.sh                                     # after a change to server/stream.blood, copy.blood or cluster.blood
python3 tools/compare.py OLD NEW                     # two programs in turns, fails if one number got a fifth slower
tools/model.sh                                       # after a change to the rules of the cluster, needs Java
```

## Hard rules

1. No answer leaves before the commit it speaks of. After a failed commit the connection is closed, never answered.
2. Everything that must survive goes through the log. Recovery and the running server apply the same function to the same records.
3. Bytes from the network and from the disk are untrusted. A bad request is an error value, never a trap and never an endless loop.
4. A change of the record format or the protocol changes `docs/protocol.md` and the Python and TypeScript clients in the same pull request.
5. A bug in durability gets a test that fails without the fix. Never skip a test to get a green run.
6. No unsafe code and no foreign bindings. `core/` keeps `caps: []`.
7. No speed is claimed without the command, the machine and the settings.

## Style

Short sentences, plain words, no dashes as punctuation. The name is always lowercase.
