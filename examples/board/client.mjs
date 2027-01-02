// A bloodstream client for browsers and Node, over anything that carries bytes in order.
//
// A wire is `{ send(bytes), close(), onbytes, onclose }`: the engine in this page (web/machine.mjs),
// a WebSocket to serve.mjs, or a TCP socket (tcp.mjs). docs/protocol.md describes the bytes.
// For a program in Node, clients/typescript is the better choice.

const CODES = ['unknown error', 'bad request', 'unauthorized', 'not found', 'already exists', 'conflict', 'lease lost',
  'too large', 'storage failure', 'follower', 'forbidden', 'full']
const MAX_FRAME = 2 * 16_777_216
const utf8 = new TextEncoder()
const text = new TextDecoder()

/** The server said no, and nothing changed. */
export class Refused extends Error {
  constructor(code, detail) {
    super(detail ? `${code}: ${detail}` : code)
    this.code = code
    this.detail = detail
  }
}

/** The connection broke. Nobody knows whether the requests under way took effect: repeat them with the same ids. */
export class Lost extends Error {}

const TABLE = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1
  return n >>> 0
})
function crc32(b) {
  let c = 0xffffffff
  for (let i = 0; i < b.length; i++) c = TABLE[(c ^ b[i]) & 255] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

const view = (b) => new DataView(b.buffer, b.byteOffset, b.byteLength)
const u64 = (v, at) => v.getUint32(at, true) + v.getUint32(at + 4, true) * 0x1_0000_0000

class Writer {
  #b = new Uint8Array(256)
  #v = view(this.#b)
  #n = 9
  #room(n) {
    const at = this.#n
    this.#n += n
    if (this.#n > this.#b.length) {
      const b = new Uint8Array(Math.max(this.#n, 2 * this.#b.length))
      b.set(this.#b)
      this.#b = b
      this.#v = view(b)
    }
    return at
  }
  raw(b) { const at = this.#room(b.length); this.#b.set(b, at); return this }
  u8(n) { const at = this.#room(1); this.#b[at] = n; return this }
  u16(n) { const at = this.#room(2); this.#v.setUint16(at, n, true); return this }
  u32(n) { const at = this.#room(4); this.#v.setUint32(at, n, true); return this }
  u64(n) {
    if (!Number.isSafeInteger(n) || n < 0) throw new RangeError(`${n} is not a number from 0 to 2^53 - 1`)
    return this.u32(n % 0x1_0000_0000).u32(Math.floor(n / 0x1_0000_0000))
  }
  short(s) {
    const b = utf8.encode(s)
    if (b.length > 255) throw new Refused('too large', 'name')
    return this.u8(b.length).raw(b)
  }
  start(s) { return s === 'new' ? this.u8(2).u64(0) : this.u8(0).u64(s) }
  leases(list) {
    this.u32(list.length)
    for (const l of list) this.u64(l.seq).u64(l.lease)
    return this
  }
  frame(corr, op) {
    this.#v.setUint32(0, this.#n - 4, true)
    this.#v.setUint32(4, corr, true)
    this.#b[8] = op
    return this.#b.slice(0, this.#n)
  }
}

export const MESSAGE = 1
export const CONTROL = 2
export const FORK = 3

/** Every record in `b`, with its checksum checked: messages, and what the server itself wrote. */
function records(b) {
  const v = view(b)
  const out = []
  for (let at = 0; at < b.length;) {
    const size = b.length - at < 40 ? 0 : v.getUint32(at, true)
    if (size < 40 || at + size > b.length || crc32(b.subarray(at + 8, at + size)) !== v.getUint32(at + 4, true)) {
      throw new Lost('damaged record in an answer')
    }
    const subject = at + 40
    const id = subject + v.getUint16(at + 34, true)
    const payload = id + v.getUint16(at + 36, true)
    out.push({
      seq: u64(v, at + 8), time: u64(v, at + 16), kind: b[at + 32], more: (b[at + 33] & 1) === 1, size,
      subject: text.decode(b.subarray(subject, id)), id: text.decode(b.subarray(id, payload)), payload: b.slice(payload, at + size),
    })
    at += size
  }
  return out
}

const EVENTS = ['', 'create', 'delete', 'deliver', 'settle', 'release', 'extend', 'reset', 'restore']

/** What a control record says: `{ event, seqs }`, for the events of a queue that concern messages. */
export function control(r) {
  const v = view(r.payload)
  const event = EVENTS[r.payload[0]] ?? ''
  const seqs = []
  if (event === 'deliver') for (let at = 25; at + 16 <= v.byteLength; at += 16) seqs.push(u64(v, at))
  if (event === 'settle') for (let at = 1; at + 8 <= v.byteLength; at += 8) seqs.push(u64(v, at))
  if (event === 'release') seqs.push(u64(v, 1))
  if (event === 'extend') for (let at = 9; at + 8 <= v.byteLength; at += 8) seqs.push(u64(v, at))
  return { event, seqs }
}

export const textOf = (m) => text.decode(m.payload)

export class Client {
  #wire
  #corr = 0
  #waiting = new Map()
  #have = new Uint8Array(0)
  #ended
  /** Settles when the connection is gone. */
  closed

  constructor(wire) {
    this.#wire = wire
    let over
    this.closed = new Promise((resolve) => { over = resolve })
    wire.onbytes = (b) => this.#receive(b)
    wire.onclose = (why) => { this.#end(new Lost(why ?? 'the server closed the connection')); over() }
  }

  close() {
    this.#end(new Lost('the client was closed'))
  }

  #end(why) {
    if (this.#ended) return
    this.#ended = why
    for (const w of this.#waiting.values()) w.reject(why)
    this.#waiting.clear()
    this.#wire.close()
  }

  #receive(b) {
    if (this.#have.length) {
      const all = new Uint8Array(this.#have.length + b.length)
      all.set(this.#have)
      all.set(b, this.#have.length)
      b = all
    }
    while (b.length >= 9) {
      const v = view(b)
      const size = v.getUint32(0, true) + 4
      if (size < 9 || size > MAX_FRAME) return this.#end(new Lost('the server sent something else than an answer'))
      if (b.length < size) break
      const corr = v.getUint32(4, true)
      const w = this.#waiting.get(corr)
      if (!w) return this.#end(new Lost('answer to a request that nobody made'))
      this.#waiting.delete(corr)
      const body = b.slice(9, size)
      if (b[8] === 255) w.reject(new Refused(CODES[view(body).getUint16(0, true)] ?? CODES[0], text.decode(body.subarray(2))))
      else w.resolve(body)
      b = b.subarray(size)
    }
    this.#have = b.slice()
  }

  #ask(op, body) {
    if (this.#ended) return Promise.reject(this.#ended)
    return new Promise((resolve, reject) => {
      this.#corr = (this.#corr + 1) >>> 0
      this.#waiting.set(this.#corr, { resolve, reject })
      this.#wire.send(body.frame(this.#corr, op))
    })
  }

  async hello(token = '') {
    await this.#ask(1, new Writer().u16(1).short(token))
  }

  async createStream(name, { retainBytes = 0, segmentBytes = 0, dedupeMs = 120_000 } = {}) {
    await this.#ask(2, new Writer().short(name).u64(retainBytes).u64(0).u64(segmentBytes).u64(dedupeMs))
  }

  async info(stream = '') {
    return JSON.parse(text.decode(await this.#ask(4, new Writer().short(stream))))
  }

  /**
   * Stores all of `drafts` or none, and answers their numbers. With `consumer` and `done` the leases of
   * that queue end in the same commit, and a lease that somebody else has by now refuses all of it.
   */
  async publish(stream, drafts, { consumer, done = [] } = {}) {
    const w = new Writer().short(stream).u8(consumer ? 4 : 0)
    if (consumer) w.short(consumer).leases(done)
    w.u32(drafts.length)
    for (const d of drafts) {
      const [subject, id, payload] = [d.subject, d.id ?? '', d.payload ?? ''].map((s) => utf8.encode(s))
      if (subject.length > 255 || id.length > 255) throw new Refused('too large', 'message')
      w.u16(subject.length).u16(id.length).u32(payload.length).raw(subject).raw(id).raw(payload)
    }
    const v = view(await this.#ask(5, w))
    const repeated = v.getUint32(16, true)
    return drafts.map((_, i) => (repeated ? u64(v, 20 + 8 * i) : u64(v, 0) + i))
  }

  /** A piece of the log from message `start` on, as it is: messages, forks and the events of the queues. */
  async log(stream, start = 1, { waitMs = 0, maxBytes = 1 << 20 } = {}) {
    const b = await this.#ask(6, new Writer().short(stream).start(start).u32(maxBytes).u32(waitMs).short('>'))
    const v = view(b)
    return { records: records(b.subarray(24)), next: u64(v, 0), last: u64(v, 8), first: u64(v, 16) }
  }

  /** The last messages of `subject`, oldest first, through all the forks that it came from. */
  async history(stream, subject, { limit = 200 } = {}) {
    return records((await this.#ask(7, new Writer().short(stream).u64(0).u32(limit).u32(1 << 20).short(subject))).subarray(9))
  }

  /** Starts `target` from message `at` of `source`. Copies nothing. */
  async fork(stream, source, target, at) {
    return u64(view(await this.#ask(8, new Writer().short(stream).u64(at).short(source).short(target))), 0)
  }

  async createConsumer(stream, name, { filter, leaseMs, maxDeliver }) {
    await this.#ask(9, new Writer().short(stream).short(name).short(filter).u64(leaseMs).u64(maxDeliver).u64(1024).start(1))
  }

  /** Takes one task, and waits up to `waitMs` for it. Answers `undefined` if there was none. */
  async pull(stream, consumer, { waitMs = 0 } = {}) {
    const b = await this.#ask(11, new Writer().short(stream).short(consumer).u32(1).u32(1 << 20).u32(waitMs))
    const v = view(b)
    if (v.getUint32(16, true) === 0) return undefined
    return { ...records(b.subarray(24))[0], lease: u64(v, 0), deadlineMs: u64(v, 8), attempt: v.getUint32(20, true) }
  }
}
