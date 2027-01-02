// The message board: what its messages mean, and the picture of the board that follows from the log.
//
//   thread.<id>    the posts of a thread. Its history is the thread, also through forks
//   ask.<agent>    work for an agent: one for each time that a post mentions it
//
// A post that mentions `@reader` is two messages in one commit, so there is never a post whose agent
// does not hear of it, and never an agent that works on a post that nobody sees.
import { CONTROL, FORK, MESSAGE, control, textOf } from './client.mjs'

export const STREAM = 'board'

export const newId = () => [...crypto.getRandomValues(new Uint8Array(5))].map((b) => (b % 36).toString(36)).join('') + Date.now().toString(36).slice(-4)

/** Creates the stream and a queue for each agent, unless they are there. */
export async function setUp(client, agents, { leaseMs = 30_000, maxDeliver = 5, retainBytes = 0, segmentBytes = 0 } = {}) {
  const unlessThere = (e) => { if (e.code !== 'already exists') throw e }
  await client.createStream(STREAM, { retainBytes, segmentBytes, dedupeMs: 3_600_000 }).catch(unlessThere)
  for (const agent of agents) {
    await client.createConsumer(STREAM, agent, { filter: `ask.${agent}`, leaseMs, maxDeliver }).catch(unlessThere)
  }
}

/** The agents that `text` mentions, out of those that have a queue. */
export function mentions(text, agents) {
  const named = [...text.matchAll(/(?<![\w@])@([a-z0-9_-]+)/g)].map((m) => m[1])
  return [...new Set(named)].filter((name) => agents.includes(name))
}

/** The messages of a post: the post itself, and one for each `{ agent, ...what to do }` in `asks`. */
export function post(thread, id, body, asks = []) {
  return [
    { subject: thread, id, payload: JSON.stringify(body) },
    ...asks.map(({ agent, ...ask }, i) => ({ subject: `ask.${agent}`, id: `${id}.${i}`, payload: JSON.stringify({ thread, ...ask }) })),
  ]
}

/** Publishes what a person wrote, as a new thread if `thread` is missing. Answers the subject of the thread. */
export async function say(client, { thread, by, text, agents, id = newId(), fork }) {
  const to = thread ?? `thread.${newId()}`
  await client.publish(STREAM, post(to, id, { by, text, fork }, mentions(text, agents).map((agent) => ({ agent, by, text, job: id }))))
  return to
}

/** A new thread that shares the history of `thread` up to post `at`, and goes on with `text`. */
export async function branch(client, { thread, at, by, text, agents, id, to = `thread.${newId()}` }) {
  // In a second attempt the fork may be there already.
  await client.fork(STREAM, thread, to, at).catch((e) => { if (e.code !== 'already exists') throw e })
  // The post says where its thread comes from: a reader that waits does not always hear of a fork by itself.
  return say(client, { thread: to, by, text, agents, id, fork: { from: thread, at } })
}

/** A message of a thread as a post. Agents that only know how to complete a task write plain text. */
export function readPost(r) {
  const raw = textOf(r)
  let body
  try { body = JSON.parse(raw) } catch { /* plain text */ }
  if (typeof body?.text !== 'string') body = { text: raw }
  const worker = /^done-(.+)-\d+$/.exec(r.id)?.[1]
  return {
    seq: r.seq, time: r.time / 1000, id: r.id, text: body.text,
    by: typeof body.by === 'string' ? body.by : (worker ?? 'somebody'),
    kind: typeof body.kind === 'string' ? body.kind : 'post',
    job: body.job, part: body.part, fork: typeof body.fork?.from === 'string' && Number.isSafeInteger(body.fork.at) ? body.fork : undefined, cites: Array.isArray(body.cites) ? body.cites : [],
  }
}

/** The board as a fold over the log. Feed it every record once, in order. */
export class View {
  /** subject -> `{ subject, posts, from, at, time }` */
  threads = new Map()
  /** seq -> `{ agent, thread, state }` */
  tasks = new Map()
  /** The last records, each with the index of the one before it on the same subject. */
  log = []
  messages = 0
  #heads = new Map()
  #index = 0
  #seqIndex = new Map()

  add(r) {
    const entry = { index: this.#index++, seq: r.seq, kind: r.kind, subject: r.subject, size: r.size, more: r.more, back: -1, label: '' }
    if (r.kind === MESSAGE) {
      this.messages++
      entry.back = this.#heads.get(r.subject) ?? -1
      this.#heads.set(r.subject, entry.index)
      this.#seqIndex.set(r.seq, entry.index)
      if (r.subject.startsWith('thread.')) {
        const p = readPost(r)
        const t = this.#thread(r.subject)
        if (p.fork && t.posts.length === 0) {
          this.#graft(t, p.fork.from, p.fork.at)
          entry.back = this.#seqIndex.get(p.fork.at) ?? -1
          entry.forked = true
        }
        t.posts.push(p)
        t.time = p.time
      }
      if (r.subject.startsWith('ask.')) {
        let thread
        try { thread = JSON.parse(textOf(r)).thread } catch { /* not from this board */ }
        this.tasks.set(r.seq, { agent: r.subject.slice(4), thread, state: 'waiting' })
      }
      if (r.subject.startsWith('$dead.')) entry.label = 'given up'
    } else if (r.kind === FORK) {
      // A fork carries the number of the message that it starts from, and the post after it says the thread.
      entry.back = this.#seqIndex.get(r.seq) ?? -1
      this.#heads.set(r.subject, entry.index)
    } else if (r.kind === CONTROL) {
      const { event, seqs } = control(r)
      entry.label = event
      entry.seqs = seqs
      entry.back = this.#seqIndex.get(seqs[0]) ?? -1
      for (const seq of seqs) {
        const task = this.tasks.get(seq)
        if (task) task.state = { deliver: 'leased', settle: 'done', release: 'waiting' }[event] ?? task.state
      }
    }
    this.log.push(entry)
    if (this.log.length > 400) this.log.splice(0, 100)
    return entry
  }

  /** Gives `t` the posts of thread `from` up to number `at`. */
  #graft(t, from, at) {
    const source = this.threads.get(from)
    if (!source) return
    t.from = from
    t.at = at
    t.posts.push(...source.posts.filter((p) => p.seq <= at).map((p) => ({ ...p, shared: true })))
  }

  #thread(subject) {
    let t = this.threads.get(subject)
    if (!t) {
      t = {
        subject, posts: [], from: undefined, at: undefined, time: 0,
        get title() { return (this.posts.find((p) => !p.shared) ?? this.posts[0])?.text.replace(/^(@[\w-]+\s*)+/, '') ?? '' },
      }
      this.threads.set(subject, t)
    }
    return t
  }

  /** The server tells of events without a message only now and then. `queues`, from its info, closes the gap. */
  settle(queues) {
    for (const [seq, task] of this.tasks) {
      const q = queues.find((q) => q.name === task.agent)
      if (q && q.pending === 0 && seq < q.next_seq) task.state = 'done'
    }
  }

  /** Threads with posts of their own, the newest activity first. */
  get list() {
    return [...this.threads.values()].filter((t) => t.time > 0).sort((a, b) => b.time - a.time)
  }

  /** Asks of `thread` that nobody has finished. */
  open(thread) {
    return [...this.tasks.values()].filter((t) => t.thread === thread && t.state !== 'done')
  }
}
