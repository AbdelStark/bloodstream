// Prints everything that happens in a stream, also across a restart of the server.
//     npm --prefix clients/typescript ci && npm --prefix clients/typescript run build
//     node --experimental-strip-types examples/dashboard.ts office
import { Lost, connect } from "../clients/typescript/dist/index.js";

const stream = process.argv[2] ?? "office";
let next = 1;
for (;;) {
  try {
    const s = await connect({ servers: (process.env.BLOODSTREAM_SERVERS ?? "127.0.0.1:7433").split(",") });
    for await (const m of s.follow(stream, next)) {
      console.log(new Date(m.time / 1000).toISOString(), m.seq, m.subject, m.text().slice(0, 100));
      next = m.seq + 1;
    }
  } catch (e) {
    if (!(e instanceof Lost)) throw e;
    await new Promise((r) => setTimeout(r, 500));
  }
}
