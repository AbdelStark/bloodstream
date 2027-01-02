// Runs against a real server: BLOODSTREAM=path/to/bloodstream npm test
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { after, test } from "node:test";
import { Lost, Refused, connect } from "../dist/index.js";

const program = resolve(process.env.BLOODSTREAM ?? "../../bloodstream");
const stops = [];
after(async () => { for (const stop of stops) await stop(); });

async function server(...args) {
  const dir = mkdtempSync(join(tmpdir(), "bloodstream-"));
  const child = spawn(program, ["serve", "--dir", dir, "--listen", "127.0.0.1:0", ...args], { stdio: ["ignore", "ignore", "pipe"] });
  const ended = new Promise((r) => child.once("exit", r));
  stops.push(async () => { child.kill(); await ended; rmSync(dir, { recursive: true }); });
  for await (const line of createInterface({ input: child.stderr })) {
    const port = / on 127\.0\.0\.1:(\d+),/.exec(line)?.[1];
    if (port) return `127.0.0.1:${port}`;
  }
  throw new Error("the server did not start");
}

const refused = (code) => (e) => e instanceof Refused && e.code === code;

test("publish, read, history and fork", async (t) => {
  const c = await connect({ servers: await server() });
  t.after(() => c.close());
  await c.createStream("a");
  await assert.rejects(c.createStream("a"), refused("already exists"));
  assert.equal(await c.publish("a", "run.1", "one", { expectSubject: 0 }), 1);
  assert.deepEqual(await c.publishBatch("a", [{ subject: "run.1", payload: Buffer.alloc(300_000, 7), id: "x" }, { subject: "run.2", payload: '{"a":1}' }]), [2, 3]);
  assert.deepEqual(await c.publishBatch("a", [{ subject: "run.1", id: "x" }, { subject: "run.1", payload: "é" }]), [2, 4]);
  await assert.rejects(c.publish("a", "run.1", "", { expectSubject: 1 }), refused("conflict"));
  const f = await c.fetch("a");
  assert.deepEqual(f.messages.map((m) => [m.seq, m.subject, m.id, m.payload.length]), [[1, "run.1", "", 3], [2, "run.1", "x", 300_000], [3, "run.2", "", 7], [4, "run.1", "", 2]]);
  assert.deepEqual([f.next, f.last, f.first], [5, 4, 1]);
  assert.deepEqual(f.messages[2].json(), { a: 1 });
  assert.ok(Math.abs(f.messages[0].time / 1000 - Date.now()) < 60_000);
  assert.equal(await c.fork("a", "run.1", "run.3", 2), 2);
  await c.publish("a", "run.3", "other");
  const h = await c.history("a", "run.3", { limit: 2 });
  assert.deepEqual(h.messages.map((m) => m.seq), [2, 5]);
  assert.deepEqual((await c.history("a", "run.3", { before: h.before })).messages.map((m) => m.seq), [1]);
  assert.equal((await c.info("a")).streams[0].last_seq, 5);
  await c.changeStream("a", { retainMs: 86_400_000 });
  const { retain_ms, retain_bytes } = (await c.info("a")).streams[0];
  assert.deepEqual([retain_ms, retain_bytes], [86_400_000, 0]);
  await c.deleteStream("a");
});

test("many requests at once, and answers out of order", async (t) => {
  const c = await connect({ servers: await server() });
  t.after(() => c.close());
  await c.createStream("a");
  const waiting = c.fetch("a", 1, { waitMs: 5000, filter: "late" });
  const seqs = await Promise.all(Array.from({ length: 2000 }, (_, i) => c.publish("a", "x", String(i))));
  assert.deepEqual(seqs, Array.from({ length: 2000 }, (_, i) => i + 1));
  await c.publish("a", "late", "now");
  assert.equal((await waiting).messages[0].seq, 2001);
  const got = [];
  for await (const m of c.follow("a", 1995)) { got.push(m.seq); if (m.seq === 2001) break; }
  assert.deepEqual(got, [1995, 1996, 1997, 1998, 1999, 2000, 2001]);
});

test("work queues", async (t) => {
  const c = await connect({ servers: await server() });
  t.after(() => c.close());
  await c.createStream("a");
  await c.createConsumer("a", "w", { filter: "job.*", leaseMs: 60_000 });
  await c.publishBatch("a", [{ subject: "job.1" }, { subject: "other" }, { subject: "job.2" }]);
  const { messages, deadlineMs } = await c.pull("a", "w", { max: 5 });
  assert.deepEqual(messages.map((m) => [m.seq, m.attempt]), [[1, 1], [3, 1]]);
  assert.ok(deadlineMs > Date.now() + 30_000);
  await c.publish("a", "result", "", { consumer: "w", done: [messages[0]] });
  await assert.rejects(c.publish("a", "result", "", { consumer: "w", done: [messages[0]] }), refused("lease lost"));
  assert.deepEqual(await c.extend("a", "w", [messages[1]], 90_000), ["held"]);
  assert.deepEqual(await c.retry("a", "w", messages), ["gone", "held"]);
  const again = await c.pull("a", "w", { waitMs: 1000 });
  assert.deepEqual(again.messages.map((m) => [m.seq, m.attempt]), [[3, 2]]);
  assert.deepEqual(await c.done("a", "w", [messages[1]]), ["lost"]);
  assert.deepEqual(await c.done("a", "w", again.messages), ["held"]);
  await c.deleteConsumer("a", "w");
});

test("the primary among several servers", async (t) => {
  const primary = await server();
  const follower = await server("--follow", primary);
  const c = await connect({ servers: [follower, primary] });
  t.after(() => c.close());
  assert.equal(c.follower, false);
  await c.createStream("a");
  const d = await connect({ servers: [follower] });
  t.after(() => d.close());
  assert.equal(d.follower, true);
  await assert.rejects(d.publish("a", "x"), (e) => refused("follower")(e) || refused("not found")(e));
  await d.promote();
  await d.createStream("b");
});

test("tokens, broken connections and nonsense", async () => {
  const s = await server("--token", "secret");
  await assert.rejects(connect({ servers: s }), refused("unauthorized"));
  const c = await connect({ servers: s, token: "secret" });
  await c.createStream("a");
  const open = c.fetch("a", 1, { waitMs: 60_000 });
  c.close();
  await assert.rejects(open, Lost);
  await assert.rejects(c.info(), Lost);
  await assert.rejects(connect({ servers: "127.0.0.1:1" }), Lost);
  const liar = net.createServer((x) => x.end("HTTP/1.1 400 Bad Request\r\n\r\n")).listen(0);
  await new Promise((r) => liar.once("listening", r));
  await assert.rejects(connect({ servers: `127.0.0.1:${liar.address().port}` }), Lost);
  liar.close();
  const held = [];
  const mute = net.createServer((x) => held.push(x)).listen(0);
  await new Promise((r) => mute.once("listening", r));
  await assert.rejects(connect({ servers: `127.0.0.1:${mute.address().port}`, timeoutMs: 200 }), Lost);
  held.forEach((x) => x.destroy());
  mute.close();
});
