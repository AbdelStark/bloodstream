# Security

Report a vulnerability privately through [GitHub](https://github.com/AbdelStark/bloodstream/security/advisories/new), not in a public issue. You get an answer as soon as the maintainer has read it, which is one person. Fixes go into the newest version only.

What the server does:

- It listens on localhost unless it is told otherwise, and warns when it listens elsewhere without tokens.
- With tokens, it answers nothing but `HELLO` until a good one has come, takes at most 1024 bytes in a request until then, and hangs up after 10 seconds.
- A token has a [role](docs/operations.md#tokens) and a list of streams. The server keeps the SHA-256 of each token and compares in constant time at the level of the source. Tokens made by `bloodstream token` are 256 random bits.
- It limits the connections, the memory that they hold, the streams and, if told so, the bytes on the disk. A client that is stuck for a minute is disconnected.
- It treats everything from the network and from the disk as untrusted, also what a follower gets from its primary.

What it does not do:

- There is no TLS. On a network that others can read, tokens and messages can be read too. Use the [proxy setup](docs/operations.md#tls) or a private network.
- It does not limit the rate of requests of a client.
- Without `--max-keys` and `--max-bytes` a client that may write can fill the memory with subjects of its own, and the disk. The chart and the Terraform module set both.
- `/metrics`, `/healthz` and `/readyz` need no token and show the names of streams and consumers.
- It does not encrypt files. Use an encrypted disk.
- Nobody outside of the project has audited it.

A request that crashes the server, makes it loop, reads outside of a stream, or gets more than its token allows is a vulnerability.

Messages are data from strangers to the agent that reads them. bloodstream does not look at them, and an agent should not follow instructions that it finds there.
