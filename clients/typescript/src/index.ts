/**
 * A client for bloodstream without dependencies, for Node.js 22.2 or later, Bun and Deno.
 *
 *     import { connect } from "bloodstream";
 *     const s = await connect();
 *     await s.createStream("agents");
 *     await s.publish("agents", "run.1.step", "think");
 *     for await (const m of s.follow("agents")) console.log(m.seq, m.subject, m.text());
 *
 * One client is one connection, and any number of requests can be under way on it at once.
 * docs/protocol.md in the repository describes the protocol.
 */

import * as net from "node:net";
import * as tls from "node:tls";
import { crc32 } from "node:zlib";

const PROTOCOL_VERSION = 1;
const MAX_FRAME = 2 * 16_777_216;
const MAX_PAYLOAD = 8_388_608;
const HEADER = 40;

const CODES: Record<number, Code> = {
  1: "bad request", 2: "unauthorized", 3: "not found", 4: "already exists", 5: "conflict", 6: "lease lost",
  7: "too large", 8: "storage failure", 9: "follower", 10: "forbidden", 11: "full",
};

export type Code =
  | "bad request" | "unauthorized" | "not found" | "already exists" | "conflict" | "lease lost"
  | "too large" | "storage failure" | "follower" | "forbidden" | "full" | "unknown error";

/** The server said no, and nothing changed. */
export class Refused extends Error {
  override name = "Refused";
  constructor(readonly code: Code, readonly detail: string) {
    super(detail ? `${code}: ${detail}` : code);
  }
}

/**
 * The connection broke. Whether the requests that were under way took effect is unknown: connect
 * again and repeat them with the same ids.
 */
export class Lost extends Error {
  override name = "Lost";
}

/** The proof that a message is ours to work on. */
export interface Lease {
  readonly seq: number;
  readonly lease: number;
}

export class Message {
  constructor(
    readonly seq: number,
    /** Microseconds since 1970, set by the server. */
    readonly time: number,
    readonly subject: string,
    readonly id: string,
    readonly payload: Buffer,
    /** For work: the lease, and how often the message was handed out, this time included. */
    readonly lease: number = 0,
    readonly attempt: number = 0,
  ) {}
  text(): string {
    return this.payload.toString("utf8");
  }
  json<T = unknown>(): T {
    return JSON.parse(this.text()) as T;
  }
}

export type Payload = string | Uint8Array;

export interface Draft {
  subject: string;
  payload?: Payload;
  /** Publishing the same id again within the window of the stream has no effect. */
  id?: string;
}

export interface Terms {
  /** The number that the newest message of the stream must have. */
  expectStream?: number;
  /** The same for the subject of the first message, 0 for a new subject. */
  expectSubject?: number;
  /** The consumer that gave out the leases in `done`. They end in the same commit. */
  consumer?: string;
  done?: readonly Lease[];
}

export interface StreamOptions {
  /** Drop the oldest messages above this size, or older than this. 0 for no limit. */
  retainBytes?: number;
  retainMs?: number;
  segmentBytes?: number;
  /** How long a message id is remembered. */
  dedupeMs?: number;
}

export interface ConsumerOptions {
  filter?: string;
  leaseMs?: number;
  /** Attempts before a message goes to `$dead.<name>.<subject>`, 0 for no limit. */
  maxDeliver?: number;
  maxInflight?: number;
  start?: Start;
}

/** A message number, or "new" for the place after the newest message. */
export type Start = number | "new";

export interface Fetched {
  messages: Message[];
  /** Where to go on, and the newest and oldest numbers in the stream. */
  next: number;
  last: number;
  first: number;
}

export interface History {
  messages: Message[];
  /** For the page before this one, 0 at the beginning. */
  before: number;
  /** Older messages existed and were dropped by the limits of the stream. */
  truncated: boolean;
}

export interface Work {
  messages: Message[];
  /** When the lease ends, in milliseconds since 1970 on the clock of the server. */
  deadlineMs: number;
}

/** "held": it was ours. "lost": another worker has it. "gone": it was done already. */
export type Verdict = "held" | "lost" | "gone";

export interface ConnectOptions {
  /** `host:port`, or several of them: then this connects to the primary among them. */
  servers?: string | readonly string[];
  token?: string;
  /** How long to wait for an answer beyond what a request asks for. */
  timeoutMs?: number;
  /** For a proxy in front of the server: `true`, or the options of `tls.connect`. */
  tls?: boolean | tls.ConnectionOptions;
}

/**
 * Connects and says hello. With several servers this connects to the primary among them, or to a
 * follower, which only answers readers, if none of them is the primary. After `Lost`, or `Refused`
 * with the code "follower", connect again.
 */
export async function connect(options: ConnectOptions = {}): Promise<Client> {
  const given = options.servers ?? "127.0.0.1:7433";
  const servers = typeof given === "string" ? [given] : given;
  let spare: Client | undefined;
  let why: unknown = new Lost("no address");
  for (const server of servers) {
    let c: Client;
    try {
      c = await Client.open(server, options);
    } catch (e) {
      why = e;
      if (e instanceof Refused) throw e;
      continue;
    }
    if (!c.follower) {
      spare?.close();
      return c;
    }
    if (spare) c.close();
    else spare = c;
  }
  if (spare) return spare;
  throw why;
}

/** Leaves a limit as it is. */
const KEEP = Buffer.alloc(8, 255);

class Writer {
  private parts: Buffer[] = [];
  private size = 0;
  raw(b: Uint8Array): this {
    const part = Buffer.isBuffer(b) ? b : Buffer.from(b.buffer, b.byteOffset, b.byteLength);
    this.parts.push(part);
    this.size += part.length;
    return this;
  }
  u8(n: number): this {
    return this.raw(Buffer.of(n));
  }
  u16(n: number): this {
    const b = Buffer.allocUnsafe(2);
    b.writeUInt16LE(n);
    return this.raw(b);
  }
  u32(n: number): this {
    const b = Buffer.allocUnsafe(4);
    b.writeUInt32LE(n);
    return this.raw(b);
  }
  u64(n: number): this {
    if (!Number.isSafeInteger(n) || n < 0) throw new RangeError(`${n} is not a number from 0 to 2^53 - 1`);
    const b = Buffer.allocUnsafe(8);
    b.writeUInt32LE(n % 0x1_0000_0000, 0);
    b.writeUInt32LE(Math.floor(n / 0x1_0000_0000), 4);
    return this.raw(b);
  }
  short(s: string): this {
    const b = Buffer.from(s, "utf8");
    if (b.length > 255) throw new Refused("too large", "name");
    return this.u8(b.length).raw(b);
  }
  start(s: Start): this {
    return s === "new" ? this.u8(2).u64(0) : this.u8(0).u64(s);
  }
  leases(list: readonly Lease[]): this {
    this.u32(list.length);
    for (const l of list) this.u64(l.seq).u64(l.lease);
    return this;
  }
  frame(corr: number, op: number): Buffer {
    const head = Buffer.allocUnsafe(9);
    head.writeUInt32LE(this.size + 5, 0);
    head.writeUInt32LE(corr, 4);
    head[8] = op;
    return Buffer.concat([head, ...this.parts], this.size + 9);
  }
}

function u64(b: Buffer, at: number): number {
  return b.readUInt32LE(at) + b.readUInt32LE(at + 4) * 0x1_0000_0000;
}

/** The messages among the records in `b`, with their checksums checked. */
function records(b: Buffer): Message[] {
  const out: Message[] = [];
  let at = 0;
  while (at < b.length) {
    const size = b.length - at < HEADER ? 0 : b.readUInt32LE(at);
    if (size < HEADER || at + size > b.length || crc32(b.subarray(at + 8, at + size)) !== b.readUInt32LE(at + 4)) {
      throw new Lost("damaged record in an answer");
    }
    if (b[at + 32] === 1) {
      const subject = at + HEADER;
      const id = subject + b.readUInt16LE(at + 34);
      const payload = id + b.readUInt16LE(at + 36);
      out.push(new Message(u64(b, at + 8), u64(b, at + 16), b.toString("utf8", subject, id), b.toString("utf8", id, payload), b.subarray(payload, at + size)));
    }
    at += size;
  }
  return out;
}

interface Waiting {
  resolve(b: Buffer): void;
  reject(e: Error): void;
  timer: NodeJS.Timeout;
}

export class Client {
  /** Whether the server copies another one and takes no writes. */
  follower = false;
  private corr = 0;
  private waiting = new Map<number, Waiting>();
  private chunks: Buffer[] = [];
  private have = 0;
  private ended: Error | undefined;

  private constructor(private readonly socket: net.Socket, private readonly timeoutMs: number) {
    socket.setNoDelay(true);
    socket.on("data", (b: Buffer) => this.receive(b));
    socket.on("error", (e) => this.end(new Lost(e.message)));
    socket.on("close", () => this.end(new Lost("the server closed the connection")));
  }

  /** Connects to one server. `connect` is the usual way. */
  static async open(server: string, options: ConnectOptions = {}): Promise<Client> {
    const at = server.lastIndexOf(":");
    const host = at < 0 ? server : server.slice(0, at).replace(/^\[|\]$/g, "");
    const port = at < 0 ? 7433 : Number(server.slice(at + 1));
    const timeoutMs = options.timeoutMs ?? 10_000;
    const socket = await new Promise<net.Socket>((resolve, reject) => {
      const more = typeof options.tls === "object" ? options.tls : {};
      const s: net.Socket = options.tls
        ? tls.connect({ host, port, ...(net.isIP(host) ? {} : { servername: host }), ...more })
        : net.connect({ host, port });
      const fail = (e: Error) => {
        s.destroy();
        reject(new Lost(`${server}: ${e.message}`));
      };
      s.setTimeout(timeoutMs, () => fail(new Error("no answer")));
      s.once("error", fail);
      s.once(options.tls ? "secureConnect" : "connect", () => {
        s.setTimeout(0);
        s.off("error", fail);
        resolve(s);
      });
    });
    const c = new Client(socket, timeoutMs);
    try {
      const hello = await c.ask(1, new Writer().u16(PROTOCOL_VERSION).short(options.token ?? ""));
      c.follower = hello[2] === 2;
    } catch (e) {
      c.close();
      throw e;
    }
    return c;
  }

  /** Ends the connection. Requests that are under way fail with `Lost`. */
  close(): void {
    this.end(new Lost("the client was closed"));
  }

  [Symbol.dispose](): void {
    this.close();
  }

  private end(why: Error): void {
    if (this.ended) return;
    this.ended = why;
    this.socket.destroy();
    for (const w of this.waiting.values()) {
      clearTimeout(w.timer);
      w.reject(why);
    }
    this.waiting.clear();
  }

  private receive(b: Buffer): void {
    this.chunks.push(b);
    this.have += b.length;
    while (this.have >= 9) {
      if (this.chunks[0]!.length < 4) this.chunks = [Buffer.concat(this.chunks)];
      const size = this.chunks[0]!.readUInt32LE(0) + 4;
      if (size < 9 || size > MAX_FRAME) return this.end(new Lost("the server sent something else than an answer"));
      if (this.have < size) return;
      const all = this.chunks.length === 1 ? this.chunks[0]! : Buffer.concat(this.chunks);
      this.chunks = all.length > size ? [all.subarray(size)] : [];
      this.have = all.length - size;
      const corr = all.readUInt32LE(4);
      const w = this.waiting.get(corr);
      if (!w) return this.end(new Lost("answer to a request that nobody made"));
      this.waiting.delete(corr);
      clearTimeout(w.timer);
      const body = all.subarray(9, size);
      if (all[8] === 255) w.reject(new Refused(CODES[body.length < 2 ? 0 : body.readUInt16LE(0)] ?? "unknown error", body.toString("utf8", 2)));
      else w.resolve(body);
    }
  }

  private ask(op: number, body: Writer, waitMs = 0): Promise<Buffer> {
    if (this.ended) return Promise.reject(this.ended);
    return new Promise((resolve, reject) => {
      do this.corr = (this.corr + 1) >>> 0;
      while (this.waiting.has(this.corr));
      const timer = setTimeout(() => this.end(new Lost("no answer in time")), this.timeoutMs + waitMs);
      this.waiting.set(this.corr, { resolve, reject, timer });
      this.socket.write(body.frame(this.corr, op));
    });
  }

  async createStream(name: string, o: StreamOptions = {}): Promise<void> {
    await this.ask(2, new Writer().short(name).u64(o.retainBytes ?? 0).u64(o.retainMs ?? 0).u64(o.segmentBytes ?? 0).u64(o.dedupeMs ?? 120_000));
  }

  /** Changes the limits that are given. What they ask to delete goes within seconds. */
  async changeStream(name: string, o: StreamOptions): Promise<void> {
    const body = new Writer().short(name);
    for (const v of [o.retainBytes, o.retainMs, o.segmentBytes, o.dedupeMs]) v === undefined ? body.raw(KEEP) : body.u64(v);
    await this.ask(19, body);
  }

  async deleteStream(name: string): Promise<void> {
    await this.ask(3, new Writer().short(name));
  }

  /** The state of one stream, or of the server and all streams. */
  async info(stream = ""): Promise<any> {
    return JSON.parse((await this.ask(4, new Writer().short(stream))).toString("utf8"));
  }

  /** Makes the follower that this is connected to the primary. The old primary must be stopped first. */
  async promote(): Promise<void> {
    await this.ask(15, new Writer());
    this.follower = false;
  }

  /** Publishes one message and answers its number once it is in the log. */
  async publish(stream: string, subject: string, payload: Payload = "", o: Terms & { id?: string } = {}): Promise<number> {
    const { id, ...terms } = o;
    const draft: Draft = id === undefined ? { subject, payload } : { subject, payload, id };
    return (await this.publishBatch(stream, [draft], terms))[0]!;
  }

  /** Publishes all of the messages or none, and answers their numbers. */
  async publishBatch(stream: string, drafts: readonly Draft[], t: Terms = {}): Promise<number[]> {
    if (t.expectStream !== undefined && t.expectSubject !== undefined) throw new TypeError("one expectation at a time");
    if (t.done && !t.consumer) throw new TypeError("done needs the name of the consumer");
    const expect = t.expectStream ?? t.expectSubject;
    const flags = (t.expectStream !== undefined ? 1 : 0) | (t.expectSubject !== undefined ? 2 : 0) | (t.consumer ? 4 : 0);
    const w = new Writer().short(stream).u8(flags);
    if (expect !== undefined) w.u64(expect);
    if (t.consumer) w.short(t.consumer).leases(t.done ?? []);
    w.u32(drafts.length);
    for (const d of drafts) {
      const subject = Buffer.from(d.subject, "utf8");
      const id = Buffer.from(d.id ?? "", "utf8");
      const payload = typeof d.payload === "string" ? Buffer.from(d.payload, "utf8") : (d.payload ?? Buffer.alloc(0));
      if (subject.length > 255 || id.length > 255 || payload.length > MAX_PAYLOAD) throw new Refused("too large", "message");
      w.u16(subject.length).u16(id.length).u32(payload.length).raw(subject).raw(id).raw(payload);
    }
    const b = await this.ask(5, w);
    const repeated = b.readUInt32LE(16);
    return drafts.map((_, i) => (repeated ? u64(b, 20 + 8 * i) : u64(b, 0) + i));
  }

  /** Reads messages from `start` on, and waits up to `waitMs` if there is none yet. */
  async fetch(stream: string, start: Start = 1, o: { filter?: string; maxBytes?: number; waitMs?: number } = {}): Promise<Fetched> {
    const filter = o.filter ?? ">";
    const waitMs = o.waitMs ?? 0;
    const b = await this.ask(6, new Writer().short(stream).start(start).u32(o.maxBytes ?? 1 << 20).u32(waitMs).short(filter), waitMs);
    // Without a filter the server sends a piece of its log as it is, dead letters included.
    const messages = records(b.subarray(24)).filter((m) => filter.startsWith("$") || !m.subject.startsWith("$"));
    return { messages, next: u64(b, 0), last: u64(b, 8), first: u64(b, 16) };
  }

  /** All messages from `start` on, waiting for new ones without end. */
  async *follow(stream: string, start: Start = 1, o: { filter?: string } = {}): AsyncGenerator<Message, never, void> {
    for (;;) {
      const f = await this.fetch(stream, start, { ...o, waitMs: 30_000 });
      yield* f.messages;
      start = f.next;
    }
  }

  /** The last messages of `subject`, oldest first, through all the forks that it came from. */
  async history(stream: string, subject: string, o: { limit?: number; before?: number; maxBytes?: number } = {}): Promise<History> {
    const b = await this.ask(7, new Writer().short(stream).u64(o.before ?? 0).u32(o.limit ?? 100).u32(o.maxBytes ?? 1 << 20).short(subject));
    return { messages: records(b.subarray(9)), before: u64(b, 0), truncated: b[8] !== 0 };
  }

  /** Starts `target` from message `at` of `source`, 0 for its newest one. Copies nothing. */
  async fork(stream: string, source: string, target: string, at = 0): Promise<number> {
    return u64(await this.ask(8, new Writer().short(stream).u64(at).short(source).short(target)), 0);
  }

  /** Creates a work queue over the messages that match the filter. */
  async createConsumer(stream: string, name: string, o: ConsumerOptions = {}): Promise<void> {
    await this.ask(9, new Writer().short(stream).short(name).short(o.filter ?? ">").u64(o.leaseMs ?? 30_000).u64(o.maxDeliver ?? 0).u64(o.maxInflight ?? 1024).start(o.start ?? 1));
  }

  async deleteConsumer(stream: string, name: string): Promise<void> {
    await this.ask(10, new Writer().short(stream).short(name));
  }

  /** Takes up to `max` messages, and waits up to `waitMs` for the first. */
  async pull(stream: string, consumer: string, o: { max?: number; waitMs?: number; maxBytes?: number } = {}): Promise<Work> {
    const waitMs = o.waitMs ?? 0;
    const b = await this.ask(11, new Writer().short(stream).short(consumer).u32(o.max ?? 1).u32(o.maxBytes ?? 1 << 20).u32(waitMs), waitMs);
    const lease = u64(b, 0);
    const n = b.readUInt32LE(16);
    const messages = records(b.subarray(20 + 4 * n)).map(
      (m, i) => new Message(m.seq, m.time, m.subject, m.id, m.payload, lease, b.readUInt32LE(20 + 4 * i)),
    );
    return { messages, deadlineMs: u64(b, 8) };
  }

  /** Ends leases: the work is done. */
  done(stream: string, consumer: string, leases: readonly Lease[]): Promise<Verdict[]> {
    return this.settle(stream, consumer, 1, 0, leases);
  }

  /** Gives work back, to be handed out again after `delayMs`. */
  retry(stream: string, consumer: string, leases: readonly Lease[], delayMs = 0): Promise<Verdict[]> {
    return this.settle(stream, consumer, 2, delayMs, leases);
  }

  /** Keeps leases for `leaseMs` from now. */
  extend(stream: string, consumer: string, leases: readonly Lease[], leaseMs: number): Promise<Verdict[]> {
    return this.settle(stream, consumer, 3, leaseMs, leases);
  }

  private async settle(stream: string, consumer: string, verb: number, ms: number, leases: readonly Lease[]): Promise<Verdict[]> {
    const b = await this.ask(12, new Writer().short(stream).short(consumer).u8(verb).u64(ms).leases(leases));
    return Array.from(b, (x) => (["held", "lost", "gone"] as const)[x] ?? "gone");
  }
}
