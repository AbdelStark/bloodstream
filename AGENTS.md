# AGENTS.md

For coding agents, and for people in a hurry.

## What this is

Event streaming for agents in Blood: a server with one durable log per stream, a client, a command line tool and an MCP server. It is a pre-alpha MVP for one machine.

## Layout

| | |
|---|---|
| `core/` | record format, subjects, wire protocol, state of the work queues. `caps: []` |
| `server/` | the log on disk, the engine, the event loop |
| `client/` | the blocking client |
| `cli/` | commands, `bench`, `mcp` |
| `clients/python/` | the Python client. It shares no code with the server on purpose: it checks the protocol |
| `tests/end_to_end.py` | tests against a real server process |

## Commands

Blood 0.0.27, a C compiler (Clang 16 or later on Linux) and Python 3.10 or later:

```sh
blood pkg fetch                 # once
blood check
blood lint
blood test
blood build --release bloodstream.cli.main -o bloodstream
python3 tests/end_to_end.py ./bloodstream            # add names to run only these
tools/mutants.sh                                     # after a change to server/stream.blood
```

## Hard rules

1. No answer leaves before the commit it speaks of. After a failed commit the connection is closed, never answered.
2. Everything that must survive goes through the log. Recovery and the running server apply the same function to the same records.
3. Bytes from the network and from the disk are untrusted. A bad request is an error value, never a trap and never an endless loop.
4. A change of the record format or the protocol changes `docs/protocol.md` and the Python client in the same pull request.
5. A bug in durability gets a test that fails without the fix. Never skip a test to get a green run.
6. No unsafe code and no foreign bindings. `core/` keeps `caps: []`.
7. No speed is claimed without the command, the machine and the settings.

## Style

Short sentences, plain words, no dashes as punctuation. The name is always lowercase.
