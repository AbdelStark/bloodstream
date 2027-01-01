# Security

This is pre-alpha software. Report a vulnerability privately through [GitHub](https://github.com/AbdelStark/bloodstream/security/advisories/new), not in a public issue.

What the server does:

- It listens on localhost unless it is told otherwise.
- With a token, it answers nothing but `HELLO` until the token was sent. Pass the token in `BLOODSTREAM_TOKEN`, because other users of the machine can see arguments.

What it does not do:

- There is no TLS. On a network that others can read, put it behind a tunnel.
- There are no accounts. Who has the token can read and delete every stream.
- There is no limit on the number of connections, streams, subjects or consumers. A client with the token can use up the memory and the disk.

A request that crashes the server, makes it loop, reads outside of a stream, or gets an answer without the token is a vulnerability.

Messages are data from strangers to the agent that reads them. bloodstream does not look at them, and an agent should not follow instructions that it finds there.
