# bloodstream for TypeScript

A client for [bloodstream](https://github.com/AbdelStark/bloodstream), event streaming for agents. No dependencies, Node.js 22.2 or later. It is not on npm yet. Build it from the repository:

```sh
npm ci && npm run build && npm pack
```

```ts
import { connect } from "@abdelstark/bloodstream";

const s = await connect();
await s.createStream("agents");
await s.createConsumer("agents", "workers", { filter: "task.*", leaseMs: 60_000, maxDeliver: 5 });
await s.publish("agents", "task.1", "summarize the report", { id: "task-1" });

const { messages } = await s.pull("agents", "workers", { waitMs: 5_000 });
for (const task of messages) {
  // The result is stored and the task is done, in one commit.
  await s.publish("agents", "result.1", "…", { consumer: "workers", done: [task] });
}
s.close();
```

- One client is one connection, and any number of requests can be under way on it. Publishes that are not awaited one by one share their trips to the disk.
- `connect({ servers: ["10.0.0.1:7433", "10.0.0.2:7433"] })` finds the primary among several servers. `tls: true` is for a proxy in front of the server.
- `Refused` means that nothing happened, and `code` says why. `Lost` means that the outcome of the requests under way is unknown: connect again and repeat them with the same message `id`.

Tests: `BLOODSTREAM=path/to/bloodstream npm test`.
